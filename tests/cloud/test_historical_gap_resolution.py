"""Adversarial fixture, clock and workload cases, independent of live captures."""
import sqlite3
import unittest
from types import SimpleNamespace

from ops.cloud.historical_workload import adjudicate,collect,discovery,facts,online,plan,view


class GapResolution(unittest.TestCase):
    day='2025-09-11'

    def mirrored(self,delta=30,score='1-3',minutes=65):
        common=dict(competition='INTERNATIONAL_FRIENDLY',duration=90,day=self.day)
        a=self.day+'T17:00:00Z'
        b=self.day+f'T17:{delta:02}:00Z'
        info={('N','a'):dict(common,time=a,kickoff=a,sides=['north','south'],team_keys=['N','S'],score='3-1'),
              ('N','b'):dict(common,time=b,kickoff=b,sides=['south','north'],team_keys=['S','N'],score=score)}
        rows=[[self.day,'N',mid,n,'STARTER'] for mid,n in [('b',minutes),('a',60)]]
        return view.separate_overlaps(rows,set(),info,{})

    def test_reversed_clock_window_and_score_direction(self):
        kept,audit=self.mirrored()
        self.assertEqual([r[3] for r in kept],[60])
        self.assertEqual(audit[0]['reason'],'REVERSED_ORDER')
        self.assertEqual(len(self.mirrored(delta=31)[0]),2)
        self.assertEqual(len(self.mirrored(score='3-1')[0]),2)
        kept,audit=self.mirrored(minutes=66)
        self.assertEqual([r[3:] for r in kept],[[None,'STARTER']])
        self.assertCountEqual([a['other'][3] for a in audit],[60,66])

    def test_unretained_clocks_are_queued(self):
        _,reviews=self.mirrored(delta=0,score='3-1',minutes=72)
        person=dict(player='p',priority=1,periods=[['2025-07-01','2026-01-01','FIRST_TEAM']],
                    included=[],unattributed=[],possible=[],observed=True,links=[],missing_minutes=[],
                    status='MANAGED',overlaps=reviews)
        jobs=plan.schedule({'u':{'p':person}})
        self.assertEqual({k for _,_,(op,k),_ in jobs if op=='minutes'},{'a','b'})

    def test_mirror_does_not_create_another_credit(self):
        saved,audit=self.mirrored()
        key=SimpleNamespace(key=lambda p,t,m:m)
        ledger={'paid_before':['b']}
        online.mirror_exclusions(ledger,{'u':{'p':dict(overlaps=audit)}},key)
        self.assertEqual(ledger['paid_before'],['a','b'])
        self.assertEqual(saved[0][2],'a')

    def test_dismissal_and_single_caution_are_different(self):
        ids={'p':[('A Player','Starting lineup')]}
        self.assertEqual(facts.exits(ids,['A Player 94 Y'],90),{})
        self.assertIsNone(facts.exits(ids,['A Player 94 R'],90))
        self.assertIsNone(facts.exits(ids,['A Player 32 Y','A Player 94 Y'],90))
        self.assertEqual(facts.exits(ids,['A Player 30 Y','A Player 54 Y'],90),{'p':54})
        self.assertIsNone(facts.exits(ids,None,90))

    def test_missing_cards_need_an_independent_clock(self):
        lineup=[[str(i),[[f'Name {i}',str(i)]]] for i in range(11)]
        entries={'Starting lineup':lineup,'On the bench':[['B',[['New Man','b']]]]}
        data={'duration':90,'timelines':{'A':{'Substitutions':['New Man for Name 1 59']}}}
        _,players=facts.sheet_side(data,'A',entries)
        self.assertEqual(players['b'][:2],('SUBSTITUTE_USED',None))
        self.assertEqual(data['conditional']['A']['b'],31)
        row=[self.day,'N','g',None,'SUBSTITUTE_USED']
        proof=dict(source='11v11',minutes=None,conditional=31,sha256='a',role=row[-1],
                   match='g',events=[],outcome='EXISTING')
        def decide(extra):
            return adjudicate.reconcile([row],{},1,{'g':{'1':[proof,*extra]}},[],{})[0][0][3]
        self.assertIsNone(decide([]))
        self.assertEqual(decide([dict(proof,source='FotMob',sha256='b',minutes=30)]),30)
        self.assertIsNone(decide([dict(proof,source='FotMob',sha256='b',minutes=24)]))

    def test_goal_corroboration_and_contradiction(self):
        def record(provider,goal,end):
            return dict(provider=provider,status='STARTER',minutes=end,token=provider,
                        events=[['goal',{'base':goal}],['sub-off',{'base':end}]])
        bad=record('DERIVED_CLOCK',69,55)
        good=record('Sky',69,73)
        self.assertEqual(adjudicate.goal_clock([bad,good]),good)
        self.assertIsNone(adjudicate.goal_clock([bad,record('Sky',52,73)]))
        self.assertIsNone(adjudicate.goal_clock([bad,good,dict(good,minutes=55)]))
        self.assertIsNone(adjudicate.goal_clock([bad,dict(good,status='SUBSTITUTE_USED')]))

    def test_copy_of_an_inferred_clock_is_not_an_extra_vote(self):
        old=dict(status='STARTER',minutes=90,provider='SKY_DERIVED')
        copy=dict(old,provider='Sky',events=[])
        stat=dict(status='STARTER',minutes=69,provider='FotMob',
                  events=dict(swap={'minute':69},stat=69,role='STARTER'))
        self.assertEqual(adjudicate.event_clock([1],[old,copy,copy,stat]),stat)
        copy['events']=[['sub-off',{'base':90}]]
        self.assertIsNone(adjudicate.event_clock([1],[old,copy,stat]))

    def test_historical_probe_limit_never_blocks_direct_evidence(self):
        def offer(k,old):
            return dict(url='https://www.fotmob.com/'+k,key=k,route='team' if old else 'report',
                        explore=old,older=[k] if old else [],state='OPEN',cost=[2,8],
                        targets={k:dict(minutes=70,primary=True,probability=.12)})
        chosen=online.choose([offer('1',True),offer('2',True),offer('3',False)],12)
        self.assertEqual(sum(bool(x['older']) for x in chosen),2)
        self.assertIn('3',[x['key'] for x in chosen])

    def test_scoped_tenure_requires_independent_dated_record(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
            CREATE TABLE matches(match_id,local_date,match_state,home_id,away_id);
            CREATE TABLE player_match_minutes(player_id,match_id,club_id,minutes,participation_status);
            CREATE TABLE international_appearances(player_id,match_id,minutes);
            CREATE TABLE international_matches(match_id,madrid_date);
            INSERT INTO matches VALUES('g','2025-09-11','COMPLETED',9823,123);
            INSERT INTO player_match_minutes VALUES(7,'g',9823,24,'SUBSTITUTE_USED');
        """)
        url='https://www.fotmob.com/players/99'
        claim=dict(player='7',native='99',label='Test Name',day=self.day,club=9823,
                   match='g',token='lineup',locator='sub')
        spell=dict(teamId=9823,startDate='2025-07-01',endDate='2026-01-01',
                   participantId=99,teamGender='male',hasUncertainData=False)
        data=dict(id=99,gender='male',name='Test Name',isCoach=False,
                  careerHistory={'careerItems':{'senior':{'teamEntries':[spell]}}})
        fields=SimpleNamespace(paths={'profile':1},read=lambda *args:data)
        inp=dict(inventory={'profiles':{url:['2026-03-01',{},'7','profile']}},
                 captures={url:'profile'},_club_identity={('7','g'):claim})
        def evaluate():
            return collect.refresh_days(db,dict(inp,spells=[]),fields)
        self.assertEqual(evaluate()[0][0][2:4],['2025-09-11','2025-09-12'])
        spell['startDate']='2025-09-22'
        self.assertEqual(evaluate(),[])
        spell['startDate']='2025-07-01'
        # A closed internal overlap still requires this very game's anchor.
        spell.update(team='Bayern München',active=False)
        reserve=dict(spell,teamId=777,team='Bayern München II')
        rows=data['careerHistory']['careerItems']['senior']['teamEntries']
        rows.append(reserve)
        self.assertEqual(evaluate()[0][0][2:4],['2025-09-11','2025-09-12'])
        claim['match']='different'
        self.assertEqual(evaluate(),[])
        claim['match']='g'
        reserve['team']='Unrelated United'
        self.assertEqual(evaluate(),[])
        reserve.update(team='Bayern München II',isLoan=True)
        self.assertEqual(evaluate(),[])
        rows.pop()
        data['name']='Other Name'
        self.assertEqual(evaluate(),[])
        self.assertEqual(db.execute('select count(*) from verified_identity_links').fetchone()[0],0)

    def test_identity_route_consumes_report_and_rejects_wrong_competition(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
            CREATE TABLE players(player_id,display_name);
            CREATE TABLE matches(match_id,local_date,match_state,home_id,away_id,kickoff,competition_id,result);
            CREATE TABLE player_match_minutes(player_id,match_id,club_id,minutes,participation_status);
            INSERT INTO players VALUES(7,'One Name');
            INSERT INTO matches VALUES('g','2025-09-11','COMPLETED',9823,123,'2025-09-11T18:00:00Z',12,'3-0');
            INSERT INTO player_match_minutes VALUES(7,'g',9823,24,'SUBSTITUTE_USED');
        """)
        stamp='2025-09-11T18:00:00Z'
        url='https://www.fotmob.com/match/444'
        home,away=dict(id=9823),dict(id=123)
        fixture=dict(home=home,away=away,kickoff=stamp,competition_key='12',score='3-0',provider_match_id=444)
        player=dict(club=9823,name='One Name',native='99',state='EXACT_STAT',role='SUBSTITUTE_USED',
                    minutes=25,path='bench[0]')
        doc=dict(general=dict(finished=True,matchId=444,matchTimeUTCDate=stamp,gender='male',
                              homeTeam=home,awayTeam=away,leagueId=12),
                 header=dict(status=dict(finished=True,utcTime=stamp),
                             teams=[dict(home,score=3),dict(away,score=0)]),players=[player])
        data=dict(captures={},calendar_index={'leads':{url:[dict(unit='9823:2025/26-H1',fixture=fixture)]}})
        fields=SimpleNamespace(paths={'verified':1},panel=lambda *args:doc)
        def route():
            return discovery.club_identity_routes(db,data,fields)['7','g']
        self.assertEqual(route()['url'],url)
        self.assertNotIn('native',route())
        data['captures'][url]='verified'
        self.assertEqual(route()['native'],'99')
        db.executescript('''
            CREATE TABLE verified_name_aliases(player_id,source_name);
            INSERT INTO verified_name_aliases VALUES(7,'Short Name');
        ''')
        player['name']='Short Name'
        self.assertEqual(route()['native'],'99')
        db.execute("INSERT INTO verified_name_aliases VALUES(8,'Short Name')")
        self.assertNotIn('native',route())
        player['name']='Shorter Name'
        self.assertNotIn('native',route())
        player['name']='One Name'
        doc['general']['leagueId']=13
        self.assertNotIn('native',route())
        doc['general']['leagueId']=12
        doc['players'].append(dict(player,native='100'))
        self.assertNotIn('native',route())
        doc['players'].pop()
        db.execute("INSERT INTO verified_identity_links VALUES('FotMob','99',8)")
        self.assertNotIn('native',route())

    def test_existing_fixture_needs_an_explicit_unique_profile_appearance(self):
        fixture=dict(home=dict(id=123),away=dict(id=9823),competition_key=4,provider_match_id=900)
        event=dict(score='2-1',kickoff='2025-10-01T19:00:00Z')
        row=dict(id=900,isHomeTeam=False,teamId=9823,opponentTeamId=123,leagueId=4,
                 homeScore=2,awayScore=1,matchDate={'utcTime':'2025-10-01T18:30:00Z'},
                 playedInMatch=True,onBench=False,minutesPlayed=46,lineupPositionId=34)
        def locate(rows,role='STARTER'):
            return discovery.corroborated_game(rows,fixture,event,9823,41,role)
        self.assertEqual(locate([dict(row,id=999),row]),'initialMatchesPage.matches[1]')
        self.assertEqual(locate([dict(row,subbedIn=True)],'SUBSTITUTE_USED'),'initialMatchesPage.matches[0]')
        for bad in [dict(id=888),dict(teamId=123),dict(opponentTeamId=124),dict(isHomeTeam=True),
                    dict(leagueId=7),dict(homeScore=0),dict(minutesPlayed=47),dict(onBench=True),
                    dict(playedInMatch=False),dict(lineupPositionId=None),dict(subbedIn=True),
                    dict(matchDate={'utcTime':'2025-10-01T18:29:59Z'})]:
            with self.subTest(bad=bad):
                self.assertIsNone(locate([dict(row,**bad)]))
        self.assertIsNone(locate([row,row]))
        self.assertIsNone(locate([row],'SUBSTITUTE_USED'))
        self.assertIsNone(locate([row],'UNUSED_SUBSTITUTE'))
