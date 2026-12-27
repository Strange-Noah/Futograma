"""Historical discovery invariants with withheld, independent expected results."""
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from collections import defaultdict
from ops.cloud import historical_reverse_audit as audit, historical_target_audit as target, historical_feed as feed
from ops.cloud.historical_workload import discovery, coverage, demand, online, facts


class DiscoveryPaths(unittest.TestCase):
    def test_opponent_without_lineup_demand(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE international_appearances(match_id,represented_team_key,player_id,minutes);
            CREATE TABLE international_matches(match_id,home_team_key,away_team_key);
            INSERT INTO international_matches VALUES('X','a','b'),('Y','b','c');
            INSERT INTO international_appearances VALUES('X','a',12,75),('Y','b',33,80);
        """)
        u='5:2025/26-H1'
        view={u:{'12':dict(periods=[['2025-07-01','2026-01-01','FIRST_TEAM']])}}
        calendar={'france':[(u,'12',[['2025-09-01','2025-10-01']],False,'q','proof')]}
        got=[]
        def offer(url,*a,**kw):got.append(url)
        def run():
            discovery.peer_offers(db,calendar,view,{'X':('France','Mexico'),'Y':('Mexico','Spain')},
                {('N','X'):{'day':'2026-02-04'},('N','Y'):{'day':'2026-02-15'}},offer)
        run()
        self.assertEqual(got,['https://www.11v11.com/teams/mexico/tab/matches/season/2026/'])
        got.clear()
        db.execute('UPDATE international_appearances SET minutes=0')
        run()
        self.assertFalse(got)

    def test_official_is_a_lead_not_new_match(self):
        u='7:2025/26-H1'
        fixture=dict(own=0,time='2025-09-01T13:00Z',names=['Alpha','Beta'],score=dict(home_score=1,away_score=0))
        rows=[(u,{'id':'a'},fixture)]
        self.assertEqual(len(discovery.official_gaps(rows,{})),1)
        f=dict(home={'id':7},away={'name':'Beta'},score='1 - 0',kickoff='2025-09-01T13:30Z')
        record=dict(unit=u,fixture=f)
        self.assertFalse(discovery.official_gaps(rows,{'url':[record]}))
        self.assertEqual(record['official'],[{'id':'a'}])
        f['kickoff']='2025-09-01T13:30:01Z'
        self.assertTrue(discovery.official_gaps(rows,{'url':[record]}))

    def test_directory_is_not_player_history(self):
        q=defaultdict(list)
        c=dict(day='2025-10-05',native='111',kind='calendar')
        v=dict(player='1',priority=10,periods=[['2025-07-01','2026-01-01','FIRST_TEAM']])
        discovery.national_questions({'a':[c]},{'a':[['2025-09-01','2026-01-01']]},v,'u',0,q)
        self.assertEqual(len(q),1)
        claim=q['lineup','fotmob:111'][0][-1]
        self.assertFalse({'provider_player','minutes','played'} & claim.keys())
        v['periods'][0][-1]='UNKNOWN'
        q.clear()
        discovery.national_questions({'a':[c]},{'a':[['2025-09-01','2026-01-01']]},v,'u',0,q)
        self.assertFalse(q)

    def test_cap_binding(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            body=b'<a href="/players/some-player-400/">Some Player</a>'
            token=sha256(body).hexdigest()
            (root/(token+'.response')).write_bytes(body)
            item=dict(route='caps',parent=token,player='55',url='https://www.11v11.com/players/some-player-400/')
            feed.check_caps(root,item)
            self.assertRaises(ValueError,feed.check_caps,root,dict(item,url=item['url'].replace('400','401')))
            self.assertIsNone(online.resource(item['url']+'?id=9'))

    def test_partial_side_and_unknown_minutes(self):
        listed=[('a','starters'),('b','bench')]
        rows=[('a','STARTER',90),('b','UNUSED_SUBSTITUTE',0)]
        self.assertTrue(demand.inspect_side(listed,rows))
        self.assertFalse(demand.inspect_side(listed,rows,verified_roster=True))
        view=dict(links=[['away','2025-01-01','2026-01-01']])
        data={('m','home'):[dict(role='STARTER',closed_side=True)]}
        def need(kind='lineup'):
            return coverage.needs_sheet(data,'m',('home','away'),'7',view,'2025-09-01',kind)
        self.assertEqual(need(),'lineup')
        data['m','away']=[dict(role='STARTER')]
        self.assertEqual(need(),'events')
        data['m','away'][0]['closed_side']=True
        self.assertIsNone(need())
        self.assertEqual(need('minutes'),'minutes')
        view['stages']={'m':'NOT_PLAYED'}
        self.assertIsNone(need())

    def test_report_cannot_be_a_profile(self):
        profile=dict(source='FotMobHistory',sha256='p')
        self.assertEqual(target.report_refs('m',[profile],{'other':['z']}),[])
        self.assertEqual(target.report_refs('m',[profile],{'m':['report']}),['report'])

    def test_exploration_does_not_displace_concrete_questions(self):
        candidates=[dict(cost=[1,2],route='directory',url='https://www.11v11.com/',
            key=str(i),state='OPEN',explore=i<5,
            targets={str(i):dict(minutes=40,probability=.5,primary=False)}) for i in range(6)]
        self.assertEqual([x['key'] for x in online.choose(candidates,6)],['5','0','1','2','3','4'])
        self.assertEqual(online.choose(candidates,1)[0]['key'],'5')
        self.assertGreater(online.discovered_yield(dict(calls=8,downstream=150)),
                           online.discovered_yield(dict(calls=8,downstream=0)))

    def test_reverse_scan_survives_opaque_keys(self):
        before={'u':{'a':dict(included=[['2025-09-01','N','opaque',35,'STARTER']])}}
        after={'u':{'a':dict(included=[['2025-09-02','N','z',34,'STARTER'],
                                        ['2025-09-01','N','opaque',35,'STARTER']])}}
        _,pairs=audit.scan(after)
        self.assertEqual(pairs,{('N','opaque','z'):1})
        self.assertTrue(next(audit.source_pairs(pairs,{}))['review_required'])
        self.assertEqual(len(audit.compare(before,after)['additions']),1)
        self.assertEqual(audit.compare(after,before)['missing'][('a','N','z')][2],34)

    def test_cooldown_is_local_and_downstream_credit_counts(self):
        def probe(url):
            return dict(explore=True,route='directory',marginal=['x'],target_versions={'x':'v1'},
                        url=url,status='CAPTURED')
        data=dict(attempts={'a':probe('a'),'b':probe('b')})
        self.assertEqual(online.exploration_cooldown(data),{('directory','x','v1')})
        data['attempts']['report']=dict(sha256='sha',directory='a',url='child')
        data.update(credited={'p':True},origin={'p':dict(sources=['sha'])})
        self.assertFalse(online.exploration_cooldown(data))

    def test_new_directories_do_not_starve_reports(self):
        pool=[dict(key=str(i),url='https://www.11v11.com/',cost=[1,1],state='OPEN',
                   route='directory' if i<8 else 'eleven',
                   targets={str(i):dict(minutes=200 if i<8 else 20,probability=.5,primary=False)})
              for i in range(12)]
        self.assertEqual([r['route'] for r in online.choose(pool,6)].count('eleven'),4)

    def test_calendar_validation_checks_order_and_score_without_person_assertion(self):
        stamp='2025-12-01T00:15:00+00:00'
        panel=dict(native='123',general=dict(finished=True,gender='male',leagueId=45,
                 homeTeamIsNationalTeam=True,awayTeamIsNationalTeam=True,matchTimeUTCDate=stamp,
                 homeTeam=dict(id=1,name='France'),awayTeam=dict(id=2,name='Greece')),
                 header=dict(status=dict(finished=True,utcTime=stamp),teams=[dict(id=1,score=2),dict(id=2,score=0)]))
        claim=dict(kind='calendar',native='123',ids=['1','2'],teams=['France','Greece'],
                   score='2 - 0',competition='45',kickoff='2025-11-30T23:45:00Z')
        self.assertEqual(facts.match_context(panel,[claim])['score'],'2-0')
        self.assertRaises(ValueError,facts.match_context,panel,[dict(claim,score='0-2')])
        self.assertRaises(ValueError,facts.match_context,panel,[dict(claim,ids=['2','1'])])

    def test_withdrawn_anchor_not_usable(self):
        obs=dict(role='STARTER',team='x',match='m',sha256='old',closed_side=True)
        data={'old':dict(output=dict(observations=[obs]))}
        self.assertEqual(coverage.side_index(data,{},set())['m','x'],[obs])
        self.assertFalse(coverage.side_index(data,{}, {'old'}))
