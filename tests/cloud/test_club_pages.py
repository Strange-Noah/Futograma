"""Production screen boundaries with synthetic records only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ops.cloud.club_pages import assets, display_data, position_key, project
from ops.cloud.pages_target import target, unchanged


class PublishedClubs(unittest.TestCase):
    def test_no_change_check_date_and_versioned_static(self):
        raw = b'{"browser_sha256":"example"}'
        first = dict(checkedThrough='2027-01-01', name='X</script>', generation=1)
        content = assets(first)
        self.assertEqual(set(content), {'index.html', 'app.js', 'style.css'})
        page = content['index.html']
        self.assertNotIn(b'X</script>', page)
        self.assertIn(b"script-src 'self'", page)
        self.assertIn(b'app.js?v=', page)
        self.assertNotIn(b'/*DATA*/', page)
        self.assertNotIn(b'/*VIEW*/', page)
        expected = target(raw, 'a'*40, content)
        site = {**content, 'data/manifest.json': raw, 'target.json': json.dumps(expected).encode()}
        self.assertTrue(unchanged(expected, site.get))
        for change in [dict(checkedThrough='2027-01-02'), dict(generation=2)]:
            after = target(raw, 'a'*40, assets(dict(first, **change)))
            self.assertFalse(unchanged(after, site.get))

    def test_fail_closed_on_pointer_and_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pointer = dict(generation=1, current=dict(version='v1', database=dict(sha256='old')))
            meta = dict(generation=2, path='database/Futograma.sqlite.gz', version='v1',
                        source_sha256='old', archive_sha256='invalid')
            (root/'manifest.json').write_text(json.dumps(meta))
            with self.assertRaisesRegex(ValueError, 'POINTER_MISMATCH'):
                project(root, pointer)
            (root/'Futograma.sqlite.gz').write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError, 'ARCHIVE_MISMATCH'):
                project(root, dict(pointer, generation=2))

    def test_public_fields_and_lineup_gaps(self):
        names = {str(i): 'Test '+str(i) for i in range(13)}
        rows = [[0,str(i),90,'STARTER','STARTER','',1,1] for i in range(11)]
        rows.extend([[0,'11',None,'UNKNOWN','UNKNOWN','',0,0],
                     [0,'12',0,'UNUSED_SUBSTITUTE','UNUSED_SUBSTITUTE','',0,0],
                     [1,'1',32,'SUBSTITUTE_USED','SUBSTITUTE_USED','',1,0]])
        data = dict(names=names, clubs={'x':'Club'}, rows=rows, generation=2, asOf='2026-01-01',
                    games=[['2026-01-01','x','ESP_LIGA','League','Home','Away','0-0'],
                           ['2025-12-01',None,'C','Private match','Team','Other','1-1']],
                    profiles={'0':'private link'}, secret='irrelevant')
        result = display_data(data, dict(keepers=[position_key('0')],examples={}))
        self.assertNotIn('profiles', result)
        self.assertNotIn('secret', result)
        self.assertNotIn('0', result['names'])
        self.assertNotIn('12', result['names'])
        self.assertEqual(result['positions']['x']['usable'], [])
        self.assertEqual(result['games'][1][2:], ['']*5)
        self.assertEqual(result['rows'][-1][2],32)
        with self.assertRaisesRegex(ValueError, 'GOALKEEPER_COVERAGE'):
            display_data(data, dict(keepers=[position_key('12')],examples={}))
