"""Regression coverage for independent history facts, clock and identity boundaries."""
import unittest
import sqlite3

from ops.cloud import historical_membership as member, historical_official_minutes as official
from ops.cloud import historical_sky_replay as sky
from ops.cloud.historical_match_report import Hold


class HistoryIntervals(unittest.TestCase):
    def test_reserve_is_not_a_different_loan(self):
        parent=dict(teamId=8634,teamName='Barcelona',teamGender='male',participantId=22,hasUncertainData=False)
        reserve=dict(parent,teamId=2200,teamName='Barça Atlètic')
        self.assertTrue(member.internal_spell(parent,reserve,8634))
        for change in (dict(onLoan=True),dict(teamName='Other B'),dict(teamGender='female'),
                       dict(participantId=23),dict(transferType='Loan')):
            self.assertFalse(member.internal_spell(parent,dict(reserve,**change),8634))

    def test_anchors_require_both_sides_and_no_competing_club(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE matches(match_id,home_id,away_id,local_date,match_state);
            CREATE TABLE player_match_minutes(match_id,player_id,club_id,minutes,participation_status);
            INSERT INTO matches VALUES(1,11,12,'2025-03-10','COMPLETED'),
              (2,12,11,'2025-03-25','COMPLETED'),(3,12,13,'2025-03-17','COMPLETED');
            INSERT INTO player_match_minutes VALUES(1,33,11,50,'STARTER');""")
        self.assertFalse(member.club_anchors(db,33,11,'2025-03-15'))
        db.execute("INSERT INTO player_match_minutes VALUES(2,33,11,20,'SUBSTITUTE_USED')")
        self.assertEqual(len(member.club_anchors(db,33,11,'2025-03-15')),2)
        db.execute("INSERT INTO player_match_minutes VALUES(3,33,12,90,'STARTER')")
        self.assertFalse(member.club_anchors(db,33,11,'2025-03-15'))

    def test_ordered_registration_is_evidence_based(self):
        match=dict(matchId='m',teams={'home':dict(dflDatalibraryClubId='DFL-CLU-00000G'),
                                      'away':dict(dflDatalibraryClubId='DFL-CLU-000001')})
        source=dict(provider_match_id='m',declared={'match':'m'})
        row=dict(home_id=9823,away_id=91)
        self.assertEqual(official.ordered_clubs(match,source,row,9823,'home')['away']['canonical'],91)
        with self.assertRaises(Hold):official.ordered_clubs(match,source,row,9823,'away')
        source['declared']['away']='DFL-CLU-000002'
        with self.assertRaises(Hold):official.ordered_clubs(match,source,row,9823,'home')

    def test_listed_only_never_writes_a_negative_record(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("CREATE TABLE players(player_id,display_name); INSERT INTO players VALUES(7,'First Last');")
        ctx=dict(match_id='m',madrid_date='2024-04-01',home_team_key='h',away_team_key='a')
        with self.assertRaisesRegex(ValueError,'LISTED_IDENTITY_NOT_RESOLVED'):
            sky.positive_only(db,ctx,{},dict(home={1:dict(name='Home Peer')},away={1:dict(name='Away Peer')}),'h',7)


class SharedScope(unittest.TestCase):
    def test_walk_only_observed_older_same_team_calendars(self):
        root='https://www.skysports.com/alpha-scores-fixtures'
        def links(*urls):
            return ''.join('<a href="'+x+'"></a>' for x in urls)
        parent=root+'/2026-03-01'
        ignored=root.replace('alpha','other')+'/2024-09-01'
        months={'2024-09','2026-05'}
        target=root+'/2026-05-01'
        self.assertEqual(sky.month_navigation(links(parent,ignored,target),root,months,set()),[target,parent])
        final=root+'/2024-09-01'
        self.assertEqual(sky.month_navigation(links(ignored,parent,final),parent,months,{'2026-03','2026-05'}),[final])
        self.assertFalse(sky.month_navigation(links(ignored,parent),parent,months,{'2026-03'}))

    def test_calendar_matches_only_current_exact_team_obligations(self):
        from ops.cloud.historical_national import calendar_witnesses,competition_agrees
        scope={'u':dict(missing=[['INDEPENDENT_TEAM_CALENDAR','home'],['MANAGEMENT_INTERVAL','away']])}
        freezes={'u':dict(unit=dict(start='2025-01-01',end_exclusive='2025-07-01'),player_ids=[123])}
        self.assertEqual(calendar_witnesses(scope,freezes,['home','other'],'2025-01-01'),[['u','home']])
        self.assertFalse(calendar_witnesses(scope,freezes,['away','other'],'2025-01-01'))
        self.assertFalse(calendar_witnesses(scope,freezes,['home','other'],'2025-07-01'))
        event=dict(competition='OFFICIAL_COMPETITION:AFCON',level='SENIOR',provider='11v11',day='2025-12-28')
        self.assertTrue(competition_agrees('OFFICIAL_COMPETITION:CAF_AFCON',event))
        self.assertFalse(competition_agrees('OFFICIAL_COMPETITION:CAF_AFCON',dict(event,day='2024-12-28')))

    def test_only_listed_names_in_active_freezes_enter_secondary_review(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE players(player_id,display_name);
          INSERT INTO players VALUES(1,'First Last'),(2,'Held Name'),(3,'Absent Name'),(4,'Else Where');
          CREATE TABLE verified_name_aliases(player_id,source_name);
          INSERT INTO verified_name_aliases VALUES(1,'Distinct Alias');""")
        ctx=dict(madrid_date='2025-03-18',home_team_key='H',away_team_key='A')
        sides=dict(home={1:dict(name='Distinct Alias'),2:dict(name='Held Name')},away={3:dict(name='Else Where')})
        scope={'u':dict(unit=dict(start='2025-01-01',end_exclusive='2025-07-01'),player_ids=['1',2,3])}
        self.assertEqual(sky.roster_opportunities(db,ctx,sides,scope,{2}),[('H',1)])
        sides['away'][4]=dict(name='First Last')
        self.assertFalse(sky.roster_opportunities(db,ctx,sides,scope,{2}))
        self.assertFalse(sky.roster_opportunities(db,dict(ctx,madrid_date='2025-07-01'),sides,scope,set()))


class SpecialClocks(unittest.TestCase):
    def fixture(self,subs=1):
        players=[]
        for i in range(11+subs+1):
            bench=i>=11
            played=60 if i<subs else 90 if not bench else 30 if i<11+subs else None
            stats=[] if bench else [dict(type='gameStarted',value='1')]
            stats.append(dict(type='minsPlayed',value=str(played)) if played else dict(type='formationPlace',value='0'))
            p=dict(id=str(i),firstName='Example',lastName=str(i),position='Substitute' if bench else 'Defender',stat=stats)
            if i<subs or 11<=i<11+subs:
                off=i-11 if bench else i
                p['substitution']=dict(playerOnId=str(off+11),playerOffId=str(off),timeMin=60,timeMinSec='59:57',
                    contestantId='h',periodId=2,type='in' if bench else 'out')
            players.append(p)
        self.team=dict(scores=dict(total_regular=1),Gender='Male',Local_section='Pros',id='h',
                       Name_official='Paris Saint-Germain',cards=[],players=players)
        self.other=dict(scores=dict(total_regular=1),id='a')
        self.row=dict(kickoff='2025-01-01T18:00:00Z',match_state='COMPLETED',result='1-1')
        self.match=dict(id='fixture',matchStatus='Played',numberOfPeriods=2,periodLength=45,
                        currentPeriod=dict(state='fullTime',baseTime=90),periods=[dict(id=1),dict(id=2)],
                        lineupStatus=dict(available=True,show=True),matchStartDateTime=self.row['kickoff'],
                        teams=dict(home=self.team,away=self.other))
        self.source=dict(provider_match_id='fixture')

    def replay(self):
        return official.paris(self.match,self.source,self.row,9847,'home')

    def test_penalty_kicks_never_enter_minutes(self):
        self.fixture()
        self.team['scores'].update(total_penalties=4,total=5)
        self.other['scores'].update(total_penalties=3,total=4)
        self.row['result']='5-4'
        self.assertEqual(sum(p['derived_minutes'] for p in self.replay()['players']),990)
        self.assertEqual(self.source['shootout']['minutes'],0)
        self.match['numberOfPeriods']=4
        with self.assertRaisesRegex(Hold,'PSG_SHOOTOUT_REVIEW'):self.replay()

    def test_red_clock_and_unrelated_cards(self):
        self.fixture()
        self.team['cards']=[dict(type='RC',timeMin=37,periodId=1,contestantId='h',playerId='1')]
        with self.assertRaisesRegex(Hold,'PSG_CLOCK_CONFLICT'):self.replay()
        self.team['players'][1]['stat'][1]['value']='37'
        self.assertEqual(self.replay()['players'][1]['derived_minutes'],37)
        self.team['cards'][0].update(playerId='missing')
        self.team['players'][1]['stat'][1]['value']='90'
        with self.assertRaisesRegex(Hold,'PSG_CARD_PLAYER'):self.replay()

    def test_complete_sixth_pair_and_unmatched_endpoint(self):
        self.fixture(6)
        self.assertEqual(len(self.replay()['events']),6)
        self.team['players'][11]['substitution']['timeMin']=61
        with self.assertRaisesRegex(Hold,'PSG_SUBS'):self.replay()
