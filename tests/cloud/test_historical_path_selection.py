"""Historical scheduling and evidence boundaries. All fixtures are synthetic."""
import sqlite3
import unittest

from ops.cloud import historical_allocation as pool
from squad_pipeline.managed_roster import migrate, add_event
from squad_pipeline.roster_policy import dated_roster_decision


class HistoricalPath(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        migrate(self.db)

    def cohort(self, day, **dossier):
        return dated_roster_decision(self.db, 1, 7, day, {(1, 7): dossier})['cohort']

    def test_departure_summary_does_not_override_unknown_before_event(self):
        add_event(self.db, 1, 7, 'TRANSFERRED_OUT', '2026-09-03', '2026-10-29',
                  [{'accepted': 'departure'}], 'Verified departure', precision='EXPLICIT_SIGNING_DAY')
        summary = dict(state='EXCLUDED', status='TRANSFERRED_OUT', effective_from='2026-09-03')
        self.assertEqual(self.cohort('2025-01-22', management=summary), 'UNKNOWN')
        self.assertEqual(self.cohort('2026-09-03', management=summary), 'EXCLUDED')

    def test_unsupported_inclusion_and_youth_summaries_do_not_backfill(self):
        self.assertEqual(self.cohort('2024-11-01', management={'state': 'INCLUDED'}), 'UNKNOWN')
        self.assertEqual(self.cohort('2024-11-01', academy_affiliation_status=
                                     'VERIFIED_CURRENT_ACADEMY_EVIDENCE'), 'UNKNOWN')

    def test_diagnostic_rotates_beyond_closest_and_ignores_foreign_keys(self):
        plans = {k: dict(national=dict(missing={'sheets': n}))
                 for k, n in [('near', 43), ('pilot', 48), ('third', 80)]}
        visits = {}
        for key in ['pilot', 'near', 'third', 'pilot']:
            actual = pool.diagnostic_unit(plans, ['foreign', 'pilot', 'near'], visits)
            self.assertEqual(actual, key)
            visits[actual] = visits.get(actual, 0) + 1
        self.assertEqual(pool.diagnostic_unit(plans, None, {}), 'near')

    def test_queued_profile_must_match_both_player_and_unit(self):
        work = {'1': [{'unit': 'near'}], '2': [{'unit': 'far'}],
                '3': [{'unit': 'far', 'date': '2025-03-01', 'player': 3}]}
        scope = {'far': {'missing': [['PLAYER_HISTORY_REQUIRED', 1],
                                    ['PLAYER_HISTORY_REQUIRED', 2],
                                    ['MANAGEMENT_INTERVAL', [4, 'match']]]}}
        self.assertEqual(pool.profile_order(work, {'near': 1, 'far': 10}, scope), ['3', '2', '1'])
        self.assertEqual(pool.profile_order(work, {'near': 1, 'far': 10}, {}), ['3', '1', '2'])
