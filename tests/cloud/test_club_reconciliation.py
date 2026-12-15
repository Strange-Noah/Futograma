import unittest
from ops.cloud.club_reconciliation import bind,counterpart,exact_support


class RetainedScope(unittest.TestCase):
    def test_player_scope(self):
        x=dict(name='Éric Test',role='bench',shirt=8)
        other=dict(x,name='Eric Test',shirt='8')
        self.assertEqual(counterpart(x,[other]),other)
        for rows in ([other,other],[dict(other,shirt=7)],[dict(other,name='E Test')],[dict(other,role='starters')]):
            with self.assertRaises(ValueError):
                counterpart(x,rows)

    def test_no_cross_fixture(self):
        f=dict(home_id=1,away_id=2,competition_id=7,score='2-1',kickoff='2026-02-01T20:00:00Z')
        c=dict(home=dict(id='1'),away=dict(id='2'),provider_match_id='3')
        m=dict(competition_key='7',score='2 - 1',provider_match_id='3',kickoff_utc=f['kickoff'],
               sheets=[dict(side='home',provider_team_id='1',complete_squad=True,players=[])])
        self.assertEqual(bind(f,dict(club_id=1),c,m),[])
        for changes in [dict(score='1-2'),dict(competition_key='8'),dict(provider_match_id='8'),dict(kickoff_utc='2026-02-01T21:00:00Z')]:
            with self.assertRaises(ValueError):
                bind(f,dict(club_id=1),c,dict(m,**changes))

    def test_no_ambiguous_provider_bridge(self):
        p=dict(name='Eric Test',shirt='23',role='bench',status='UNUSED')
        one=(dict(p,shirt=''),42,'digest')
        self.assertEqual(exact_support(p,{'url':one}),one)
        self.assertIsNone(exact_support(dict(p,name='Eric'),{'url':one}))
        for links in ({'a':one,'b':one},{'a':(dict(p,shirt='24'),42,'digest')}):
            with self.assertRaises(ValueError):
                exact_support(p,links)
