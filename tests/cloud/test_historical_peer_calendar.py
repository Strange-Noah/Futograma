"""Ordinary historical planner, independently specified calendar and roster cases."""
import sqlite3
import unittest
from copy import deepcopy

from ops.cloud.historical_workload import collect, coverage, online


class PeerCalendar(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE international_appearances(player_id, match_id, represented_team_key);
            INSERT INTO international_appearances VALUES (2,'second','a');
        """)
        self.url='https://www.11v11.com/teams/alpha/tab/matches/season/2026/'
        self.old=dict(day='2025-09-10',teams=['Alpha','Gamma'],score='1-0',
            url='https://www.11v11.com/matches/alpha-v-gamma-10-september-2025-101/')
        self.link=dict(day='2026-03-22',teams=['Beta','Alpha'],score='0-2',
            url='https://www.11v11.com/matches/beta-v-alpha-22-march-2026-102/')
        self.partial=dict(url=self.url,match_links=[self.old])
        self.witness=dict(included=[['2026-03-23','N','second',28,'SUBSTITUTE_USED']],
                          stages={'second':'PLAYED'})
        self.player=dict(included=[],links=[['a','2026-01-01','2026-07-01','career']],
                         periods=[['2026-01-01','2026-07-01','FIRST_TEAM']],stages={})
        self.data=dict(db=self.db,views={'prior':{'2':self.witness},'active':{'1':self.player}},
            calendar={'alpha':[('active','1',[['2026-02-01','2026-04-01']],True,'calendar:a','stamp')]},
            labels={'a':'Alpha','b':'Beta'},pairs={'m':('a','b')},aliases={'second':'m'},
            context={('N','m'):dict(day='2026-03-23',anchor='one')},snapshots={},sheets={},
            directories=[self.partial],windows=[[self.url,'2025-09-10','2025-09-11']],known=set())

    def gaps(self,**overrides):
        return coverage.peer_calendar(**{**self.data,**overrides})

    def test_an_independent_match_is_a_page_question_only(self):
        before=deepcopy(self.data['views'])
        gap,=self.gaps()
        self.assertEqual((gap['url'],gap['match']),(self.url,'m'))
        row,=gap['targets']
        self.assertEqual((row['peers'],row['player'],row['need']),(['2'],'1','lineup'))
        self.assertEqual(self.data['views'],before)
        self.assertIsNone(self.gaps(known={row['key']})[0]['targets'][0]['need'])
        self.assertFalse(self.gaps(windows=[]))
        self.assertFalse(self.gaps(windows=[[self.url,'2025-07-01','2026-07-01']]))
        self.assertFalse(self.gaps(pairs={}))

    def test_person_side_role_and_time_are_required(self):
        self.assertFalse(self.gaps(calendar={'alpha':[('prior','2',[['2026-01-01','2026-04-01']],False,'q','t')]}))
        self.player['periods'][0][2]='YOUTH'
        self.assertFalse(self.gaps())
        self.player['periods'][0][2]='FIRST_TEAM'
        self.player['links'][0][1]='2026-03-24'
        self.assertFalse(self.gaps())
        self.player['links'][0][1]='2026-01-01'
        for role in ('LISTED','UNUSED_SUBSTITUTE','PLAYED_ROLE_UNKNOWN'):
            self.witness['included'][0][-1]=role
            self.assertFalse(self.gaps())
        self.witness['included'][0][-1]='STARTER'
        self.db.execute("UPDATE international_appearances SET represented_team_key='b'")
        self.assertFalse(self.gaps())
        frozen={'u':dict(facts=dict(national_appearances=[dict(player_id=2,match_id='second',represented_team_key='a')]))}
        self.assertFalse(self.gaps(snapshots=frozen))
        self.db.execute('DELETE FROM international_appearances')
        self.assertEqual(len(self.gaps(snapshots=frozen)),1)

    def test_cross_directory_stop_and_preservation(self):
        other=dict(url='https://www.11v11.com/players/player-x-1/',match_links=[self.link])
        self.assertFalse(self.gaps(directories=[self.partial,other]))
        # Even a fetched original omitting the witnessed match is not retried.
        raw=dict(url=self.url,sha256='new',match_links=[])
        self.assertFalse(self.gaps(directories=[self.partial,raw]))
        raw['match_links']=[self.link]
        kept,=collect.retained_leads([self.partial],{self.url:raw})
        self.assertEqual(kept['match_links'],[self.old])
        self.assertTrue(kept['retained_extract'])
        self.assertIsNone(kept['sha256'])
        raw['match_links'].append(self.old)
        self.assertEqual(list(collect.retained_leads([self.partial],{self.url:raw})),[])

    def test_shared_fixture_and_broad_rotation(self):
        def item(k,route,side,target):
            return dict(key=k,state='OPEN',route=route,subject=side,cost=[1,2],
                        url='https://www.11v11.com/'+k,explore=True,targets={target:dict(primary=True)})
        pages=[item('x','directory','Alpha','calendar:m'),item('y','directory','Beta','calendar:m'),
               item('a','caps','Alpha','1'),item('b','caps','Alpha','2'),item('c','caps','Gamma','3')]
        self.assertEqual([x['key'] for x in online.choose(pages,6)],['x','c','a','b'])
        self.assertEqual(online.choose(pages,1)[0]['lane'],'discovery')
        pages[0]['state']='HELD'
        self.assertEqual(online.choose(pages,1)[0]['key'],'y')

    def test_sole_played_witness_opens_only_the_missing_season(self):
        self.player.update(self.witness)
        self.db.execute("UPDATE international_appearances SET player_id=1")
        before=deepcopy(self.player)
        gap,=self.gaps()
        target,=gap['targets']
        self.assertEqual((target['self_witness'],target['peers'],target['need']),(True,[],None))
        self.assertEqual(self.player,before)
        self.assertFalse(self.gaps(directories=[self.partial,dict(url=self.url,sha256='raw')]))
        self.player['stages']['second']='MINUTES'
        self.assertFalse(self.gaps())

    def test_direct_evidence_then_missing_seasons_before_absence_resample(self):
        def offer(k,route,**targets):
            return dict(key=k,state='OPEN',route=route,cost=[1,2],url='https://www.11v11.com/'+k,
                        explore=route!='eleven',targets=targets)
        direct=dict(primary=True,minutes=45,probability=1)
        absent=dict(direct,unseen=True)
        probe=dict(primary=True)
        pages=[offer(str(i),'directory',**{'calendar:'+str(i):probe}) for i in range(4)]
        pages+=[offer('a','caps',broad=probe),offer('real','eleven',p=dict(direct,minutes=100)),
                offer('mixed','eleven',p=direct,q=absent),offer('other','eleven',r=absent)]
        self.assertEqual([x['key'] for x in online.choose(pages,6)],['real','0','1','2','3','a'])
        fallback=online.choose(pages,12)[6:]
        self.assertEqual([x['marginal'] for x in fallback],[['q']])
        self.assertEqual(online.choose(pages[-2:],1)[0]['key'],'mixed')
