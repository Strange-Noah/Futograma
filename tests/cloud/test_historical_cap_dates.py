"""An anchored player page supplies dates only, including across unit boundaries."""
import unittest
from ops.cloud.historical_workload.demand import cap_dates


class CapDates(unittest.TestCase):
    def test_exact_links_only(self):
        url='https://www.11v11.com/players/one-name-21/'
        def game(day,sides=['Alpha','Beta']):
            return dict(provider='11v11',teams=sides,day='2025-03-'+day,
                        url='https://www.11v11.com/matches/alpha-v-beta-'+day+'-march-2025-1/')
        page=dict(url=url,team='Alpha',sha256='raw',match_links=[game('02'),game('04'),game('02'),
                  game('07',['Other','Beta']),dict(game('10'),url=url)])
        self.assertFalse(cap_dates([page]))
        source=dict(page,cap_player='7')
        self.assertEqual(cap_dates([source]),{'7':[('Alpha',['2025-03-02','2025-03-04'],'raw')]})
        self.assertFalse(cap_dates([dict(source,sha256=None),dict(source,url='https://www.11v11.com/teams/alpha/tab/matches/season/2025/')]))
