"""Coverage exceptions must not manufacture appearances or widen club intervals."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops.cloud import historical_national as nt, historical_coverage as cv
from squad_pipeline.managed_roster import migrate, add_event


class GradedCoverage(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        migrate(db)
        db.executescript("""
          CREATE TABLE players(player_id, display_name);
          INSERT INTO players VALUES (7,'Example Player');
          CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
          INSERT INTO verified_identity_links VALUES(7,'FotMob','750');
          CREATE TABLE national_affiliation_events(player_id,team_key,effective_from,end_exclusive,
              observed_on,date_precision,evidence_id,event_id);
          CREATE TABLE persistent_source_evidence(evidence_id,source_url,body_sha256);
          CREATE TABLE football_teams(team_key,display_name,level,team_type);
          INSERT INTO football_teams VALUES ('A','Alpha','SENIOR','NATIONAL'),('B','Beta','SENIOR','NATIONAL');
          CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key,
              match_state,competition_key,score);
          CREATE TABLE international_appearances(match_id,player_id,represented_team_key,
              participation_status,minutes,evidence_scope);
        """)
        self.window = dict(club_id=1,start='2025-01-01',end_exclusive='2025-07-01')
        self.freeze = dict(unit=self.window,unit_key='1:2024/25:H2',player_ids=['7'],
                           players={'7':dict(observed_dates=['2025-05-01'])})
        self.review = dict(unit='1:2024/25-H2',player='7',method='PUBLIC_RENDERED_FACT_LINES_V1',
                           observed='2025-08-01',canonical='Example Player')
        self.youth = dict(self.review,kind='YOUTH_SCOPE',level='U19',source='https://example.org/academy',
                          excerpt='U19 Example Player',start='2025-01-01',end_exclusive='2025-07-01')
        self.report = dict(self.review,kind='FRIENDLY_MATCHDAY',provider='WorldFootball',
            target_match='m',date='2025-06-05',home='Alpha',away='Beta',score='1-0',
            source='https://www.worldfootball.net/match-report/co10/friendlies/ma22/alpha_beta/',
            side='home',team_key='A',native='750',scope='FINAL_MATCHDAY',official_gap='Final sheet unavailable',
            xi=[dict(name='Starter '+str(i),source_position=i) for i in range(1,12)],
            bench=[dict(name='Reserve '+str(i),source_position=i) for i in range(1,8)])

    def proof(self,*records):
        with tempfile.TemporaryDirectory() as folder, patch('ops.cloud.historical_batch.local_path',Path):
            refs=[]
            for row in records:
                raw=json.dumps(row).encode()
                token=hashlib.sha256(raw).hexdigest()
                file=Path(folder)/token
                file.write_bytes(raw)
                refs.append(dict(asset=str(file),sha256=token))
            return cv.proof_rows(self.db,self.freeze,investigation=dict(unit=self.review['unit'],scope_reviews=refs))

    def event(self,club,status,start='2025-01-01',end=None,precision='DAY'):
        add_event(self.db,club,7,status,start,start,[dict(url='https://example.org/event')],
                  'Confirmed effective playing registration',end_exclusive=end,precision=precision)

    def fixture(self):
        self.event(1,'FIRST_TEAM')
        self.db.execute("INSERT INTO persistent_source_evidence VALUES(1,'https://example.org/e',?)",('a'*64,))
        self.db.execute("""INSERT INTO national_affiliation_events VALUES
          (7,'A','2025-01-01','2025-07-01','2025-01-01','DAY',1,1)""")
        self.db.execute("""INSERT INTO international_matches VALUES
          ('m','2025-06-05','A','B','COMPLETED','INTERNATIONAL_FRIENDLY','1-0')""")

    def test_youth_history_is_supplementary_without_fabricated_absence(self):
        self.assertIn(['PLAYER_HISTORY_REQUIRED',7],self.proof()['missing'])
        p=self.proof(self.youth)
        self.assertEqual((p['missing'],p['conflicts'],p['sets']['appearances']),([],[],[]))
        self.assertEqual(p['coverage']['player_search'][0][1],'SUPPLEMENTARY_OBSERVATION')
        self.assertTrue(p['coverage']['youth_gaps'])

    def test_youth_level_calendar_and_absence_do_not_block(self):
        self.fixture()
        self.db.execute("UPDATE football_teams SET level='U20'")
        result=self.proof()
        self.assertFalse(result['missing'])
        self.assertFalse(result['conflicts'])
        self.assertFalse(result['sets']['callups'])
        self.assertEqual(nt.load_class('U20','FIRST_TEAM',81),'FORMAL')

    def test_youth_does_not_erase_senior_history_or_identity_conflict(self):
        self.db.execute("INSERT INTO international_matches VALUES('z','2024-09-01','A','B','COMPLETED','QUALIFIER','2-0')")
        self.db.execute("INSERT INTO international_appearances VALUES('z',7,'A','STARTER',90,'COMPLETE_SHEET')")
        self.assertIn(['PLAYER_HISTORY_REQUIRED',7],self.proof(self.youth)['missing'])
        self.assertTrue(self.proof(dict(self.youth,canonical='Somebody Else'))['conflicts'])

    def test_friendly_coverage_only_keeps_independent_calendar_gate(self):
        self.fixture()
        p=self.proof(self.report)
        self.assertIn(['INDEPENDENT_TEAM_CALENDAR','A'],p['missing'])
        self.assertNotIn('CALLUP_OR_COMPLETE_SHEET',[r[0] for r in p['missing']])
        with patch.object(cv,'directory',return_value=['m']):
            with patch('ops.cloud.historical_scope_policy.reviews',return_value={
                    (7,'m'):dict(self.report,sha256='a'*64)}):
                reviewed=cv.proof_rows(self.db,self.freeze,refs={'A':dict(sha256='b'*64)},
                                       investigation=dict(unit='1:2024/25-H2'))
        self.assertFalse(reviewed['missing'])
        self.assertFalse(reviewed['conflicts'])
        self.assertFalse(p['conflicts'])
        self.assertEqual(len(p['coverage']['friendly_reviews']),1)
        self.assertFalse(p['sets']['appearances'])
        self.assertFalse(p['sets']['callups'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM international_appearances').fetchone()[0],0)

    def test_friendly_cannot_hide_selection_or_ambiguity(self):
        self.fixture()
        for change in (dict(bench=[]),dict(xi=self.report['xi'][:-1]),dict(scope='PRELIMINARY'),
                       dict(away='Gamma'),dict(score='0-1'),dict(side='away'),dict(native='99'),
                       dict(official_gap=''),dict(bench=[dict(name='E Player',source_position=1)])):
            self.assertIn('CALLUP_OR_COMPLETE_SHEET',[m[0] for m in self.proof(dict(self.report,**change))['missing']])
        self.db.execute("UPDATE international_matches SET competition_key='QUALIFIER'")
        self.assertIn('CALLUP_OR_COMPLETE_SHEET',[m[0] for m in self.proof(self.report)['missing']])

    def test_loan_in_is_a_normal_player_and_ownership_is_not_a_second_club(self):
        self.event(1,'FIRST_TEAM')
        self.event(2,'LOAN_IN','2025-01-12','2025-06-01')
        def at(club,day):
            return nt.management(self.db,club,7,day,{},None)['cohort']
        self.assertEqual(at(2,'2025-01-12'),'FIRST_TEAM')
        self.assertEqual(at(1,'2025-01-12'),'EXCLUDED')
        self.assertEqual(at(1,'2025-01-11'),'FIRST_TEAM')
        self.assertEqual(at(2,'2025-06-01'),'UNKNOWN')
        self.assertEqual(at(1,'2025-06-01'),'UNKNOWN')
        self.event(1,'LOAN_OUT','2025-01-12','2025-06-01')
        self.assertEqual(at(1,'2025-06-01'),'UNKNOWN')
        self.event(1,'FIRST_TEAM','2025-06-04',precision='EXPLICIT_RETURN_DAY')
        self.assertEqual(at(1,'2025-06-04'),'FIRST_TEAM')

    def test_two_receiving_clubs_must_not_double_count(self):
        self.event(2,'LOAN_IN')
        self.event(3,'LOAN_IN')
        self.assertEqual(nt.management(self.db,2,7,'2025-02-01',{},None)['status'],'LOAN_CONFLICT')
        self.assertTrue(self.proof(self.youth)['conflicts'])
