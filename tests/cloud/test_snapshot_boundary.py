"""No HTTP or hosted runner needed. Use isolated data and the real Pages gates."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ops.cloud import platform, production_entry
from ops.cloud.pages_generation import delivery
from ops.cloud.production_report import record_projection
from pages_samples import sample
from squad_pipeline.cloud.driver import same_scope, projection_day
from squad_pipeline.cloud.export_publish import bind_clubs
from squad_pipeline.cloud.release_gate import verify_frontend
from squad_pipeline.cloud.storage import StaleWriter


class SnapshotBoundary(unittest.TestCase):
    def test_live_reader(self):
        subprocess.run(['node','tests/cloud/refresh_snapshot.mjs'], check=True,
                       cwd=Path(__file__).resolve().parents[2])

    def test_gate_without_collectors_or_workload_engine(self):
        subprocess.run([sys.executable, '-B', '-c', """
import json,sys
from ops.cloud.build_pages import verify_frontend
sys.path.insert(0, 'tests/cloud')
from pages_samples import sample
m,p,raw=sample()
obj=json.loads(raw)
obj['workload']=[]
import hashlib
raw=json.dumps(obj).encode()
m['browser_sha256']=hashlib.sha256(raw).hexdigest()
verify_frontend(m,p,'b'*40,'f'*40,raw)
assert not any(name.startswith(('squad_pipeline.workload', 'squad_pipeline.live_',
                                'squad_pipeline.acquisition', 'ops.cloud.production_entry'))
               for name in sys.modules)
"""], check=True, cwd=Path(__file__).resolve().parents[2])

    def test_nine_clubs_bound_to_snapshot_not_build_checkout(self):
        m,p,raw=sample()
        data=json.loads(raw)
        meta=p['current']['database']
        from squad_pipeline.workload.scope import ZONES
        extra={10001:'Europe/London',10002:'Europe/Madrid',10003:'Europe/Madrid'}
        for i,club in enumerate(extra,7):
            cid,pid=str(club),str(i)
            data['players'][pid]=dict(player_id=pid,name='Fixture '+pid)
            data['clubs'].append(dict(club_id=cid,name=cid,managed_count=1,youth_count=0,
                unknown_count=0,players=[dict(player_id=pid,management=dict(state='INCLUDED',included=True))]))
        for name in ('players','clubs'):
            meta['tables'][name]['rows']=9
        with TemporaryDirectory() as tmp, patch.dict(ZONES,extra):
            path=Path(tmp)/'fixture.sqlite'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE clubs(club_id INTEGER PRIMARY KEY, name TEXT)')
                db.executemany('INSERT INTO clubs VALUES (?,?)',
                               [(x['club_id'],x['name']) for x in data['clubs']])
                db.commit()
            bind_clubs(path,meta)
        # The new clubs are absent from the reader's own configuration.
        self.assertNotIn(10001,ZONES)
        def check():
            body=json.dumps(data).encode()
            m['browser_sha256']=hashlib.sha256(body).hexdigest()
            return verify_frontend(m,p,'b'*40,'c'*40,body)
        self.assertEqual(check()['club_rows'],6)
        meta['tables']['clubs']['rows']=8
        with self.assertRaisesRegex(ValueError,'ROW_COUNT_MISMATCH'):
            check()
        meta['tables']['clubs']['rows']=9
        data['clubs'][-1]['name']='substitution'
        with self.assertRaisesRegex(ValueError,'club name'):
            check()
        data['clubs'][-1]['club_id']='7654'
        with self.assertRaisesRegex(ValueError,'club scope'):
            check()

    def test_half_season_changes_without_appearances(self):
        with closing(sqlite3.connect(':memory:')) as before, closing(sqlite3.connect(':memory:')) as after:
            for db in (before,after):
                db.execute('CREATE TABLE periods(period_id TEXT)')
                db.execute("INSERT INTO periods VALUES ('H1')")
            self.assertTrue(same_scope(before,after))
            after.execute("INSERT INTO periods VALUES ('H2')")
            self.assertFalse(same_scope(before,after))
        self.assertEqual(projection_day(dict(club_recovery=dict(
            phases=[dict(until='2026-12-31T16:30:00Z')]))),'2027-01-01')

    def test_unchanged_database_reprojects_and_checks_existing_parent(self):
        day='2026-10-02'
        m,p,raw=sample()
        p['current']['created_at']='2026-10-01T07:00:00Z'
        obj=json.loads(raw)
        obj['as_of']=m['as_of']=day
        obj['generated_at']=m['exported_at']=day+'T01:10:00Z'
        body=json.dumps(obj).encode()
        m['browser_sha256']=hashlib.sha256(body).hexdigest()
        store=Mock(base='/repo',ref='main')
        store.head.return_value=('d'*40,p)
        def get(method,path,**kwargs):
            self.assertEqual(method,'GET')
            if 'commits?path=current.json' in path:
                return [dict(sha='b'*40)]
            return dict(object=dict(sha='e'*40))
        store.api.side_effect=get
        def export(source,folder,head,pointer,as_of,acceptance):
            self.assertEqual((source.name,head,as_of,acceptance),('restored.sqlite','b'*40,day,False))
            (folder/'data').mkdir(parents=True)
            (folder/'data/manifest.json').write_text(json.dumps(m))
            (folder/'data/browser.json').write_bytes(body)
            return m
        detail=dict(status='WINDOW_COMPLETE_NO_CHANGE',publish_site=True,settlement='d'*40,
                    as_of=day,evidence=dict(as_of=day))
        with TemporaryDirectory() as tmp, patch('squad_pipeline.cloud.quality.inspect'), \
             patch.object(production_entry,'export_all_matches',side_effect=export), \
             patch.object(platform,'commit_tree',return_value='f'*40) as ship:
            root=Path(tmp)
            (root/'update').mkdir()
            with closing(sqlite3.connect(root/'update/restored.sqlite')) as db:
                db.execute('CREATE TABLE international_appearances(id INT)')
            (root/'update/working.sqlite').write_bytes(b'unpublished')
            actual=platform.deliver_update(store,root,'c'*40,detail)
            self.assertEqual(actual['as_of'],day)
            self.assertEqual(ship.call_args.kwargs['expected'],'e'*40)
            self.assertEqual(ship.call_args.args[2]['data/browser.json'],body)
            store.publish.assert_not_called()
            store.restore.assert_not_called()
            self.assertIsNone(platform.deliver_update(store,root,'c'*40,
                dict(status='WINDOW_ALREADY_COMPLETED',publish_site=False)))
            with self.assertRaisesRegex(RuntimeError,'TRANSPORT_BASE_CHANGED'):
                platform.deliver_update(store,root,'c'*40,dict(detail,settlement='a'*40))
            ship.assert_called_once()
        report=dict(data_commit='b'*40,after=p['current'])
        record_projection(report,detail,None)
        self.assertEqual(report['next_action'],'SITE_ONLY')
        record_projection(report,detail,actual)
        self.assertFalse(report['business_changed'])
        self.assertEqual(report['next_action'],'VERIFY_PAGES')
        with self.assertRaisesRegex(RuntimeError,'unchanged_site_binding'):
            record_projection(report,detail,dict(actual,as_of='2026-10-01'))
        state=delivery(p,'b'*40,m,m,datetime(2026,10,2,2,tzinfo=timezone.utc))
        self.assertFalse(state['collection_since_due'])
        self.assertTrue(state['projection_for_day'])
        self.assertEqual(state['next_action'],'VERIFY_RUN_RECEIPT')

    def test_moved_site_ref_cannot_be_overwritten(self):
        store=Mock(base='/repo')
        store.api.return_value={'object':{'sha':'c'*40}}
        with self.assertRaises(StaleWriter):
            platform.commit_tree(store,'site',{},'site',expected='a'*40)
        store.api.assert_called_once_with('GET','/repo/git/ref/heads/site')
