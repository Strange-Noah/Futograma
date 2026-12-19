"""Synthetic daily runs for the read-only candidate discovery path."""
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ops.cloud import club_gap_review as gap


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE live_runs(finished_at INTEGER, payload_json TEXT);
            CREATE TABLE canonical_fixture_sources(match_id,provider,provider_match_id,domain);
            CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
            CREATE TABLE match_retry_queue(provider,provider_match_id,club_id,state);
        """)
        self.sides = []
        self.history = {}
        for num in range(1, 11):
            day = f'2026-09-{num:02}'
            self.db.execute("INSERT INTO canonical_fixture_sources VALUES(?, 'Sky', ?, 'CLUB')",
                            (str(num), str(num)))
            self.sides.append((str(num), 1, {'kickoff': day}))
            self.history[str(num)] = [
                dict(kickoff=day, represented_team_provider_id='1', provider_player_id=pid,
                     provider_match_id=str(num), home={}, away={}, competition_key='c',
                     url=f'https://www.fotmob.com/matches/example/{num}#{num}')
                for pid in ('1', '2')
            ]
        self.round = 0

    def daily(self, budget=4):
        def fail(client, url, purpose):
            client.calls += 1
            return {'status': 'UNAVAILABLE'}, b''

        client = SimpleNamespace(calls=0, budget=budget)
        with patch.object(gap, 'discover', return_value=(self.history, {})), \
             patch.object(gap, 'targets', return_value=iter(self.sides)), \
             patch.object(gap, 'fetch_fixture_discovery', side_effect=fail):
            out = gap.review(self.db, client, [], '2026-09-01', '2026-09-30')
        self.round += 1
        self.db.execute("INSERT INTO live_runs VALUES (?, ?)", (
            self.round, json.dumps({'club_recovery': {'discovery': out}})))
        self.assertEqual(out['requests'], out['attempts'])
        self.assertLessEqual(out['requests'], min(4, budget))
        return out

    def test_first_failures_do_not_starve_later_sides(self):
        rounds = [self.daily(20) for _ in range(3)]
        tried = [{x['side'] for x in r['items'] if x['status'] == 'UNAVAILABLE'} for r in rounds]
        self.assertEqual([len(x) for x in tried], [4, 4, 4])
        self.assertFalse(tried[0] & tried[1])
        self.assertEqual(len(set.union(*tried)), 10)
        self.assertEqual(self.db.execute('SELECT count(*) FROM match_retry_queue').fetchone()[0], 0)

    def test_exhausted_budget_preserves_waiting_order(self):
        self.daily(1)
        self.assertEqual(self.daily(0)['counts'], {'DEFERRED': 10})
        self.assertEqual(self.daily(1)['items'][0]['side'], '2/1')

    def test_empty_history_is_visible_without_requests(self):
        self.history = {}
        result = self.daily()
        self.assertEqual((result['history_fixtures'], result['attempts']), (0, 0))
        self.assertEqual(result['counts'], {'NO_VALID_HISTORY': 10})

    def test_changed_nonfirst_claim_invalidates_prior_evidence(self):
        self.sides = self.sides[:1]
        row = self.daily()['items'][0]
        row['status'] = 'REVIEW_CANDIDATE'
        self.db.execute('UPDATE live_runs SET payload_json=?', (json.dumps(
            {'club_recovery': {'discovery': {'items': [row]}}}),))
        self.assertEqual(self.daily()['attempts'], 0)
        self.history['1'][1]['competition_key'] = 'different'
        self.assertEqual(self.daily()['attempts'], 1)
