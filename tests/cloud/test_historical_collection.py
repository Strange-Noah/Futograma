import json,sqlite3,unittest
from types import SimpleNamespace
from unittest.mock import patch
from ops.cloud import historical_collection as flow,historical_national as nt
from squad_pipeline.source_interface import SourceService,SourceAcquisitionResult


class Collection(unittest.TestCase):
    def test_window_scales_with_backlog_and_clock(self):
        with patch.object(flow.time,'monotonic',return_value=50):
            small=flow.allocation(150,[],['a'],{},[],0,0)
            large=flow.allocation(150,list(range(39)),list(range(54)),{},[],0,0)
            late=flow.allocation(52,list(range(39)),list(range(54)),{},[],0,0)
        self.assertLess(small['review'],large['review'])
        self.assertGreater(large['review'],12)
        self.assertGreater(large['profile'],3)
        self.assertLessEqual(large['review'],50)
        self.assertLessEqual(late['review'],1)

    def test_origin_cooldown_does_not_affect_other_hosts_or_archive(self):
        service=object.__new__(flow.HistoricalService)
        service.configure({},'policy',float('inf'))
        a,b=(SimpleNamespace(target_url='https://'+host+'/') for host in ['www.fotmob.com','www.skysports.com'])
        with patch.object(SourceService,'acquire',side_effect=[SourceAcquisitionResult(s) for s in
                ['RATE_LIMITED','FOUND','FOUND']]) as execute:
            self.assertEqual(service.acquire(a).outcome,'RATE_LIMITED')
            self.assertEqual(service.acquire(a).outcome,'BUDGET_EXHAUSTED')
            self.assertEqual(service.acquire(b).outcome,'FOUND')
            self.assertEqual(service.acquire(a,object()).outcome,'FOUND')
            self.assertEqual(execute.call_count,3)
        previous=dict(origin_holds=service.checkpoint({},100))
        with patch.object(flow.time,'time',return_value=101):
            service.configure(previous,'policy',float('inf'))
            self.assertEqual(service.checkpoint(previous,101),previous['origin_holds'])
        with patch.object(flow.time,'time',return_value=3800):
            service.configure(previous,'policy',float('inf'))
            self.assertFalse(service.holds)

    def test_distinct_route_yield_and_noop(self):
        delta=dict(missing=dict(removed=dict(PLAYER_HISTORY_REQUIRED=2),added={}),conflicts=dict(removed={},added={}))
        state={}
        for i in range(2):
            metrics=flow.yield_state(state,'version',delta,dict(calendar=16,profiles=4),{})
            state=dict(code='version',route_yield=metrics)
        self.assertEqual(metrics['profiles']['empty'],0)
        self.assertEqual(metrics['calendar']['empty'],2)
        self.assertEqual(metrics['sky']['empty'],0)
        self.assertEqual(flow.yield_state(state,'version',None,{},dict(calendar=1))['calendar']['empty'],0)

    def test_competition_translation_never_overrides_team_or_clock(self):
        f=dict(provider='11v11',level='SENIOR',competition='INTERNATIONAL_FRIENDLY',
               score='0-0',kickoff='2025-09-01T19:00:00Z',duration=90)
        k='OFFICIAL_COMPETITION:SENIOR_FRIENDLY'
        self.assertTrue(nt.competition_agrees(k,f))
        self.assertFalse(nt.competition_agrees(k,dict(f,level='U21')))
        row=dict(home_team_key='a',away_team_key='b',competition_key=k,match_id='x',score='0-0',
                 match_state='COMPLETED',kickoff_utc=f['kickoff'],duration_minutes=90)
        nt.check_fixture_columns(row,['a','b'],f,nt.competition_agrees(k,f))
        for r in [dict(row,home_team_key='other'),dict(row,kickoff_utc='2025-09-01T20:00:00Z')]:
            with self.assertRaises(ValueError):nt.check_fixture_columns(r,['a','b'],f,nt.competition_agrees(k,f))
        af=dict(f,competition='FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup Africa 1st round group A',day='2025-09-01')
        self.assertTrue(nt.competition_agrees('OFFICIAL_COMPETITION:FIFA_WCQ_CAF',af))
        self.assertFalse(nt.competition_agrees('OFFICIAL_COMPETITION:FIFA_WCQ_UEFA',af))

    def test_full_name_requires_birth_and_issuer_match(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE players(player_id,display_name);
            CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
            INSERT INTO players VALUES(1,'Test Alpha-Beta'),(2,'Test Alpha');
            INSERT INTO verified_identity_links VALUES(1,'FotMob','123');""")
        method='PUBLIC_RENDERED_FACT_LINES_V1'
        record=dict(method=method,title='Test Alpha Beta',bio='Né : 1 janvier 2000',
                    identity=dict(url='https://www.fotmob.com/players/123/test-alpha',
                                  name='Title: # Test Alpha',birth='Born: Jan 01, 2000'))
        row=dict(player='1',provider_id='123',source=dict(method=method),raw=json.dumps(record))
        self.assertTrue(nt.profile_identity(db,row,'Test Alpha'))
        for bad in [dict(title='Test Alpha Other'),dict(bio='Né : 2 janvier 2000')]:
            with self.assertRaises(ValueError):nt.profile_identity(db,dict(row,raw=json.dumps(dict(record,**bad))),'Test Alpha')
        db.execute("INSERT INTO verified_identity_links VALUES(2,'FotMob','123')")
        with self.assertRaises(ValueError):nt.profile_identity(db,row,'Test Alpha')

    def test_profile_demand_preserves_other_units_and_reserves_panel_capacity(self):
        work={'1':[dict(unit='a')],'2':[dict(unit='b',player=2)],'3':[dict(unit='c')],'4':[dict(unit='b')]}
        scope={'a':dict(missing=[['PLAYER_HISTORY_REQUIRED',1]]),'b':dict(missing=[])}
        self.assertEqual(set(flow.profile_demand(work,scope)),{'1','2','3'})
        self.assertEqual(flow.profile_demand(work,{}),work)
        with patch.object(flow.time,'monotonic',return_value=50):
            job=dict(refs={},requests=list(range(12)))
            result=flow.allocation(150,list(range(20)),['a'],{'m':job},[],0,0)
            self.assertLess(result['profile_share'],.8)
            self.assertGreater(result['review'],result['profile'])
