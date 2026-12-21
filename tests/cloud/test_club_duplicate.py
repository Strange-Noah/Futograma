import sqlite3
import unittest
from unittest.mock import patch
from squad_pipeline import canonical_fixture as cf, club_duplicate as dup


class DuplicateTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        cf.migrate(self.db)
        self.db.execute("insert into canonical_fixtures values('m','CLUB','club:1','other','7','season',null)")
        self.kick='2026-10-01T19:00:00+00:00'
        self.fixture=dict(competition_id=7,home_team='arsenal',away_team='everton',
            home_id=1,away_id=None,kickoff=self.kick,score='2-0',
            source_team_names=dict(home='Arsenal',away='Everton'))
        self.values=dict(kickoff=self.kick,home_score=2,away_score=0,match_status='FINISHED')
        self.db.commit()

    def test_same_day_ambiguity_order_and_score(self):
        with patch.object(cf,'value',side_effect=lambda db,m,k:(self.values[k],'VERIFIED')), patch.object(
                cf,'metadata',return_value=dict(home_team='Arsenal',away_team='Everton')):
            self.assertEqual(dup.match(self.db,self.fixture,1),'m')
            for changes in (dict(home_team='everton'),dict(score='1-0'),dict(kickoff='2026-10-01T17:00:00Z')):
                with self.assertRaises(ValueError):
                    dup.match(self.db,dict(self.fixture,**changes),1)
            self.db.execute("insert into canonical_fixtures values('n','CLUB','club:1','other','7','season',null)")
            with self.assertRaisesRegex(ValueError,'UNIQUE'):
                dup.match(self.db,self.fixture,1)

    def test_names_cannot_overrule_identity_or_missing_bench(self):
        rows=[dict(name='A Player',shirt=i+1,role='starters' if i<11 else 'bench',
              status='STARTER' if i<11 else 'UNUSED_SUBSTITUTE',derived_minutes=90 if i<11 else 0,player_id=i+1)
              for i in range(13)]
        side=dict(complete_squad=True,complete_events=True,players=rows,club_id=1)
        with patch.object(dup,'lookup',side_effect=lambda db,c,p:p['player_id']):
            self.assertEqual(dup.compare_players(self.db,1,side,side),13)
            for players in (rows[:-1],rows[:-1]+[dict(rows[-1],player_id=42)],
                            rows[:-1]+[dict(rows[-1],derived_minutes=1)]):
                with self.assertRaises(ValueError):
                    dup.compare_players(self.db,1,side,dict(side,players=players))

    def test_stale_task_rolls_back_and_prior_binding_blocks(self):
        self.db.execute('create table match_retry_queue(match_key,state,resolved_at,canonical_match_id,next_retry_at,escalation_status,last_error,evidence_json)')
        task=dict(url='url',provider_match_id='id',match_key='key',failure_classification='cause',
                  state='QUARANTINED',evidence_json='{}')
        self.db.commit()
        with self.assertRaisesRegex(ValueError,'STALE_TASK'),self.db:
            self.db.execute('BEGIN')
            dup.close(self.db,task,'m',{},'now')
        for table in ('canonical_fixture_sources','canonical_revalidation_events'):
            self.assertFalse(self.db.execute('select * from '+table).fetchall())
        self.db.execute("insert into canonical_fixture_sources values('CLUB','Torlytics','id','m','{}')")
        with self.assertRaisesRegex(ValueError,'PRIOR_BINDING'):
            dup.close(self.db,task,'other',{},'now')

    def test_calendar_prioritizes_unresolved_and_rotates_across_clubs(self):
        from datetime import date
        from types import SimpleNamespace
        from squad_pipeline.club_calendar import confirm_pending
        calls=[]
        def fetch(url,*args,**kwargs):
            calls.append(url[-1])
            raise OSError()
        client=SimpleNamespace(calls=0,budget=20,fetch=fetch)
        clubs={}
        pending={}
        for club,keys in [('a','12345'),('b','6')]:
            clubs[club]=dict(requests=0,times={},items=[[i,'2026-10-01',['a','b'],'7','STATUS_PENDING'] for i in keys])
            pending[club]={i:dict(url='https://www.skysports.com/football/a-b/teams/'+i,
                               catalog_competition='Cup') for i in keys}
        confirm_pending(client,clubs,pending,date(2026,10,2),{'a':{'review_next':['5']}})
        self.assertEqual(calls,['5','6','1','2'])

    def test_evidence_readback_and_dependency_invalidation(self):
        import hashlib,gzip,json
        from ops.cloud import independent_sheet as audit
        digest=hashlib.sha256(b'original').hexdigest()
        self.db.execute("create table club_source_checks(scope,unit,state,signature,detail)")
        self.db.execute("create table cloud_evidence_blobs(payload_sha256,payload_gzip)")
        self.db.execute("insert into cloud_evidence_blobs values(?,?)",(digest,gzip.compress(b'original')))
        proof=dict(mid='m',club=1,native='3',digest=digest)
        self.db.execute('insert into club_source_checks values(?,?,?,?,?)',
            (audit.RULE,cf.digest(['1','m','3']),'VERIFIED','f',json.dumps(proof)))
        with patch.object(audit,'fingerprint',return_value='f'):
            self.assertTrue(audit.certified(self.db,'1','3','m'))
            self.assertFalse(audit.certified(self.db,'2','3','m'))
            self.assertFalse(audit.certified(self.db,'1','4','m'))
            self.db.execute("update cloud_evidence_blobs set payload_gzip=?",(gzip.compress(b'wrong'),))
            self.assertFalse(audit.certified(self.db,'1','3','m'))
        with patch.object(audit,'fingerprint',return_value='changed'):
            self.assertFalse(audit.certified(self.db,'1','3','m'))


class Versions(unittest.TestCase):
    def test_order_ties_streams_and_wrong_digest(self):
        import json
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table live_sheets(club_id,match_id,provider,version_sha,payload_json)')
        def put(h,day,pid=1,url='teams/1',digest=None):
            src=dict(sha256=(digest or h)*64,provider='Sky',url='https://www.skysports.com/'+url,acquired_at=day)
            p=dict(player_id=pid,role='starters',status='STARTER',shirt=10,derived_minutes=90)
            s=dict(complete_squad=True,complete_events=True,source=src,club_id=1,match_id='m',provider='Sky',players=[p])
            db.execute("insert into live_sheets values(1,'m','Sky',?,?)",(h*64,json.dumps(s)))
        get=lambda:dup.independent_sheets(db,1,'m')
        with self.assertRaisesRegex(ValueError,'MISSING_SKY'):get()
        day='2026-11-02T00:00:00Z'
        put('b',day)
        put('a','2026-11-01T00:00:00Z',2)
        self.assertEqual(len(get()),1)
        put('c',day)
        put('d',None)
        self.assertEqual(len(get()),3)
        db.commit()
        for args in [('e',day,2),('e',None,2),('e',day,2,'teams/2')]:
            put(*args)
            with self.assertRaisesRegex(ValueError,'CONFLICTING'):get()
            db.rollback()
        put('e',day,digest='f')
        with self.assertRaisesRegex(ValueError,'DIGEST'):get()
