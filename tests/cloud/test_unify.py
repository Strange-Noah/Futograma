"""Regression checks for frozen-snapshot consolidation."""
import unittest
from ops.cloud.historical_expansion.unify import reconcile, unify_minutes


class TestUnify(unittest.TestCase):
    def setUp(self):
        self.policy=dict(aliases={'Alpha':['Alpha City']},competitions={'Cup':['City Cup']},decisions=[])
        self.game=dict(domain='C',home='Alpha',away='Beta',score='1 - 0',match_id='a',match_day='2024-10-03',
                       kickoff='2024-10-03T18:00:00Z',home_level=None,away_level=None,competition='Cup',
                       home_pens=None,away_pens=None,aggregate_home=None,aggregate_away=None)
        self.other=dict(self.game,match_id='b',home='Alpha City',score='1-0',competition='City Cup',
                        kickoff='2024-10-03T19:00:00+01:00')

    def test_multi_source(self):
        facts,ids=reconcile([self.game,self.other],self.policy)
        self.assertEqual(len(facts),1)
        self.assertEqual(ids['C','b'],'a')

    def test_conflicts(self):
        for updates in [dict(score='0-0'),dict(kickoff='2024-10-03T17:00:00Z'),dict(competition='League'),
                        dict(home='Unverified'),dict(home='Beta',away='Alpha',score='0-1')]:
            with self.assertRaises(ValueError):
                reconcile([self.game,dict(self.other,**updates)],self.policy)

    def test_age_level_is_distinct(self):
        a=dict(self.game,domain='N',home_level='SENIOR',away_level='SENIOR')
        b=dict(a,home_level='U21',away_level='U21',match_id='b')
        self.assertEqual(len(reconcile([a,b],self.policy)[0]),2)

    def test_unknown_remains_unknown(self):
        rows=[('club',1,'N','a','included','SUBSTITUTE_USED',None)]
        self.assertEqual(list(unify_minutes(rows,{('N','a'):'a'},self.policy)),rows)

    def test_reject_unreviewed_difference(self):
        rows=[('one',1,'N','a','included','STARTER',70),('two',1,'N','a','supplementary','STARTER',71)]
        ids={('N','a'):'a'}
        with self.assertRaises(ValueError):
            list(unify_minutes(rows,ids,self.policy))
        record=dict(pid=1,domain='N',match_id='a',minutes=70,source='https://example.org/match',observations=[70,71])
        self.assertEqual([r[-1] for r in unify_minutes(rows,ids,dict(minutes=[record]))],[70,70])
        with self.assertRaises(ValueError):
            list(unify_minutes(rows,ids,dict(minutes=[dict(record,minutes=71)])))
