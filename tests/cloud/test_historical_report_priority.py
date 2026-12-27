"""Fixed assertions for national report selection without transport or estimated gains."""
import copy
import sqlite3
import unittest
from ops.cloud.historical_workload import online,routes


class ReportPriority(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE international_appearances(match_id,represented_team_key,player_id,minutes);
            INSERT INTO international_appearances VALUES
              ('past','a',1,30),('past','a',2,0),('live','b',3,45),('live','a',4,12);
        """)
        self.game=dict(day='2025-09-01',sides=['alpha','beta'],competition='cup')
        self.context={('N',k):dict(self.game) for k in ('past','live','rep','one','two')}
        self.view=dict(links=[['a','2025-07-01','2026-07-01']],stages={'one':'NOT_SEEN','two':'LISTED'})
        self.packets={t:dict(output=dict(panels=[dict(status='PARSED',match=t)])) for t in ('one','two')}
        self.ledger=dict(attempts={t:dict(route='report',status='CAPTURED',sha256=t,marginal=['k'],
                                            people={'k':'1'}) for t in self.packets})

    def support(self,p='1',removed=(),claim=None):
        check=routes.report_evidence(self.db,self.context,{'live':'rep'},{'a':'Alpha','b':'Beta'},
                                     self.ledger,self.packets,set(removed))
        return check(p,self.view,'rep','2025-09-01',claim or {},'lineup',bool(claim))

    def test_positive_same_side_and_season_only(self):
        self.assertEqual(self.support(),dict(side='alpha',teammate=True,same_competition=True,
                                             direct=False,prior_misses=2))
        self.assertFalse(self.support('2')['same_competition'])
        self.assertFalse(self.support('4')['teammate'])
        self.context['N','past']['day']='2025-06-30'
        self.assertFalse(self.support()['same_competition'])
        self.context['N','past'].update(day='2025-07-01',competition='other')
        self.assertFalse(self.support()['same_competition'])
        self.view['links'].append(['b','2025-07-01','2026-07-01'])
        self.assertNotIn('side',self.support())

    def test_prior_misses_are_reassessed(self):
        self.assertEqual(self.support(removed=['one'])['prior_misses'],1)
        self.view['stages']['two']='PLAYED'
        self.assertEqual(self.support()['prior_misses'],1)
        self.packets['one']['output']['panels'][0]['status']='REVIEW'
        self.assertEqual(self.support()['prior_misses'],0)
        proof=dict(pid='1',minutes=12,sha256='own')
        self.assertTrue(self.support(claim=proof)['direct'])
        self.assertFalse(self.support('2',claim=proof)['direct'])
        self.assertFalse(self.support(removed=['own'],claim=proof)['direct'])

    @staticmethod
    def report(k,side,**proof):
        return dict(key=k,url='https://www.fotmob.com/match/'+k,route='report',cost=[1,2],
                    state='OPEN',targets={k:dict(primary=True,minutes=10,probability=1,
                                                  evidence=dict(side=side,**proof))})

    def test_diversity_is_a_preference_and_each_limit_is_a_prefix(self):
        pages=[self.report('1','A'),self.report('2','A'),self.report('3','B'),
               self.report('4','C',prior_misses=2),self.report('5','D',same_competition=True),
               self.report('6','E',teammate=True),self.report('7','A',direct=True,prior_misses=4)]
        pages.append(dict(self.report('8','F'),route='caps',explore=True))
        initial=copy.deepcopy(pages)
        ordered=online.choose(pages,12)
        self.assertEqual([r['key'] for r in ordered],['7','5','6','3','8','4','1','2'])
        for n in range(1,13):
            self.assertEqual(online.choose(pages[::-1],n),ordered[:n])
        self.assertEqual(pages,initial)

    def test_mixed_report_loses_priority_after_direct_target_is_served(self):
        first=self.report('1','alpha',direct=True)
        first['targets']['1']['minutes']=80
        other=self.report('2','alpha',prior_misses=2)
        other['targets'].update(self.report('1','alpha',direct=True)['targets'])
        ordered=online.choose([other,first,self.report('3','beta')],3)
        self.assertEqual([r['key'] for r in ordered],['1','3','2'])
        self.assertEqual(ordered[-1]['marginal'],['2'])

    def test_no_dated_side_still_rotates_distinct_beneficiaries(self):
        pages=[dict(self.report(k,None),people={k:p}) for k,p in [('1','p'),('2','p'),('3','q')]]
        self.assertEqual([z['key'] for z in online.choose(pages,3)],['1','3','2'])
