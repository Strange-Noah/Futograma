"""Faults spanning selection, revalidation, publication and independent recovery."""
from datetime import datetime,timezone,timedelta
import json
import sqlite3
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from squad_pipeline import live_ingest as live,pending_matches as retry,minute_policy as policy
from squad_pipeline.club_calendar import roster
from ops.cloud import production_entry as entry,club_reconciliation as cross
from ops.cloud import automatic_club_backfill as backfill
from ops.cloud.daily_outcome import obligations
from ops.cloud.pages_generation import delivery


class PathTests(unittest.TestCase):
    def setUp(self):
        self.db=db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript(live.DDL)
        db.executescript("""CREATE TABLE player_match_minutes(
            club_id INTEGER,match_id TEXT,player_id INTEGER,minutes INTEGER,
            participation_status TEXT,revision INTEGER,evidence_json TEXT);
            CREATE TABLE matches(match_id TEXT,local_date TEXT);""")
        retry.migrate(db)
        self.at=datetime(2026,9,3,12,tzinfo=timezone.utc)
        self.home=dict(club_id=1,url='https://example.org/1',provider='Sky',date='2026-09-03',
                       catalog_provider_id='1')
        self.away=dict(self.home,club_id=2)

    def test_side_budget_and_restart(self):
        db=self.db
        a,b=self.home,self.away
        live.task(db,a,dict(status='UNCHANGED'),'first',at=self.at)
        live.task(db,b,dict(status='SOURCE_UNAVAILABLE',error='HTTP_503'),'first',at=self.at)
        for club in (1,2):
            db.execute("insert into live_documents values(?,?,'m','Sky','sha','now','{}')",(a['url'],club))
        retry.migrate(db)
        self.assertEqual(len(list(db.execute('select * from live_tasks'))),2)
        self.assertEqual(len(list(db.execute('select * from live_documents'))),2)
        due=retry.due_candidates(db,self.at+timedelta(hours=80))
        chosen,left=retry.select_details([a,b]+due,1)
        self.assertEqual((len(chosen),len(left)),(2,0))
        side=next(c for c in chosen if c['club_id']==2)
        self.assertTrue(side['durable_pending_retry'] and side['alternative_sources_allowed'])
        self.assertIsNone(side['window_start_utc'])
        live.task(db,side,dict(status='UPDATED_MATCH',match_id='m'),'second',at=self.at+timedelta(hours=80))
        self.assertFalse(retry.due_candidates(db,self.at+timedelta(days=5)))

    def test_original_survives_failed_alternative(self):
        db=self.db
        cand=dict(self.home,verified_alternative_sources=[dict(url='https://example.org/other',
                  provider='Torlytics',verified_same_fixture=True)])
        failure=dict(status='SOURCE_UNAVAILABLE',error='HTTP_503')
        retry.observe(db,cand,failure,'day1',self.at)
        first,alt=retry.due_candidates(db,self.at+timedelta(days=4))
        retry.observe(db,alt,failure,'day5',self.at+timedelta(days=4))
        self.assertEqual(json.loads(db.execute('select candidate_json from match_retry_queue').fetchone()[0])['url'],first['url'])

    def sheet(self,day,minutes,provider='Sky'):
        source=dict(url=provider,sha256=str(day),acquired_at=f'2026-09-{day:02d}T01:00:00Z')
        payload=dict(provider=provider,source=source,players=[
            dict(player_id=i,status='STARTER',derived_minutes=minutes) for i in range(11)])
        self.db.execute("insert into live_sheets values(1,'m',?,?,?,?)",(provider,str(day),json.dumps(payload),'same'))

    def facts(self,start,end):
        self.db.executemany("insert into player_match_minutes values(1,'m',?,90,'STARTER',1,'{}')",
                            [(i,) for i in range(start,end)])

    def test_partial_then_complete_and_reopen(self):
        db=self.db
        self.sheet(3,90)
        self.sheet(1,85)
        self.facts(0,1)
        self.assertEqual(roster(db,'m',1),'PARTIAL')
        self.facts(1,6)
        self.assertEqual(roster(db,'m',1),'PARTIAL')
        self.facts(6,11)
        self.assertEqual(roster(db,'m',1),'COMPLETE')
        self.sheet(2,75,'Other')
        self.assertEqual(roster(db,'m',1),'MINUTE_OR_STATUS_CONFLICT')
        self.sheet(4,90,'Other')
        for _ in range(2):self.assertEqual(roster(db,'m',1),'COMPLETE')

    def test_same_day(self):
        self.db.executemany("insert into matches values(?,'2026-09-03')",[('m',),('peer',)])
        self.facts(0,1)
        self.db.execute("insert into player_match_minutes values(1,'peer',1,10,'SUBSTITUTE_USED',1,'{}')")
        self.assertEqual(len(backfill.facts(self.db,dict(fixture='m',club=1,day=self.home['date']))),1)

    def test_revision_not_arrival_order(self):
        db=self.db
        self.facts(0,1)
        def vote(v):return policy.select([dict(minutes=v,status='STARTER',provider='Sky')])
        policy.audit(db,'NATIONAL','m',0,vote(13))
        self.assertEqual(policy.active(db,'CLUB','m',0,90,1),[])
        policy.audit(db,'CLUB','m',0,vote(90))
        new=policy.audit(db,'CLUB','m',0,vote(78))
        with self.assertRaises(ValueError):policy.active(db,'CLUB','m',0,90,1)
        policy.supersede(db,1,'m',0,db.execute('select * from player_match_minutes').fetchone(),new)
        db.execute('update player_match_minutes set revision=2,minutes=78')
        self.assertEqual(policy.active(db,'CLUB','m',0,78,1),[vote(78)])
        self.assertEqual(db.execute('select count(*) from minute_policy_decisions').fetchone()[0],3)

    def test_audit_backlog(self):
        db=self.db
        entry.audit_queue(db)
        entry.save_audit(db,1,'2026-08-01','2026-08-04','ERROR',{})
        entry.save_audit(db,2,'2026-08-01','2026-08-04','VERIFIED',{})
        entry.save_audit(db,1,'2026-09-01','2026-09-04','EVIDENCE_INCOMPLETE',{})
        self.assertEqual([r[0] for r in db.execute('select first_day from daily_audit_queue')],['2026-08-01'])
        for _ in range(2):entry.save_audit(db,1,'2026-08-01','2026-09-04','VERIFIED',{})
        self.assertFalse(list(db.execute('select * from daily_audit_queue')))

    def test_late_transport(self):
        p=dict(current=dict(version='v',database=dict(sha256='h'),code_commit='c',created_at='2026-09-02T12:00:00Z'))
        m=dict(version=dict(data_commit='a',data_version='v',sqlite_sha256='h',code_commit='c'))
        prior=delivery(p,'a',m,m,self.at)
        self.assertTrue(prior['consistent'])
        self.assertFalse(prior['collection_since_due'])
        self.assertEqual(delivery(p,'b',m,m,self.at)['next_action'],'WAIT_TRANSPORT')
        self.assertEqual(delivery(p,'a',m,dict(m,extra=True),self.at)['next_action'],'NEXT_DEPLOYMENT')

    def test_deferred(self):
        recovery=dict(calendar={'clubs':{}},verified_backfill=dict(state='DEFERRED',
                      season=dict(status='UNCHANGED'),source_associations={}))
        self.assertEqual(obligations(recovery,{'clubs':[]})[0]['state'],'DEFERRED')
        recovery['verified_backfill']['state']='CHECKED'
        self.assertFalse(obligations(recovery,{'clubs':[]}))

    def test_two_matches_then_backfill(self):
        from unittest.mock import patch
        import os
        db=self.db
        url='https://www.fotmob.com/match'
        cfg=dict(start='2026-09-03',end='2026-09-03',bounds=(self.at,self.at),asset='retained')
        src=dict(url=url,response_timestamp=self.at.isoformat(),status='SUCCESS',sha256='s')
        task=dict(provider='Sky',candidate_json=json.dumps(dict(url=url)),url=url,
                  evidence_json=json.dumps(dict(source=src)))
        db.execute("create table facts(k text primary key)")
        db.execute("insert into facts values('original')")
        db.commit()
        for i,error in enumerate(('kickoff','identity','minutes','score')):
            cid=i+11
            first=str(2*i+1)
            second=str(2*i+2)
            def claims(mid):
                return [dict(home=dict(id=str(cid)),away=dict(id='0'),kickoff=self.at.isoformat(),
                    competition_key='x',represented_team_provider_id=str(cid),url=url,
                    player_provider_id=str(j),provider_match_id=mid) for j in (1,2)]
            def match(raw,source,claim,people):
                early=claim['provider_match_id']==first
                return dict(provider_match_id=claim['provider_match_id'],competition_key='x',
                    kickoff_utc=(self.at+timedelta(minutes=15 if early and error=='kickoff' else 0)).isoformat(),
                    score='2-0' if early and error=='score' else '1-0',
                    sheets=[dict(side='home',provider_team_id=str(cid),complete_squad=True,players=[])])
            def reconcile(conn,fixture,sheet,secondary,source,*args):
                key=source['provider_match_id']
                conn.execute("insert into facts values(?)",(key,))
                if key==first:
                    if error=='identity':raise live.IdentityError('UNBOUND')
                    raise ValueError('MATERIAL_MINUTE_CONFLICT')
                return dict(status='UPDATED_MATCH',match_id=key)
            fx=dict(home_id=cid,competition_id='x',kickoff=self.at.isoformat(),score='1-0')
            with (patch.dict(os.environ,{'GITHUB_RUN_ID':'123'}),
                  patch.object(cross,'discover',return_value=({first:claims(first),second:claims(second)},{'s':(src,'')})),
                  patch.object(cross,'resolve_directory',return_value=[task]),
                  patch.object(cross,'parse_public_club_match',side_effect=match),
                  patch.object(cross,'sky_detail',return_value=(fx,[dict(club_id=cid,source={})])),
                  patch.object(cross,'corroboration',return_value={}),
                  patch.object(cross,'reconcile',side_effect=reconcile)):
                results=cross.apply(db,[],cfg,None,retained_cache={url:(src,b'')})
            self.assertEqual([r['status'] for r in results],['OPEN','UPDATED_MATCH'])
            db.execute('insert into facts values(?)',('extra'+first,))
            db.commit()
            keys={r[0] for r in db.execute('select k from facts')}
            self.assertTrue({'original',second,'extra'+first}<=keys)
            self.assertNotIn(first,keys)

    def test_changed_scope_only(self):
        import os
        task=dict(self.home,provider='FotMob',task_kind='CLUB_CROSSCHECK',business_hold=True)
        claim=dict(home={},away={},kickoff=self.at.isoformat(),competition_key='1')
        self.assertTrue(cross.retry_changed(self.db,task,claim,{},self.at))
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'1'}):
            cross.track(self.db,task,dict(status='OPEN',error='ORDERED_MATCH_SCOPE_MISMATCH'),self.at)
        self.assertFalse(cross.retry_changed(self.db,task,claim,{},self.at))
        claim['kickoff']=(self.at+timedelta(minutes=15)).isoformat()
        self.assertFalse(cross.retry_changed(self.db,task,claim,{},self.at+timedelta(hours=168)))
        self.assertTrue(cross.retry_changed(self.db,task,claim,{},self.at+timedelta(hours=24)))
        self.assertEqual(self.db.execute('select state from match_retry_queue').fetchone()[0],'PENDING')

    def test_controller_shared_response_and_failure(self):
        from types import SimpleNamespace
        from datetime import datetime,timezone
        from squad_pipeline.core import ROOT
        import os
        import contextlib
        import io
        (ROOT/'.cloud').mkdir(exist_ok=True)
        with TemporaryDirectory(dir=ROOT/'.cloud') as directory:
            root=Path(directory)
            path=root/'copy.sqlite'
            db=live.connect(path)
            db.execute('create table player_match_minutes(club_id,player_id)')
            db.close()
            requests=[]
            class Client:
                def __init__(self,*args,**kwargs):
                    self.calls=0
                    self.records=[]
                def fetch(self,url,purpose):
                    self.calls+=1
                    if purpose=='match_detail':requests.append(url)
                    return dict(url=url,status='SUCCESS',sha256='a'),b''
            def catalog(body,provider,cid,asof):
                if provider!='Sky':return []
                return [dict(self.home,club_id=cid,date=asof)]
            def detail(*args):
                return (dict(kickoff=(datetime.now(timezone.utc)-timedelta(minutes=20)).isoformat(),match_date='2026-09-03'),
                        [dict(club_id=i) for i in (1,2)])
            def apply(db,f,s,*args):
                db.execute('insert into player_match_minutes values(?,1)',(s['club_id'],))
                if s['club_id']==1:raise live.IdentityError('UNBOUND')
                return dict(status='UPDATED_MATCH',match_id='m')
            config=root/'settings.json'
            config.write_text(json.dumps(dict(first_formal_run='2020-01-01T00:00:00Z',timezone='Asia/Shanghai',lookback_hours=72)))
            with (patch.dict(os.environ,{'FUTBOL_SETTINGS_PATH':str(config),'FUTBOL_RUN_ORIGIN':'test'}),
                  patch.multiple(live,ROOT=root,DB=path,OUT=root,Client=Client,CLUBS=[],write=lambda p,v:p.write_text(json.dumps(v)),
                                 CLUB_FEEDS={1:('a','b'),2:('c','d')},catalogs=catalog,sky_detail=detail,
                                 apply_sheet=apply,stage_sheet=lambda *a:None,weekend_report=lambda *a:None),
                  contextlib.redirect_stdout(io.StringIO())):
                live.run(SimpleNamespace(preflight=False,recheck=False,budget=10,max_details=1))
            self.assertEqual(requests,[self.home['url']])
            db=live.connect(path)
            try:
                self.assertEqual([r[0] for r in db.execute('select club_id from player_match_minutes')],[2])
                self.assertEqual(dict(db.execute('select club_id,status from live_tasks')),{1:'VALIDATION_FAILED',2:'UPDATED_MATCH'})
            finally:db.close()

    def test_transport_only_retry(self):
        from unittest.mock import Mock
        client=Mock(base='/test')
        client.head.return_value=('parent',{})
        client.api.return_value={'object':{'sha':'prior'}}
        with patch.object(entry,'transport',side_effect=[TimeoutError(),{'commit':'sent'}]) as publish:
            self.assertEqual(entry.publish_site(client,Path('site'),'app'),{'commit':'sent'})
            self.assertEqual(publish.call_count,2)
        client.api.side_effect=[{'object':{'sha':'prior'}},{'object':{'sha':'changed'}}]
        with patch.object(entry,'transport',side_effect=TimeoutError()) as publish:
            with self.assertRaisesRegex(RuntimeError,'TRANSPORT_CHANGED'):
                entry.publish_site(client,Path('site'),'app')
            publish.assert_called_once()

    def test_deferred_download_is_retried_without_duplicate(self):
        import os
        from unittest.mock import patch
        db=self.db
        db.commit()
        source=dict(sides=[],digest='x')
        pin=dict(revision='a')
        with patch.dict(os.environ,{'GITHUB_RUN_ID':'test'}),patch.object(
                backfill,'download',side_effect=[TimeoutError(),(source,None)]) as get:
            self.assertEqual(backfill.replay(db,None,pin,'2026-09-03')['state'],'DEFERRED')
            out=backfill.replay(db,None,pin,'2026-09-04')
            self.assertEqual((out['state'],out['added'],get.call_count),('CHECKED',0,2))

    def test_team_error_then_resume_original_window(self):
        from squad_pipeline.core import ROOT
        import os
        (ROOT/'.cloud').mkdir(exist_ok=True)
        with TemporaryDirectory(dir=ROOT/'.cloud') as directory:
            work=Path(directory)
            db=sqlite3.connect(work/'audit.sqlite')
            db.executescript('CREATE TABLE clubs(club_id INTEGER);INSERT INTO clubs VALUES(1),(2);')
            db.close()
            ok=dict(metrics={'resolved':1},calendar_coverage='OFFICIAL_AND_OBSERVED')
            with (patch.dict(os.environ,{'GITHUB_RUN_ID':'test'}),
                  patch('squad_pipeline.reconstruction.retained_adapter.RetainedAdapter'),
                  patch('squad_pipeline.reconstruction.engine.run',side_effect=[ValueError(),ok,ok,ok,ok,ok]) as engine):
                first,_=entry.run_audits(work/'audit.sqlite',work/'a',[],'2026-08-01','2026-08-04')
                self.assertEqual([r['club_id'] for r in first['clubs']],[2])
                for dest in ('b','c'):
                    result,_=entry.run_audits(work/'audit.sqlite',work/dest,[],'2026-09-01','2026-09-04')
                    self.assertEqual(len(result['clubs']),2)
                self.assertEqual([call.args[2] for call in engine.call_args_list[2:]],
                    ['2026-08-01','2026-09-01','2026-09-01','2026-09-01'])

    def test_held_sheet_expires_but_new_input_is_immediately_due(self):
        from ops.cloud.independent_sheet import due_review
        catalog={'sha256':'one'}
        hold=('signature','HELD',json.dumps(dict(checked='2026-09-01',catalog=catalog)))
        self.assertFalse(due_review(hold,'signature',catalog,'2026-09-02'))
        self.assertTrue(due_review(hold,'signature',catalog,'2026-09-04'))
        self.assertTrue(due_review(hold,'signature',{'sha256':'two'},'2026-09-02'))
        self.assertTrue(due_review(hold,'corrected',catalog,'2026-09-02'))

    def test_distinct_match_or_ambiguous_offset(self):
        from ops.cloud import club_side_review as side
        from squad_pipeline import canonical_fixture as cf
        fx=dict(match_date='2026-09-01',home_team='home',away_team='away',kickoff='2026-09-01T12:00:00Z')
        with (patch.object(side,'registered_on',return_value={'m'}),
              patch.object(cf,'value',return_value=('2026-09-01T12:15:00+00:00','VERIFIED')),
              patch.object(cf,'metadata',return_value=dict(home_team='home',away_team='away'))):
            with self.assertRaises(ValueError):side.require_distinct(self.db,1,fx)
            side.require_distinct(self.db,1,dict(fx,away_team='other'))
