"""Scheduling must reuse evidence without creating a match or a player fact."""
import unittest

from ops.cloud.historical_workload import coverage


class SheetPriority(unittest.TestCase):
    def test_source_stage_and_representative_sheet_are_consulted_together(self):
        rows=[dict(match='raw',team='a',role='STARTER',native=str(i),sha256='s') for i in range(11)]
        rows.append(dict(rows[0],role='LISTED',native='bench'))
        aliases={'raw':'rep'}
        packets={'s':dict(output=dict(observations=rows))}
        view=dict(links=[['a','2025-01-01','2026-01-01']],stages={'raw':'NOT_SEEN'})
        def demand(kind='lineup',withdrawn=()):
            index=coverage.side_index(packets,aliases,withdrawn)
            return coverage.needs_sheet(index,'rep',('a','b'),'p',view,'2025-08-09',kind,aliases)
        self.assertEqual(demand(),'unseen')
        self.assertEqual(view['stages'],{'raw':'NOT_SEEN'})
        self.assertEqual(demand('minutes'),'minutes')
        self.assertEqual(demand(withdrawn={'s'}),'lineup')
        rows[1]['candidates']=['p']
        self.assertEqual(demand(),'identity')
        view['stages']['rep']='APPEARANCE_REVIEW'
        self.assertEqual(demand(),'participation')
        view['stages']['rep']='MINUTES'
        self.assertEqual(demand(),'minutes')
        self.assertTrue(all('minutes' not in r and r['match']=='raw' for r in rows))

    def test_reverse_hint_requires_per_team_score_and_unique_nearby_friendly(self):
        game=dict(teams=['Alpha','Bravo'],day='2025-08-08',score='2-1')
        prior=dict(competition='INTERNATIONAL_FRIENDLY',day='2025-08-09',duration=90,
                   kickoff='2025-08-09T00:30:00Z')
        index={('bravo','alpha'):[('2025-08-09','raw','1-2')]}
        aliases={'raw':'m'}
        def hint(link=game,fixture=prior):
            return coverage.reverse_hint(link,index,aliases,{('N','m'):fixture},{'m'})
        self.assertEqual(hint(),'m')
        for change in (dict(day='2025-08-07'),dict(score='1-2'),dict(score=''),
                       dict(teams=['Alpha U21','Bravo']),dict(day='invalid')):
            self.assertIsNone(hint(dict(game,**change)))
        self.assertIsNone(hint(fixture=dict(prior,competition='CUP')))
        index['alpha','bravo']=[('2025-08-08','another','0-0')]
        self.assertIsNone(hint())
        self.assertEqual(aliases,{'raw':'m'})
        self.assertEqual(game['teams'],['Alpha','Bravo'])
