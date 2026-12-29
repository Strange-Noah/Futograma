import unittest
from ops.cloud.historical_joint_review import joint_review, native_bench


class JointReviewTest(unittest.TestCase):
    def test_disambiguation(self):
        rows=[dict(id=None,role='bench') for _ in range(4)]
        panel=[dict(native=n,role='bench',status='UNUSED_SUBSTITUTE',derived_minutes=0)
               for n in (1,2,3,3)]
        native_bench(rows,panel,{'1':{'a'},'2':{'b','c'},'3':{'d'}})
        self.assertEqual([r['id'] for r in rows],['a',None,None,None])

    def test_disjoint_and_aliases(self):
        e=dict(ids=['a','b'],day='2024-01-11',tasks=[],sources=[
            dict(sha256='src',partial=True,issues=[],rows=[])])
        base=dict(interval=['2024-01-01','2024-02-01'],player='9',domain='CLUB',state='SOURCE_WORK_REQUIRED')
        hints=[dict(base,trigger='R3',claim_key='interval',opportunities=['a']),
               dict(base,trigger='R4',claim_key='peer',canonical='b'),
               dict(base,trigger='R4',claim_key='missing',canonical='c')]
        dates=dict(a=e['day'],b=e['day'])
        result=joint_review(hints,[e],dates)
        self.assertEqual(result['unbound'],['missing'])
        packet,=result['packets']
        self.assertEqual(len(packet['claims']),2)
        self.assertEqual(packet['result'],'CHECK_BENCH')
        e['sources'][0]['partial']=False
        self.assertEqual(joint_review(hints,[e],dates)['packets'][0]['result'],'NO_BOUND_LISTING')
        with self.assertRaises(ValueError):
            joint_review(hints,[e,e],dates)

    def test_bound_population(self):
        from ops.cloud.historical_frozen_scope import bound_population
        from squad_pipeline.international_store import digest
        value=-(2**54+1)
        raw=dict(player_ids=[value],players={str(value):{'observed_dates':['2025-01-01']}})
        freeze=dict(raw,freeze_sha256=digest(raw))
        rounded=dict(freeze,player_ids=[int(float(value))])
        self.assertEqual(bound_population(rounded),freeze)
        self.assertNotEqual(rounded,freeze)
        with self.assertRaises(ValueError):
            bound_population(dict(rounded,extra=True))
        with self.assertRaises(ValueError):
            bound_population(dict(rounded,player_ids=[45]))

    def test_partial_national_claim_is_neither_proof_nor_conflict(self):
        from ops.cloud.historical_coverage import claim_status
        def verdict(status, value, **extra):
            return claim_status(dict(extra,minutes=value,participation_status=status),'n',1,'team','STARTER',78)
        self.assertEqual(verdict('STARTER',None),'INCOMPLETE')
        self.assertEqual(verdict('STARTER',83),'MATCH')
        self.assertEqual(verdict('STARTER',84),'CONFLICT')
        self.assertEqual(verdict('STARTER',78,match_id='another'),'CONFLICT')
        self.assertEqual(verdict('UNUSED_SUBSTITUTE',None),'CONFLICT')
        self.assertEqual(verdict(None,78),'INCOMPLETE')
        self.assertEqual(claim_status(dict(participation_status='BENCH_PARTICIPATION_UNKNOWN',minutes=None),
                                      'n',1,'t','UNUSED_SUBSTITUTE',0),'INCOMPLETE')

    def test_archived_evidence_needs_exact_receipt(self):
        from ops.cloud.historical_coverage import archived_claim
        prev=dict(player_id=1,match_id='old',evidence_id='eid',accepted=1,claim_json='a')
        registry=dict(links={'old':'new'},keys={'old':'k','new':'k'},
                      archive={'old':dict(international_fact_evidence=[prev])})
        self.assertTrue(archived_claim(registry,'old','new',1,'eid','a'))
        self.assertFalse(archived_claim(registry,'old','new',1,'eid','b'))
        self.assertFalse(archived_claim(registry,'old','new',2,'eid','a'))
