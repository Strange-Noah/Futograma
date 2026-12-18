import unittest
from ops.cloud import historical_national as nt
from ops.cloud import historical_coverage as cv
from ops.cloud import historical_uefa_sheet as sheet


class TestGradedV3(unittest.TestCase):
    def test_opportunity_only(self):
        self.assertEqual(nt.opportunity_gaps(['2025-03-20'],[('2025-03-20','2025-03-21')]),[])

    def test_whole_season_not_bracketed(self):
        raw=b"<h1>Example national football team 'A' international record: 2025</h1><table><tr><td>22 Dec 2024</td><td>Example v B</td><td>W</td><td>1-0</td></tr><tr><td>13 Mar 2025</td><td>B v Example</td><td>D</td><td>0-0</td></tr></table>"
        self.assertEqual(len(nt.annual(raw,'Example',2025)),2)
        self.assertEqual(len(nt.season_rows(raw,'Example',2025,'2025-01-01','2025-07-01')),1)

    def test_management(self):
        self.assertEqual(nt.load_class('U19','UNKNOWN',None),'SUPPLEMENTARY_OBSERVATION')
        self.assertEqual(nt.load_class('SENIOR','FIRST_TEAM',None),'MATERIAL_FACT_MISSING')
        self.assertEqual(nt.load_class('SENIOR','EXCLUDED',90),'NOT_APPLICABLE')

    def test_issue_levels(self):
        self.assertEqual(nt.severity('NO_REPORT_BINDING:'),'SOURCE_GAP')
        self.assertEqual(nt.severity('TEAM_IDENTITY_CONFLICT'),'IDENTITY')
        self.assertEqual(nt.severity('PHYSICAL_MATCH_CONFLICT'),'CONFLICT')

    def test_events(self):
        squad={i:dict(role='starters' if i<11 else 'bench') for i in range(14)}
        result=sheet.timeline(squad,[{'in':11,'out':0,'minute':46},{'in':12,'out':2,'minute':90}],90,
                              [{'player':1,'minute':70},{'player':13,'minute':80}])
        self.assertEqual(sum(r['minutes'] for r in result.values()),970)
        self.assertEqual(result[11]['minutes'],44)
        self.assertEqual(result[12]['status'],'SUBSTITUTE_USED')
        self.assertEqual(nt.participation('SUBSTITUTE_USED',0,True,entered=True),'SUBSTITUTE_USED')
        self.assertEqual(sheet.clock("46'"),46)
        self.assertEqual(sheet.clock('HT'),45)

    def test_adult_partial(self):
        self.assertEqual(nt.classify('SENIOR',True,False,3,False,False),'VERIFIED_FACTS_PARTIAL_COVERAGE')
        self.assertEqual(nt.classify('SENIOR',False,False,0,False,False),'UNINVESTIGATED')
        self.assertEqual(nt.classify('SENIOR',True,False,0,True,False),'MATERIAL_FACT_MISSING')

    def test_closed_audit(self):
        from squad_pipeline.international_store import digest
        findings=[dict(domain='CLUB',player='1',canonical='a',team='c',state='STARTER')]
        audit=dict(stages=['R1','R2','R5','R3_R4','R6'],resolutions=[],final_gaps=[],opportunities=findings,
                   final_opportunities=findings,metrics=dict(opportunities=1,conflicts=0,unperformed_paths=0,
                   source_work_required=0,accepted_challenges=0,pending=0,human_pending=0,final_gap_count=0,r4_triggers=0,resolved=0))
        audit['execution']=cv.execution(audit,['1'],['a'],['1'],['a'],1,'f','d')
        cv.stable_receipt(audit,'d','f')
        with self.assertRaises(ValueError):cv.stable_receipt(dict(audit,final_opportunities=[]),'d','f')
        with self.assertRaises(ValueError):cv.stable_receipt(dict(audit,execution={}), 'd','f')
        audit['metrics'].update(resolved=1,r4_triggers=1)
        audit['resolutions']=[dict(state='RESOLVED')]
        audit['execution']=cv.execution(audit,['1'],['a'],['1'],['a'],1,'f','d')
        cv.stable_receipt(audit,'d','f')

    def test_audit_restart(self):
        self.assertEqual(cv.next_review('a','b',{'a'},1),'RECOMPILE')
        self.assertEqual(cv.next_review('a','b',{'a','b'},1),'REPEATED')
        self.assertEqual(cv.next_review('a','b',{'a'},3),'CHECKPOINT')

    def test_population(self):
        self.assertRaises(ValueError,cv.execution,{},['1'],['a'],[],['a'],1,'f','d')

    def test_route(self):
        self.assertTrue(nt.calendar_work('Example','SENIOR','2024-07-01','2025-01-01'))
        self.assertFalse(nt.calendar_work('Example','U18','2024-07-01','2025-01-01'))

    def test_static_reference(self):
        from ops.cloud import historical_static as hs
        self.assertEqual(hs.snapshot_evidence({'sqlite_sha256':'a','review_sha256':'b','national_coverage':{}},'a')['review_sha256'],'b')
        self.assertRaises(ValueError,hs.snapshot_evidence,{'sqlite_sha256':'a'},'c')

    def test_space(self):
        from ops.cloud import historical_layers as hl
        self.assertRaises(ValueError,hl.reserve,10,5)
        self.assertIsNone(hl.reserve(10,10**9))

    def test_red_and_period_clock(self):
        squad={'9':dict(name='One Two')}
        page=dict(text=[(220,649,'9 One Two'),(270,649,'YR'),(282,649,"81'")])
        self.assertEqual(sheet.dismissals([page],True,squad,90)[0]['minute'],81)
        self.assertFalse(sheet.dismissals([page],False,squad,90))
        self.assertEqual(sheet.clock("90+4'"),90)
        self.assertRaises(ValueError,sheet.clock,"4'21''")

    def test_no_partial_exclusion(self):
        self.assertEqual(nt.uncovered('2025-01-01','2025-07-01',[('2025-01-01','2025-02-01')]),
                         [['2025-02-01','2025-07-01']])

    def test_same_date_only_with_zone(self):
        event=['2025-06-10','Home','Visitors','1-0']
        row=['2025-06-11','Home','Visitors','1-0','2025-06-11T00:45:00Z']
        self.assertTrue(nt.local_pair(event,row,'America/Sao_Paulo'))
        self.assertFalse(nt.local_pair(event,row,None))
        self.assertFalse(nt.local_pair(event,[*row[:3],'0-0',row[4]],'America/Sao_Paulo'))

    def test_bench_explicit(self):
        self.assertEqual(nt.ledger_time('A',False,[('X','Y',90)],True),('UNUSED_SUBSTITUTE',0))
        self.assertRaises(ValueError,nt.ledger_time,'A',False,[],False)
        self.assertEqual(nt.ledger_time('A',False,[('A','B',74)],True),('SUBSTITUTE_USED',16))

    def test_adjacent_seasons(self):
        early=[['2024-09-01','H','V','1-0']]
        late=[['2025-03-02','V','H','1-0']]
        self.assertEqual(nt.combine_pages([early,early,late]),early+late)
        self.assertRaises(ValueError,nt.combine_pages,[early,[['2024-09-01','H','V','0-1']]])

    def test_uninvestigated_no_record(self):
        self.assertEqual(nt.classify('SENIOR',False,False,0,False,False),'UNINVESTIGATED')
        self.assertEqual(nt.classify('SENIOR',True,False,0,False,True),'UNRESOLVED_CONFLICT')
        self.assertEqual(nt.classify('U19',True,False,0,False,False),'NO_RECORD_FOUND')

    def test_club_bound_ledger(self):
        roster={str(i):dict(player_id=i,role='starters' if i<=11 else 'bench',source_name='Player '+str(i)) for i in range(1,13)}
        players={k:dict(name=r['source_name'],role=r['role'],status='STARTER' if k!='12' else 'SUBSTITUTE_USED',
                 minutes=90 if k not in ('1','12') else 50 if k=='1' else 40) for k,r in roster.items()}
        self.assertEqual(len(sheet.club_side(players,roster)),12)
        players['12']['name']='Another'
        self.assertRaises(ValueError,sheet.club_side,players,roster)

    def test_conflict_incomplete_club(self):
        self.assertRaises(ValueError,sheet.club_side,{},{})

    def test_earned_priority(self):
        from ops.cloud.historical_allocation import detail_priority
        self.assertLess(detail_priority(9,'ACQUIRE_SOURCE',12),detail_priority(9,'DISCOVER_SOURCE',12))

    def test_corroborated_short_name(self):
        people=[(1,'First Middle Last'),(2,'Another Test')]
        self.assertEqual(nt.short_name('First Last',people,{1}),1)
        self.assertIsNone(nt.short_name('First Last',people,set()))
        self.assertIsNone(nt.short_name('First Last',people+[(3,'First Other Last')],{1,3}))

    def test_season_links(self):
        html=b'<table><tr><td>25 Mar 2025</td><td><a href="/matches/alpha-v-beta-25-march-2025-321/">Alpha v Beta</a></td><td>D</td><td>0-0</td></tr></table>'
        self.assertEqual(len(nt.match_links(html,'Alpha','2025-01-01','2025-07-01')),1)
        self.assertFalse(nt.match_links(html.replace(b'/matches/',b'https://other.org/matches/'),'Alpha','2025-01-01','2025-07-01'))

    def test_stoppage_entry_requires_replayable_clock(self):
        roster={i:dict(role='starters' if i<12 else 'bench') for i in range(1,14)}
        side=sheet.timeline(roster,[{'in':12,'out':5,'minute':90}],90)
        self.assertEqual(side[12]['entry_clock'],[90,90])
        proof=dict(provider='UEFA',entry_clock=side[12]['entry_clock'],sha256='c'*64)
        self.assertTrue(nt.zero_entry('SUBSTITUTE_USED',0,proof))
        self.assertFalse(nt.zero_entry('UNUSED_SUBSTITUTE',0,proof))
        self.assertFalse(nt.zero_entry('SUBSTITUTE_USED',0,dict(proof,entry_clock=[89,90])))
        self.assertFalse(nt.zero_entry('SUBSTITUTE_USED',0,{}))
        self.assertNotIn('entry_clock',side[13])

    def test_one_season_resource_multiple_windows(self):
        scopes=[dict(label='Alpha',year=2025,start=lo,end_exclusive=hi)
                for lo,hi in [('2024-07-01','2025-01-01'),('2025-01-01','2025-07-01')]]
        sources={}
        items=nt.discover({'seasons':scopes+scopes},sources)
        self.assertEqual(len(sources['discovery']),1)
        self.assertEqual(len(next(iter(items.values()))['windows']),2)

    def test_only_content_named_responses_share_storage(self):
        from ops.cloud.historical_layers import shareable
        key='f'*64
        self.assertTrue(shareable('.cloud/history/'+key+'.response',key))
        for name in ('db.sqlite','index.json','raw.response','a'*64+'.response'):
            self.assertFalse(shareable('.cloud/'+name,key))

    def test_archive_reuse_only_for_historical_transport(self):
        from ops.cloud.historical_layers import transport_objects
        digest='b'*64
        base='.cloud/history/delivery-100003-review-3/'
        names=[base+'a'*64+'/directory.tar.gz',base+'full-reports.tar.gz',
               base+'x/directory.tar.gz',base+'senior-directory.json',
               'other/delivery-1/'+'a'*64+'/directory.tar.gz',base+'review.sqlite']
        rows=[dict(path=n,sha256=digest) for n in names]
        self.assertEqual(transport_objects(rows),{n:digest for n in names[:2]})

    def test_empty_history_has_no_coverage_boundary(self):
        self.assertFalse(nt.reviewed_history([], '31', '2025-01-01', '2025-07-01'))

    def test_bounded_review_uses_real_dates(self):
        evidence=dict(kind='CAP_TABLE', provider='11v11',
            url='https://www.11v11.com/players/fixture-name-12345/',
            lines=['01 Jan 2022','31 Dec 2024','01 Jul 2025'], total=3)
        verdict=lambda:nt.outside_window(evidence,'2025-01-01','2025-07-01')
        self.assertTrue(verdict())
        evidence['total']=4
        self.assertFalse(verdict())
        evidence.update(total=3,lines=['01 Jan 2022','01 Jan 2025','01 Jul 2025'])
        self.assertFalse(verdict())
        evidence.update(url='https://www.11v11.com.example.org/players/fixture-name-12345/',lines=['01 Jan 2022','31 Dec 2024','01 Jul 2025'])
        self.assertFalse(verdict())

    def test_fff_count_is_not_a_match_table(self):
        evidence=dict(provider='FFF',url='https://www.fff.fr/equipe-nationale/joueur/31-example-player/fiche.html',
                kind='YOUTH_TABLE',total=2,lines=['08/09/2025','16/11/2024'],played=[True,False])
        check=lambda:nt.outside_window(evidence,'2025-01-01','2025-07-01')
        self.assertFalse(check())
        evidence.update(played=[True,True])
        self.assertTrue(check())
        evidence.update(kind='LATEST_CAP',heading='Dernière sélection',lines=['30/06/2025'])
        self.assertFalse(check())
        evidence.update(lines=['31/12/2024'])
        self.assertTrue(check())

    def test_directory_alias_needs_ordered_external_id(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE football_teams(team_key,display_name,level,team_type);
                INSERT INTO football_teams VALUES('A','SouthKorea','SENIOR','NATIONAL'),('B','Korea Republic','SENIOR','NATIONAL');
                CREATE TABLE international_matches(match_id,home_team_key,away_team_key);
                INSERT INTO international_matches VALUES('x','A','Z');
                CREATE TABLE international_match_provider_ids(provider,provider_match_id,match_id,evidence_id);
                INSERT INTO international_match_provider_ids VALUES('11v11','456','x','e');""")
            links=[dict(day='2025-06-01',teams=['Korea Republic','Away'],url='https://www.11v11.com/matches/game-456/')]
            self.assertEqual(nt.calendar_team(db,'Korea Republic',links,'2025-01-01','2025-07-01'),'A')
            self.assertIsNone(nt.calendar_team(db,'Korea Republic',links,'2024-01-01','2024-07-01'))
            links[0]['teams'].reverse()
            self.assertIsNone(nt.calendar_team(db,'Korea Republic',links,'2025-01-01','2025-07-01'))

    def test_zero_club_evaluations_cannot_certify_a_frozen_sheet(self):
        with self.assertRaisesRegex(ValueError,'FROZEN_EVALUATION_GAP'):
            cv.panel_receipt({'m':{'5':'starters'}},[],[],[])
        opportunities=[dict(domain='CLUB',canonical='m',player='5')]
        self.assertEqual(cv.panel_receipt({'m':{'5':'starters'}},opportunities,opportunities,[])['club_rows'],1)

    def test_long_substitute_and_shared_clock(self):
        roster={'1':{'name':'Long Family Name'},'2':{'name':'Player Two'}}
        self.assertEqual(sheet.event_name([(144,637,'1 Long Family Name'),(128,637,'period')],637,True,roster),'1')
        page=dict(marks=[(143,748,12,'swap'),(317,388,11,'swap')],
                  text=[(160,751,'Substitution'),(282,380,"35' 40'"),(339,382,'2 Player Two'),(339,388,'1 Long Family Name')])
        self.assertEqual(sheet.substitutions([page],False,roster),[{'in':'2','out':'1','minute':40}])

    def test_fixture_route_requires_calendar_detail_agreement(self):
        item=dict(day='2025-06-08',teams=['A','B'],score='1-1',url='https://www.11v11.com/matches/a-v-b-08-june-2025-123/')
        raw=b'<h1>A v B, 08 June 2025</h1><tr><td>Score</td><td>1-1</td></tr><tr><td>Competition</td><td>International Friendly</td></tr><tr><td>Venue</td><td>Stadium, City</td></tr>Kick-off: 8.00pm local'
        self.assertEqual(nt.historical_detail(raw,item,{'City':'Asia/Tbilisi'})['kickoff'],'2025-06-08T16:00:00+00:00')
        with self.assertRaises(ValueError):nt.historical_detail(raw,dict(item,score='1-0'),{'City':'Asia/Tbilisi'})

    def test_exclusion_requires_positive_counterpart_identity(self):
        from ops.cloud.historical_national_sheet import panel_witness
        def roster(offset):
            return {str(i):{'name':'Given Name'+chr(97+i%26)+chr(97+offset//10),'role':'starters' if i<=11 else 'bench'} for i in range(1,24)}
        a,b=roster(0),roster(0)
        b['1']['name']='New Player'
        self.assertTrue(panel_witness(a,b,'New Player'))
        self.assertFalse(panel_witness(b,a,'New Player'))
        a.pop('21')
        self.assertFalse(panel_witness(a,b,'New Player'))
        self.assertFalse(panel_witness(roster(30),b,'New Player'))

    def test_youth_total_needs_all_dates_outside(self):
        item=dict(provider='BeSoccer',kind='YOUTH_HISTORY',url='https://www.besoccer.com/player/example-67890',
                  lines=[['U18',2022,2],['U20',2024,4]],totals={'U18':2,'U20':4})
        outside=lambda:nt.outside_window(item,'2025-01-01','2025-07-01')
        self.assertTrue(outside())
        item['lines'][1][1]=2025
        self.assertFalse(outside())
        item['debut']=['U20','2025-11-03']
        self.assertTrue(outside())
        item['lines'].pop()
        self.assertFalse(outside())
