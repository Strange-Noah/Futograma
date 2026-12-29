import unittest

from ops.cloud.historical_event_review import outcome
from ops.cloud.historical_workload.completion import matches_score
from ops.cloud.historical_workload.adjudicate import reconcile
from squad_pipeline.international_store import digest


class ScoreReview(unittest.TestCase):
    def test_distinguish_deciding_kicks_from_goals(self):
        for score, kicks in [([1, 0], [4, 1]), ([2, 2], [3, 3]), ([0, 0], [-1, 0])]:
            with self.assertRaises(ValueError):
                outcome(score, kicks)
        self.assertEqual(outcome([0, 1], [1, 4], [2, 2])['minutes'], 0)
        with self.assertRaises(ValueError):
            outcome([0, 1], [1, 4], [0, 0])

    def test_exact_source_and_direction(self):
        proof = dict(provider='league', provider_match_id='23', sha256='abc')
        data = dict(shootout=dict(outcome([1, 1], [4, 3]), source=proof))
        self.assertTrue(matches_score('1 - 1', '5-4', data, 'league', '23'))
        self.assertTrue(matches_score('1 - 1', '1-1', {}, 'other', '24'))
        for score, provider, native in [('4-5','league','23'), ('5-4','league','24'),
                                        ('5-4','other','23'), ('4-3','league','23')]:
            self.assertFalse(matches_score('1 - 1', score, data, provider, native))

    def test_withdrawal_and_new_evidence_reopen_clock(self):
        rows = [['2025-09-25', 'N', 'n', 67, 'STARTER']]
        sheet = dict(outcome='EXISTING', source='FotMob', role='STARTER',
                     minutes=90, match='n', sha256='other', events=None)
        def run(saved=None, withdrawn=()):
            return reconcile(rows, {}, 7, {'n': {'7': [sheet]}}, [], {},
                             reviewed=saved, withdrawn=withdrawn)
        missing, audit = run()
        self.assertIsNone(missing[0][3])
        saved = {'n': dict(day=rows[0][0], minutes=67, role='STARTER',
                           source=dict(sha256='exit'), signal=digest(audit[0]))}
        self.assertEqual(run(saved)[0], rows)
        self.assertIsNone(run(saved, {'exit'})[0][0][3])
        sheet['sha256'] = 'changed'
        self.assertIsNone(run(saved)[0][0][3])
