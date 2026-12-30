"""The collection and consumer validators must agree on the configured scope."""
from copy import deepcopy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pages_samples import sample
from squad_pipeline import live_parse
from squad_pipeline.cloud.export_publish import bind_clubs
from squad_pipeline.cloud.pages_contract import validate, LEGACY_ZONES
from squad_pipeline.core import ROOT
from squad_pipeline.workload.scope import match_day, ZONES


class EnabledClubs(unittest.TestCase):
    def setUp(self):
        self.clubs = [c for c in json.loads((ROOT/'ops/cloud/clubs.json').read_text()) if c['enabled']]
        self.catalog = {str(c['club_id']):dict(name=c['name'], timezone=c['timezone']) for c in self.clubs}

    def test_directory_to_fixture(self):
        self.assertEqual(set(live_parse.CLUBS), set(ZONES))
        for c in self.clubs:
            for label in ('name', 'torlytics_slug', 'sky_slug'):
                self.assertEqual(live_parse.canon(c[label]), c['canonical_slug'])
            f = live_parse.fixture('UEFA Champions League', '2026-10-01T17:00:00Z',
                                   'Away opponent', c['name'], '0-1', {})
            self.assertEqual(f['away_id'], c['club_id'])
            self.assertIsNone(f['home_id'])

    def test_local_day(self):
        stamp = '2026-08-01T22:20:00Z'
        for cid, zone in ZONES.items():
            if zone in ('Europe/London', 'Europe/Madrid'):
                self.assertEqual(match_day(stamp,cid), '2026-08-01' if zone=='Europe/London' else '2026-08-02')

    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d)/'scope.sqlite'
            db = sqlite3.connect(file)
            db.execute('CREATE TABLE clubs(club_id INTEGER,name TEXT)')
            db.executemany('INSERT INTO clubs VALUES(?,?)', [(k,v['name']) for k,v in self.catalog.items()])
            db.commit()
            db.close()
            metadata = dict(tables={'clubs':{'rows':len(self.clubs)}})
            bind_clubs(file,metadata)
            self.assertEqual(metadata['club_catalog'],self.catalog)
            with self.assertRaises(ValueError):
                bind_clubs(file,dict(tables={'clubs':{'rows':len(self.clubs)-1}}))

    def test_legacy_and_new_snapshots_are_separate(self):
        meta,_,raw = sample()
        data = json.loads(raw)
        validate(data,meta)
        with self.assertRaises(ValueError):
            validate(data,meta,catalog=self.catalog)
        for club in data['clubs']:
            cid = club['club_id']
            club['name'] = self.catalog[cid]['name']
            row=data['records'][club['players'][0]['player_id']][0]
            row['club']=row['represented_team']=club['name']
        for cid in sorted(self.catalog.keys()-LEGACY_ZONES.keys()):
            pid = str(len(data['clubs'])+1)
            club = deepcopy(data['clubs'][0])
            club.update(club_id=cid,name=self.catalog[cid]['name'])
            club['players'][0]['player_id']=pid
            data['clubs'].append(club)
            data['players'][pid]=dict(name=pid,player_id=pid)
            row=deepcopy(data['records']['1'][0])
            row.update(match_id=pid,club_id=cid,club=club['name'],represented_team=club['name'])
            row['canonical_metadata'].update(match_id=pid,home_team_id='club:'+cid)
            data['records'][pid]=[row]
        self.assertEqual(validate(data,meta,catalog=self.catalog)['club_rows'],len(self.clubs))
        with self.assertRaises(ValueError):
            validate(data,meta)
        for k,v in [('name','Wrong'), ('timezone','Not/AZone')]:
            bad=deepcopy(self.catalog)
            bad[cid][k]=v
            with self.assertRaises(ValueError):
                validate(data,meta,catalog=bad)

    def test_reviewed_promotion_checks_scope_before_upload(self):
        from unittest.mock import patch
        from squad_pipeline.cloud.github_store import GitHubStore
        for ref in ('main','acceptance/isolated'):
            store=GitHubStore('example/project','test',ref)
            store.head=lambda:('a'*40,{'schema_version':1})
            with patch('squad_pipeline.cloud.github_store.metadata',return_value={'database':{}}), \
                 patch('squad_pipeline.cloud.export_publish.bind_clubs',side_effect=ValueError('catalog')) as bind, \
                 patch.object(store,'api') as remote:
                with self.assertRaisesRegex(ValueError,'catalog'):
                    store.publish('db','gz','a'*40,'b'*40)
                bind.assert_called_once_with('db',{})
                remote.assert_not_called()
