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

    def test_single_page_report_still_dispatches_to_event_ledger(self):
        import hashlib
        from unittest.mock import patch, MagicMock
        from ops.cloud import historical_match_report as reports
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""CREATE TABLE matches(match_id,home_id,away_id);
            INSERT INTO matches VALUES('match',1,2);
            CREATE TABLE squad_observations(match_id,club_id,shirt_number,json_path,player_id);
            INSERT INTO squad_observations VALUES('match',1,'9','page1 home XI/bench',17);""")
        raw=b'fixture'
        proof=dict(report_sha256=hashlib.sha256(raw).hexdigest(),actual_provider_match_id='1',
                   directory_match_id='1',provider_match_id='1',source_identity_verified=True,
                   complete_squad=True,report_url='https://www.uefa.com/newsfiles/UCL/2025/1_FR.pdf')
        pdf=MagicMock()
        page=MagicMock()
        page.mediabox.width=610
        pdf.PdfReader.return_value.pages=[page]
        with patch.dict('sys.modules',{'pypdf':pdf}),patch.object(reports,'layout',return_value=([],[])),patch.object(
                reports,'ledger',side_effect=Hold('EXPECTED_LEDGER_HOLD')) as parse:
            with self.assertRaisesRegex(Hold,'EXPECTED_LEDGER_HOLD'):
                reports.read_side(db,'match',1,proof,raw)
            parse.assert_called_once()

    def test_only_separable_bench_rows_can_remain_outside_a_full_ledger(self):
        from ops.cloud.historical_match_report import project_panel
        panel=[dict(name='Player '+str(n),shirt=str(n),role='starters' if n<=11 else 'bench',
                    status='STARTER' if n<=11 else 'SUBSTITUTE_USED',derived_minutes=75 if n==1 else
                    90 if n<=11 else 15) for n in range(1,13)]
        observed=[(int(p['shirt']),p['role'],p['name'],int(p['shirt'])) for p in panel]
        proof={}
        self.assertEqual(project_panel(panel,observed[:-1],proof),panel[:-1])
        self.assertEqual(proof['panel_exception']['total'],990)
        self.assertEqual(proof['panel_exception']['entries'][0]['derived_minutes'],15)
        for bad in [observed[1:],observed+[observed[0]],observed[:-1]+[observed[0]],
                    observed[:-1]+[(12,'bench','Player 12',9)]]:
            with self.assertRaises(Hold):project_panel(panel,bad,{})

    def test_long_gap_requires_an_unbroken_career_interval_and_distinct_matches(self):
        from datetime import date
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE matches(match_id,home_id,away_id,local_date,match_state);
            CREATE TABLE player_match_minutes(match_id,player_id,club_id,minutes,participation_status);
            INSERT INTO matches VALUES(1,11,12,'2025-01-10','COMPLETED'),
              (2,12,11,'2025-09-25','COMPLETED'),(3,12,13,'2025-03-19','COMPLETED');
            INSERT INTO player_match_minutes VALUES(1,33,11,50,'STARTER'),(2,33,11,20,'SUBSTITUTE_USED');""")
        row=dict(teamId=11)
        def check(periods=(),start=date(2025,1,1)):
            return member.bracketed_day(db,33,11,date(2025,7,15),start,date(2025,12,31),periods,row)
        self.assertTrue(check())
        self.assertFalse(check(start=date(2025,2,1)))
        self.assertFalse(check([(date(2025,2,1),date(2025,3,1),dict(teamId=13,onLoan=True))]))
        db.execute("INSERT INTO player_match_minutes VALUES(3,33,12,90,'STARTER')")
        self.assertFalse(check())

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


class Occurrences(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
        CREATE TABLE football_teams(team_key,display_name,level,team_type);
        CREATE TABLE international_matches(match_id,madrid_date,kickoff_utc,home_team_key,away_team_key,
            duration_minutes,match_state,competition_key,score);
        INSERT INTO football_teams VALUES('a','Turkey','SENIOR','NATIONAL'),
            ('other','Turkiye','SENIOR','NATIONAL'),('b','Spain','SENIOR','NATIONAL');
        INSERT INTO international_matches VALUES('m','2025-09-07','2025-09-07T18:45:00+00:00',
            'a','b',90,'FINISHED','qual','0-6');
        """)
        self.f=dict(teams=['Türkiye','Spain'],day='2025-09-07',kickoff='2025-09-07T20:45:00+02:00',
                    score='0-6',competition='qual',duration=90,level='SENIOR',provider='UEFA')

    def test_competing_label_binds_existing_physical_fixture_only(self):
        from ops.cloud.historical_national import ordered_occurrence
        self.assertEqual(ordered_occurrence(self.db,self.f),['a','b'])
        for teams in (['Spain','Turkey'],['Turkmenistan','Spain']):
            self.assertIsNone(ordered_occurrence(self.db,dict(self.f,teams=teams)))
        self.assertIsNone(ordered_occurrence(self.db,dict(self.f,level='U21')))
        self.assertEqual(self.db.execute('SELECT count(*) FROM football_teams').fetchone()[0],3)

    def test_context_cannot_override_mismatch_or_duplicates(self):
        from ops.cloud.historical_national import ordered_occurrence
        for update in [dict(score='0-5'),dict(kickoff='2025-09-07T20:45:00+00:00'),dict(duration=120)]:
            with self.assertRaises(ValueError):ordered_occurrence(self.db,dict(self.f,**update))
        self.db.execute('INSERT INTO international_matches SELECT * FROM international_matches')
        with self.assertRaisesRegex(ValueError,'MULTIPLE_SAME_TEAM'):ordered_occurrence(self.db,self.f)

    def test_unit_witness_requires_same_freeze_team_and_accepted_selection(self):
        from ops.cloud.historical_national import unit_team_witness
        self.db.executescript("""
            CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status);
            CREATE TABLE international_fact_evidence(match_id,player_id,evidence_id,accepted);
            INSERT INTO international_appearances VALUES('m',7,'a','UNUSED_SUBSTITUTE');
            INSERT INTO international_fact_evidence VALUES('m',7,'proof',1);
        """)
        unit=dict(start='2025-07-01',end_exclusive='2026-01-01')
        def check(player=7,day='2025-12-29',team='a'):
            return unit_team_witness(self.db,{'k':dict(unit=unit,player_ids=[player])},[team,'x'],day)
        self.assertEqual(check()[0]['evidence'],'proof')
        self.assertFalse(check(8))
        self.assertFalse(check(day='2026-01-01'))
        self.assertFalse(check(team='b'))
        self.db.execute("UPDATE international_fact_evidence SET accepted=0")
        self.assertFalse(check())
        self.db.execute("UPDATE international_fact_evidence SET accepted=1")
        self.db.execute("UPDATE international_appearances SET participation_status='NOT_IN_MATCHDAY_SQUAD'")
        self.assertFalse(check())

    def test_cold_directory_does_not_starve_profiles(self):
        from ops.cloud.historical_controller import profile_window
        due={'a':[],'b':[]}
        self.assertEqual(profile_window({},due,[],set(),{}),due)
        self.assertEqual(profile_window({'b':[]},due,[],set(),{}),{'b':[]})
        self.assertFalse(profile_window({},due,['report'],set(),{}))
        self.assertFalse(profile_window({},due,[],set(),{'www.fotmob.com':1}))
        self.assertFalse(profile_window({},due,[],{'profiles'},{}))


class SharedScope(unittest.TestCase):
    def test_match_corroboration_requires_independent_positive_co_selection(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE players(player_id,display_name);
        CREATE TABLE international_matches(match_id,madrid_date,match_state);
        CREATE TABLE international_appearances(match_id,player_id,represented_team_key,minutes,participation_status);
        CREATE TABLE international_fact_evidence(match_id,player_id,evidence_id,accepted);
        CREATE TABLE persistent_source_evidence(evidence_id,body_sha256);
        INSERT INTO players VALUES(1,'Own Name'),(2,'Peer One'),(3,'Peer Two');
        INSERT INTO international_matches VALUES('old','2025-02-02','COMPLETED');
        INSERT INTO international_appearances SELECT 'old',player_id,'a',55,'STARTER' FROM players;
        INSERT INTO international_fact_evidence SELECT 'old',player_id,1,1 FROM players;
        """)
        db.execute("INSERT INTO persistent_source_evidence VALUES(1,?)",('b'*64,))
        roster={i:dict(name='Friend '+str(i)) for i in range(11)}
        roster[0]['name']='Peer One'
        roster[1]['name']='Peer Two'
        other={i:dict(name='Opponent '+str(i)) for i in range(11)}
        def witness(token='a'*64):
            return sky.shared_squad(db,'a','new',1,'2025-03-03',token,roster,other)
        self.assertEqual(witness()['match'],'old')
        self.assertIsNone(witness('b'*64))
        roster[3]['name']='O Name'
        self.assertIsNone(witness())
        roster[3]['name']='Another Person'
        db.execute("UPDATE international_fact_evidence SET accepted=0 WHERE player_id=3")
        self.assertIsNone(witness())

    def test_listed_witness_requires_joint_independent_positive_selection(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE players(player_id,display_name);
        CREATE TABLE international_matches(match_id,madrid_date,match_state);
        CREATE TABLE international_appearances(match_id,player_id,represented_team_key,minutes,participation_status);
        CREATE TABLE international_fact_evidence(match_id,player_id,evidence_id,accepted);
        CREATE TABLE persistent_source_evidence(evidence_id,body_sha256);
        INSERT INTO players VALUES(1,'Player One'),(2,'Player Two'),(3,'Player Three');
        INSERT INTO international_matches VALUES('old','2025-03-10','COMPLETED');
        INSERT INTO international_appearances SELECT 'old',player_id,'a',55,'STARTER' FROM players;
        INSERT INTO international_fact_evidence SELECT 'old',player_id,1,1 FROM players;
        """)
        db.execute("INSERT INTO persistent_source_evidence VALUES(1,?)",('b'*64,))
        home={i:dict(name='Home '+str(i)) for i in range(11)}
        away={i:dict(name='Away '+str(i)) for i in range(11)}
        for n,label in db.execute('SELECT * FROM players'):home[n]['name']=label
        def witness(day='2025-03-13',token='a'*64):
            return sky.joint_witness(db,'a','new',1,day,token,home,away)
        self.assertEqual(witness()['match'],'old')
        self.assertFalse(witness('2025-03-10'))
        self.assertFalse(witness('2026-03-11'))
        self.assertFalse(witness(token='b'*64))
        away[0]['name']='Player Two'
        self.assertFalse(witness())
        away[0]['name']='Someone Else'
        db.execute("UPDATE international_fact_evidence SET accepted=0 WHERE player_id=3")
        self.assertFalse(witness())
        db.execute("UPDATE international_fact_evidence SET accepted=1")
        db.execute("INSERT INTO players VALUES(4,'Player Two')")
        self.assertFalse(witness())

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

    def test_unmatched_clock_never_becomes_an_unused_player(self):
        self.fixture()
        self.team['players'][11]['stat'][0]['value']='1'
        with self.assertRaisesRegex(Hold,'PSG_CLOCK_CONFLICT'):self.replay()
        panel=official.paris(self.match,self.source,self.row,9847,'home',separate_unused=True)
        self.assertEqual(self.source['panel_exception']['expected'],30)
        self.assertEqual(panel['players'][11]['status'],'SUBSTITUTE_USED')
        self.assertEqual(panel['players'][12]['status'],'UNUSED_SUBSTITUTE')

    def test_only_expired_overlap_outside_both_anchors(self):
        from unittest.mock import patch
        from datetime import date
        d=date.fromisoformat
        row=dict(teamId=1)
        args=(None,5,1,d('2025-02-10'),d('2023-07-01'),d('2026-01-01'))
        with patch.object(member,'club_anchors',return_value=[('2025-02-02',1,'m1'),('2025-02-20',1,'m2')]):
            for end,ok in [('2025-02-01',True),('2025-02-02',False),('2025-02-11',False)]:
                span=[(d('2023-04-01'),d(end),dict(teamId=2))]
                self.assertEqual(member.bracketed_day(*args,span,row),ok)
        with patch.object(member,'club_anchors',return_value=[]):
            self.assertFalse(member.bracketed_day(*args,[],row))

    def test_extra_used_is_a_separate_obligation_and_needs_its_own_event(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE squad_observations(match_id,club_id,player_id,role,source_name,shirt_number,artifact_id);
            CREATE TABLE raw_artifacts(artifact_id,sha256);
            INSERT INTO raw_artifacts VALUES(1,'abc');
            INSERT INTO squad_observations VALUES('m',1,23,'starters','First Player',6,1);
        """)
        src=dict(provider='BUNDESLIGA',sha256='abc',ordered_clubs=['a','b'])
        sheet=dict(players=[dict(name='First Player',role='starters',shirt=6,derived_minutes=83),
                            dict(name='Second Player',role='bench',status='SUBSTITUTE_USED',shirt=4,
                                 derived_minutes=7,provider_key=77)],events=[])
        with self.assertRaisesRegex(Hold,'DFL_EXTRA_IDENTITY'):official.bind_roster(db,'m',1,src,sheet)
        sheet['events'].append(dict(type='sub',provider_key=77))
        from copy import deepcopy
        wider=deepcopy(sheet)
        wider['players'].append(dict(name='Third Player',role='bench',status='UNUSED_SUBSTITUTE',
                                     shirt=9,derived_minutes=0,provider_key=78))
        expanded=dict(src)
        official.bind_roster(db,'m',1,expanded,wider)
        self.assertEqual([p['provider_key'] for p in expanded['unlinked_unused_panel']],[78])
        self.assertEqual([p['provider_key'] for p in expanded['panel_exception']['entries']],[77])
        official.bind_roster(db,'m',1,src,sheet)
        self.assertEqual(src['panel_exception']['total'],90)
        self.assertEqual(src['panel_exception']['entry']['derived_minutes'],7)
        self.assertEqual([p['player_id'] for p in sheet['players']],[23])

    def test_duplicate_labels_need_distinct_native_ids_and_events(self):
        from copy import deepcopy
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE squad_observations(match_id,club_id,player_id,role,source_name,shirt_number,artifact_id);
            CREATE TABLE raw_artifacts(artifact_id,sha256);
            CREATE TABLE canonical_fixture_sources(domain,provider,match_id,provider_match_id);
            INSERT INTO raw_artifacts VALUES(1,'abc');
            INSERT INTO canonical_fixture_sources VALUES('CLUB','BUNDESLIGA','m','n');
            INSERT INTO squad_observations VALUES('m',1,23,'starters','First Player',6,1),
                ('m',1,25,'bench','Other Player',6,1);
        """)
        src=dict(provider='BUNDESLIGA',via='REGISTERED_EVENT',provider_match_id='n',ordered_clubs=['a','b'])
        data=dict(players=[dict(name='First Player',role='starters',shirt=6,derived_minutes=83,provider_key='a'),
                           dict(name='Other Player',role='bench',shirt=6,derived_minutes=0,provider_key='b'),
                           dict(name='Second Player',role='bench',status='SUBSTITUTE_USED',shirt=4,
                                derived_minutes=7,provider_key='c')],events=[dict(type='sub',provider_key='c')])
        selected=deepcopy(data)
        official.bind_roster(db,'m',1,src,selected)
        self.assertEqual(src['panel_exception']['duplicate_shirts'],{'6':['a','b']})
        self.assertEqual([p['player_id'] for p in selected['players']],[23,25])
        data['players'][1]['provider_key']='a'
        with self.assertRaisesRegex(Hold,'DFL_DUPLICATE_SHIRT'):official.bind_roster(db,'m',1,src,data)

    def test_cross_report_scope_is_bound_to_exact_existing_side_and_capture(self):
        from ops.cloud.historical_match_report import verified_replay
        token='e'*64
        proof=dict(binding='CANONICAL_CAPTURE',match='fixture',club=11,side='away',total=990,
                   sha256=token,members=['1','2'])
        source=dict(provider='Sky',via='MATCH',complete_events=True,sha256=token,side_replay=proof)
        def accepts(**overrides):
            return verified_replay(dict(source,**overrides),'fixture',11,{1,2})
        self.assertTrue(accepts())
        self.assertTrue(accepts(via='OPPONENT',side_replay=dict(proof,binding='ORDERED_FIXTURE')))
        for change in [dict(match='wrong'),dict(club=12),dict(members=['1']),dict(sha256='c'*64),
                       dict(total=900),dict(binding='DISCOVERED')]:
            self.assertFalse(accepts(side_replay=dict(proof,**change)))
        self.assertFalse(accepts(complete_events=False))
        self.assertFalse(accepts(side_replay=None))

    def test_panel_alias_requires_unique_owner_role_and_number(self):
        from ops.cloud.historical_routes import aliases_for_panel
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE players(player_id,display_name);
            CREATE TABLE squad_observations(match_id,club_id,player_id,source_name);
            CREATE TABLE player_match_minutes(match_id,club_id,player_id,minutes,participation_status);
            INSERT INTO players VALUES(7,'First Name'),(8,'Other Name');
            INSERT INTO squad_observations VALUES('old',1,7,'Earlier Name');
            INSERT INTO player_match_minutes VALUES('old',1,7,55,'STARTER');
        """)
        panel=[dict(role='bench',name='Earlier Name',shirt=11)]
        def check(label='First Name',role='bench',shirt=11):
            return aliases_for_panel(db,1,'now',panel,[(7,role,label,shirt)])
        self.assertEqual(check()[0][0]['player_id'],7)
        for change in (dict(role='starters'),dict(shirt=12),dict(label='Other Name')):
            with self.assertRaises(Hold):check(**change)
        db.execute("INSERT INTO players VALUES(9,'Earlier Name')")
        with self.assertRaisesRegex(Hold,'PANEL_ALIAS_UNPROVEN'):check()

    def test_complete_sixth_pair_and_unmatched_endpoint(self):
        self.fixture(6)
        self.assertEqual(len(self.replay()['events']),6)
        self.team['players'][11]['substitution']['timeMin']=61
        with self.assertRaisesRegex(Hold,'PSG_SUBS'):self.replay()
