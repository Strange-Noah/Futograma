import sqlite3
import unittest
from ops.cloud.historical_workload.facts import bind, decision, played, atomic
from ops.cloud.historical_workload.view import active, person, rolling
from ops.cloud.historical_workload.engine import delta, samples, schedule


class Workload(unittest.TestCase):
    def test_identity(self):
        label = 'One Name'
        args = ({'one name':{7}}, {7}, set(), {'one name':1})
        self.assertEqual(bind(label,*args),7)
        self.assertIsNone(bind(label,{'one name':{7,8}},*args[1:]))
        self.assertIsNone(bind(label,args[0],set(),{7},args[-1]))
        self.assertIsNone(bind(label,*args[:-1],{'one name':2}))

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
        for bad in (['8 72 R'],['8 33 Y','8 72 Y'],['unreadable']):
            self.assertFalse(closed_side(side,dict(ledger,Cards=bad),swaps))

    def test_dated_debut(self):
        from ops.cloud.historical_workload.facts import career_identity
        key = 'first last'
        r = dict(roster_name='First Last',lo='2024-07-05',hi='2025-01-31',team='Alpha',
                 native='4',source='x',path='career',games=[])
        def resolve(label,team,day):
            return career_identity(label,{label:{5}},{label:1},set(),team,day,None,'Alpha','Beta',{'5':[r]})[0]
        self.assertEqual(resolve(key,'Alpha','2024-09-01'),5)
        self.assertIsNone(resolve(key,'Beta','2024-09-01'))
        self.assertIsNone(resolve(key,'Alpha','2024-07-04'))
        r['roster_name'] = 'Single'
        self.assertIsNone(resolve('single','Alpha','2024-09-01'))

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
