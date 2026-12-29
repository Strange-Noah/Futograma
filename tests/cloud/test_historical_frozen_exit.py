import unittest
from ops.cloud.historical_workload.adjudicate import reconcile


class FrozenExitTests(unittest.TestCase):
    def resolve(self, *, frozen=True, withdrawal=False, extra=None, exit=67, inferred=54):
        base=['2024-01-01','N','m',67,'STARTER']
        def claim(name, n, events):
            return dict(role='STARTER',source=name,match='m',outcome='EXISTING',minutes=n,
                        sha256=name,events=events)
        proof=[claim('Sky',67,[['sub-off',dict(base=exit)]]),
               claim('11v11',inferred,[['sub-off',dict(base=inferred)]])]
        if extra:
            proof.append(dict(claim('FotMob',67,[]), **extra))
        return reconcile([base],{},1,{'m':{'1':proof}},[],{},
                         frozen_rows=[base] if frozen else [],withdrawn=['Sky'] if withdrawal else [])

    def test_frozen_with_exit(self):
        for end in (54,90):
            result,decisions=self.resolve(inferred=end)
            self.assertEqual(result[0][3],67)
            self.assertEqual(decisions[0]['reason'],'FROZEN_EXIT_CONFIRMED')
            self.assertEqual(len(decisions[0]['observations']),3)

    def test_witness_required(self):
        for opts in [dict(frozen=False),dict(withdrawal=True),dict(exit=65),
                     dict(extra=dict(minutes=80)),dict(extra=dict(events=[['goal',dict(base=82)]]))]:
            result,decisions=self.resolve(**opts)
            self.assertIsNone(result[0][3])
            self.assertFalse(decisions[0]['accepted'])

    def test_appearance_contradiction_still_blocks(self):
        result,decisions=self.resolve(extra=dict(role='UNUSED_SUBSTITUTE',minutes=0))
        self.assertEqual(result,[])
        self.assertEqual(decisions[0]['reason'],'APPEARANCE_STATUS_CONTRADICTION')

    def test_hidden_positive_reappears_without_first_credit(self):
        from ops.cloud.historical_workload.online import mirror_exclusions
        class Keys:
            def key(self,p,kind,m):
                return p+kind+m.replace('legacy','current')
        ledger={'paid_before':['previous']}
        snapshot=[['2025-01-02','N','legacy',78,'STARTER'],
                  ['2025-01-12','N','unknown',None,'STARTER']]
        mirror_exclusions(ledger,{'u':{'1':dict(baseline=snapshot)}},Keys())
        self.assertEqual(ledger['paid_before'],['1Ncurrent','previous'])
