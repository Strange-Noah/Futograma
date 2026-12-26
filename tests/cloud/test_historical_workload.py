import sqlite3
import unittest
from ops.cloud.historical_workload.facts import bind, decision, played, atomic
from ops.cloud.historical_workload.view import active, person, rolling
from ops.cloud.historical_workload.engine import delta, samples, schedule


class Workload(unittest.TestCase):
    def test_bound_delivery_modules(self):
        import ast
        from pathlib import Path
        from hashlib import sha256
        cloud = Path(__file__).resolve().parents[2]/'ops'/'cloud'
        code = ast.parse((cloud/'historical_delivery.py').read_text(encoding='utf-8'))
        tables = [ast.literal_eval(n.value) for n in ast.walk(code) if isinstance(n,ast.Assign)
                  and any(isinstance(t,ast.Name) and t.id=='modules' for t in n.targets)
                  and isinstance(n.value,ast.Dict) and any(isinstance(k,ast.Constant)
                  and k.value=='__init__.py' for k in n.value.keys)]
        actual = {p.name:sha256(p.read_bytes()).hexdigest() for p in (cloud/'historical_workload').glob('*.py')}
        self.assertEqual(tables,[actual])

    def test_null_fill_binds_both_minute_sources(self):
        from unittest.mock import patch
        from contextlib import closing
        from ops.cloud.historical_workload.facts import promote
        for provider,reported in [('11v11',False),('Sky',False),('FotMob',True)]:
            with self.subTest(provider=provider),closing(sqlite3.connect(':memory:')) as db:
                db.row_factory = sqlite3.Row
                db.executescript('''
                    CREATE TABLE international_appearances(match_id,player_id,represented_team_key,
                        participation_status,minutes,reported_minutes,derived_minutes,minutes_precision,
                        revision,metadata_json,verification_status,PRIMARY KEY(match_id,player_id));
                    CREATE TABLE international_fact_evidence(mid,pid,eid,kind,body,revision,status);
                    INSERT INTO international_appearances VALUES('m',1,'t','STARTER',NULL,NULL,NULL,NULL,1,'{}','VERIFIED_PARTICIPATION');
                ''')
                proof=dict(provider=provider,reported=reported,label='Full Name')
                with patch('squad_pipeline.quality_pipeline.verify_participation',return_value={'decision':'ACCEPT'}), \
                     patch('ops.cloud.historical_workload.facts.evidence',return_value='e'):
                    args=(db,'m',1,'t','2025-09-01','STARTER',84,proof)
                    self.assertEqual(promote(*args),'FILL')
                    self.assertEqual(promote(*args),'EXISTING')
                    self.assertEqual(promote(*args[:-2],85,proof),'CONFLICT')
                row=db.execute('SELECT minutes,reported_minutes,derived_minutes,revision FROM international_appearances').fetchone()
                self.assertEqual(tuple(row),(84,84 if reported else None,None if reported else 84,2))
                self.assertEqual(db.execute('SELECT count(*) FROM international_fact_evidence').fetchone()[0],1)

    def test_directory_names_do_not_merge_teams(self):
        from ops.cloud.historical_workload.collect import directory_label
        self.assertEqual(directory_label('Turkiye'),'Turkey')
        self.assertEqual(directory_label('southkorea'),'Korea Republic')
        self.assertEqual(directory_label('South Korea'),'Korea Republic')
        self.assertEqual(directory_label('Korea DPR'),'Korea DPR')
        self.assertEqual(directory_label('Turkey U21'),'Turkey U21')

    def test_precise_arena(self):
        from ops.cloud.historical_workload.collect import detail_zones
        detail={'labels':{'Venue':['Arena Kombëtare, Tirana']}}
        self.assertEqual(detail_zones(detail,{}),{'Tirana':'Europe/Tirane'})
        self.assertIsNone(detail_zones(detail,{'Tirana':'Europe/Rome'})['Tirana'])
        self.assertEqual(detail_zones({'labels':{'Venue':['Other, Tirana']}},{}),{})

    def test_corroboration_is_specific_to_number_game_team_and_proof(self):
        from ops.cloud.historical_workload.facts import independent_numbers
        from contextlib import closing
        a=dict(source='11v11',native='first-last-15',player='7',candidates=['7'],match='g',
               team='first',name='First Last',outcome='EXISTING',role='STARTER',minutes=60,sha256='a')
        b=dict(a,source='Sky',sha256='b')
        key=('first-last-15','firstlast','first','7')
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE international_fact_evidence(match_id,player_id INTEGER,evidence_id);
                CREATE TABLE persistent_source_evidence(evidence_id,body_sha256);
                INSERT INTO international_fact_evidence VALUES('g',7,1);
            """)
            self.assertFalse(independent_numbers(db,[a,b]))
            db.execute("INSERT INTO persistent_source_evidence VALUES(1,'b')")
            self.assertIn(key,independent_numbers(db,[b,a]))
            self.assertIn(key,independent_numbers(db,[dict(b,minutes=61),a]))
            for field,value in [('team','other'),('match','game2'),('role','SUBSTITUTE_USED'),
                                ('name','Other Name'),('sha256','a'),('outcome','CONFLICT')]:
                self.assertFalse(independent_numbers(db,[a,dict(b,**{field:value})]))
            self.assertFalse(independent_numbers(db,[a,b,dict(a,player='9')]))
            self.assertFalse(independent_numbers(db,[dict(a,name='Single'),dict(b,name='Single')]))

    def test_replay_source_order(self):
        import inspect
        from ops.cloud.historical_workload.facts import replay
        from squad_pipeline.minute_policy import select
        body=inspect.getsource(replay)
        self.assertLess(body.index('personal_sheet('),body.index('sky_rows('))
        self.assertLess(body.index('sky_rows('),body.index('appearances('))
        earlier=dict(provider='Sky',status='STARTER',minutes=45)
        later=dict(earlier,provider='DERIVED_CLOCK',minutes=46)
        for rows in ([earlier,later],[later,earlier]):
            self.assertEqual(select(rows)['minutes'],45)

    def test_scoped_venue(self):
        from ops.cloud.historical_workload.collect import detail_zones
        info = dict(labels=dict(Venue=['Lower.com Field, Columbus']))
        self.assertEqual(detail_zones(info,{}),{'Columbus':'America/New_York'})
        self.assertEqual(detail_zones(dict(labels=dict(Venue=['Other, Columbus'])),{}),{})
        self.assertEqual(detail_zones(info,{'Columbus':'Europe/Berlin'}),{'Columbus':None})

    def test_identity(self):
        label = 'One Name'
        args = ({'onename':{7}}, {7}, set(), {'onename':1})
        self.assertEqual(bind(label,*args),7)
        self.assertIsNone(bind(label,{'onename':{7,8}},*args[1:]))
        self.assertIsNone(bind(label,args[0],set(),{7},args[-1]))
        self.assertIsNone(bind(label,*args[:-1],{'onename':2}))

    def test_loan_and_transfer(self):
        rows = [[1,'2024-07-01',None,'FIRST_TEAM','x'],
                [1,'2024-09-01','2025-01-01','LOAN_OUT','z'],
                [2,'2024-09-01','2025-01-01','LOAN_IN','y']]
        self.assertEqual(active(rows,'2024-09-01'),{1:'LOAN_OUT',2:'LOAN_IN'})
        self.assertEqual(active(rows,'2025-01-01')[1],'RETURN_UNVERIFIED')
        rows.append([1,'2025-01-02',None,'TRANSFERRED_OUT','t'])
        self.assertEqual(active(rows,'2025-01-02')[1],'TRANSFERRED_OUT')

    def test_partial(self):
        self.assertEqual(played(True,[],90),('STARTER',None))
        event = [['sub-off',{'base':61}]]
        self.assertEqual(played(True,event,90),('STARTER',61))
        self.assertEqual(played(False,[],90),('LISTED',None))
        self.assertEqual(played(False,[['sub-on',None]],90),('SUBSTITUTE_USED',None))

    def test_fill(self):
        self.assertEqual(decision(['x','STARTER',None],'x','STARTER',60),'FILL')
        self.assertEqual(decision(['x','STARTER',59],'x','STARTER',60),'CONFLICT')
        self.assertEqual(decision(['x','STARTER',60],'x','STARTER',60),'EXISTING')
        self.assertEqual(decision(['y','STARTER',60],'x','STARTER',60),'CONFLICT')

    def test_observation_does_not_extend(self):
        f = [['2024-07-02','C','1',45,'STARTER'],['2024-07-04','N','2',13,'SUBSTITUTE_USED']]
        row = person(1,2,'2024-07-01','2025-01-01',[[1,'2024-07-02','2024-07-03','FIRST_TEAM','r']],
                     [],[['2024-07-02','1']],f,[],[])
        self.assertEqual((row['Total'],len(row['unattributed'])),(45,1))
        self.assertIsNone(row['complete_minutes'])
        self.assertEqual(rolling(f,'2024-07-09')['7'],13)
        self.assertTrue(schedule({'x':{'2':row}}))

    def test_date_and_duplicate(self):
        m = ({'old'},{('old','2'):['A','STARTER',45]})
        self.assertEqual(delta(m,m)['minutes'],0)
        with self.assertRaises(ValueError):
            delta(m,({'moved'},m[1]))

    def test_calendar(self):
        a = dict(sky=[],missing=[['u',['INDEPENDENT_TEAM_CALENDAR','A']],
            ['v',['INDEPENDENT_TEAM_CALENDAR','B','SHORT']]],held=[])
        out = dict(panels=[],observations=[],fixtures=[],clubs=[])
        self.assertEqual(len(samples(a,out,None)['calendar']),2)

    def test_atomic(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE t(n INTEGER PRIMARY KEY)')
        atomic(db,lambda:db.execute('INSERT INTO t VALUES(1)'))
        with self.assertRaises(sqlite3.IntegrityError):
            atomic(db,lambda:db.execute('INSERT INTO t VALUES(2),(1)'))
        self.assertEqual(db.execute('SELECT * FROM t').fetchall(),[(1,)])
        db.close()

    def test_field_independence(self):
        from ops.cloud.historical_workload.facts import club_detail
        import json
        stats = {'7':dict(id=7,teamId=9,stats=[dict(stats={'m':dict(key='minutes_played',stat={'value':62})})])}
        own = dict(id=9,starters=[dict(id=7,name='One Name')],subs=[dict(id=11,name='Someone Else')])
        raw = dict(general=dict(matchId=1,homeTeam=dict(id=9)),content=dict(playerStats=stats,
                   lineup=dict(matchId=1,homeTeam=own,awayTeam=dict(id=5,starters=[]))))
        def read():
            obj = json.dumps(dict(props=dict(pageProps=raw)))
            return club_detail(('<script id="__NEXT_DATA__">'+obj+'</script>').encode(),'1')['players'][0]
        original = read()
        self.assertEqual(original['minutes'],62)
        del own['subs'],raw['content']['lineup']['awayTeam']
        self.assertEqual(original,read())
        stats['7']['teamId'] = 5
        self.assertIsNone(read()['minutes'])
        self.assertEqual(read()['role'],'STARTER')

    def test_reschedule(self):
        from ops.cloud.historical_workload.facts import sky_rows
        ctx = dict(home='Alpha',away='Beta',kickoff_utc='2025-04-05T16:00:00Z')
        panel = dict(teams=['Alpha','Beta'], start='2025-04-06T16:00:00Z')
        with self.assertRaisesRegex(ValueError,'MOVED'):
            sky_rows(None,panel,ctx,'','',{}, {}, [])

    def test_spells(self):
        from ops.cloud.historical_workload.collect import periods
        base = dict(teamId=5,participantId=42,teamGender='male',startDate='2024-01-01',
                    endDate='2026-01-01',hasUncertainData=False)
        loan = dict(base,teamId=6,startDate='2024-03-01',endDate='2024-07-01',isLoan=True)
        data = dict(id=42,gender='male',careerHistory={'careerItems':{'senior':{'teamEntries':[base,loan]}}})
        self.assertEqual(periods(data,'42','2026-06-01',{5,6}),
                [[5,'2024-01-02','2024-03-01','FIRST_TEAM'],[6,'2024-03-02','2024-07-01','LOAN_IN']])
        self.assertEqual(periods(data,'43','2026-06-01',{5,6}),[])

    def test_responsive(self):
        from ops.cloud.historical_workload.facts import eleven
        side = b'<h3>1 Alpha</h3><h4>Goals:</h4><h4>Starting lineup:</h4><tr><td><a href="/players/an-example-5/">An Example</a></td></tr>'
        markup = side+b'<h3>0 Beta</h3>'
        self.assertEqual(eleven(markup+markup)['teams']['Alpha']['Starting lineup'],[['An Example',[['An Example','an-example-5']]]])

    def test_one_team_end_minutes(self):
        from ops.cloud.historical_workload.facts import side_clocks
        team = [('A',str(k),True,[]) for k in range(11)]
        self.assertFalse(side_clocks(team,90))
        ledger = side_clocks(team+[('A','12',False,[]),('B','40',True,[])],90)
        self.assertEqual(ledger['A','2'],90)
        self.assertNotIn(('A','12'),ledger)
        self.assertNotIn(('B','40'),ledger)

    def test_div_sections(self):
        from ops.cloud.historical_workload.facts import eleven
        data = eleven(b'<h3>1 Alpha</h3><h4>Starting lineup:</h4><div><a href="https://www.11v11.com/players/name-17/">Sample Player</a></div>')
        self.assertEqual(data['teams']['Alpha']['Starting lineup'][0][1][0][0],'Sample Player')

    def test_text_clocks(self):
        from ops.cloud.historical_workload.facts import swaps_from_text
        ids = {'a':[('Alpha One','On the bench')],'b':[('Beta Two','Starting lineup')]}
        lines = ['Alpha One for Beta Two 61', 'Alpha One for Third Person 76']
        self.assertEqual(swaps_from_text(lines,ids),[('a','b',61)])
        ids['c'] = [('Alpha One','On the bench')]
        self.assertFalse(swaps_from_text(lines,ids))

    def test_packages(self):
        from ops.cloud.historical_workload.engine import packages
        from squad_pipeline.international_store import digest
        data = [dict(i=k) for k in range(7)]
        out = packages(data,3)
        index = out.pop('observations')
        self.assertEqual(index['rows'],7)
        self.assertEqual(index['digest'],digest([x for key in sorted(out) for x in out[key]]))

    def test_closed_side(self):
        from ops.cloud.historical_workload.facts import closed_side
        side = {n:[(str(n),'Starting lineup')] for n in range(11)}
        side[12] = [('12','On the bench')]
        ledger = {'Substitutions':['12 for 5 65'],'Cards':['8 33 Y']}
        swaps = [(12,5,65)]
        self.assertTrue(closed_side(side,ledger,swaps))
        self.assertFalse(closed_side(side,ledger,[]))
        self.assertFalse(closed_side(side,ledger,[(12,13,65)]))
        for cards in (['8 72 R'],['8 33 Y','8 72 Y']):
            self.assertTrue(closed_side(side,dict(ledger,Cards=cards),swaps))
        for bad in (['unknown 72 R'],['8 72 Y','8 91 Y'],['unreadable']):
            self.assertFalse(closed_side(side,dict(ledger,Cards=bad),swaps))

    def test_dated_debut(self):
        from ops.cloud.historical_workload.facts import career_identity,identity
        key = 'first last'
        r = dict(roster_name='First Last',lo='2024-07-05',hi='2025-01-31',team='Alpha',
                 native='4',source='x',path='career',games=[])
        def resolve(label,team,day):
            return career_identity(label,{identity(label):{5}},{identity(label):1},set(),team,day,None,'Alpha','Beta',{'5':[r]})[0]
        self.assertEqual(resolve(key,'Alpha','2024-09-01'),5)
        self.assertIsNone(resolve(key,'Beta','2024-09-01'))
        self.assertIsNone(resolve(key,'Alpha','2024-07-04'))
        r['roster_name'] = 'Single'
        self.assertIsNone(resolve('single','Alpha','2024-09-01'))

    def test_scope_reasons_preserve_unknown_and_transition_days(self):
        from ops.cloud.historical_workload.view import trace_scope
        rows = [dict(reason='NO_DATED_LINK',player_id='7',day=d,follow=['management','7'])
                for d in ('2024-09-01','2024-09-02','2024-10-01','2024-10-03')]
        rows.append(dict(reason='MISSING_ROSTER',player_id='8',day='2024-09-02',follow=['management','8']))
        source = dict(careers={},covered=['7'],spells=[[2,7,'2024-10-03','2024-10-05','s','FIRST_TEAM']],
                      external={'7':[[3,'2024-09-02','2024-10-01','FIRST_TEAM','t']]})
        trace_scope(rows,source)
        self.assertEqual([r['scope_check']['state'] for r in rows],[
            'OTHER_PERIOD_ONLY','EXTERNAL_SENIOR_EVIDENCE','OTHER_PERIOD_ONLY',
            'TARGET_PERIOD_NOT_PROJECTED','NO_VERIFIED_PROFILE'])
        self.assertEqual(rows[1]['reason'],'NO_DATED_LINK')
        self.assertEqual(rows[1]['follow'],['management','7'])

    def test_internal_team_observation(self):
        from ops.cloud.historical_workload.collect import senior_days
        main = dict(teamId=9825,participantId=8,teamGender='male',teamName='Arsenal',
                    hasUncertainData=False,startDate='2024-07-01',endDate='2025-01-01',active=False)
        other = dict(main,teamId=20001,teamName='Arsenal U21')
        dates = [('2024-07-01',9825,'start'),('2024-08-01',9825,'first'),
                 ('2024-08-10',9825,'second'),('2025-01-01',9825,'end')]
        def check(alt,marks=dates):
            return senior_days([main,alt],'8','2025-02-01',marks,{'2024-08-05','2024-12-31'})
        self.assertEqual([x[1] for x in check(other)],['2024-08-01','2024-08-05','2024-08-10'])
        self.assertFalse(check(dict(other,teamName='Different')))
        self.assertFalse(check(dict(other,onLoan=True)))
        self.assertFalse(check(dict(other,hasUncertainData=True)))
        self.assertNotIn('2024-08-05',[x[1] for x in check(other,dates+[('2024-08-03',9,'conflict')])])
        self.assertFalse(check(other,[]))
        variant = dict(other,teamName=None,team='Arsenal U21')
        self.assertEqual(check(variant),check(other))
        self.assertFalse(check(dict(variant,team='Unrelated U21')))
        self.assertFalse(check(dict(variant,teamName='Different')))

    def test_simultaneous_senior_games_require_supported_competition(self):
        from ops.cloud.historical_workload.view import separate_overlaps
        day='2025-05-05'
        when=day+'T12:00:00+00:00'
        a=[day,'N','a',90,'STARTER']
        b=[day,'N','b',90,'STARTER']
        context=dict(time=when,kickoff=when,sides=['A','B'],score='1-0',
                     competition='INTERNATIONAL_FRIENDLY',duration=90)
        for other,reason in [(dict(competition='114'),'SIMULTANEOUS_REVIEW'),
                             (dict(duration=120),'SIMULTANEOUS_REVIEW'),
                             (dict(competition='OFFICIAL_COMPETITION:SENIOR_FRIENDLY'),'PHYSICAL_ALIAS')]:
            info={('N','a'):context,('N','b'):dict(context,**other)}
            keep,review=separate_overlaps([a,b],{('N','b')},info,{})
            self.assertEqual(keep,[a])
            self.assertEqual(review[0]['reason'],reason)

    def test_cross_source_game_aliases(self):
        from ops.cloud.historical_workload.view import separate_overlaps
        a = ['2025-05-05','C','a',90,'STARTER']
        b = [*a[:2],'b',89,'STARTER']
        context = dict(time='2025-05-05T12:00:00+00:00',sides=['a','b'],score='1-0')
        info = {('C','a'):context,('C','b'):dict(context)}
        keys = {('C','b')}
        keep,review = separate_overlaps([a,b],keys,info,{})
        self.assertEqual(keep,[])
        self.assertEqual(review[0]['reason'],'MINUTES_CONFLICT')
        b[3]=90
        self.assertEqual(separate_overlaps([a,b],keys,info,{})[1][0]['reason'],'PHYSICAL_ALIAS')
        info['C','b'] = dict(context,time='2025-05-05T18:00:00+00:00')
        self.assertEqual(separate_overlaps([a,b],keys,info,{})[0],[a,b])
        self.assertEqual(separate_overlaps([a,b],keys,{},{}),([a,b],[]))
        info['C','b'] = dict(context,score='2-0')
        self.assertEqual(separate_overlaps([a,b],keys,info,{})[1][0]['reason'],'SIMULTANEOUS_REVIEW')

    def test_stream_identities_are_read_only_and_bijective(self):
        from ops.cloud.historical_workload.collect import snapshot_profiles
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
        INSERT INTO verified_identity_links VALUES ('FotMob','55',1),('FotMob','44',3);
        CREATE TABLE players(player_id,display_name);
        INSERT INTO players VALUES (2,'Wrong Name');
        """)
        def snapshot(p,code):
            return dict(frozen_roster=dict(player_ids=[p]),facts=dict(players=[dict(player_id=p,display_name='A Name')]),
                        original=dict(sha256='original'),profiles=[dict(provider='FotMob',player_id=p,
                        provider_player_id=code,evidence_json='{"verified":true}')])
        cases = [(1,'12'),(2,'13'),(4,'44'),(5,'15'),(6,'16'),(6,'17'),(7,'19'),(8,'19')]
        extra = snapshot_profiles(db,{str(i):snapshot(*x) for i,x in enumerate(cases)})
        self.assertEqual(set(extra),{'5'})
        self.assertEqual(extra['5']['native'],'15')
        self.assertEqual(db.execute('SELECT count(*) FROM verified_identity_links').fetchone()[0],2)

    def test_personal_fixture_targets(self):
        from ops.cloud.historical_workload.collect import personal_targets
        game = dict(home=True,kickoff='2024-09-02T18:00:00Z',provider_match_id='9',
                    minutes=64,opponent='B',opponent_id='2',competition='3',path='games/0')
        spell = dict(team='A',team_id='1',native='15',lo='2024-09-01',hi='2024-10-01',source='s',
                     games=[game,dict(game,minutes=0,provider_match_id='10')])
        person = dict(player='7',periods=[['2024-09-01','2024-10-01','FIRST_TEAM']],priority=80,
                      dependency='d',included=[],unattributed=[],supplementary=[])
        views = {'2:2024/25-H1':{'7':person}}
        tasks = personal_targets(views,{'7':[spell]})
        self.assertEqual(list(tasks),['fotmob:9'])
        self.assertEqual(tasks['fotmob:9'][0][1],'7')
        person.update(missing_minutes=[],possible=[],observed=['fixture'],status='MANAGED',links=[])
        duplicate = dict(spell,games=[dict(game,path='games/10')])
        def queued(entries):
            return next(x for x in schedule(views,{'7':entries}) if x[2]==['lineup','fotmob:9'])
        two = queued([spell,duplicate])
        self.assertEqual(two,queued([duplicate,spell]))
        self.assertEqual(two[:2],[80,1])
        self.assertEqual(len(two[3]),2)
        person['included'] = [['2024-09-02','N','n',64,'STARTER']]
        self.assertEqual(list(personal_targets(views,{"7":[spell]})),["fotmob:9"])
        self.assertEqual(list(personal_targets(views,{'7':[spell]},retained={'9'})),['fotmob:9'])
        person['included'][0][3] = None
        self.assertTrue(personal_targets(views,{'7':[spell]}))
        person['periods'][0][2] = 'EXCLUDED'
        self.assertFalse(personal_targets(views,{'7':[spell]}))

    def test_personal_no_full_bench_required(self):
        from unittest.mock import patch
        from ops.cloud.historical_workload.facts import personal_sheet
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
        INSERT INTO verified_identity_links VALUES ('FotMob','33',7);
        CREATE TABLE international_appearances(player_id,match_id,represented_team_key);
        """)
        claim = dict(provider_player='33',pid='7',represented='1',minutes=27)
        player = dict(native='33',role='LISTED',minutes=None,name='Example',club=1,path='home.subs[1]',state='OBSERVED')
        ctx = dict(ids=['1','2'],day='2024-09-02')
        panel = dict(native='9',players=[player],general={})
        observed = []
        with patch('ops.cloud.historical_workload.facts.match_context',return_value=ctx), \
             patch('ops.cloud.historical_workload.facts.personal_fixture',return_value=('n',['a','b'],90)), \
             patch('ops.cloud.historical_workload.facts.promote',return_value='ADD') as promote:
            for c in (claim,dict(claim,represented='2')):
                personal_sheet(db,panel,dict(claims=[c]),dict(url='url',sha256='sha'),observed)
            self.assertEqual(promote.call_count,1)
            self.assertEqual(promote.call_args.args[1:7],('n',7,'a','2024-09-02','SUBSTITUTE_USED',27))
        self.assertEqual([r['outcome'] for r in observed],['ADD','IDENTITY_CONFLICT'])

    def test_personal_team_sheet(self):
        from ops.cloud.historical_workload.facts import match_context, reported_role
        g = dict(homeTeam={'id':1,'name':'Alpha'},awayTeam={'id':2,'name':'Beta'},finished=True,
                 gender='male',matchTimeUTCDate='2024-09-02T18:00:00Z',leagueId=8)
        status = dict(utcTime=g['matchTimeUTCDate'],finished=True,halfs={'secondHalfEnded':True},reason={'short':'FT'})
        panel = dict(general=g,header={'status':status,'teams':[{'id':1,'score':2},{'id':2,'score':0}]},native='9')
        claim = dict(teams=['Alpha','Beta'],ids=['1','2'],competition='8',kickoff=status['utcTime'],native='9')
        self.assertEqual(match_context(panel,[claim])['duration'],90)
        parent=dict(panel,general=dict(g,parentLeagueId=7))
        self.assertEqual(match_context(parent,[],bound=True)['competitions'],['7','8'])
        status['halfs'] = {}
        self.assertIsNone(match_context(panel,[claim])['duration'])
        for bad in (dict(ids=['2','1']),dict(kickoff='2024-09-02T19:00:00Z'),dict(competition='7')):
            with self.assertRaises(ValueError):
                match_context(panel,[dict(claim,**bad)])
        row = dict(role='LISTED',minutes=None,state='OBSERVED')
        self.assertEqual(reported_role(row,[27],90),('SUBSTITUTE_USED',27))
        self.assertEqual(reported_role(row,[0],90),('LISTED',None))
        self.assertEqual(reported_role(dict(row,role='STARTER'),[],90),('STARTER',None))
        with self.assertRaises(ValueError):
            reported_role(dict(row,minutes=54),[20],90)

    def test_career_team_lead(self):
        import json
        from ops.cloud.historical_workload.collect import national_rows
        t = dict(team='Example',teamId=3,participantId=123,startDate='2024-09-01')
        d = dict(id=123,name='Example Name',gender='male',careerHistory={'careerItems':{'national team':{'teamEntries':[t]}}})
        raw = ('<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=dict(data=d))))+'</script>').encode()
        proof = dict(observed='2025-01-01',sha256='x')
        self.assertEqual(national_rows(raw,'123',5,proof)[0]['games'],[])
        self.assertFalse(national_rows(raw,'1',5,proof))

    def test_competition_alias(self):
        from ops.cloud.historical_workload.facts import competition_alias
        info = dict(fields=['competition_key'],existing_competition='OFFICIAL_COMPETITION:CAF_AFCON_QUALIFIERS',
                    existing_keys=['A','B'],incoming_keys=['A','B'])
        event = dict(provider='11v11',level='SENIOR',competition='OFFICIAL_COMPETITION:AFCON_QUALIFYING')
        self.assertEqual(competition_alias(info,event),info['existing_competition'])
        self.assertIsNone(competition_alias(dict(info,fields=['competition_key','score']),event))
        self.assertIsNone(competition_alias(info,dict(event,competition='OFFICIAL_COMPETITION:AFCON')))
        self.assertIsNone(competition_alias(dict(info,incoming_keys=['B','A']),event))


class LiveRegression(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE players(player_id,display_name);
        CREATE TABLE matches(match_id,local_date);
        CREATE TABLE player_match_minutes(match_id,player_id,club_id,minutes,participation_status);
        CREATE TABLE squad_observations(match_id,club_id,player_id);
        CREATE TABLE international_appearances(match_id,player_id INTEGER,represented_team_key,participation_status,minutes);
        CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key,duration_minutes);
        CREATE TABLE football_teams(team_key,display_name,team_type,level);
        CREATE TABLE international_acquisition_queue(match_id,url,provider);
        CREATE TABLE international_match_provider_ids(match_id,evidence_id,provider);
        CREATE TABLE persistent_source_evidence(evidence_id,source_url);
        INSERT INTO football_teams VALUES ('national:a','A','NATIONAL','SENIOR'),('national:b','B','NATIONAL','SENIOR');
        INSERT INTO international_matches VALUES ('n','2024-09-02','national:a','national:b',90),
          ('other','2024-09-02','national:a','national:b',90),('early','2024-07-02','national:a','national:b',90);
        INSERT INTO international_acquisition_queue VALUES
          ('n','https://www.skysports.com/football/a-v-b/teams/123456','Sky'),
          ('other','https://www.skysports.com/football/a-v-b/teams/123457','Sky');
        """)
        self.matrix = dict(units=[dict(club_id=2,unit='2024/25-H1',source_ready=True,data_accepted=True)])
        self.unit = '2:2024/25-H1'
        self.target = [7,'national:a','n','2024-09-02']

    def test_frozen(self):
        import inspect
        from ops.cloud.historical_workload.view import views
        f = dict(players=[dict(player_id=7,display_name='X')],management=[],eligibility=[],
                 club_fixtures=[dict(match_id='c',local_date='2024-09-01')],
                 club_appearances=[dict(match_id='c',player_id=7,club_id=2,minutes=61,participation_status='STARTER')],
                 national_fixtures=[],national_appearances=[])
        frozen = {self.unit:dict(facts=f,frozen_roster=dict(player_ids=[7,8]),events=[])}
        def run():
            kwargs = dict(frozen=frozen) if 'frozen' in inspect.signature(views).parameters else {}
            return views(self.db,self.matrix,[],{},**kwargs)[0][self.unit]
        self.assertEqual(set(run()),{'7','8'})
        self.db.executescript("""INSERT INTO matches VALUES ('c','2024-09-01'),('d','2024-09-08');
          INSERT INTO player_match_minutes VALUES ('c',7,2,61,'STARTER'),('d',7,2,13,'SUBSTITUTE_USED');""")
        self.assertEqual(run()['7']['knownClub'],74)
        self.assertEqual(run()['7']['Club'],0)

    def test_single_day(self):
        from ops.cloud.historical_workload.view import views
        self.db.execute("INSERT INTO international_appearances VALUES ('n',7,'national:a','STARTER',NULL)")
        v = views(self.db,self.matrix,[[2,7,'2024-07-01','2025-01-01','r']],{})[0]
        self.assertNotIn('early',[x[1] for x in v[self.unit]['7']['possible']])

    def test_null_minutes(self):
        self.db.execute("INSERT INTO international_appearances VALUES ('n',7,'national:a','STARTER',NULL)")
        a = dict(sky=[],missing=[[self.unit,['POSITIVE_PARTICIPATION_MINUTES',self.target]]],held=[])
        out = dict(panels=[],observations=[],fixtures=[],clubs=[])
        x = samples(a,out,self.db)['positive'][0]
        self.assertNotEqual(x['reason'],'FACT')
        self.assertTrue(x['found'])
        self.assertFalse(x['resolved'])

    def test_live(self):
        from unittest.mock import patch,MagicMock
        from pathlib import Path
        import time
        from ops.cloud.historical_workload import collect as mod
        url = 'https://www.skysports.com/football/a-v-b/teams/123456'
        task = [1,1,['lineup','n'],[[self.unit,'7',1,1]]]
        for old in ([],[[self.unit,['CALLUP_OR_COMPLETE_SHEET',self.target]]]):
            for cached in (False,True):
                service = MagicMock(bytes=0,deadline=time.monotonic()+50)
                service.client.calls,service.client.budget = 0,3
                service.max_bytes = 10000
                service.acquire.return_value.outcome = 'NOT_FOUND'
                stock = ({'t':Path('body')},{'t':[url]}) if cached else ({},{})
                with patch.object(mod,'HistoricalService',return_value=service),patch.object(mod,'EvidenceStore'),patch.object(mod,'sha',return_value='t'):
                    result = mod.collect(self.db,dict(missing=old,directories=[]),{},{},stock,Path('.'),{},
                                         [task,task],{},{})
                self.assertEqual(service.acquire.call_count,0 if cached else 1)
                if not cached:
                    self.assertEqual(service.acquire.call_args.args[0].target_url,url)

    def test_http_absence_is_scoped_to_the_dependency(self):
        from ops.cloud.historical_workload.collect import exhausted
        r = dict(status='UNAVAILABLE',reason='HTTP_404',dependency='a',tries=1)
        self.assertTrue(exhausted(r,'a'))
        self.assertFalse(exhausted(r,'b'))
        self.assertFalse(exhausted(dict(r,status='TEMPORARILY_FAILED',reason='timeout'),'a'))
        self.assertTrue(exhausted(dict(r,status='TEMPORARILY_FAILED',reason='timeout',tries=2),'a'))

    def test_dispatch_and_reopen(self):
        from unittest.mock import patch,MagicMock
        from pathlib import Path
        import time
        from ops.cloud.historical_workload import collect as mod
        from ops.cloud.historical_workload.engine import settle
        target = [[self.unit,'7',0,10,[['2024-07-01','2025-01-01']],'initial']]
        tasks = [[10,1,[kind,key],target] for kind,key in (
            ('calendar','national:a'),('lineup','n'),('minutes','n'),('history','7'),('management','7'))]
        service = MagicMock(bytes=0,deadline=time.monotonic()+50,max_bytes=10000)
        service.client.calls,service.client.budget = 0,0
        base = dict(missing=[],directories=[])
        def run(history):
            with patch.object(mod,'HistoricalService',return_value=service),patch.object(mod,'EvidenceStore'),patch.object(mod,'sha',return_value='t'):
                return mod.collect(self.db,base,history,{},({},{}),Path('.'),{},tasks,{},{})
        a = run({})
        self.assertEqual(len(a['tasks']),5)
        self.assertGreaterEqual(a['waiting'],1)
        service.client.budget = 5
        service.acquire.return_value.outcome = 'REDIRECT_REQUIRES_REVIEW'
        b = run(a)
        self.assertEqual(b['tasks']['lineup:n']['routes'],b['tasks']['minutes:n']['routes'])
        self.assertEqual(b['tasks']['minutes:n']['routes'][0][2],'REDIRECT_REQUIRES_REVIEW')
        output = dict(panels=[],fixtures=[],clubs=[],observations=[])
        result = settle(b,tasks,output,dict(covered=['7'],spells=[]),base)
        self.assertEqual(result['pending'],5)
        self.assertEqual(b['tasks']['history:7']['state'],'PROFILE_READ')
        self.assertEqual(b['tasks']['management:7']['state'],'PARTIAL')
        self.assertTrue(b['tasks']['calendar:national:a']['routes'])
        service.acquire.return_value.outcome = 'RETRY'
        c = run(b)
        self.assertTrue(c['ledger'])
        retained = run(c)
        self.assertFalse(retained['ledger'])
        settle(retained,tasks,output,dict(covered=['7'],spells=[]),base)
        self.assertEqual(retained['tasks']['lineup:n']['state'],'EXHAUSTED')
        self.assertEqual(retained['tasks']['lineup:n']['reopen'],'DEPENDENCY_OR_SOURCE_CHANGE')
        target[0][-1] = 'different'
        self.assertTrue(run(c)['ledger'])

    def test_damaged_snapshot(self):
        from ops.cloud.historical_workload.engine import verify_snapshot
        from squad_pipeline.international_store import digest
        w = dict(club_id=2,start='2024-07-01',end_exclusive='2025-01-01')
        f = dict(unit=w,player_ids=[7])
        fp = f['freeze_sha256'] = digest(f)
        facts = dict(players=[dict(player_id=7,display_name='A')],club_appearances=[],national_appearances=[])
        obj = dict(unit=w,unit_key=self.unit,original=dict(sha256='db'),frozen_roster=f,
                   facts=facts,facts_sha256=digest(facts),counts=dict(club_rows=0,national_rows=0),
                   original_acceptance=dict(frozen_union_sha256=fp))
        self.assertEqual(verify_snapshot(obj,self.unit,'db'),fp)
        f['player_ids'].append(8)
        with self.assertRaises(ValueError):
            verify_snapshot(obj,self.unit,'db')

    def test_routing_preserves_original_null_after_fill(self):
        from ops.cloud.historical_workload.view import views,destinations
        self.db.execute("INSERT INTO international_appearances VALUES ('n',7,'national:a','STARTER',46)")
        v = views(self.db,self.matrix,[[2,7,'2024-09-02','2024-09-03','p']],{})[0]
        def ledger(value):
            return dict(national=dict(facts=[['ADD','n','7','national:a','STARTER',value]]))
        with self.assertRaises(ValueError):
            destinations(self.db,v,ledger(45),v,retained=True)
        with self.assertRaises(ValueError):
            destinations(self.db,v,ledger(None),v)
        r = destinations(self.db,v,ledger(None),v,retained=True)['records'][0]
        self.assertEqual((r['original_minutes'],r['minutes'],r['reason']),(None,46,'INCLUDED'))

    def test_routing(self):
        from ops.cloud.historical_workload.view import views,destinations
        self.db.execute("INSERT INTO international_appearances VALUES ('n',7,'national:a','STARTER',46)")
        fields = dict(national=dict(facts=[['ADD','n','7','national:a','STARTER',46]]))
        v = views(self.db,self.matrix,[],{})[0]
        lost = destinations(self.db,v,fields,{})['records'][0]
        self.assertEqual((lost['reason'],lost['day']),('MISSING_ROSTER','2024-09-02'))
        v = views(self.db,self.matrix,[[2,7,'2024-09-02','2024-09-03','p']],{})[0]
        self.assertEqual(destinations(self.db,v,fields,{})['net'],46)
        self.assertEqual(destinations(self.db,v,fields,v)['net'],0)
        self.assertEqual(destinations(self.db,{},fields,v)['net'],-46)

    def test_affiliation_timestamp(self):
        from ops.cloud.historical_workload.view import views
        self.db.executescript("""
        CREATE TABLE national_affiliation_events(player_id,team_key,effective_from,observed_on,end_exclusive,evidence_id);
        INSERT INTO national_affiliation_events VALUES (7,'national:a','2024-09-02T00:00:00',NULL,NULL,'proof');
        """)
        v = views(self.db,self.matrix,[[2,7,'2024-07-01','2025-01-01','proof']],{})[0]
        self.assertEqual([r[0] for r in v[self.unit]['7']['possible']],['2024-09-02']*2)

class CurrentObligations(unittest.TestCase):
    def test_external_day_is_not_global(self):
        from ops.cloud.historical_workload.view import trace_scope
        rows=[dict(player_id='1',reason='MISSING_ROSTER',day='2024-07-0'+str(i),
                   match_id=i,evidence=str(i),follow=['management','1']) for i in range(1,5)]
        dated=dict(spells=[[2,1,'2024-07-03','2024-07-07','id','FIRST_TEAM']],covered=[],
                   external={'1':[[3,'2024-07-01','2024-07-04','LOAN_IN','a']]})
        trace_scope(rows,dated)
        low=[]
        q=schedule({},records=rows,reviews=low)
        self.assertEqual(len(q[0][3]),3)
        self.assertEqual([x['match'] for x in low],[2])
        dated['spells'][0][2]='2024-07-02'
        trace_scope(rows,dated)
        self.assertEqual(len(schedule({},records=rows)[0][3]),4)

    def test_observed_profile_still_needs_pages(self):
        from ops.cloud.historical_workload.history import demands
        tasks=dict(t=dict(kind='history',targets=[['8456:2024/25-H1','1',0,10,[['a','b']],'x']]))
        self.assertEqual(len(demands(tasks,{'1':dict(state='PARTIAL')},{'1':{'9'}})),1)

    def test_conflicting_clock_not_summed(self):
        from ops.cloud.historical_workload.history import join
        game=dict(provider_match_id='m',minutes=30)
        self.assertEqual(len(join([game,game])),1)
        self.assertIsNone(join([game,dict(game,minutes=9)])[0]['minutes'])
        self.assertIsNone(join([dict(game,minutes=None)])[0]['minutes'])

    def test_actions_when_no_new_minutes(self):
        from ops.cloud.historical_workload.plan import dispatch
        from ops.cloud.historical_workload.routes import describe
        queue=[[2,1,['history','7'],[['unit','7',1,2,[['a','b']],'map']]]]
        inv={}
        rules={'by_task':{'history:7':'A'}}
        live,_,steps=dispatch(queue,{},inv,rules,True)
        self.assertEqual(live,queue)
        old={'tasks':{'history:7':dict(state='PROFILE_READ',processed=inv['history:7'])}}
        self.assertFalse(describe(old,queue,steps)['pause'])
        self.assertTrue(describe(old,queue,dispatch(queue,old,{},rules,True)[2])['pause'])
        rules['by_task']['history:7']='new-page'
        self.assertEqual(dispatch(queue,old,{},rules,True)[0],queue)
        rules['by_task']['history:7']='A'
        queue[0][3][0][5]='updated'
        self.assertEqual(dispatch(queue,old,{},rules,True)[0],queue)

    def test_same_name_wrong_team_and_reverse_alias(self):
        from ops.cloud.historical_workload.facts import bound_person,evidence_index
        from unittest.mock import Mock,patch
        db=Mock()
        from unittest.mock import MagicMock
        db.execute.return_value=MagicMock()
        db.execute.return_value.fetchone.return_value=['d','A','B']
        row=dict(match='m',name='Alex',candidates=['1','2'],team='A',sha256='proof',day='d')
        self.assertEqual(bound_person(db,row,'1',{'B'}),'DATE_OR_SIDE_CONFLICT')
        self.assertEqual(bound_person(db,dict(row,sha256=None),'1'),'MISSING_MATCH_PROOF')
        with patch('ops.cloud.historical_workload.facts.dated_side',return_value={'B':{1}}):
            self.assertEqual(bound_person(db,row,'1'),'OPPOSING_SIDE')
        panel=dict(provider='FotMob',status='PARSED',native='123',teams=['B','A'],**row)
        self.assertFalse(evidence_index(db,dict(observations=[],panels=[panel]),{})[0])

    def test_resume_verified_page(self):
        from ops.cloud.historical_workload.history import walk
        from squad_pipeline.source_interface import EvidenceStore
        from unittest.mock import Mock,patch
        from pathlib import Path
        import tempfile,json
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve()
            target=dict(player='7',club=8456,native='77',start='2024-07-01')
            service=Mock()
            service.store=EvidenceStore(root)
            def page(d,c):
                return dict(matches=[dict(matchDate=dict(utcTime=d+'T00:00:00Z'))],previous=c)
            data=dict(data=dict(id='77',gender='male',initialMatchesPage=page('2025-01-01','https://pub.fotmob.com/p')))
            def fetch(req):
                payload=data if 'www.' in req.url else page('2024-07-01',None)
                return Mock(outcome='FOUND',artifact=service.store.import_body(req,json.dumps(payload).encode(),
                    dict(response_timestamp='2026-01-01',http_status=200)))
            service.acquire.side_effect=fetch
            with patch('ops.cloud.historical_workload.history.next_data',side_effect=json.loads),patch(
                    'ops.cloud.historical_workload.collect.national_rows',return_value=[]):
                first=walk(service,target,root/'index')
                self.assertEqual(first['state'],'WINDOW_REACHED')
                self.assertEqual(first,walk(service,target,root/'index',online=False))
                self.assertEqual(service.acquire.call_count,2)


    def test_page_failures_retain_observations(self):
        from ops.cloud.historical_workload.history import walk
        from squad_pipeline.source_interface import EvidenceStore
        from unittest.mock import Mock,patch
        from pathlib import Path
        import tempfile,json
        target=dict(player='7',club=8456,native='77',start='2024-07-01')
        def row(d):
            return dict(matchDate=dict(utcTime=d+'T00:00:00Z'))
        cursor='https://pub.fotmob.com/page'
        cases=[(dict(matches=[]),'EMPTY_PAGE'),
               (dict(matches=[row('2025-02-01')]),'CURSOR_MISSING'),
               (dict(matches=[row('2025-04-01')],previous=None),'OUT_OF_ORDER'),
               (dict(matches=[row('2025-02-01')],previous=cursor),'CURSOR_LOOP'),
               (dict(matches=[row('2025-02-01')],previous=None,playerId='6'),'UNVERIFIED_PAGE'),
               ('RATE_LIMITED','RATE_LIMITED'),('REPEATED','REPEATED_PAGE')]
        for page,issue in cases:
            with self.subTest(issue=issue),tempfile.TemporaryDirectory() as t:
                root=Path(t).resolve()
                service=Mock()
                service.store=EvidenceStore(root)
                data=dict(data=dict(id='77',gender='male',initialMatchesPage=dict(
                    matches=[row('2025-03-01')],previous=cursor)))
                def fetch(req):
                    if 'www.' not in req.url and page=='RATE_LIMITED':
                        return Mock(outcome='RATE_LIMITED',reason='429')
                    raw=data if 'www.' in req.url or page=='REPEATED' else page
                    return Mock(outcome='FOUND',artifact=service.store.import_body(req,json.dumps(raw).encode(),
                        dict(response_timestamp='2026-01-01',http_status=200)))
                service.acquire.side_effect=fetch
                with patch('ops.cloud.historical_workload.history.next_data',side_effect=json.loads),patch(
                        'ops.cloud.historical_workload.collect.national_rows',return_value=[1]):
                    result=walk(service,target,root/'index')
                self.assertEqual(result['state'],'PARTIAL')
                self.assertEqual(result['careers'],[1])
                self.assertIn(issue,str(result['errors']))

    def test_independent_page_games_preserve_unknown(self):
        from ops.cloud.historical_workload.collect import national_rows
        from unittest.mock import patch
        game=dict(id=123,teamId=1,opponentTeamId=2,opponentTeamName='Italy',
                  isHomeTeam=True,matchDate=dict(utcTime='2024-08-01T00:00:00Z'),
                  playedInMatch=True,leagueId=1)
        team=dict(participantId=7,teamId=1,team='France',startDate='2022-01-01')
        data=dict(id=7,gender='male',careerHistory=dict(careerItems={
            'national team':dict(teamEntries=[team])}))
        with patch('squad_pipeline.identity_sources.next_data',return_value=dict(data=data)):
            spells=national_rows(b'raw','7','7',dict(observed='2026-01-01',sha256='profile'),
                [(dict(sha256='older',url='url'),[game,game])])
        self.assertEqual(len(spells[0]['games']),1)
        self.assertEqual(spells[0]['games'][0]['page_sha256'],'older')
        self.assertIsNone(spells[0]['games'][0]['minutes'])


class WindowedWorkload(unittest.TestCase):
    def setUp(self):
        from ops.cloud import historical_discovery as d
        self.d=d
        self.event=dict(domain='N',level='SENIOR',teams=['a','b'],score='1-0',
                        competition='wc',kickoff='2025-01-01T23:45:00+00:00')

    def test_utc_midnight(self):
        self.assertEqual(self.d.physical(self.event,dict(self.event,kickoff='2025-01-02T00:45:00+01:00')),'ALIAS')

    def test_no_reverse(self):
        self.assertEqual(self.d.physical(self.event,dict(self.event,teams=['b','a'])),'CONFLICT')

    def test_level_and_unknown(self):
        self.assertEqual(self.d.physical(self.event,dict(self.event,level='U21')),'DISTINCT')
        self.assertEqual(self.d.physical(self.event,dict(self.event,kickoff=None)),'INSUFFICIENT')

    def test_loan_boundary(self):
        periods=[['1:u','2024-01-01','2024-01-22','FIRST_TEAM'],['1:u','2024-01-22','2024-02-01','LOAN']]
        self.assertIsNone(self.d.member(periods,'2024-01-22','1','C'))
        self.assertEqual(self.d.member(periods,'2024-01-21','1','C'),'1:u')

    def test_ambiguous_or_revoked(self):
        p=dict(source='s',side='a',number='2',player='p',unique=True,proof=['x'],method='VERIFIED_ID')
        for other in (dict(p,player='q'),dict(p,revoked=True)):
            self.assertIsNone(self.d.bind_person(self.d.numbers([p,other]),p))
        self.assertIsNone(self.d.bind_person(self.d.numbers([]),p))

    def test_unknown_and_fill(self):
        from ops.cloud.historical_workload.facts import decision
        self.assertEqual(decision(None,'1','STARTER',None),'PARTIAL')
        self.assertEqual(decision(('1','STARTER',None),'1','STARTER',45),'FILL')
        self.assertEqual(decision(('1','STARTER',46),'1','STARTER',45),'CONFLICT')

    def test_invalidate_one(self):
        from ops.cloud.historical_dependencies import select
        d=dict(bodies={'a':'1','b':'2'},directories=[dict(url='t',match_links=[
            dict(day='2025-01-01',url='a'),dict(day='2025-01-02',url='b')])])
        self.assertEqual(select(d,[['t','2025-01-01','2025-01-02']]),{'a':'1'})

    def test_equivalent_competitions(self):
        a=dict(self.event,day='2025-01-02',competition='FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup South America qualifying')
        b=dict(a,competition='OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL')
        self.assertEqual(self.d.resolve(a,{'a':a,'b':b}),'a')

    def test_incomplete_unrelated_game(self):
        self.assertEqual(self.d.physical(self.event,dict(self.event,teams=['c','d'],kickoff='')),'DISTINCT')

    def test_unknown_duration_known_exit(self):
        self.assertEqual(played(True,[['sub-off',{'base':58}]],None),('STARTER',58))
        self.assertEqual(played(False,[['sub-on',{'base':58}]],None),('SUBSTITUTE_USED',None))

    def test_score_normalization(self):
        from ops.cloud.historical_national import normal_score
        self.assertEqual(normal_score('3 : 2'),'3-2')
        self.assertEqual(normal_score('2 – 2 (4 : 3 pens)'),'2-2 (4-3 pens)')


class DetailStages(unittest.TestCase):
    def test_knockout_and_score(self):
        from ops.cloud import historical_national as nt
        from datetime import datetime
        self.assertEqual(nt.normal_score('2 – 1'),'2-1')
        for label in ('UEFA Nations League Quarter-final 2nd leg','CONCACAF Gold Cup Final','FIFA World Cup Finals - Round of 32'):
            self.assertTrue(nt.group_competition(label,datetime(2025,1,1)))
        self.assertIsNone(nt.group_competition('U21 International Friendly',datetime(2025,1,1)))


class CareerAndClock(unittest.TestCase):
    def test_delay(self):
        from ops.cloud.historical_national import historical_detail
        head='<h1>France v Spain, 17 March 2025</h1>'
        for a,b in [('Venue','Paris'),('Competition','International Friendly'),('Score','0-0')]:
            head+='<tr><td>'+a+'</td><td>'+b+'</td></tr>'
        item=dict(day='2025-03-17',teams=['France','Spain'],score='0-0',
                  url='https://www.11v11.com/matches/france-v-spain-17-march-2025-11/')
        raw=(head+' Kick-off: 9.00pm local. Kick-off delayed by ten minutes to 9.10pm local').encode()
        self.assertIn('20:10',historical_detail(raw,item,{'Paris':'Europe/Paris'})['kickoff'])
        with self.assertRaisesRegex(ValueError,'DETAIL_CLOCK'):
            historical_detail(raw.split(b' to 9')[0],item,{'Paris':'Europe/Paris'})

    def test_typed_profile(self):
        from ops.cloud.historical_dependencies import digest,upgrade,mask_games
        r=dict(pid='5',native='9',roster_name='Player Name',lo='2024-08-01',hi='2025-07-01',
               team='A',team_id='7',path='0',source='proof',games=[dict(kickoff='2025-01-05',minutes=None,played=False)])
        spells=dict(careers={'5':[r]})
        c,_=upgrade({},spells,digest(spells))
        self.assertEqual(c['careers'],spells['careers'])
        masked=mask_games(c['careers'],[dict(day='2025-01-05',teams=['A','B'])])
        self.assertEqual(masked['5'][0]['games_state'],'MASKED')
        self.assertFalse(masked['5'][0]['games'])
        with self.assertRaises(ValueError):
            upgrade({},spells,'bad')


class DiscoveryPaths(unittest.TestCase):
    def test_scoped_stadium_clock(self):
        from ops.cloud.historical_workload.collect import detail_zones
        from datetime import datetime
        from zoneinfo import ZoneInfo
        detail={'labels':{'Venue':['Prince Moulay Abdellah Stadium, Rabat']}}
        zone=detail_zones(detail,{})['Rabat']
        self.assertEqual(datetime(2026,1,1,tzinfo=ZoneInfo(zone)).utcoffset().total_seconds(),3600)
        self.assertFalse(detail_zones({'labels':{'Venue':['Unknown, Rabat']}},{}))

    def test_assignment_retry_keeps_other_keys(self):
        from ops.cloud.historical_workload.engine import followups
        first=dict(national=dict(facts=[['ADD','m',1,'t','STARTER',None],['ADD','m',2,'t','STARTER',90]]))
        update=dict(national=dict(facts=[['FILL','m','1','t','STARTER',71]]),club=dict(facts=[]))
        merged=followups(first,update)
        self.assertEqual(merged['national']['facts'],[update['national']['facts'][0],first['national']['facts'][1]])
        self.assertEqual(followups(merged,update),merged)

    def test_mixed_case_calendar_demands(self):
        from ops.cloud.historical_workload.collect import collect
        from unittest.mock import patch,MagicMock
        from pathlib import Path
        import time
        url='https://www.11v11.com/teams/france/tab/matches/season/2025/'
        db=sqlite3.connect(':memory:')
        db.executescript("""CREATE TABLE football_teams(team_key,display_name,team_type,level);
            INSERT INTO football_teams VALUES ('national:a','france','NATIONAL','SENIOR');
            CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key);
            CREATE TABLE international_acquisition_queue(match_id,url,provider);
            CREATE TABLE international_match_provider_ids(match_id,provider,evidence_id);
            CREATE TABLE persistent_source_evidence(source_url,evidence_id);""")
        service=MagicMock(bytes=0,deadline=time.monotonic()+40,max_bytes=800000)
        service.client.calls,service.client.budget=0,3
        service.acquire.return_value.outcome='UNAVAILABLE'
        tasks=[[2,1,('calendar',k),[['1:2024/25-H1','1',0,2,[['2024-09-01','2024-10-01']]]]]
               for k in ('national:a','career:France')]
        with patch('ops.cloud.historical_workload.collect.HistoricalService',return_value=service):
            out=collect(db,dict(directories=[]),{},{},{},Path('.'),
                        dict(windows=[[url,'2024-09-01','2024-10-01']]),tasks,{},{})
        self.assertEqual(len(out['requests']),1)
        self.assertEqual(len(out['requests'][0]['demands']),2)
        db.close()


class JoinedIdentity(unittest.TestCase):
    def test_alias(self):
        from ops.cloud.historical_workload.identity import team,person,key,madrid
        self.assertEqual(team('Türkiye'),team('Turkey'))
        self.assertEqual(person('Kim Min-Jae','South Korea'),person('Min Jae Kim','Korea Republic'))
        self.assertNotEqual(team('Turkey U21'),team('Turkey'))
        self.assertEqual(key('Çalhanoğlu'),key('Çalhanoglu'))
        self.assertIsNone(bind('Josè Doe',{'josedoe':{1,2}},{1},set(),{'josedoe':1}))
        self.assertEqual(madrid('2026-06-17T23:00:00Z'),'2026-06-18')

    def test_shootout(self):
        from ops.cloud.historical_workload.identity import score_header
        self.assertEqual(score_header('0 (4) Morocco'),(0,4,'Morocco'))

    def test_batch_owns_missing_parent_and_rolls_back(self):
        from contextlib import closing
        from ops.cloud.historical_workload.engine import begin_batch
        pid=-9007199254740997
        frozen={'unit':{'facts':{'players':[dict(player_id=pid,display_name='Test Player')],
                                'national_teams':[]}}}
        careers={str(pid):[dict(pid=pid,native='77',source='a'*64,path='rows/1',
                               roster_name='Test Player',team='Test',lo='2024-07-01',hi='2025-01-01')]}
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory=sqlite3.Row
            db.executescript("""
                CREATE TABLE players(player_id INTEGER PRIMARY KEY,display_name);
                CREATE TABLE verified_name_aliases(player_id,source_name);
                CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
                CREATE TABLE football_teams(team_key,display_name,level,team_type);
                CREATE TABLE football_team_provider_ids(provider,provider_team_id);
            """)
            with self.assertRaisesRegex(RuntimeError,'abort batch'),db:
                names,registry=begin_batch(db,frozen,careers,{},[])
                self.assertTrue(db.in_transaction)
                self.assertEqual(registry['created'],[str(pid)])
                self.assertEqual(names['names']['testplayer'],{pid})
                raise RuntimeError('abort batch')
            self.assertIsNone(db.execute('SELECT player_id FROM players').fetchone())
            for expected in ([str(pid)],[]):
                with db:
                    _,registry=begin_batch(db,frozen,careers,{},[])
                    self.assertTrue(db.in_transaction)
                    self.assertEqual(registry['created'],expected)
            self.assertEqual([r[0] for r in db.execute('SELECT player_id FROM players')],[pid])

    def test_regional_qualifier_equality_is_scoped(self):
        from ops.cloud.historical_workload.identity import competition
        name='FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup Asia 3rd round group B'
        self.assertEqual(competition(name,'2025-01-12'),'OFFICIAL_COMPETITION:FIFA_WCQ_AFC')
        self.assertEqual(competition(name,'2021-01-12'),name)
        self.assertNotEqual(competition(name+' U21','2025-01-12'),'OFFICIAL_COMPETITION:FIFA_WCQ_AFC')

    def test_sheet_tokens_and_simultaneous_dismissal(self):
        from ops.cloud.historical_workload.facts import swaps_from_text,exits
        players={'a':[('Al Lan','Starting lineup')],'b':[('Allan','Starting lineup')],
                 'c':[('Sam Lee','On the bench')]}
        self.assertEqual(swaps_from_text(['Sam Lee for Al Lan 69'],players),[('c','a',69)])
        self.assertEqual(swaps_from_text(['Sam Lee for A L Lan 69'],players),[])
        self.assertEqual(exits(players,['Sam Lee 75 Y','Sam Lee 84 Y','Sam Lee 84 R'],90),{'c':84})
        self.assertIsNone(exits(players,['Sam Lee 75 Y','Sam Lee 84 Y','Sam Lee 85 R'],90))
        self.assertIsNone(exits(players,['Allan 70 R'],90))

    def test_structured_profile_links_can_coexist_with_withdrawals(self):
        from ops.cloud.historical_workload.identity import withdrawn
        link=dict(proof=['a',dict(source=dict(sha256='b'),date=None)])
        self.assertFalse(withdrawn(link,set()))
        self.assertFalse(withdrawn(link,{'unrelated'}))
        for token in ('a','b'):
            self.assertTrue(withdrawn(link,{token}))

    def test_anchor_change_reopens_only_dependent_rows(self):
        from ops.cloud.historical_workload.identity import invalidated,withdraw_observations
        removed={'vanished'}
        anchor=dict(method='DUAL_REPORT',proof=['form','vanished','provider'])
        good=dict(method='DUAL_REPORT',proof=['form','independent','provider'])
        self.assertFalse(invalidated([anchor,good],removed))
        self.assertFalse(invalidated([],removed))
        a=dict(player='-20',day='2025-04-02',match='a',source='11v11',anchors=[anchor],outcome='ADD')
        b=dict(a,anchors=[good])
        material={'token':{'output':{'observations':[a,b]}}}
        self.assertEqual(len(withdraw_observations(material,removed)),1)
        self.assertEqual(a['outcome'],'DATED_EVIDENCE_REQUIRED')
        self.assertIsNone(a['player'])
        self.assertEqual(b['outcome'],'ADD')
        self.assertEqual(withdraw_observations(material,removed),[])

class StockProduction(unittest.TestCase):
    def test_loan_in_conflict_is_local(self):
        from ops.cloud.historical_workload.view import active
        from ops.cloud.historical_dependencies import upgrade,digest
        first=[8456,'2024-07-02','2025-01-06','LOAN_IN','a']
        second=[9772,'2024-09-02','2025-01-05','LOAN_IN','b']
        spells=dict(careers={},external={'1':[second]})
        old=dict(management={'1':[first]},careers={})
        new,_=upgrade(old,spells,digest(spells))
        events=new['management']['1']
        self.assertEqual(active(events,'2024-09-01')[8456],'LOAN_IN')
        self.assertEqual(active(events,'2024-09-10')[8456],'CONFLICT')
        self.assertEqual(active(events,'2025-01-05')[8456],'LOAN_IN')
        self.assertEqual(upgrade(new,spells,digest(spells))[0],new)
        self.assertEqual(old['management']['1'],[first])

    def test_korean_order_uses_same_count_and_candidate(self):
        from ops.cloud.historical_workload.identity import person
        from ops.cloud.historical_workload.facts import bind
        k=person('Min-jae Kim','Korea Republic')
        self.assertEqual(k,person('KIM Min-jae','South Korea'))
        for count,opposed,expected in [(1,set(),9),(2,set(),None),(1,{9},None)]:
            self.assertEqual(bind('KIM Min-jae',{k:{9}},{9},opposed,{k:count},'South Korea'),expected)

    def test_clocks_do_not_follow_frozen_order(self):
        from ops.cloud.historical_workload.view import separate_overlaps
        day='2026-06-28'
        a,b=([day,'N',m,v,'STARTER'] for m,v in [('x',45),('y',44)])
        info={('N',m):dict(time=day+'T00:30:00Z') for m in ['x','y']}
        for pair in ([a,b],[b,a]):
            kept,review=separate_overlaps(pair,{('N','x')},info,{})
            self.assertFalse(kept)
            self.assertEqual({r['other'][3] for r in review},{44,45})

    def test_delayed_kickoff_requires_explicit_evidence(self):
        from ops.cloud.historical_discovery import physical
        a=dict(domain='N',level='SENIOR',score='1-2',teams=['Germany','Portugal'],
               kickoff='2025-06-04T19:00:00Z',competition='UEFA_NATIONS_LEAGUE')
        b=dict(a,kickoff='2025-06-04T19:10:00Z')
        self.assertEqual(physical(a,b),'CONFLICT')
        self.assertEqual(physical(a,dict(b,delay_minutes=10)),'ALIAS')
        self.assertEqual(physical(a,dict(b,delay_minutes=9)),'CONFLICT')

    def test_inventory_covers_known_directory_and_every_month(self):
        from ops.cloud.historical_prepare import rank_windows
        links=[dict(day=f'2025-{i:02}-01',teams=['A','B'],url=str(i)) for i in range(1,13)]
        wins,_=rank_windows({},{},[dict(url='known',match_links=links)],dict(urls={r['url']:'t' for r in links}))
        self.assertEqual(len(wins),12)

    def test_frozen_projection_across_madrid_midnight(self):
        from ops.cloud.historical_workload.engine import compare_frozen
        from ops.cloud.historical_workload.identity import madrid
        raw=['2025-06-30','N','match',90,'STARTER']
        obj=dict(frozen_roster=dict(player_ids=[1]),facts=dict(
            national_fixtures=[dict(match_id='match',madrid_date=raw[0])],
            national_appearances=[dict(match_id='match',player_id=1,minutes=90,participation_status='STARTER')]))
        original=dict(baseline=[raw],frozen=True,dynamic=[],included=[raw],unattributed=[],supplementary=[])
        view={'1:a':{'1':original}}
        compare_frozen({'1:a':obj},view)
        day=madrid('2025-06-30T23:00:00Z')
        self.assertEqual(day,'2025-07-01')
        original['included']=[]
        view['1:b']={'1':dict(original,frozen=False,baseline=[],included=[[day,*raw[1:]]])}
        compare_frozen({'1:a':obj},view)
        view['1:b']['1']['included'][0][3]=89
        with self.assertRaisesRegex(ValueError,'FROZEN_VALUE'):
            compare_frozen({'1:a':obj},view)

    def test_sparse_archive_does_not_discard_current_events(self):
        from ops.cloud.historical_workload.view import merge_management
        recent=[1,'2026-09-03',None,'FIRST_TEAM','present']
        older=[1,'2025-09-03','2026-01-02','LOAN_IN','archived']
        rows=[recent]
        merge_management(rows,[older])
        merge_management(rows,[older])
        self.assertEqual(rows,[recent,older])
        with self.assertRaisesRegex(ValueError,'CURRENT_MANAGEMENT_CHANGED'):
            merge_management(rows,[[1,'2026-09-01',None,'FIRST_TEAM','present']])

    def test_zero_penalties_require_explicit_score(self):
        from ops.cloud.historical_workload.facts import shootout_matches
        heads=[(0,3,'Portugal'),(0,None,'Slovenia')]
        self.assertTrue(shootout_matches(heads,[None,'0-0','3','0','Portugal']))
        self.assertFalse(shootout_matches(heads,[None,'0-0','3','1','Portugal']))
        self.assertFalse(shootout_matches(heads,[None,'0-0','3','0','Slovenia']))

    def test_senior_competition_and_source_spelling(self):
        from ops.cloud.historical_national import group_competition
        from ops.cloud.historical_workload.identity import team
        from datetime import datetime
        self.assertEqual(team('Korea Rep'),team('Korea Republic'))
        self.assertNotEqual(team('Korea DPR'),team('Korea Rep'))
        self.assertEqual(group_competition('Kirin Challenge Cup',datetime(2025,11,14)),
                         'OFFICIAL_COMPETITION:KIRIN_CHALLENGE_CUP')
        self.assertIsNone(group_competition('Kirin Challenge Cup U19',datetime(2025,11,14)))
