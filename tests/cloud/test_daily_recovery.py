import hashlib
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from ops.cloud.club_reconciliation import daily
from ops.cloud.retained_scope import records
from squad_pipeline.core import ROOT
from squad_pipeline.live_sources import Client


class DailyRecovery(unittest.TestCase):
    def setUp(self):
        self.end=datetime.now(timezone.utc)
        self.start=self.end-timedelta(days=3)
        self.client=Client('test',budget=160)
        self.client.blocked.add('www.uefa.com')
        self.client.calls=158

    def test_remaining_budget_and_scope(self):
        earlier=self.start-timedelta(days=4)
        report={'missed_window_catchup':[{'from_utc':earlier.isoformat()}]}
        def run(db,inputs,cfg,client):
            self.assertEqual(cfg['bounds'],(earlier,self.end))
            self.assertNotIn('extra',cfg)
            self.assertEqual(client.budget,160)
            self.assertEqual(client.fetch('https://www.uefa.com/','test')[0]['error'],'HOST_ACCESS_DENIED_THIS_RUN')
            client.calls+=2
            return [dict(status='OPEN')]
        with patch('ops.cloud.club_reconciliation.apply',side_effect=run):
            r=daily(None,self.client,report,[],{'max_requests':65,'extra':{}},self.start,self.end,'test')
        self.assertEqual((r['requests'],r['budget'],r['state']),(2,2,'OPEN'))

    def test_subcap_and_no_budget(self):
        with patch('ops.cloud.club_reconciliation.apply',return_value=[]) as call:
            daily(None,self.client,{},[],{},self.start,self.end,'test')
            call.assert_not_called()
            daily(None,self.client,{},[],{'max_requests':1},self.start,self.end,'test')
            self.assertEqual(self.client.budget,159)
            with self.assertRaises(ValueError):
                daily(None,self.client,{},[],{'max_requests':-1},self.start,self.end,'test')

    def test_same_run_captures_verify_digest_and_scope(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as parent:
            raw=Path(parent)/'body'
            raw.write_bytes(b'valid')
            row=dict(http_status=200,status='SUCCESS',url='https://example.org/',
                     path=str(raw.relative_to(ROOT)),sha256=hashlib.sha256(b'valid').hexdigest())
            self.assertEqual(list(records([row,row,dict(row,http_status=403)])),[(row,'valid')])
            raw.write_bytes(b'wrong')
            with self.assertRaisesRegex(ValueError,'HASH'):
                list(records([row]))
            with self.assertRaisesRegex(ValueError,'INVALID_SOURCE_BODY'):
                list(records([dict(row,path='../outside')]))

    def test_delayed_task_uses_only_the_original_archive(self):
        from ops.cloud.club_reconciliation import bind_daily_archive,previous_input
        from squad_pipeline import pending_matches as retry
        import sqlite3,json,shutil
        from contextlib import closing
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            work=Path(folder)
            asset=work/'daily-with-audits.tar.gz'
            asset.write_bytes(b'retained')
            database=work/'db'
            task=dict(club_id=1,provider='FotMob',provider_match_id='5',date='2026-01-01',
                      url='https://www.fotmob.com/fixture',task_kind='CLUB_CROSSCHECK',archive_tag='daily-evidence-1')
            with closing(sqlite3.connect(database)) as db,db:
                db.row_factory=sqlite3.Row
                retry.migrate(db)
                retry.observe(db,task,dict(status='SOURCE_UNAVAILABLE',error='TimeoutError'),'a',self.start)
                self.assertFalse(retry.due_candidates(db,self.start))
            bind_daily_archive(database,'daily-evidence-1',asset)
            with closing(sqlite3.connect(database)) as db, db:
                db.row_factory=sqlite3.Row
                [due]=retry.due_candidates(db,self.end)
                self.assertEqual(due['task_kind'],'CLUB_CROSSCHECK')
                with patch('ops.cloud.club_reconciliation.release.store') as store:
                    store.return_value.base='repo'
                    store.return_value.api.return_value={'assets':[dict(name=asset.name,id=1)]}
                    store.return_value.download.side_effect=lambda _,path:shutil.copyfile(asset,path)
                    restored=previous_input(due['archive_tag'],due['archive_digest'],work)
                    self.assertEqual(restored.read_bytes(),b'retained')
                    asset.write_bytes(b'changed')
                    with self.assertRaisesRegex(ValueError,'CHANGED_RECOVERY_ARCHIVE'):
                        previous_input(due['archive_tag'],due['archive_digest'],work)
                retry.observe(db,due,dict(status='NEW_MATCH',match_id='m'),'b',self.end)
                self.assertEqual(db.execute('select state from match_retry_queue').fetchone()[0],'RESOLVED')
