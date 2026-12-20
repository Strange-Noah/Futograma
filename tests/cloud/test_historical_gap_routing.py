"""Offline checks for independent discovery and replay in historical builds."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from ops.cloud import historical_catalogue as catalogue, historical_controller as controller
from ops.cloud import foundation_hops
from ops.cloud.historical_queue import task, resume
from squad_pipeline.source_interface import SourceRequest


class GapRouting(unittest.TestCase):
    def row(self, **updates):
        return dict(dict(club_id=1, unit='2024/25-H2', source_ready=False,
                         data_accepted=False, unknown_minutes=1), **updates)

    def test_minutes_do_not_suppress_competition_discovery(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""CREATE TABLE matches(competition_id,home_id,away_id,local_date);
                INSERT INTO matches VALUES(53,1,2,'2025-02-01');""")
            rows=[self.row(),self.row(unit='2024/25-H1'),self.row(club_id=2,source_ready=True),
                  self.row(club_id=3,data_accepted=True)]
            work={r.expected_ids['competition']: units for r,units in catalogue.requests(db,rows)}
            self.assertTrue({'134','207','53','42','74'} <= work.keys())
            self.assertEqual(work['134'],['1:2024/25-H1','1:2024/25-H2'])
            self.assertEqual(catalogue.team_routes(db,rows,{})[0][('1','CLUB')],set(work['134']))

    def test_required_german_cup_can_be_requested_with_no_minute_gaps(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""CREATE TABLE matches(competition_id,home_id,away_id,local_date);
                INSERT INTO matches VALUES(54,1,2,'2025-02-01');""")
            urls=[r.url for r,_ in catalogue.requests(db,[self.row(unknown_minutes=0)])]
            self.assertIn('https://www.fotmob.com/leagues/209/overview/dfb-pokal?season=2024-2025',urls)

    def test_complete_roster_does_not_resolve_unknown_bench_participation(self):
        with tempfile.TemporaryDirectory() as td:
            file=Path(td)/'candidate.sqlite'
            with closing(sqlite3.connect(file)) as db:
                db.executescript("""
                CREATE TABLE matches(match_id,local_date,competition_id);
                INSERT INTO matches VALUES('m','2025-02-01',53);
                CREATE TABLE canonical_fixtures(match_id,home_key,away_key,domain);
                INSERT INTO canonical_fixtures VALUES('m','club:1','club:2','CLUB');
                CREATE TABLE canonical_fixture_sources(match_id,domain,provider,provider_match_id,evidence_json);
                INSERT INTO canonical_fixture_sources VALUES('m','CLUB','FotMob','7',
                    '{"complete_squad":1,"url":"https://www.fotmob.com/match/7"}');
                CREATE TABLE football_team_provider_ids(team_key,provider_team_id,provider,evidence_id);
                CREATE TABLE canonical_provider_entities(entity_id,provider_id,provider,kind);
                CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
                INSERT INTO verified_identity_links VALUES(12,'FotMob','12');
                CREATE TABLE squad_observations(club_id,match_id);
                INSERT INTO squad_observations VALUES(1,'m');
                CREATE TABLE player_match_minutes(club_id,match_id,player_id,minutes,participation_status);
                INSERT INTO player_match_minutes VALUES(1,'m',12,NULL,'BENCH_PARTICIPATION_UNKNOWN');
                """)
                db.executemany("INSERT INTO player_match_minutes VALUES(1,'m',?,90,'STARTER')",
                               [(i,) for i in range(1,12)])
                db.commit()
                work=foundation_hops.plan(file,[self.row()])
                self.assertIn('match',[req.category for req,_ in work])
                self.assertNotIn('player_history',[req.category for req,_ in work])
                db.execute("UPDATE player_match_minutes SET minutes=0,participation_status='UNUSED_SUBSTITUTE' WHERE player_id=12")
                db.commit()
                self.assertFalse(foundation_hops.plan(file,[self.row(unknown_minutes=0)]))

    def test_season_request_keeps_exact_fixture_targets(self):
        req=SourceRequest('FotMob','competition_history','https://www.fotmob.com/leagues/53/overview/ligue-1',
                          'calendar',expected_ids={'competition':'53'},context={'season':'2024-2025'})
        item=task('DISCOVER_SOURCE',req.url,['calendar'])
        key=item['task_id']
        initial=item['dependency_fingerprint']
        material={key:(req,[])}
        target=dict(unit='1:2024/25-H2',match='a',date='2025-01-07')
        controller.attach_targets(item,material,req,[target,target],'parser')
        self.assertEqual(material[key],(req,[target]))
        self.assertNotEqual(initial,item['dependency_fingerprint'])
        from dataclasses import replace
        with self.assertRaisesRegex(ValueError,'DISCOVERY_SEASON_MISMATCH'):
            controller.attach_targets(item,material,replace(req,context={'season':'2023-2024'}),[target],'parser')

    def test_reappearing_body_reopens_only_the_missing_dependency(self):
        from squad_pipeline.cloud.quality import sha
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'body.response'
            path.write_bytes(b'original')
            token=sha(path)
            def build(cache):
                return controller.retained_task('m',1,dict(sha256=token),['parser'],'u',cache)
            old=dict(build({}),status='BLOCKED',attempts=1)
            prior={old['task_id']:old}
            self.assertEqual(resume(build({}),prior)['status'],'BLOCKED')
            self.assertEqual(resume(build({token:path}),prior)['status'],'READY')
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'RETAINED_FIXTURE_DIGEST'):
                build({token:path})

    def test_count_rows_once_across_paths_and_separate_unrouted_gaps(self):
        from ops.cloud.historical_inspection import minute_routes
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""CREATE TABLE matches(match_id,local_date);
                INSERT INTO matches VALUES('a','2025-01-01'),('b','2025-03-03'),('c','2025-06-30'),('d','2025-07-01');
                CREATE TABLE player_match_minutes(match_id,club_id,participation_status,minutes);
                INSERT INTO player_match_minutes VALUES('a',1,'STARTER',NULL),('a',1,'SUBSTITUTE_USED',NULL),
                  ('a',1,'STARTER',90),('b',1,'BENCH_PARTICIPATION_UNKNOWN',NULL),
                  ('c',1,'STARTER',NULL),('d',1,'STARTER',NULL),('c',2,'STARTER',NULL);""")
            jobs=[task('RESTORE_MINUTES',['a',1,t],[],unit='u') for t in ('x','y')]
            jobs.append(task('PARSE_EVIDENCE',['c',2,'z'],[],unit='u'))
            rows={'u':self.row(unknown_minutes=4),'accepted':self.row(data_accepted=True)}
            result=minute_routes(db,rows,jobs,{('a','u'),('b','u')})
            self.assertEqual(list(result),['u'])
            self.assertEqual(result['u']['sql_unknown'],4)
            self.assertEqual(result['u']['by_route'],dict(REPLAY_TASK=2,DISCOVERY_ONLY=1,NO_MINUTE_ROUTE=1))

    def test_new_competition_competes_before_profiles_consume_first_window(self):
        from ops.cloud.historical_allocation import distribute
        req=SourceRequest('FotMob','competition_history','https://www.fotmob.com/leagues/53/overview/ligue-1',
                          'season',expected_ids={'competition':'53'},context={'season':'2024-2025'})
        def plan(previous,index):
            jobs=controller.catalogue_work([(req,['u'])],index,['parser'])
            return distribute(controller.allocation_work(previous,jobs),11,9,{'1':[]},{'other'})
        fresh=plan({},{})
        self.assertEqual((fresh['routine'],fresh['total']),(3,11))
        self.assertEqual(plan({},{('53','2024-2025'):True})['routine'],0)
        item,_=next(controller.catalogue_work([(req,['u'])],{},['parser']))
        prior={item['task_id']:dict(item,status='EXHAUSTED',attempts=3)}
        self.assertEqual(plan(prior,{})['routine'],0)
        self.assertEqual(prior[item['task_id']]['status'],'EXHAUSTED')
