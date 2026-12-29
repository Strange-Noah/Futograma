from unittest import TestCase

from squad_pipeline.live_parse import Pending, finish
from ops.cloud.historical_workload.facts import played, side_clocks
from ops.cloud.historical_league_events import resolve


class IntervalTests(TestCase):
    def setUp(self):
        self.team=[dict(name='Person '+str(i),role='starters' if i<11 else 'bench',
                        provider_key=str(i)) for i in range(14)]
        self.events=[dict(provider_key=k,type=t,clock={'base':60})
                     for k,t in [('0','sub-off'),('11','sub-on')]]

    def test_missing_pair_even_with_balanced_count(self):
        self.events.append(dict(provider_key='12',type='assist',clock={'base':80}))
        with self.assertRaisesRegex(Pending,'PLAY_WITHOUT_ENTRY'):
            finish(self.team,self.events,{},1,'Sky')
        rows=[('A',x['name'],i<11,[(e['type'],e['clock']) for e in self.events
                                    if e['provider_key']==str(i)]) for i,x in enumerate(self.team)]
        self.assertFalse(side_clocks(rows,90))
        self.assertEqual(played(False,rows[12][-1],90),('SUBSTITUTE_USED',None))
        self.assertEqual(played(False,[('yellow-card',{'base':85})],90),('LISTED',None))

    def test_after_exit_and_boundary(self):
        self.events.append(dict(provider_key='0',type='shot',clock={'base':66}))
        with self.assertRaisesRegex(Pending,'PLAY_OUTSIDE_INTERVAL'):
            finish(self.team,self.events,{},1,'Sky')
        self.events[-1]['clock']['base']=65
        self.assertTrue(finish(self.team,self.events,{},1,'Sky')['complete_events'])

    def test_named_pairs_in_two_languages(self):
        rows=[dict(time=73,content='Substitution, City. Person 12 replaces Person 11.'),
              dict(time=50,content='Cambio en City, entra al campo Person 11 sustituyendo a Person 3.')]
        result=resolve(self.team,rows,2,{'City'})
        self.assertEqual([result[i]['derived_minutes'] for i in [3,11,12]],[50,23,17])
        self.assertEqual(sum(x['minutes']for x in result),990)
        with self.assertRaisesRegex(ValueError,'SUB_COUNT'):
            resolve(self.team,rows[1:],2,{'City'})
        with self.assertRaisesRegex(ValueError,'PLAY_OUTSIDE_INTERVAL'):
            resolve(self.team,[dict(time=60,content='Foul by Person 3 (City).')]+rows,2,{'City'})

    def test_ambiguous_exit(self):
        self.team[5]['alias']='Person 3'
        with self.assertRaisesRegex(ValueError,'PERSON_AMBIGUOUS'):
            resolve(self.team,[dict(time=70,content='Substitution, City. Person 11 replaces Person 3.')],1,{'City'})


class ReverseReviewTests(TestCase):
    def test_unknown_unused_and_zero_entry_are_distinct(self):
        from ops.cloud.historical_integrity import findings
        people=[dict(id=None,name='New'),dict(id='1'),dict(id='2'),dict(id='3')]
        rows=[dict(status='SUBSTITUTE_USED',derived_minutes=0),
              dict(status='SUBSTITUTE_USED',derived_minutes=0),
              dict(status='LISTED'),dict(status='STARTER',derived_minutes=70)]
        previous={'1':(0,'UNUSED_SUBSTITUTE'),'2':(0,'UNUSED_SUBSTITUTE'),'3':(75,'STARTER')}
        self.assertEqual([(p,r)for p,_,r in findings(people,rows,previous)],
                         [('P0','MISSING_PERSON'),('P1','PLAYED_NOT_RECORDED')])

    def test_offsetting_minute_errors(self):
        from ops.cloud.historical_integrity import findings
        before={'1':(60,'STARTER'),'2':(90,'STARTER')}
        changes=list(findings([dict(id=i)for i in before],
            [dict(status='STARTER',derived_minutes=n) for n in (90,60)],before))
        self.assertEqual([p for p,_,_ in changes],['P2','P2'])

    def test_shared_position_glyphs(self):
        from ops.cloud.historical_uefa_sheet import event_name
        cells=[(165,330,'17 De'),(181,330,'ﬁ'),(181,330,'ne')]
        self.assertEqual(event_name(cells,330,True,{'17':dict(name='Define')}),'17')
