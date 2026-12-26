import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from ops.cloud.historical_workload import online
from ops.cloud.historical_feed import redirect,collect
from ops.cloud.historical_gateway import LIMITS


class FeedTests(unittest.TestCase):
    def test_public_scope(self):
        url='https://pub.fotmob.com/prod/db/api/player/123/matches?before=1750000000&teamId=&leagueId='
        self.assertEqual(online.resource(url),'cursor')
        for bad in (url+'&a=b',url.replace('pub.', 'pub.x.'),url.replace('175','135'),
                    'http://www.fotmob.com/match/8','https://www.fotmob.com/match/3?next=a',
                    'https://www.fotmob.com@x.io/players/232'):
            self.assertIsNone(online.resource(bad))

    def test_exact_canonical_redirect(self):
        url=online.FM+'match/12'
        self.assertEqual(redirect(url,'/matches/a-vs-b/x#12'),online.FM+'matches/a-vs-b/x#12')
        for other in ('//different.example/matches/a-vs-b/x#12','/matches/a-vs-b/x#23','/api/match/12'):
            self.assertIsNone(redirect(url,other))

    def test_first_credit_fills_and_retractions(self):
        def row(n):return ['u','p','d','N','m',n,'STARTER']
        ledger={}
        def change(b,a):
            return online.account(ledger,b,a,dict(run=str(len(ledger.get('runs',{}))),
                   plan=[],wire=[],eligible=0,records=[],holds={}))
        s={'a':row(77),'b':row(None),'c':row(0)}
        t={'a':row(78),'b':row(53),'c':row(10),'d':row(45)}
        r=change(s,t)
        self.assertEqual((r['first'],r['net']),(98,109))
        self.assertEqual(change(t,{})['total'],0)
        self.assertEqual(change({},s)['first'],0)
        replay=change(s,t)
        self.assertEqual((replay['first'],replay['total']),(0,98))

    def test_alias_and_attempt(self):
        self.assertEqual(online.key('https://www.skysports.com/football/a-vs-b/teams/123'),
                         online.key('https://www.skysports.com/football/c-vs-d/teams/123'))

    def test_empty_reopen_binding(self):
        with TemporaryDirectory() as w:
            cap=dict(mode='GET',limits=LIMITS,run_id='test')
            first=collect(Path(w),[],cap,{})
            self.assertEqual(first,collect(Path(w),[],cap,{}))
            self.assertRaises(ValueError,collect,Path(w),[],dict(cap,plan='change'),{})

    def test_unbound_cannot_read(self):
        with TemporaryDirectory() as w:
            self.assertRaises(ValueError,collect,Path(w),[dict(url=online.FM+'match/1',questions=[])],
                              dict(run_id='test',mode='GET'),{})

    def test_event_overrides_only_inferred_sky_extreme(self):
        from ops.cloud.historical_workload.adjudicate import event_clock
        sub=dict(provider='FotMob',status='SUBSTITUTE_USED',minutes=31,
                 events=dict(stat=31,role='SUBSTITUTE_USED',swap=dict(minute=59)))
        prior=dict(provider='SKY_DERIVED',status='UNUSED_SUBSTITUTE',minutes=0)
        self.assertEqual(event_clock([1],[prior,sub]),sub)
        for change in [dict(provider='RETAINED_ACCEPTED'),dict(minutes=13)]:
            self.assertIsNone(event_clock([1],[dict(prior,**change),sub]))
        self.assertIsNone(event_clock([1],[prior,dict(sub,events=None)]))
        self.assertIsNone(event_clock([1],[prior,sub,dict(sub,minutes=50)]))

    def test_correction_is_not_gain(self):
        g=online.account({}, {},{'k':['u','p','d','N','m',31,'SUBSTITUTE_USED']},
            dict(run='a',plan=[],wire=[],eligible=0,records=[],holds={}),
            {'u':{'p':dict(clock_review=[dict(match='m',reason='SKY_DERIVATION_REPLACED')])}})
        self.assertEqual((g['first'],g['net']),(0,31))


class MaterialTests(unittest.TestCase):
    @staticmethod
    def item(n,route,targets,seconds=4):
        return dict(key='report:'+str(n),route=route,state='OPEN',cost=[1,seconds],
                    url=online.FM+'match/'+str(n),number=1,questions=['lineup:x'],
                    version='1',dependency='v',targets={k:dict(minutes=v,probability=1,primary=False)
                                                      for k,v in targets.items()})

    def test_overlap_and_separate_constraints(self):
        a=self.item(1,'club',{'x':80,'y':70})
        b=self.item(2,'club',{'x':80,'z':5})
        c=self.item(3,'report',{'j':60})
        picked=online.choose([b,c,a],3,requests=3)
        self.assertEqual([x['key']for x in picked],['report:1','report:3'])
        self.assertEqual([r['reserved'] for r in picked],[[2,8],[1,4]])
        self.assertEqual(online.choose([a],1,seconds=7),[])
        self.assertEqual(online.choose([a],1,requests=1),[])
        self.assertEqual(online.choose([a,b,c],3)[2]['expected'],5)
        self.assertEqual(online.choose([a,dict(a,key='repeat')],2)[0]['expected'],150)
        self.assertEqual(len(online.choose([a,dict(a,key='repeat')],2)),1)

    def test_local_backoff_and_reopening(self):
        i=self.item(1,'club',{'x':50})
        hist=dict(history={'report:1':[dict(i,status='UNAVAILABLE',retry=80)]})
        self.assertEqual(online.eligibility(i,hist,79),'BACKOFF')
        self.assertEqual(online.eligibility(i,hist,80),'RETRY')
        self.assertEqual(online.eligibility(dict(i,key='report:2'),hist,79),'OPEN')
        hist['history'][i['key']].append(dict(i,status='UNAVAILABLE',retry=95))
        self.assertEqual(online.eligibility(i,hist,96),'EXHAUSTED')
        hist['history'][i['key']][-1].update(status='CAPTURED')
        self.assertEqual(online.eligibility(i,hist,96),'USED')
        self.assertEqual(online.eligibility(dict(i,dependency='new'),hist,96),'LOCAL')
        self.assertEqual(online.eligibility(dict(i,version='2'),hist,96),'NEW_VERSION')
        hist['blocked']=['www.fotmob.com']
        self.assertEqual(online.eligibility(dict(i,version='2'),hist,97),'RESTRICTED')

    def test_actual_trace_resume_and_stale(self):
        from unittest.mock import patch
        a=self.item(12,'club',{'x':77})
        b=self.item(13,'report',{'x':5})
        calls=[]
        def wire(self,url):
            calls.append(url)
            self.state['log'].append(dict(url=url,status=404,time=1,end=2))
            return dict(code=404)
        with TemporaryDirectory()as w,patch('ops.cloud.historical_feed.Meter.fetch',wire):
            f=Path(w);cap=dict(mode='GET',limits=LIMITS,run_id='test')
            plan=dict(items=[a,b])
            selection=online.choose(plan['items'],2)
            r=collect(f,selection,cap,{})
            self.assertEqual(r,collect(f,selection,cap,{}))
            self.assertEqual(calls,[online.FM+'robots.txt',online.FM+'match/12'])
            ledger={'history':{}}
            r.update(origin=online.digest(plan),limit=2)
            self.assertRaises(ValueError,online.receive,f,ledger,dict(r,origin='stale'),plan)
            self.assertRaises(ValueError,online.receive,f,ledger,dict(r,records=[dict(r['records'][0],number=3)]),plan)
            self.assertRaises(ValueError,online.receive,f,ledger,dict(r,wire=r['wire']+[dict(url=b['url'])]),plan)
            online.receive(f,ledger,r,plan)
            self.assertRaises(ValueError,online.receive,f,ledger,r,plan)

    def test_empty_scope_and_same_day_partial(self):
        import sqlite3
        from ops.cloud.historical_workload.demand import directories,club_routes
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE matches(competition_id,home_id,away_id,local_date,match_id,kickoff,scheduled_kickoff,result);
        CREATE TABLE squad_observations(match_id,club_id,player_id,role);
        CREATE TABLE player_match_minutes(match_id,club_id,player_id,participation_status,minutes);""")
        u='9847:2024/25-H1'
        inp=dict(matrix=dict(units=[dict(club_id=9847,unit=u.split(':')[1],data_accepted=False)]))
        self.assertIn(online.FM+'teams/9847/fixtures',[x[1]for x in directories(db,inp)])
        self.assertEqual(online.key(online.FM+'teams/9847/fixtures'),'team:9847')
        db.executescript("""INSERT INTO matches VALUES(1,9847,2,'2024-09-01','m','2024-09-01T10:00:00Z',NULL,'1 - 0');
        INSERT INTO squad_observations VALUES('m',9847,7,'starters'),('m',9847,8,'bench');
        INSERT INTO player_match_minutes VALUES('m',9847,7,'STARTER',NULL),('m',2,5,'STARTER',90);""")
        inp['calendar_index']=dict(leads={online.FM+'match/'+n:[dict(unit=u,fixture=dict(home={'id':9847},
            away={'id':2},provider_match_id=n,competition_key='1',kickoff='2024-09-01T'+t+':00:00Z'))]
            for n,t in [('1','10'),('2','18')]})
        one,two=club_routes(db,inp,{u})[0].values()
        self.assertEqual((one[2],two[2]),('m','catalogue:2'))
        self.assertEqual(one[1][0]['gaps'],[['minutes',7],['use',8]])
        self.assertEqual(two[1][0]['gaps'],[['sheet',None]])
        inp['calendar_index']['leads'][online.FM+'match/1'][0]['fixture'].update(
            kickoff='2024-09-01T10:00:01Z',score='1-0')
        self.assertEqual(club_routes(db,inp,{u})[0][online.FM+'match/1'][2],'m')

    def test_span_partition_and_credit(self):
        from ops.cloud.historical_workload.demand import management_targets
        period=['2025-01-01','2025-02-01','UNKNOWN','UNKNOWN']
        rows=[['2025-01-'+str(n),'N',str(n),45,'STARTER']for n in (10,11,12,18,19,20,21)]
        views={'1:H':{'p':dict(periods=[period],unattributed=rows+rows,management=[])}}
        outside={'p':[['2','2025-01-11','2025-01-18','LOAN_IN','proof']]}
        spans,low=management_targets(views,outside,[],{'19'},{('p','N',x[2]):x[2] for x in rows})
        self.assertEqual([[r['key']for r in s] for s in spans],[['10'],['11'],['18'],['20','21']])
        self.assertEqual([r['key']for r in low],['12'])

    def test_date_specific_not_current_club(self):
        from ops.cloud.historical_workload.collect import senior_days,periods
        main=dict(teamId=9825,participantId=9,teamGender='male',team='Arsenal',hasUncertainData=False,
                  startDate='2024-01-01',endDate='2024-12-31',active=False)
        internal=dict(main,teamId=20,team='Arsenal U18')
        future=dict(main,teamId=30,team='Other',startDate='2026-07-01',endDate=None)
        anchor=[('2024-04-02',9825,'a')]
        def check(rows,primary):
            return senior_days(rows,'9','2025-04-01',anchor,{'2024-04-01'},primary)
        self.assertEqual(check([main,internal,future],dict(teamId=30)),[[9825,'2024-04-02','2024-04-03',['a']]])
        self.assertFalse(check([main,dict(internal,team='Other U18')],dict(teamId=30)))
        open_entry=dict(main,active=True,endDate=None)
        self.assertEqual(len(check([open_entry],dict(teamId=20,teamName='Arsenal U18'))),1)
        self.assertFalse(check([open_entry],dict(teamId=20,teamName='Other U18')))
        data=dict(id=9,gender='male',careerHistory={'careerItems':{'senior':{'teamEntries':[
            dict(main,transferType={'text':'back from loan'})]}}})
        self.assertEqual(periods(data,'9','2026-01-01',{9825})[0][-1],'FIRST_TEAM')

    def test_team_scope_and_compatible_clocks(self):
        from ops.cloud.historical_workload.identity import national_label
        from ops.cloud.historical_workload.facts import reported_role
        self.assertEqual(national_label('Ireland U21','U21'),national_label('Republic of Ireland','U21'))
        self.assertNotEqual(national_label('Ireland','SENIOR'),national_label('Northern Ireland','SENIOR'))
        self.assertIsNone(national_label('Norway U21','SENIOR'))
        self.assertEqual(reported_role(dict(state='EXACT_STAT',role='STARTER',minutes=79),[74],90),('STARTER',79))
        self.assertRaises(ValueError,reported_role,dict(state='EXACT_STAT',role='STARTER',minutes=79),[73],90)
