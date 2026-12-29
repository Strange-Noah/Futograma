import unittest

from ops.cloud.historical_workload.view import person


class ScopeTests(unittest.TestCase):
    def test_day_decision_is_not_an_open_ended_loan(self):
        entry=['2025-01-02','N','match',None,'STARTER']
        event=[2,'2025-01-01','2025-01-04','LOAN_IN','proof']
        days={entry[0]:dict(signals=[entry],review=dict(status='LOAN_OUT',borrower=2,registration='proof'))}
        def apply(events, items):
            return person(1,9,'2025-01-01','2025-01-05',events,[],[],items,[],[],days)
        out=apply([event],[entry])
        self.assertEqual(out['supplementary'],[entry])
        self.assertEqual([r[2] for r in out['periods']],['UNKNOWN','EXCLUDED','UNKNOWN','UNKNOWN'])
        self.assertEqual(apply([], [entry])['unattributed'],[entry])
        self.assertEqual(apply([[3,*event[1:]]],[entry])['unattributed'],[entry])
        extra=['2025-01-02','C','new',30,'SUBSTITUTE_USED']
        self.assertEqual(apply([event],[entry,extra])['unattributed'],[entry,extra])

    def test_youth_never_replaces_known_first_team(self):
        entry=['2025-01-02','N','match',12,'SUBSTITUTE_USED']
        days={entry[0]:dict(signals=[entry],review=dict(status='YOUTH'))}
        def apply(events, row):
            return person(1,9,'2025-01-01','2025-01-04',events,[],[],[row],[],[],days)
        self.assertEqual(apply([],entry)['supplementary'],[entry])
        self.assertEqual(apply([],entry)['Total'],0)
        self.assertEqual(apply([[1,'2025-01-01',None,'FIRST_TEAM','verified']],entry)['Total'],12)
        changed=[*entry[:3],13,entry[4]]
        self.assertEqual(apply([],changed)['unattributed'],[changed])

    def test_out_of_scope_needs_new_review(self):
        entry=['2025-01-02','N','match',12,'SUBSTITUTE_USED']
        days={entry[0]:dict(signals=[entry],review=dict(status='BEFORE_JOIN',joined='2025-01-03'))}
        out=person(1,9,'2025-01-01','2025-01-04',[],[],[],[entry],[],[],days)
        self.assertEqual(out['unattributed'],[entry])
