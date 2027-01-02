"""Match-level deferrals affect optional research only."""
import sqlite3
import unittest
from unittest.mock import patch

from squad_pipeline.workload import calendar_review as cr


class Deferrals(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE en_squad_evidence(club_id,match_id,proof);
            INSERT INTO en_squad_evidence VALUES (3,'a','first'), (3,'b','second');
        """)
        self.target = 3, 'a', '5'
        self.tasks = {(3, match, player): dict(
            club_id=3, match_id=match, player_key=player, player_name='P'+player,
            match_day='2020-01-01', kickoff='2020-01-01T18:00:00Z', home_team='A',
            away_team='B', competition_code='C', management_code=role,
            role_code=cr.OUT, reason_basis='UNSPECIFIED', reason_candidates='[]',
            evidence_ids='[]', external_squad_status='not_in_squad', reports=[])
            for match, player, role in [('a','5','FIRST_TEAM'), ('b','5','FIRST_TEAM'),
                                        ('a','6','FIRST_TEAM'), ('a','7','DEVELOPMENT')]}
        self.review = self.tasks[self.target].copy()

    def defer(self, row):
        with patch.object(cr, 'queue', return_value=self.tasks):
            cr.defer_omissions(self.db, [row])

    def active(self):
        return set(cr.scheduled_targets(self.db, self.tasks))

    def test_old_database_and_factual_queue(self):
        expected = {self.target, (3,'b','5'), (3,'a','6')}
        self.assertEqual(self.active(), expected)
        self.defer(self.review)
        self.assertEqual(self.active(), expected - {self.target})
        self.assertEqual(set(cr.first_team_targets(self.tasks)), expected)
        self.assertEqual(self.tasks[self.target], self.review)

    def test_reopen_on_new_report_and_changed_sheet(self):
        self.defer(self.review)
        self.tasks[self.target]['reports'].append('https://example.org/new')
        self.assertIn(self.target, self.active())
        self.tasks[self.target]['reports'].clear()
        self.assertNotIn(self.target, self.active())
        self.db.execute("UPDATE en_squad_evidence SET proof='new' WHERE match_id='a'")
        self.assertIn(self.target, self.active())

    def test_resolved_case_does_not_reappear(self):
        self.defer(self.review)
        del self.tasks[self.target]
        self.assertNotIn(self.target, self.active())

    def test_require_current_binding(self):
        for field in ('player_name', 'match_day', 'match_id', 'club_id', 'player_key'):
            with self.assertRaisesRegex(ValueError, 'deferred_omission_binding'):
                self.defer(dict(self.review, **{field:'other'}))
        with self.assertRaisesRegex(ValueError, 'deferred_omission_binding'):
            self.defer(self.tasks[3,'a','7'])
