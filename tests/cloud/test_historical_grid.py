import unittest
from ops.cloud.historical_grid import cell,one_event,roster,sheet_refs
from ops.cloud.historical_official import route_witness
from ops.cloud.historical_workload.collect import return_days
from ops.cloud.historical_workload.matchday import confirmed


class GridTests(unittest.TestCase):
    def test_rejoining_only_on_contiguous_explicit_return(self):
        d='2024-07-01'
        loan=dict(participantId=1,teamId=2,teamGender='male',hasUncertainData=False,
                  startDate='2023-07-01',endDate='2024-06-30',transferType='on loan')
        parent=dict(loan,teamId=3,startDate=d,endDate='2024-12-30',
                    transferType=dict(text='back from loan'))
        def run(rows,anchors=()):
            return list(return_days(rows,'1',{d},anchors,[[3,'2024-07-02','2024-12-30','FIRST_TEAM']]))
        self.assertEqual(run([loan,parent]),[[3,d,'2024-07-02',[]]])
        self.assertFalse(run([parent]))
        self.assertFalse(run([loan,parent],[(d,4,'away')]))
        self.assertFalse(run([loan,dict(parent,onLoan=True)]))
        self.assertFalse(run([dict(loan,endDate='2024-06-29'),parent]))

    def test_native_start_does_not_require_another_provider(self):
        player=dict(source_path='line.1',provider_id_namespace='N',provider_player_id='7',
                    participation_status='STARTER',reported_minutes=78)
        sheet=dict(kickoff='2024-01-01T20:00:00Z',players=[player])
        def verify(time,owners,role='STARTER'):
            return confirmed(sheet,'line.1','2024-01-01T'+time+'Z',role,78,{('N','7'):owners},8)
        self.assertTrue(verify('20:30:00',{8}))
        self.assertFalse(verify('20:30:01',{8}))
        self.assertFalse(verify('20:00:00',{8,9}))
        self.assertFalse(verify('20:00:00',{8},'UNUSED_SUBSTITUTE'))

    def test_route_requires_one_uncontested_identity_and_other_fixture(self):
        row=dict(metadata_json='{"away_team":"Visitors"}',match_id='a')
        f=dict(away=dict(name='Alternate',id='9'))
        def evidence(by_id):
            return route_witness(row,'away',f,{'visitors':by_id})
        self.assertIsNone(evidence({'9':{'a'}}))
        self.assertIsNone(evidence({'9':{'b'},'10':{'c'}}))
        self.assertEqual(evidence({'9':{'b'}})['matches'],['b'])

    def test_unlisted_is_not_an_unused_substitute(self):
        self.assertEqual(cell([],[],False),'SHEET_REVIEW')
        self.assertEqual(cell([],[dict(issues=[])],False),'OUTSIDE_RETAINED_LIST')
        self.assertEqual(cell([],[dict(issues=[])],True),'LISTED_REVIEW')
        self.assertEqual(cell([(0,'SUBSTITUTE_USED')],[],True),'APPEARED')
        self.assertEqual(cell([(None,'SUBSTITUTE_USED')],[],True),'MINUTES_OPEN')
        self.assertEqual(cell([(0,'UNUSED_SUBSTITUTE')],[],True),'UNUSED')

    def test_roster_needs_bench_and_distinct_matching_observations(self):
        obs=[(i,'starters' if i<11 else 'bench',str(i),'id','a'*64) for i in range(12)]
        facts={str(i):('STARTER',1,90) if i<11 else ('UNUSED_SUBSTITUTE',0,0) for i in range(12)}
        meta=dict(source_evidence=[dict(sha256='a'*64,complete_squad=True,source_identity_verified=True)])
        self.assertFalse(roster(obs,facts,meta)['issues'])
        self.assertTrue(roster(obs[:-1],facts,meta)['issues'])
        self.assertTrue(roster(obs+obs[:1],facts,meta)['issues'])
        self.assertTrue(roster(obs,facts,{})['issues'])
        self.assertFalse(sheet_refs(dict(status='STARTER',issues=['open']),'STARTER'))

    def test_different_opponent_blocks_grouping(self):
        a=dict(day='2025-01-01',time='2025-01-01T18:00:00Z',side='away',score='1-2',
               competition=1,opponent=34,xi=set(range(11)))
        self.assertTrue(one_event(a,dict(a,xi=set(range(4,15)))))
        self.assertFalse(one_event(a,dict(a,opponent=32)))
        self.assertFalse(one_event(a,dict(a,xi=set(range(5,16)))))
