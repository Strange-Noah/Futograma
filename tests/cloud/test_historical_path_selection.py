"""Historical scheduling and evidence boundaries. All fixtures are synthetic."""
import sqlite3
from unittest.mock import patch
from pathlib import Path
from squad_pipeline.cloud.quality import sha
import unittest

from ops.cloud import historical_allocation as pool
from ops.cloud import historical_national as nt
from ops.cloud import historical_reviewed_sources as review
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
        scope = {'far': {'missing': [['INDEPENDENT_TEAM_CALENDAR', 'team', 'PAGE_END_UNPROVEN'],
                                    ['PLAYER_HISTORY_REQUIRED', 1],
                                    ['PLAYER_HISTORY_REQUIRED', 2],
                                    ['MANAGEMENT_INTERVAL', [4, 'match']]]}}
        self.assertEqual(pool.profile_order(work, {'near': 1, 'far': 10}, scope), ['3', '2', '1'])
        self.assertEqual(pool.profile_order(work, {'near': 1, 'far': 10}, {}), ['3', '1', '2'])

    def test_annual_case_variants_keep_source_spelling_and_perspective(self):
        raw = (b"<h1>Alpha national football team 'A' international record: 2025</h1>"
               b'<tr><td>12 Mar 2025</td><td><a href="/matches/b-a-123/">Beta v Alpha</a></td>'
               b'<td>W</td><td>0-2</td></tr>')
        span = ('2025-01-01', '2025-07-01')
        _, rows = nt._season_table(raw, 'alpha', 2025, *span)
        self.assertEqual(rows, [['2025-03-12', 'Beta', 'Alpha', '0-2']])
        self.assertEqual(nt.match_links(raw, 'ALPHA', *span)[0]['teams'], ['Beta', 'Alpha'])
        for broken in (raw.replace(b'Beta v Alpha', b'ALPHA v Alpha'), raw.replace(b'>W<', b'>L<')):
            with self.assertRaises(ValueError):
                nt._season_table(broken, 'alpha', 2025, *span)

    def test_calendar_work_sorted_by_actual_gap_and_window(self):
        self.db.execute("CREATE TABLE football_teams(team_key,display_name,level,team_type)")
        self.db.execute("INSERT INTO football_teams VALUES ('k','southkorea','SENIOR','NATIONAL')")
        focus = {'pilot': {'missing': [['INDEPENDENT_TEAM_CALENDAR','k','PAGE_END_UNPROVEN']]}}
        freezes = {'pilot': {'unit': {'start':'2024-07-01','end_exclusive':'2025-01-01'}}}
        rows = [dict(teams=['Other', 'Team'], day='2024-10-10'),
                dict(teams=['Korea Republic', 'Other'], day='2025-01-01'),
                dict(teams=['Other', 'Korea Republic'], day='2024-10-10')]
        self.assertEqual(nt.prioritize_children(self.db, rows, focus, freezes, ['pilot']),
                         [rows[2], rows[0], rows[1]])
        self.assertEqual(nt.prioritize_children(self.db, rows, {}, freezes, []), rows)

    def test_annual_page_gets_a_turn_without_bypassing_cooldown(self):
        url = 'https://www.11v11.com/teams/alpha/tab/matches/season/2025/'
        args = (['detail1','detail2','detail3','detail4'], [url], {})
        self.assertEqual(review.review_order(*args, {}, 1), ['detail1',url,'detail2','detail3'])
        old = {url:dict(status='TEMPORARILY_FAILED', attempts=1, retry_after=99)}
        self.assertEqual(review.review_order(*args, old, 1), ['detail1','detail2','detail3'])

    def test_frozen_witness_is_scoped_to_resolved_key_and_positive_minutes(self):
        self.db.executescript("""
            CREATE TABLE international_matches(match_id,madrid_date);
            CREATE TABLE international_appearances(match_id,player_id,represented_team_key,minutes);
            INSERT INTO international_matches VALUES ('m','2025-01-01');
            INSERT INTO international_appearances VALUES ('m',7,'k',15),('m',8,'k',0);
        """)
        match = lambda players, keys, day='2025-01-02': nt.frozen_witness(self.db, players, keys, day)
        self.assertTrue(match({7}, ['k','other']))
        self.assertFalse(match({8}, ['k','other']))
        self.assertFalse(match({7}, ['another','other']))
        self.assertFalse(match({7}, ['k','other'], '2025-07-01'))

    def test_no_frozen_link_rolls_back_the_entire_child(self):
        self.db.executescript("""
            CREATE TABLE international_match_provider_ids(provider,provider_match_id);
            CREATE TABLE international_matches(match_id,madrid_date);
            CREATE TABLE international_appearances(match_id,player_id,represented_team_key,minutes);
        """)
        body = Path(__file__)
        ref = dict(status='FOUND', url='child-12/', sha256=sha(body))
        refs = {'directory': dict(sha256='source'), ref['url']:ref}
        directories = [dict(url='directory', match_links=[dict(url=ref['url'])])]
        def write_fixture(db, event):
            db.execute("INSERT INTO international_matches VALUES ('test',?)", (event['day'],))
            return 'test',['k','other']
        with patch.object(nt, 'fixture_zones', return_value={}), \
             patch.object(nt, 'historical_detail', return_value=dict(day='2025-01-02')), \
             patch.object(nt, 'fixture', side_effect=write_fixture):
            rows = nt.consume_children(self.db, directories, refs, lambda token:body, {}, {})
        self.assertEqual(rows[0]['reason'], 'NO_FROZEN_TEAM_LINK')
        self.assertEqual(self.db.execute("SELECT count(*) FROM international_matches").fetchone()[0], 0)
