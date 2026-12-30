"""Portable tests. No live accounts, project data or requests."""
import copy
import hashlib
from pathlib import Path
import tempfile
import unittest
from ops.cloud.historical_expansion.intake import Intake, data, queue
from ops.cloud.historical_expansion.verification import compare, directory, reverse
from ops.cloud.historical_expansion.players import ObservedHistory
from ops.cloud.historical_expansion.national import claims
from squad_pipeline.source_interface import SourceService


class Expansion(unittest.TestCase):
    def test_dedup_and_resume(self):
        items = {'a':dict(units={'11':'x','12':'y'},event={'kickoff':'1'}),
                 'b':dict(units={'11':'x'},event={'kickoff':'2'}),
                 'c':dict(units={'12':'y'},event={'kickoff':'3'})}
        self.assertEqual(list(queue(items,set())),['a','b','c'])
        self.assertEqual(list(queue(items,{'b','a'})),['c'])

    def test_boundaries(self):
        job = object.__new__(Intake)
        job.teams = {'11':dict(tz='Europe/Madrid')}
        self.assertEqual(job.span('2025-06-30T22:00:00Z','11'),('2025/26','H1','2025-07-01'))
        self.assertEqual(job.span('2024-12-31T23:00:00Z','11')[1],'H2')
        with self.assertRaises(ValueError):
            job.span('2025-06-30T22:00:00','11')

    def test_integrity_and_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'captures'
            root.mkdir()
            (root/'one').write_bytes(b'abc')
            (root.parent/'other').write_bytes(b'abc')
            row = dict(size=3,sha256=hashlib.sha256(b'abc').hexdigest(),path='one')
            self.assertEqual(data(row,root),b'abc')
            for change in [dict(size=2),dict(sha256='f'*64),dict(path='../other')]:
                with self.assertRaises(ValueError):
                    data(dict(row,**change),root)

    def test_historical_observations_do_not_extend_default(self):
        service = object.__new__(ObservedHistory)
        normal = object.__new__(SourceService)
        service.verified_squads = {(101,'9')}
        links = {101:['9','6'],102:['9']}
        self.assertTrue(service._observed_for_history(101,'9',links))
        self.assertFalse(normal._observed_for_history(101,'9',links))
        self.assertFalse(service._observed_for_history(101,'6',links))
        self.assertFalse(service._observed_for_history(102,'9',links))
        self.assertFalse(service._observed_for_history(101,'9',{}))

    def test_directory_uses_order_score_and_competition(self):
        html = ('<title>Latest North Results</title><tr class="match"><a href="?team_id=2">South</a>'
                '<span class="hide">2025-04-01 23:00</span><a href="?team_id=3">North</a>'
                '<em>2</em><em>3</em><a href="?comp_id=11">Cup</a></tr>')
        team = dict(directory_id=3,directory_label='North')
        entry, = directory(html,team)
        self.assertEqual(entry['side'],1)
        scope = dict(opponent_labels={},competition_bindings={'Cup':['33']})
        event = dict(kickoff='2025-04-01T22:30:00Z',home={'name':'South'},away={'name':'North'},
                     score='2 - 3',competition_key='33')
        self.assertEqual(compare(entry,event,scope),[])
        for change,reason in [(dict(kickoff='2025-04-01T22:30:01Z'),'TIME'),
                              (dict(score='3-2'),'SCORE'),(dict(home={'name':'East'}),'OPPONENT'),
                              (dict(competition_key='22'),'COMPETITION')]:
            self.assertEqual(compare(entry,dict(event,**change),scope),[reason])
        with self.assertRaises(ValueError):
            list(directory(html,dict(team,directory_id=4)))

    def test_reverse_ledger(self):
        starters = [dict(id=i) for i in range(1,12)]
        panel = dict(lineup=dict(homeTeam=dict(id=10,starters=starters,subs=[dict(id=12),dict(id=13)])),
                     matchFacts=dict(events=dict(events=[dict(type='Substitution',isHome=True,swap=[dict(id=12),dict(id=3)])])),
                     playerStats={})
        raw = {i:('STARTER',60 if i==3 else 90) for i in range(1,12)}
        raw.update({12:('SUBSTITUTE_USED',30),13:('UNUSED_SUBSTITUTE',0)})
        for pid,(role,n) in raw.items():
            if n:
                panel['playerStats'][str(pid)]=dict(teamId=10,stats=[dict(stats={'time':dict(key='minutes_played',stat=dict(value=n))})])
        reverse(panel,'home',10,raw)
        for wrong in [{**raw,12:('SUBSTITUTE_USED',32)},{**raw,13:('BENCH_PARTICIPATION_UNKNOWN',None)},
                      {p:v for p,v in raw.items() if p!=13}]:
            with self.assertRaises(ValueError):
                reverse(panel,'home',10,wrong)
        broken = copy.deepcopy(panel)
        broken['matchFacts']['events']['events']=[]
        with self.assertRaises(ValueError):
            reverse(broken,'home',10,raw)

    def test_competing_personal_claims(self):
        row = dict(provider_match_id='13',opponent='Home',opponent_id='1',home=False,
                   kickoff='2025-01-01T12:00:00Z',competition='85',minutes=65,played=True,
                   url='https://example.org/source',page_sha256='a'*64,path='item')
        spell = dict(team='Away',team_id='2',games=[row,dict(row,conflicts=['minutes'])])
        result = claims({'12':dict(careers=[spell])})
        only, = result['13']
        self.assertEqual(only['ids'],['1','2'])
        self.assertEqual(only['pid'],'12')
        self.assertEqual(only['represented'],'2')

    def test_only_proven_sides_supply_sheet_coverage(self):
        from collections import Counter
        from ops.cloud.historical_expansion.club import side_evidence
        rows = [dict(native=str(i),group='starters' if i<=11 else 'subs',
                     name='Example',state='OBSERVED') for i in range(1,14)]
        counts = Counter(x['native'] for x in rows)
        self.assertTrue(side_evidence({},'1',rows,counts,True)['complete_squad'])
        self.assertFalse(side_evidence({},'1',rows,counts,False)['complete_squad'])
        self.assertFalse(side_evidence({},'1',rows[:11],counts,True)['complete_squad'])
        counts['3'] += 1
        self.assertFalse(side_evidence({},'1',rows,counts,True)['complete_squad'])

    def test_madrid_persistence_crosses_midnight(self):
        from ops.cloud.coldstart_acceptance import fixture_business_day
        cfg = dict(match_timezone='Europe/Madrid')
        stamp = '2025-06-30T22:00:00.000Z'
        self.assertEqual(fixture_business_day(stamp,cfg),'2025-07-01')
        self.assertEqual(fixture_business_day(stamp,{}),'2025-06-30')
        with self.assertRaises(ValueError):
            fixture_business_day('2025-06-30T22:00:00',cfg)
        with self.assertRaises(ValueError):
            fixture_business_day(stamp,dict(match_timezone='Europe/Unknown'))

    def test_no_presumed_post_loan_return(self):
        from ops.cloud.historical_expansion.tenure import spells
        history = [['First FC','10 Jun 2023','',''],['Second FC','18 Sep 2024','01 Feb 2025','L']]
        self.assertEqual(list(spells(history,'First FC','2026-03-12')),
                         [('2023-06-11','2024-09-18','FIRST_TEAM')])
        self.assertEqual(list(spells(history,'Second FC','2026-03-12')),
                         [('2024-09-19','2025-02-01','LOAN_IN')])
        with self.assertRaises(ValueError):
            list(spells([['Second FC','','','']],'Second FC','2026-03-12'))

    def test_age_evidence_and_ambiguous_player(self):
        from ops.cloud.historical_expansion.official import age,identity_matches,key
        from datetime import date
        born = date(2006,3,2)
        self.assertEqual(age(born,'2024-03-01'),17)
        self.assertEqual(age(born,'2024-03-02'),18)
        names = {(33,key('Test Player')):{5}}
        days = {(33,5):[('2024-03-01',17),('2024-03-02',18)]}
        self.assertEqual(identity_matches('Test Player',born,33,names,days),5)
        self.assertIsNone(identity_matches('Test Player',date(2006,3,1),33,names,days))
        names[33,key('Test Player')].add(6)
        self.assertIsNone(identity_matches('Test Player',born,33,names,days))

    def test_interrupted_shift(self):
        from ops.cloud.historical_expansion.reuse import clock
        changes = [dict(home=True,players=['8','7'],minute=52),dict(home=True,players=['3','8'],minute=67)]
        role = 'SUBSTITUTE_USED'
        self.assertEqual(clock(8,15,38,role,role,True,changes),'INTERRUPTED_SHIFT')
        self.assertEqual(clock(8,15,38,role,role,False,changes),'REVIEW')
        self.assertEqual(clock(8,15,38,role,role,True,changes[:1]),'REVIEW')
        self.assertEqual(clock(8,15,20,role,role,True,[]),'COMPATIBLE')
        self.assertEqual(clock(8,15,21,role,role,True,[]),'REVIEW')
        self.assertEqual(clock(8,15,15,'STARTER',role,True,changes),'REVIEW')

    def test_personal_link_requires_date_pair_score_and_target(self):
        from ops.cloud.historical_expansion.linked import disclose
        path = '/matches/england-v-france-15-march-2025-999999/'
        page = ('<tr><td>15 Mar 2025</td><td><a href="'+path+'">England v France</a></td>'
                '<td>2-1</td></tr>').encode()
        args = ['England v France','https://www.11v11.com'+path,'2025-03-15','2-1']
        self.assertIsNotNone(disclose(page,*args))
        for i,other in enumerate(['France v England',args[1]+'wrong/','2025-03-16','1-2']):
            altered = list(args)
            altered[i] = other
            self.assertIsNone(disclose(page,*altered))

    def test_register_targets_named_team_and_season(self):
        from ops.cloud.historical_expansion.rosters import members
        row = ('<h1>A Club 2024/25</h1><h2>Players of A Club in 2024/25</h2><table><tr>'
               '<td></td><th><a href="/player/123/Team_Player.html">Player, Team</a></th>'
               '<td>3 Sept 1999</td><td>B</td><td>Forward</td><td>2024/25</td><td>8</td><td>2</td>'
               '</tr></table>')
        entries = list(members(row,'A Club','2024/25'))
        self.assertEqual(len(entries),1)
        self.assertEqual(entries[0][0],'Team Player')
        self.assertEqual(entries[0][1].isoformat(),'1999-09-03')
        self.assertEqual(entries[0][2],8)
        self.assertFalse(list(members(row,'B Club','2024/25')))
        self.assertFalse(list(members(row,'A Club','2025/26')))
        self.assertFalse(list(members(row.replace('Players of','Opponents of'),'A Club','2024/25')))

    def test_all_disclosed_history_groups(self):
        from ops.cloud.historical_expansion.rosters import history
        self.assertEqual(history('<li class="pm-row">new</li><li class="pm-row older">old</li>'
                                 '<li class="pm-row related">other</li>'),['new','old'])

    def test_candidate_side_ledger_requires_balanced_switches(self):
        from ops.cloud.historical_expansion.registersheets import side_ledger
        def line(i,kind=None,mark=None):
            detail = f'<span class="mark mark-{kind}" title="{mark}"></span>' if kind else ''
            return f'<li><a class="player-link" href="/player/{i}/Name.html">Person {i}</a>{detail}</li>'
        xi = ''.join(line(i) for i in range(1,11))+line(11,'out',"off 71'")
        side = xi+'<h4>Substitutes</h4>'+line(12,'in',"on 71'")
        by_url,changes = side_ledger(side,90)
        self.assertEqual(sum(row['derived_minutes'] for row in by_url.values()),990)
        self.assertEqual([row['derived_minutes'] for row in by_url.values()][-2:],[71,19])
        self.assertEqual(len(changes),2)
        for broken in (side.replace('on 71','on 70'),side.replace('/12/','/2/'),
                       side.replace('mark-out','mark-red'),side.replace('off 71','off 99')):
            with self.assertRaises(ValueError):
                side_ledger(broken,90)

    def test_aliases_need_unique_independent_usage_and_ages(self):
        from datetime import date
        from ops.cloud.historical_expansion.rosters import variant,compatible_label
        born = date(1997,8,4)
        evidence = [('2024-08-01',26,'game-a','t','u'),('2024-10-21',27,'game-b','s','u')]
        self.assertEqual(variant('Player',born,{4:evidence},{4:9},9)[0],4)
        self.assertIsNone(variant('Player',born,{4:evidence,5:evidence},{4:9,5:9},9)[0])
        self.assertIsNone(variant('Player',born,{4:evidence},{4:8},9)[0])
        self.assertIsNone(variant('Player',born,{4:evidence[:1]},{4:9},9)[0])
        self.assertTrue(compatible_label('First Middle Family','First Family'))
        self.assertTrue(compatible_label('Player','Player'))
        self.assertFalse(compatible_label('First Family','Other Family'))
        self.assertFalse(compatible_label('First Family','First Someone'))

    def test_club_full_name_requires_unique_ordered_words_and_ages(self):
        from datetime import date
        from ops.cloud.historical_expansion.official import full_name_match
        born = date(2002,1,2)
        games = [('2024-01-01',21),('2024-03-01',22)]
        labels = {3:{(5,'First Family')}}
        people = {(3,5):games,(3,6):games}
        self.assertEqual(full_name_match('First Middle Family',born,3,labels,people),5)
        self.assertIsNone(full_name_match('First Middle Families',born,3,labels,people))
        labels[3].add((6,'First Middle'))
        self.assertIsNone(full_name_match('First Middle Family',born,3,labels,people))

    def test_senior_period_excludes_edges_and_unconfirmed_loan_return(self):
        from ops.cloud.historical_expansion.periods import interior
        history=[[2024,9999,'Club',False],[2025,2026,'Borrower',True]]
        edges=[('In','2024-08-15'),('Loans out','2025-01-10')]
        self.assertEqual(list(interior(history,'Club',edges,'2024-07-01','2026-07-01')),
                         [('2024-08-16','2025-01-10')])
        self.assertFalse(list(interior(history,'Club',edges,'2025-01-10','2026-07-01')))

    def test_ambiguous_annual_history_keeps_only_interior(self):
        from ops.cloud.historical_expansion.periods import interior
        h=[[2024,2026,'Club',False],[2026,9999,'Next',False]]
        self.assertEqual(list(interior(h,'Club',[],'2024-07-01','2026-07-01')),
                         [('2025-01-01','2026-01-01')])
        self.assertEqual(list(interior(h,'Club',[('In','2024-08-02'),('In','2024-09-01')],
                                       '2024-08-02','2025-01-01')),[])

    def test_join_review_does_not_exclude_transfer_day(self):
        from ops.cloud.historical_expansion.periods import outside
        proof=dict(sha256='a',club='New',history=[[2024,9999,'New',False]],
                   seasons=[dict(section='In',day='2024-07-25',row='Transfer')])
        events=[[1,'2024-07-26','2026-07-01','FIRST_TEAM','a']]
        self.assertEqual(outside(proof,{},'2024-07-24',events,1)['status'],'BEFORE_JOIN')
        self.assertIsNone(outside(proof,{},'2024-07-25',events,1))
        self.assertIsNone(outside(proof,{},'2024-07-26',events,1))
        proof['seasons'][0]['row']='Loan return'
        self.assertIsNone(outside(proof,{},'2024-07-24',events,1))

    def test_report_identity_keeps_score_with_team(self):
        from ops.cloud.historical_expansion.rosters import same_score
        self.assertTrue(same_score('A','B','2','1','B','A','1 - 2'))
        self.assertFalse(same_score('A','B','2','1','B','A','2-1'))
        self.assertFalse(same_score('Ireland','B','2','1','Northern Ireland','B','2-1'))
        self.assertFalse(same_score('A','A','1','1','A','A','1-1'))

    def test_expansion_case_dedup_preserves_all_units(self):
        import sqlite3
        import json
        from ops.cloud.historical_expansion.review import Issues,locator
        issues=Issues()
        self.assertEqual(locator('2025-01-01',['X','Y'],'a'),locator('2025-01-01',['Y','X'],'b'))
        for u in ['first','first','second']:
            issues.add('test','r',u,2,'pending',['match'],30)
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        issues.store(db)
        unit,value=db.execute('select units,unallocated_minutes from intake_remaining').fetchone()
        self.assertEqual(json.loads(unit),['first','second'])
        self.assertEqual(value,30)
        self.assertEqual(db.execute('select count(*) from intake_remaining').fetchone()[0],1)

    def test_register_substitution_in_added_time_and_dismissal(self):
        from ops.cloud.historical_expansion.registersheets import side_ledger
        def line(i,kind=None,mark=None):
            card=f'<span class="mark mark-{kind}" title="{mark}"></span>' if kind else ''
            return f'<li><a class="player-link" href="/player/{i}/Name.html">X</a>{card}</li>'
        squad=''.join(line(i) for i in range(1,10))+line(10,'red',"Red card 20'")
        squad+=line(11,'out',"off 93'")+'<h4>Substitutes</h4>'+line(12,'in',"on 93'")
        players,changes=side_ledger(squad,90)
        self.assertEqual(sum(p['derived_minutes'] for p in players.values()),920)
        self.assertEqual(changes[-1]['clock']['added'],3)
        self.assertEqual(changes[-1]['clock']['base'],90)
        with self.assertRaises(ValueError):
            side_ledger(squad.replace('on 93','on 94'),90)

    def test_explicit_borrower_range_cannot_certify_return(self):
        from ops.cloud.historical_expansion.periods import outside
        evidence=dict(sha256='x',club='Club',history=[[2022,9999,'Club',False],[2025,2026,'Other',True]],
                      dated_loans=[['2025-08-15','Other','joined on loan']],
                      seasons=[dict(section='Loans out',day='2025-08-15',notices=[],sha256='y',
                                    row='15 August 2025 Player Other 30 June 2026')])
        self.assertEqual(outside(evidence,{},'2025-09-05',[],11)['reason'],'ON_LOAN_ON_DAY')
        self.assertIsNone(outside(evidence,{},'2025-08-15',[],11))
        self.assertIsNone(outside(evidence,{},'2026-07-01',[],11))
        evidence['dated_loans']=[]
        self.assertIsNone(outside(evidence,{},'2025-09-05',[],11))

    def test_reserve_day_requires_club_record_and_referenced_season(self):
        from ops.cloud.historical_expansion.periods import reserve
        proof=dict(seasons=[dict(section='In',row='Promotion',day='2025-07-27',sha256='ref',
                                 notices=[dict(reserve=['2024','25','Reserves','35'])]),
                            dict(section='Players',season='2024/25',row='35 Defender')])
        proof['seasons'][0]['season']='2025/26'
        row=dict(url='url',career=[['Club','2025-'],['Reserves','2023-2025']])
        self.assertEqual(reserve(proof,row,'2025-06-15')['status'],'YOUTH')
        self.assertIsNone(reserve(proof,row,'2025-07-09'))
        self.assertIsNone(reserve(proof,{},'2025-06-15'))


class WholeExpansion(unittest.TestCase):
    def test_calendar_does_not_take_broadcast_clock(self):
        from ops.cloud.historical_expansion.corroboration import kickoff
        self.assertEqual(kickoff('2025-01-07','20:45 (21:45 UTC+3 )'),'2025-01-07T18:45:00+00:00')
        self.assertEqual(kickoff('2025-03-29','9:22 pm EDT ( UTC−4 )'),'2025-03-30T01:22:00+00:00')
        self.assertEqual(kickoff('2025-06-10','9.45pm','Europe/Athens'),'2025-06-10T18:45:00+00:00')
        for stamp in ('18:00','12:00 UTC+24','21:00 UTC+5:30','22:00 UTC-3 UTC-7'):
            with self.assertRaises(ValueError):
                kickoff('2025-03-29',stamp)

    def test_claim_identity_is_not_only_a_day(self):
        from ops.cloud.historical_expansion.assessment import Assessment, pair
        x=Assessment.__new__(Assessment)
        x.index={1:[['match','2025-03-08',pair(['A','B']),90,'SENIOR','1-1']]}
        x.alias={}
        x.listed={}
        x.external={1:[]}
        x.mark=lambda *a:True
        self.assertTrue(x.resolve(1,'2025-03-07',['B','A'],'url'))
        self.assertFalse(x.resolve(1,'2025-03-08',['A','C'],'url'))
        self.assertFalse(x.resolve(1,'2025-03-06',['A','B'],'url'))
        self.assertFalse(x.resolve(1,'2025-03-08',['A U21','B U21'],'url'))
        x.index[1]*=2
        self.assertFalse(x.resolve(1,'2025-03-08',['A','B'],'url'))

    def test_fulltime_minutes_and_missing_bench_stat(self):
        from ops.cloud.historical_expansion.youth import parse
        import json
        panel=dict(eventStatus='PostEvent',tournamentName='UEFA U21 Championship',
                   homeTeam=dict(name=dict(fullName='A U21')),awayTeam=dict(name=dict(fullName='B U21')),
                   playerStats=[])
        for team in ('A U21','B U21'):
            for n in range(12):
                panel['playerStats'].append(dict(urn=team+str(n),teamName=team,
                     name=dict(shirt=str(n)),position='Substitute' if n==11 else 'Defender',
                     stats=[] if n==11 else [dict(dataField='minsPlayed',statValue=90)]))
        def sample():
            page=dict(data={'match-lineups?test':dict(data=panel,props=dict(urn='event'))})
            return ('"startDate":"2025-01-15T19:00:00Z" A U21 0 , B U21 1 at Full time window.__INITIAL_DATA__='+
                    json.dumps(json.dumps(page))).encode()
        game,rows=parse(sample())
        self.assertEqual(game['score'],'0-1')
        self.assertIsNone(rows[11]['minutes'])
        panel['playerStats'][2]['urn']=panel['playerStats'][1]['urn']
        with self.assertRaisesRegex(ValueError,'DUPLICATE_PLAYER'):
            parse(sample())
        panel['eventStatus']='InPlay'
        with self.assertRaisesRegex(ValueError,'UNFINISHED'):
            parse(sample())
