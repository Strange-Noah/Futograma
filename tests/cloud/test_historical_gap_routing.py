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
