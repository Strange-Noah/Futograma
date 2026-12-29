import unittest

from ops.cloud.historical_appearance_review import check_decision
from ops.cloud.historical_integrity import adjudicated
from ops.cloud.historical_workload.engine import delta


class MatchdayReview(unittest.TestCase):
    def test_revision_is_exact_and_net(self):
        key = ('match', '9')
        before = [1, 'STARTER', 90]
        after = [1, 'STARTER', 74]
        old = (set(), {key: before})
        new = (set(), {key: after})
        approval = {key: (before, after)}
        self.assertEqual(delta(old, new, revisions=approval)['minutes'], -16)
        for invalid in (None, {key: (after, before)}, {key: (before, [1, 'STARTER', 75])}):
            with self.assertRaises(ValueError):
                delta(old, new, revisions=invalid)
        with self.assertRaises(ValueError):
            delta(old, old, revisions=approval)
        with self.assertRaises(ValueError):
            delta(old, (set(), {}), revisions=approval)
        other = [2, 'STARTER', 74]
        with self.assertRaises(ValueError):
            delta(old, (set(), {key: other}), revisions={key: (before, other)})

    def test_role_independent_of_clock(self):
        selected = dict(role='SUBSTITUTE_USED', minutes=0)
        check_decision(selected, dict(status='SUBSTITUTE_USED', derived_minutes=5), secondary=True)
        for status, n in [('UNUSED_SUBSTITUTE', 0), ('STARTER', 0), ('SUBSTITUTE_USED', 6)]:
            with self.assertRaises(ValueError):
                check_decision(selected, dict(status=status, derived_minutes=n), secondary=True)

    def test_reopen_changed_or_incomplete_signal(self):
        row = dict(id='9', status='STARTER', minutes=61)
        panel = dict(match='g', timed=True, partial=False, sha256='a', rows=[row])
        base = {'9': (61, 'STARTER')}
        alert = dict(person='9', reason='MINUTES', sources=['b'])
        record = dict(after=[1, 'STARTER', 61], proof=dict(sha256='a'), disputes=[alert])
        book = {'g': {'9': record}}
        self.assertEqual(adjudicated(alert, [panel], book, base)['minutes'], 61)
        for change in [dict(timed=False), dict(partial=True), dict(match='h'), dict(sha256='c'),
                       dict(rows=[row, row]), dict(rows=[dict(row, minutes=60)])]:
            self.assertIsNone(adjudicated(alert, [dict(panel, **change)], book, base))
        self.assertIsNone(adjudicated(dict(alert, sources=['d']), [panel], book, base))
        self.assertIsNone(adjudicated(alert, [panel], book, {'9': (60, 'STARTER')}))
