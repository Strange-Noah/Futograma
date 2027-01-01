"""Regulation time, substitutions, conflicting evidence and external returns."""
import json
import sqlite3
import unittest

from squad_pipeline.workload.calendar_keeper import apply_keepers, check_keepers, coverage
from squad_pipeline.workload.calendar_status import project, OUT
from squad_pipeline.workload.omissions import boundaries
from tests.cloud.test_player_calendar import LABELS, event, row


def side(duration, times):
    field = [dict(player_key=str(i), minutes=duration, keeper=False, started=1,
                  played=1, in_matchday_squad=1) for i in range(10)]
    return field + [dict(player_key='k'+str(i), keeper=True, minutes=t, source_minutes=t,
                         started=int(i == 0), played=1, in_matchday_squad=1)
                    for i, t in enumerate(times)]


class CoverageTests(unittest.TestCase):
    def test_split_keeps_both_appearances(self):
        squad = side(90, [87,3])
        result = coverage(squad, 2)
        self.assertEqual(result[:2], (90,90))
        self.assertEqual(json.loads(result[2]), [['k0',87],['k1',3]])
        self.assertEqual(squad[-1]['minutes'], 3)

    def test_bounds_and_extra_time(self):
        self.assertEqual(coverage(side(120,[120]), 2)[:2], (120,120))
        self.assertIsNone(coverage(side(120,[90]), 2))
        for t in (88,90,92):
            self.assertIsNotNone(coverage(side(90,[t]), 2))
        for t in (87,93,120):
            self.assertIsNone(coverage(side(90,[t]), 2))

    def test_unverified_and_incomplete(self):
        for prop, value in [('keeper',False),('source_minutes',None),('started',0),
                            ('minutes',None),('in_matchday_squad',0)]:
            squad = side(90, [90])
            squad[-1][prop] = value
            self.assertIsNone(coverage(squad, 2))
        self.assertIsNone(coverage(side(87,[87]), 2))

    def test_waiver_is_recomputed_and_yields_to_evidence(self):
        target = dict(row(1), reason_basis='KEEPER_MINUTES', reason_status='NOT_REQUIRED')
        project([target], [], LABELS)
        self.assertEqual(target['reason_basis'], 'UNSPECIFIED')
        target['reason_basis'] = 'KEEPER_MINUTES'
        project([target], [event(1)], LABELS)
        self.assertEqual(target['reason_status'], 'DIRECT')
        self.assertEqual(target['reason_basis'], 'DATABASE')

    def test_managed_keeper_policy_extends_only_eligible_club_rows(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE en_keeper_identity(player_key TEXT,player_name TEXT);
            CREATE TABLE en_player_calendar(
                player_key TEXT,player_name TEXT,scope TEXT,domain TEXT,club_id INTEGER DEFAULT 1,
                match_id TEXT DEFAULT 'm',match_day TEXT DEFAULT '2026-10-01',
                role_code TEXT DEFAULT 'NOT_IN_MATCHDAY_SQUAD',requires_scope_review INTEGER DEFAULT 0,
                started INTEGER DEFAULT 0,played INTEGER DEFAULT 0,in_matchday_squad INTEGER DEFAULT 0,
                minutes REAL DEFAULT 0,source_minutes REAL,injury_period TEXT DEFAULT 'NONE',
                reason_candidates TEXT DEFAULT '[]',reason_code TEXT DEFAULT 'UNKNOWN',
                reason_status TEXT DEFAULT 'UNSPECIFIED',reason_basis TEXT DEFAULT 'UNSPECIFIED',
                issues TEXT DEFAULT 'REASON_UNSPECIFIED',absence_reason TEXT);
            CREATE VIEW en_first_team_calendar AS
                SELECT * FROM en_player_calendar WHERE player_key='senior';
            CREATE VIEW en_complete_player_calendar AS SELECT * FROM en_player_calendar;
        """)
        for r in side(90, [17,71]):
            db.execute("""INSERT INTO en_player_calendar
                (player_key,player_name,scope,domain,role_code,minutes,source_minutes,
                 started,played,in_matchday_squad)
                VALUES(?,?,'managed','C',?,?,?,?,1,1)""",
                (r['player_key'],r['player_key'],'STARTER' if r['started'] else 'SUBSTITUTE_USED',
                 r['minutes'],r['minutes'],r['started']))
        for name, scope, domain in [('senior','managed','C'), ('academy','managed','C'),
                                    ('away','outside','C'), ('pending','pending','C'),
                                    ('international','managed','N'), ('conflict','managed','C')]:
            db.execute('INSERT INTO en_player_calendar(player_key,player_name,scope,domain) VALUES(?,?,?,?)',
                       (name,name,scope,domain))
        db.execute("UPDATE en_player_calendar SET requires_scope_review=1 WHERE player_key='conflict'")
        db.execute("""INSERT INTO en_keeper_identity SELECT player_key,player_name
                      FROM en_player_calendar WHERE played=0 OR player_key LIKE 'k%'""")
        apply_keepers(db, {'tolerance':2})
        check_keepers(db)
        self.assertEqual([r[0] for r in db.execute('SELECT player_key FROM en_keeper_zero')],['senior'])
        for invalid in [{'scope':'managed','tolerance':1}, {'scope':'all','tolerance':2}]:
            with self.assertRaises(ValueError):
                apply_keepers(db, invalid)
        upgrade = {'scope':'managed','tolerance':2}
        apply_keepers(db, upgrade)
        with self.assertRaises(ValueError):
            apply_keepers(db, upgrade)
        apply_keepers(db)
        check_keepers(db)
        self.assertEqual({tuple(r) for r in db.execute(
            'SELECT player_key,keeper_minutes FROM en_keeper_zero')}, {('senior',88),('academy',88)})
        self.assertEqual(sum(r[0] for r in db.execute(
            "SELECT minutes FROM en_player_calendar WHERE player_key LIKE 'k%'")),88)
        db.execute("DELETE FROM en_keeper_zero WHERE player_key='academy'")
        with self.assertRaisesRegex(ValueError,'keeper_coverage'):
            check_keepers(db)

    def test_youth_return_is_not_a_senior_appearance(self):
        rows = [row(i) for i in range(1,5)]
        evidence = [event(1), dict(event(3,'DEVELOPMENT_SQUAD'), evidence_type='PARALLEL_SHEET')]
        labels = dict(LABELS, DEVELOPMENT_SQUAD='Development')
        spans = project(rows, evidence, labels)
        self.assertEqual(spans[0]['boundary'], 'DEVELOPMENT_SQUAD')
        self.assertIsNone(spans[0]['return_match'])
        self.assertEqual([r['status_code'] for r in rows],
                         ['INJURY','INJURY_INFERRED','DEVELOPMENT_SQUAD',OUT])
        self.assertEqual(rows[2]['in_matchday_squad'], 0)

    def test_loan_return_and_prior_national_selection(self):
        fixture = dict(club_id=1,club_name='Club',match_day=row(2)['match_day'],match_id='2',
                       player_key='1',player_name='Player',home_team='Club',away_team='Visitor',
                       competition_code='Cup',kickoff=None)
        tasks = {(1,'2','1'):fixture}
        item = dict(fixture, day=row(4)['match_day'], name='Player', kind='EXTERNAL_SELECTION',
                    team='Loan', opponent='Away', code='SUBSTITUTE_USED',
                    urls=['https://example.org/team'], basis='Confirmed substitute')
        proof, = boundaries(tasks, [item])
        proof['evidence_id'] = 3
        evidence = [event(1),proof]
        rows = [row(1),row(2),row(5)]
        spans = project(rows,evidence,LABELS)
        self.assertEqual(spans[0]['boundary'],'EXTERNAL_SQUAD')
        self.assertEqual(rows[1]['inferred_injury'],1)
        self.assertEqual(rows[2]['reason_status'],'UNSPECIFIED')
        spans = project(rows+[row(3,'UNUSED_SUBSTITUTE','N')],evidence,LABELS)
        self.assertEqual(spans[0]['return_match'],'3')
        for bad in [dict(day=fixture['match_day']),dict(team='Club'),dict(code=OUT),
                    dict(name='Another'),dict(competition_code='League')]:
            with self.assertRaises(ValueError):
                list(boundaries(tasks,[dict(item,**bad)]))
