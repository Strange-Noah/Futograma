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

    def test_club_clock_requires_independent_fixture_support(self):
        from ops.cloud.historical_workload.view import club_keys,separate_overlaps
        ctx={('C',m):dict(time='2025-05-04T19:00:00Z',competition=8,score='2-0',sides=['1','']) for m in ('a','b')}
        roles={('C',m,'1'):{str(i):'STARTER' for i in range(11)} for m in ('a','b')}
        self.assertFalse(club_keys(ctx,{}))
        aliases=club_keys(ctx,roles)
        self.assertEqual(aliases,{'b':'a'})
        facts=[['2025-05-04','C',m,n,'STARTER'] for m,n in [('a',78),('b',79)]]
        for v,expected in [(79,78),(85,None)]:
            facts[1][3]=v
            rows,decisions=adjudicate.reconcile(facts,{},7,{},[],{},club_aliases=aliases)
            kept,review=separate_overlaps(rows,set(),ctx,roles,1,club_aliases=aliases)
            self.assertEqual(kept,[['2025-05-04','C','a',expected,'STARTER']])
            self.assertEqual(review[0]['reason'],'PHYSICAL_ALIAS')
            self.assertEqual(len(decisions[0]['observations']),2)
        ctx['C','b']['competition']=9
        self.assertFalse(club_keys(ctx,roles))

    def test_catalogue_demand_is_in_dispatch_and_reopen(self):
        item=dict(fixture=dict(kickoff='2025-04-01T18:00:00Z'),unit='1:2024/25-H2',source=dict(sha256='x'))
        cat=({'url':(None,[item],'catalogue:7')},{},{})
        with patch('ops.cloud.historical_workload.collect.catalogue_tasks',return_value=cat):
            q,_=plan.batch_plan(None,{}, {},{},[])
        self.assertEqual(q[0][2],['lineup','catalogue:7'])
        self.assertEqual(q[0][3][0][4],[['2025-04-01','2025-04-02']])
        stamps={}
        self.assertEqual(plan.dispatch(q,{},stamps,{},True)[0],q)
        prior={'tasks':{k:dict(processed=v) for k,v in stamps.items()}}
        self.assertFalse(plan.dispatch(q,prior,{}, {},True)[0])
