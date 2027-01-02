"""A complete senior club half is a search exemption independent of playing time."""
import sqlite3
import unittest

from squad_pipeline.workload.calendar_half import apply_halves, check_halves, period
from squad_pipeline.workload.calendar_status import OUT, project
from tests.cloud.test_player_calendar import LABELS, event, row


class HalfTests(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE inputs(as_of);
            INSERT INTO inputs VALUES ('2001-01-01');
            CREATE TABLE en_squad_evidence(club_id,match_id,day,proof);
            INSERT INTO en_squad_evidence VALUES (1,'a','2000-07-01','x'),(1,'b','2000-12-31','y');
            CREATE TABLE en_player_calendar(club_id,match_id,match_day,player_key,domain,scope,role_code,
                played,started,minutes,source_minutes,in_matchday_squad,reason_status,reason_basis,
                reason_code,injury_period,issues,reason_candidates,requires_scope_review,absence_reason);
            CREATE VIEW en_complete_player_calendar AS SELECT * FROM en_player_calendar;
            CREATE TABLE en_appearances(club_id,match_day,player_key,domain,role_code,minutes);
            INSERT INTO en_player_calendar VALUES
                (1,'a','2000-07-01','p','C','managed','NOT_IN_MATCHDAY_SQUAD',0,0,0,NULL,0,
                 'UNSPECIFIED','UNSPECIFIED','UNKNOWN','NONE','REASON_UNSPECIFIED','[]',0,'Unknown'),
                (1,'b','2000-12-31','p','C','managed','UNUSED_SUBSTITUTE',0,0,0,0,1,
                 'NOT_APPLICABLE','IN_SQUAD','NOT_APPLICABLE','NONE','','[]',0,'None');
        """)
        db.executemany("""INSERT INTO en_player_calendar
            (club_id,match_id,match_day,player_key,domain,started,role_code,played,minutes)
            SELECT club_id,match_id,day,?,'C',1,'STARTER',1,90 FROM en_squad_evidence""",
                       [(str(n),) for n in range(11)])

    def count(self):
        apply_halves(self.db, 'completed_club_halves')
        check_halves(self.db)
        return self.db.execute('SELECT count(*) FROM en_half_absence').fetchone()[0]

    def test_completed_and_unused(self):
        self.db.executescript("""
            INSERT INTO en_appearances VALUES (2,'2000-10-11','p','C','STARTER',90),
                   (1,'2000-10-11','p','N','STARTER',90),(1,'2000-06-30','p','C','STARTER',90);
        """)
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.db.execute('SELECT * FROM en_half_absence').fetchone(),
                         (1,'a','p','2000-07-01','2001-01-01',2,1))
        self.assertEqual(period('2000-06-30'), ('2000-01-01','2000-07-01'))
        self.db.execute('UPDATE en_half_absence SET team_games=1')
        with self.assertRaisesRegex(ValueError, 'half_proof'):
            check_halves(self.db)

    def test_in_progress(self):
        self.db.execute("UPDATE inputs SET as_of='2000-12-31'")
        self.assertEqual(self.count(), 0)

    def test_incomplete_or_unproven_sheet(self):
        self.db.execute("DELETE FROM en_player_calendar WHERE player_key='0' AND match_id='b'")
        self.assertEqual(self.count(), 0)

    def test_missing_match(self):
        self.db.execute("DELETE FROM en_squad_evidence WHERE match_id='b'")
        self.assertEqual(self.count(), 0)

    def test_zero_credit_is_an_appearance(self):
        self.db.execute("""UPDATE en_player_calendar SET played=1,role_code='SUBSTITUTE_USED',
                           scope='pending' WHERE player_key='p' AND match_id='b'""")
        self.assertEqual(self.count(), 0)

    def test_new_raw_fact_invalidates_old_waiver(self):
        self.assertEqual(self.count(), 1)
        self.db.execute("INSERT INTO en_appearances VALUES (1,'2000-12-31','p','C','SUBSTITUTE_USED',0)")
        with self.assertRaisesRegex(ValueError, 'half_proof'):
            check_halves(self.db)
        # The ordinary projection resets derived markers before any exemption is re-applied.
        r = dict(row(1), reason_basis='NO_HALF_APPEARANCE', reason_status='NOT_REQUIRED')
        project([r], [], LABELS)
        self.assertEqual((r['reason_status'],r['role_code']), ('UNSPECIFIED',OUT))
        project([r], [event(1)], LABELS)
        self.assertEqual(r['reason_status'], 'DIRECT')

    def test_no_waiver_by_default_or_for_keeper_coverage(self):
        apply_halves(self.db)
        check_halves(self.db)
        self.db.execute("""UPDATE en_player_calendar SET reason_status='NOT_REQUIRED',
                           reason_basis='KEEPER_MINUTES', issues='' WHERE player_key='p' AND match_id='a'""")
        self.assertEqual(self.count(), 0)

    def test_open_injury_signal_is_preserved(self):
        self.db.execute("""UPDATE en_player_calendar SET reason_status='OPEN',injury_period='OPEN',
                           issues='REASON_OPEN' WHERE player_key='p' AND match_id='a'""")
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.db.execute("""SELECT injury_period,reason_code FROM en_player_calendar
            WHERE reason_basis='NO_HALF_APPEARANCE'""").fetchone(), ('OPEN','UNKNOWN'))

    def test_review_hold(self):
        self.db.execute('UPDATE en_player_calendar SET requires_scope_review=1')
        self.assertEqual(self.count(), 0)
