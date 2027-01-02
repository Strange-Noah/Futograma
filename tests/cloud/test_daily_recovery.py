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
        self.end=datetime(2027,1,7,1,0,tzinfo=timezone.utc)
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
        import sqlite3,shutil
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


class FailureIsolation(unittest.TestCase):
    def setUp(self):
        import os,sqlite3
        from squad_pipeline import pending_matches
        self.retry=pending_matches
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        pending_matches.migrate(self.db)
        self.db.executescript('CREATE TABLE facts(n INTEGER); INSERT INTO facts VALUES(7);')
        self.at=datetime(2027,1,4,1,0,tzinfo=timezone.utc)
        self.tag='daily-evidence-123'
        self.task=dict(club_id=1,provider='FotMob',provider_match_id='44',url='https://www.fotmob.com/match',
                       archive_tag=self.tag,archive_digest=hashlib.sha256(b'evidence').hexdigest(),
                       date=self.at.date().isoformat(),task_kind='CLUB_CROSSCHECK')
        pending_matches.observe(self.db,self.task,dict(status='SOURCE_UNAVAILABLE',error='TimeoutError'),'first',self.at-timedelta(days=1))
        self.db.commit()
        self.client=Client('daily',budget=160)
        self.client.calls=150
        env=patch.dict(os.environ,{'GITHUB_RUN_ID':'2'})
        env.start()
        self.addCleanup(env.stop)
        tmp=tempfile.TemporaryDirectory(dir=ROOT)
        self.work=Path(tmp.name)
        self.addCleanup(tmp.cleanup)

    def run_daily(self):
        return daily(self.db,self.client,{},[],dict(max_requests=65),self.at-timedelta(days=3),self.at,
                     'daily-evidence-2',self.retry.due_candidates(self.db,self.at),self.work)

    def test_outage_preserves_task_and_allows_independent_work(self):
        import json
        def current(db,inputs,cfg,client):
            self.assertNotIn('only',cfg)
            db.execute('insert into facts values(8)')
            return []
        with patch('ops.cloud.club_reconciliation.release.store') as store,patch('ops.cloud.club_reconciliation.apply',side_effect=current):
            store.return_value.api.side_effect=RuntimeError('GITHUB_HTTP_503 GET /release')
            result=self.run_daily()
        self.assertEqual([r[0] for r in self.db.execute('SELECT n FROM facts')],[7,8])
        row=self.db.execute('select * from match_retry_queue').fetchone()
        self.assertEqual(row['state'],'PENDING')
        self.assertIn('503',row['last_error'])
        self.assertEqual(json.loads(row['candidate_json'])['archive_digest'],self.task['archive_digest'])
        self.assertEqual(self.retry.due_candidates(self.db,self.at),[])
        thursday=datetime(2027,1,7,0,17,tzinfo=timezone.utc)
        self.assertFalse(self.retry.due_candidates(self.db,thursday-timedelta(seconds=1)))
        self.assertEqual(len(self.retry.due_candidates(self.db,thursday)),1)
        self.assertEqual((result['budget'],result['requests'],result['state']),(10,0,'OPEN'))

    def test_changed_archive_cannot_reach_apply(self):
        with patch('ops.cloud.club_reconciliation.release.store') as store,patch('ops.cloud.club_reconciliation.apply',return_value=[]) as run:
            store.return_value.api.return_value={'assets':[dict(name='daily-with-audits.tar.gz',id=2)]}
            store.return_value.download.side_effect=lambda _,p:p.write_bytes(b'changed')
            with patch('builtins.print') as alarm:
                out=self.run_daily()
                self.assertIn('::error::CHANGED_RECOVERY_ARCHIVE',alarm.call_args.args[0])
        run.assert_called_once()
        self.assertNotIn('only',run.call_args.args[2])
        self.assertEqual(out['results'][0]['retry_state'],'QUARANTINED')
        self.assertEqual(out['results'][0]['error'],'CHANGED_RECOVERY_ARCHIVE')

    def test_restricted_redirect_and_database_errors_propagate(self):
        import sqlite3
        from squad_pipeline.cloud.storage import UploadFailed
        with patch('ops.cloud.club_reconciliation.release.store') as store:
            store.return_value.api.side_effect=UploadFailed('UNEXPECTED_ASSET_REDIRECT')
            with self.assertRaises(UploadFailed):self.run_daily()
        with patch('ops.cloud.club_reconciliation.previous_input',return_value=[]),patch('ops.cloud.club_reconciliation.apply',side_effect=sqlite3.IntegrityError()):
            with self.assertRaises(sqlite3.IntegrityError):self.run_daily()

    def test_single_source_timeout_and_identity_gate(self):
        from ops.cloud import club_reconciliation as club
        from squad_pipeline.live_ingest import IdentityError
        claim=dict(home={},away={},kickoff=self.at.isoformat(),competition_key='x',represented_team_provider_id='2',url=self.task['url'])
        self.db.executescript('CREATE TABLE matches(match_id,local_date); CREATE TABLE player_match_minutes(match_id,club_id);')
        cfg=dict(start=claim['kickoff'][:10],end=claim['kickoff'][:10],bounds=(self.at,self.at),asset='daily-evidence-2')
        with patch.object(club,'discover',return_value=({'1':[claim],'2':[claim]},{})),patch.object(club,'resolve_directory',side_effect=[TimeoutError(),ValueError('NO_VERIFIED_PRIMARY_SHEET'),IdentityError('CONFLICT'),TimeoutError()]):
            results=club.apply(self.db,[],cfg,self.client)
            self.assertEqual([r['retry_state'] for r in results],['PENDING','QUARANTINED'])
            claim['represented_team_provider_id']='3'
            isolated=club.apply(self.db,[],cfg,self.client)
            self.assertEqual([r['retry_state'] for r in isolated],['QUARANTINED','PENDING'])
            self.assertEqual(isolated[0]['kind'],'SIDE_CONFLICT')
            self.assertEqual(self.db.execute('select n from facts').fetchone()[0],7)


class InputBinding(unittest.TestCase):
    def test_original_304_and_terminal_precedence(self):
        import sqlite3,json
        from ops.cloud import season_recovery as sr
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table cloud_evidence_blobs(payload_sha256 primary key,payload_gzip)')
        r=dict(url='https://www.skysports.com/teams/1',sha256=hashlib.sha256(b'final').hexdigest(),
               status='SUCCESS',http_status=200,transport_mode='REAL_HTTP',response_timestamp='2026-11-02T00:00:00Z')
        t=dict(url=r['url'],provider='Sky',candidate_json='{}',evidence_json=json.dumps(dict(source=r)))
        old=dict(r,sha256=hashlib.sha256(b'old').hexdigest(),response_timestamp='2026-11-01T00:00:00Z')
        inputs=sr.Responses(archive={r['url']:(old,b'old')})
        with self.assertRaisesRegex(ValueError,'BODY_MISSING'):sr.evidence(db,t,inputs)
        inputs.add(r,b'bad')
        with self.assertRaisesRegex(ValueError,'BODY_DIGEST'):sr.evidence(db,t,inputs)
        inputs=sr.Responses(archive=inputs.archive)
        inputs.add(r,b'final')
        with patch.object(sr,'sky_detail'):
            self.assertEqual(sr.evidence(db,t,inputs),(r,b'final'))
            sr.retain(db,r,b'final')
            reused=dict(r,http_status=304,reused_source=r,reused_body_sha256=r['sha256'],
                        response_timestamp='2026-11-03T00:00:00Z',sha256=hashlib.sha256(b'').hexdigest())
            t.update(evidence_json=json.dumps(dict(source=reused)))
            self.assertEqual(sr.evidence(db,t,{}),(r,b'final'))
            with self.assertRaisesRegex(ValueError,'BINDING'):
                sr.evidence(db,dict(t,url='https://www.skysports.com/teams/2'),{})

    def test_offline_check_independent_of_special_package(self):
        import sqlite3,json,os
        from squad_pipeline import pending_matches as queue
        from ops.cloud import season_recovery as sr
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'copy.db'
            db=sqlite3.connect(path)
            db.row_factory=sqlite3.Row
            queue.migrate(db)
            db.executescript("""
             create table club_source_checks(scope,unit,state,signature,detail,run_id,primary key(scope,unit));
             create table canonical_revalidation_events(event_id);
             create table cloud_evidence_blobs(payload_sha256 primary key,payload_gzip);
            """)
            at=datetime.now(timezone.utc)
            rec=dict(sha256='a'*64,url='https://example.org/1')
            c=dict(club_id=1,provider='Sky',date='2026-01-01',url=rec['url'])
            queue.observe(db,c,dict(status='VALIDATION_FAILED',error='IdentityError:x',source=rec),'initial',at)
            db.commit()
            key=queue.key(c)
            with patch.dict(os.environ,GITHUB_RUN_ID='1'),patch.object(sr,'reconcile_sources',return_value=[[key,'HELD','BODY_MISSING']]) as check:
                for state in ('DISABLED','DEFERRED','UNCHANGED'):
                    with patch.object(sr,'_special',return_value=dict(status=state)):
                        result=sr.replay(path,Path(tmp),at,None)
                        self.assertEqual(result['daily_sources'][0][0],key)
                self.assertEqual(check.call_count,1)
                db.execute("insert into cloud_evidence_blobs values(?,?)",('a'*64,b'changed'))
                db.commit()
                with patch.object(sr,'_special',return_value=dict(status='UNCHANGED')):
                    sr.replay(path,Path(tmp),at,None)
                self.assertEqual(check.call_count,2)
            db.close()
