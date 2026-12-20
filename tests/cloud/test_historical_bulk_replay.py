"""Regression tests for retained-panel, discovery and admission paths."""
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from ops.cloud import historical_collection as flow, historical_material_index as packs
from ops.cloud import historical_national as nt, historical_sky_replay as sky
from ops.cloud import historical_reviewed_sources as reviewed
from ops.cloud.historical_official_minutes import bind_roster, Hold
from squad_pipeline.international_store import DDL
from squad_pipeline.source_interface import SourceAcquisitionResult


class BulkReplay(unittest.TestCase):
    def setUp(self):
        db=self.db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""CREATE TABLE raw_artifacts(artifact_id,sha256,source_id);
          CREATE TABLE squad_observations(match_id,club_id,artifact_id,player_id,role,source_name,shirt_number);
          CREATE TABLE acquisition_sources(source_id,url);
          CREATE TABLE canonical_fixture_sources(domain,match_id,provider,provider_match_id);
          CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
          INSERT INTO raw_artifacts VALUES(1,'hash',5);
          INSERT INTO squad_observations VALUES('m',9847,1,1,'bench','First Last','7');""")
        url='https://www.psg.fr/en/matches/mens-football/20252026/home-v-away'
        self.item=dict(native='n',url=url,pack='pack',size=42,sha256='hash',
                       declared_ids=dict(match='n',team='team'),
                       metadata=dict(url=url,http_status=200,sha256='hash',size=42,status='SUCCESS'))

    def routes(self):
        return list(packs.roster_sources(self.db,'m',9847,{'m':[self.item]}))

    def test_digest_without_locator_is_usable_but_not_a_conflict(self):
        self.assertEqual(self.routes()[0]['via'],'ROSTER')
        self.db.execute("INSERT INTO acquisition_sources VALUES(5,'https://www.psg.fr/en/matches')")
        self.assertEqual(len(self.routes()),1)
        self.db.execute('UPDATE acquisition_sources SET url=?',(self.item['url']+'-other',))
        self.assertFalse(self.routes())
        self.db.execute('UPDATE acquisition_sources SET url=NULL')
        self.item['metadata']['returned_resource_url']='different'
        self.assertFalse(self.routes())

    def test_distinct_capture_requires_registration_and_exact_players(self):
        self.db.execute("UPDATE raw_artifacts SET sha256='original'")
        self.assertFalse(self.routes())
        self.db.execute("INSERT INTO canonical_fixture_sources VALUES('CLUB','m','PSG','n')")
        src,=self.routes()
        self.assertEqual(src['via'],'REGISTERED_EVENT')
        p=dict(name='First Last',role='bench',shirt=7,provider_key='k')
        bind_roster(self.db,'m',9847,src,dict(players=[p]))
        self.assertEqual((p['player_id'],src['roster_sha256']),(1,['original']))
        with self.assertRaises(Hold):bind_roster(self.db,'m',9847,src,dict(players=[dict(p,shirt=9)]))
        self.db.execute("INSERT INTO canonical_fixture_sources VALUES('CLUB','m2','PSG','n')")
        self.assertFalse(self.routes())
        with self.assertRaises(Hold):bind_roster(self.db,'m',9847,src,dict(players=[p]))

    def test_only_observed_same_team_month_transitions(self):
        url='https://www.skysports.com/alpha-results/2025-02-01'
        self.assertEqual(sky.directory_redirect(url,'/alpha-scores-fixtures/2025-02-01'),
                         'https://www.skysports.com/alpha-scores-fixtures/2025-02-01')
        for value in (None,url,'/beta-results/2025-02-01','/alpha-scores-fixtures/2025-03-01',
                      '//other.example/alpha-results/2025-02-01','/alpha-results/2025-02-01?x=2','/api/private'):
            self.assertIsNone(sky.directory_redirect(url,value))

    def test_directory_migration_uses_shared_budget_then_reuses_both_outcomes(self):
        url='https://www.skysports.com/alpha-results'
        dest='https://www.skysports.com/alpha-scores-fixtures'
        prior=dict(reviewed_sources={url:dict(status='REDIRECT_REQUIRES_REVIEW',attempts=1)})
        source=dict(schema=1,role='DISCOVERY_ONLY',sky_jobs={'m':{}})
        client=SimpleNamespace(records=[],calls=0,budget=4)
        def acquire(req):
            client.calls+=1
            first=req.url==url
            client.records.append(dict(url=req.url,http_status=301 if first else 404,headers={'Location':dest}))
            return SourceAcquisitionResult('REDIRECT_REQUIRES_REVIEW' if first else 'UNAVAILABLE')
        service=SimpleNamespace(acquire=acquire,client=client,bytes=0,max_bytes=100)
        def invoke(jobs,fetch,read):
            self.assertEqual(fetch(url)['url'],dest)
        with patch.object(sky,'discover',invoke):
            for i in range(2):
                _,result=reviewed.collect(source,service,None,prior,[],None)
                prior=dict(reviewed_sources=result['by_url'])
                self.assertEqual(client.calls,2)
                self.assertEqual(prior['reviewed_sources'][url]['directory_target'],dest)

    def test_current_directory_details_share_cooldowns_and_ceiling(self):
        base='https://www.11v11.com/matches/alpha-v-beta-'
        fresh,late,waiting=[base+str(n)+'/' for n in (12,13,14)]
        prior=dict(reviewed_sources={waiting:dict(status='TEMPORARILY_FAILED',attempts=1,retry_after=9999999999)})
        client=SimpleNamespace(records=[],calls=0,budget=3)
        def acquire(req):
            client.calls+=1
            return SourceAcquisitionResult('UNAVAILABLE')
        service=SimpleNamespace(acquire=acquire,client=client,bytes=0,max_bytes=100)
        def expand(by_url,lookup):
            return [dict(url=url) for url in (waiting,fresh,fresh,late)]
        _,result=reviewed.collect(dict(schema=1,role='DISCOVERY_ONLY'),service,None,prior,[],None,
                                  ceiling=1,expand=expand)
        self.assertEqual(client.calls,1)
        self.assertEqual(list(result['by_url']),[fresh])
        self.assertEqual(result['deferred'],[late])

    def test_current_directory_shares_budget_without_stealing_routine_slots(self):
        url='https://www.11v11.com/teams/alpha/tab/matches/season/2024/'
        with patch.object(flow.time,'monotonic',return_value=0):
            pending=[dict(task_type='ACQUIRE_SOURCE',status='READY',retry_after=0,attempts=0)]
            self.assertEqual(flow.allocation(100,[],[url],{},[],0,0)['review'],50)
            self.assertLess(flow.allocation(100,[],[url],{},pending,0,0)['review'],50)

    def test_new_work_survives_two_dry_windows(self):
        previous={k:{'empty':2} for k in ('sky','calendar','club','profiles','reports')}
        self.assertEqual(flow.active_routes(previous,['https://www.11v11.com/a'],{'p':1},
            {'m':dict(refs={'url':{'token':'body'}},repair_labels=True)},[],['lead']),{'reports'})
        with patch.object(flow.time,'monotonic',return_value=0):
            slots=flow.allocation(100,[],[],{'m':dict(refs={},requests=[1])},[],0,0)
            self.assertEqual(slots['review'],slots['transport_capacity'])

    def test_scoped_competitions(self):
        f=dict(level='SENIOR',provider='11v11',day='2024-10-01',
               competition='FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup South America qualifying')
        key='OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL'
        self.assertTrue(nt.competition_agrees(key,f))
        self.assertFalse(nt.competition_agrees(key,dict(f,day='2026-09-01')))
        self.assertFalse(nt.competition_agrees(key,dict(f,level='U17')))
        self.assertTrue(nt.directory_group('Africa Cup of Nations Qualifying group B','2024-09-12'))
        self.assertIsNone(nt.directory_group('Africa Cup of Nations Final','2025-12-30'))
        self.assertIsNone(nt.directory_group('African Nations Championship Group C','2025-08-10'))

    def test_venue_conflicts_and_disambiguation(self):
        item=dict(teams=['One','Two'],url='https://www.11v11.com/matches/one-v-two-1/',
                  day='2026-06-12',score='0-0')
        zones=nt.fixture_zones(item,{'Tashkent':'UTC'},[],directory=True)
        self.assertNotIn('Tashkent',zones)
        raw=(b'<h1>One v Two, 12 June 2026</h1><tr><td>Score</td><td>0-0</td></tr>'
             b'<tr><td>Competition</td><td>FIFA World Cup Group A</td></tr>'
             b'<tr><td>Venue</td><td>Arena, Guadalupe</td></tr>Kick-off: 2.00pm local')
        self.assertEqual(nt.historical_detail(raw,item,zones)['local_zone'],'America/Monterrey')
        for data,values in [(raw,{'Guadalupe':'UTC'}),(raw.replace(b'FIFA World Cup Group A',b'International Friendly'),zones)]:
            with self.assertRaisesRegex(ValueError,'VENUE_ZONE'):nt.historical_detail(data,item,values)

    def test_positive_ledger_needs_unique_player_and_independent_peers(self):
        db=self.db
        db.executescript("""CREATE TABLE players(player_id INTEGER PRIMARY KEY,display_name);
            INSERT INTO players VALUES(1,'First Last'),(2,'Player Two'),(3,'Player Three');
            INSERT INTO verified_identity_links VALUES(1,'FotMob','45');"""+DDL)
        db.executemany("INSERT INTO football_teams VALUES(?,'NATIONAL','SENIOR',?,NULL,NULL,'VERIFIED')",
                       [('h','Home'),('a','Away')])
        db.executemany("INSERT INTO international_matches VALUES(?,'h','a','x',?,'cup',NULL,'COMPLETED','1-0',90,NULL,'verified','{}')",
                       [('old','2025-01-01'),('m','2025-01-05')])
        for mid,pid in [('old',1),('m',2),('m',3)]:
            db.execute("""INSERT INTO international_appearances
                (match_id,player_id,represented_team_key,participation_status,minutes,verification_status,evidence_scope,metadata_json)
                VALUES(?,?,'h','STARTER',90,'VERIFIED','PANEL','{}')""",(mid,pid))
            db.execute("INSERT INTO international_fact_evidence VALUES(?,?,'peer','minutes','{}',1,'verified')",(mid,pid))
        db.execute("INSERT INTO persistent_source_evidence(evidence_id,body_sha256,verification_status,payload_json) VALUES('peer','other','VERIFIED','{}')")
        roster={str(i):dict(name=n,status='STARTER',minutes=90) for i,n in db.execute('SELECT * FROM players')}
        ctx=dict(match_id='m',madrid_date='2025-01-05',home_team_key='h',away_team_key='a',duration_minutes=90)
        source=dict(provider='Sky',sha256='body',url='https://www.skysports.com/football/a-v-b/teams/1')
        def attempt():
            return sky.exclude(db,ctx,source,dict(home=roster,away={}),'h',1,[])
        db.execute("UPDATE persistent_source_evidence SET body_sha256='body'")
        with self.assertRaisesRegex(ValueError,'UNCONFIRMED_TEAMMATES'):attempt()
        db.execute("UPDATE persistent_source_evidence SET body_sha256='other'")
        db.execute("INSERT INTO players VALUES(4,'First Last')")
        with self.assertRaisesRegex(ValueError,'NONUNIQUE_PANEL_NAME'):attempt()
        db.execute("UPDATE players SET display_name='Different Name' WHERE player_id=4")
        with patch.object(nt,'verify_participation',return_value={'decision':'ACCEPT'}):
            self.assertEqual(attempt()[:2],['m',1])
        self.assertEqual(tuple(db.execute("""SELECT participation_status,derived_minutes,verification_status
            FROM international_appearances WHERE player_id=1 AND match_id='m'""").fetchone()),
            ('STARTER',90,'VERIFIED_PROVIDER_RECORD'))
