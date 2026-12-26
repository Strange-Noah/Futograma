"""Business invariants at the demand and observation boundaries."""
import unittest
from unittest.mock import patch
from ops.cloud.historical_workload import adjudicate,plan
from ops.cloud.historical_workload.adapters import Fields


class ProductionCycle(unittest.TestCase):
    def test_partial_participation_and_negative_are_distinct(self):
        self.assertEqual(adjudicate.demand({},'7'),'POSSIBLE')
        sheet={'sources':['a']}
        self.assertEqual(adjudicate.demand(sheet,'7'),'NOT_SEEN')
        sheet['7']=[dict(role='LISTED')]
        self.assertEqual(adjudicate.demand(sheet,'7'),'LISTED')
        sheet['7'].append(dict(role='DID_NOT_PLAY'))
        self.assertEqual(adjudicate.demand(sheet,'7'),'NOT_PLAYED')
        sheet['7'].append(dict(role='STARTER'))
        self.assertEqual(adjudicate.demand(sheet,'7'),'APPEARANCE_REVIEW')

    def test_physical_minute_dispute_preserves_the_start(self):
        x=['2025-01-01','N','a',78,'STARTER']
        y=[*x[:2],'b',90,'STARTER']
        rows,decisions=adjudicate.reconcile([x,y],{'b':'a'},1,{},[],{})
        self.assertEqual([z[3:] for z in rows],[[None,'STARTER']]*2)
        self.assertEqual(decisions[0]['reason'],'MATERIAL_MINUTE_SOURCE_CONFLICT')
        self.assertEqual({r['minutes'] for r in decisions[0]['observations']},{78,90})
        self.assertEqual(x[3],78)

    def test_retained_clock_priority_independent_of_order(self):
        x=['2025-02-04','N','a',44,'STARTER']
        y=[*x[:2],'b',45,'STARTER']
        for pair in ([x,y],[y,x]):
            rows,decisions=adjudicate.reconcile(pair,{'b':'a'},1,{},[],{('a',1,44):'DERIVED_CLOCK'})
            self.assertEqual({r[3] for r in rows},{45})
            self.assertTrue(decisions[0]['accepted'])

    def test_reopen_only_changed_demand(self):
        item=[2,1,['lineup','m'],[['1:2025/26-H1','7',0,2,[['a','b']],'proof']]]
        stamps={}
        self.assertEqual(plan.dispatch([item],{},stamps,{},True)[0],[item])
        old={'tasks':{'lineup:m':dict(processed=stamps['lineup:m'],state='PARTIAL')}}
        item[0]=45
        self.assertFalse(plan.dispatch([item],old,{}, {},True)[0])
        item[3][0][5]='new proof'
        self.assertEqual(plan.dispatch([item],old,{}, {},True)[0],[item])

    def test_already_decoded_sheet_does_not_open_input(self):
        from ops.cloud.historical_workload.facts import eleven
        from ops.cloud.historical_workload.adapters import revision
        key='fields-v5:11v11:eleven4:'+revision(eleven)+':a'
        f=Fields({'a':None},{key:{'teams':{}}})
        with patch.object(f,'paths',{'a':object()}):
            self.assertEqual(f.sheet('a'),{'teams':{}})
        self.assertFalse(f.decoded)

    def test_unmapped_history_is_not_an_assignment(self):
        games=[dict(played=True,kickoff='2025-04-01T23:30:00Z')]
        q=plan.schedule({}, {'9':[dict(lo='2025-01-01',hi='2025-06-30',games=games)]})
        self.assertEqual(q[0][2],['history','9'])
        self.assertEqual(q[0][3][0][0],'unmapped')
        self.assertEqual(q[0][3][0][4],[['2025-04-02','2025-04-03']])

    def test_reported_history_clock_has_no_invented_role(self):
        x=['2025-01-01','N','m',78,'STARTER']
        proof=dict(role='PLAYED_ROLE_UNKNOWN',minutes=80,match='m',source='FotMobHistory',
                   events=None,sha256='evidence',outcome='RECONCILED')
        sheet={'m':{'7':[proof]}}
        rows,a=adjudicate.reconcile([x],{},7,sheet,[],{('m',7,78):'DERIVED_CLOCK'})
        self.assertEqual(rows[0][3:],[80,'STARTER'])
        self.assertEqual(a[0]['selected_source']['status'],'PLAYED_ROLE_UNKNOWN')
        proof['minutes']=90
        rows,a=adjudicate.reconcile([x],{},7,sheet,[],{})
        self.assertEqual(rows[0][3:],[None,'STARTER'])
        self.assertFalse(a[0]['accepted'])
