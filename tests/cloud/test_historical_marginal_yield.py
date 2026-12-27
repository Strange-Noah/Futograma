"""Independent scheduling cases. No historical data or network calls."""
from collections import defaultdict
import sqlite3
import unittest

from ops.cloud.historical_workload import coverage, discovery, online, plan


class YieldTests(unittest.TestCase):
    def test_calendar_costs_and_credit_follow_actual_parent(self):
        parent=dict(route='directory',url='first',status='CAPTURED',sha256='a',
                    explore=True,cost=[1,2])
        other=dict(parent,url='second',sha256='b',explore=False,cost=[1,3])
        report=dict(route='eleven',url='game',directory='second',status='CAPTURED',
                    sha256='c',cost=[1,5])
        retry=dict(parent,status='UNAVAILABLE',cost=[1,1])
        ledger=dict(history={'a':[retry,parent],'b':[other],'c':[report]},
                    attempts={'a':parent,'b':other,'c':report},
                    books={'prior':dict(credited={'k':['unit','p','day','N','g',67]},
                                        origin={'k':dict(sources=['c'])})})
        result=online.calendar_yields(ledger)
        self.assertEqual(result['opponent'],dict(calls=2,minutes=0,seconds=3,downstream=0))
        self.assertEqual(result['directory']['downstream'],67)
        self.assertEqual(result['directory']['calls'],1)
        report['directory']='first'
        self.assertEqual(online.calendar_yields(ledger)['opponent']['downstream'],67)
        ledger['books']['prior']['credited'].clear()
        self.assertEqual(online.calendar_yields(ledger)['opponent']['downstream'],0)

    def test_large_anchor_set_cannot_outbid_one_real_gap(self):
        broad={'scope:'+str(i):dict(minutes=75,primary=True,probability=.04) for i in range(20)}
        page=dict(targets=broad,explore=True,dependency='v',state='OPEN')
        plan.price_targets(page,1,'opponent',{})
        self.assertAlmostEqual(sum(75*x['probability'] for x in broad.values()),3)
        broad['game']=dict(minutes=60,probability=.2,primary=False)
        plan.price_targets(page,1,'national-team',{})
        self.assertEqual(set(page['targets']),{'game'})
        self.assertEqual(page['targets']['game']['probability'],.2)

    def test_unseen_repeats_do_not_hide_a_known_starter(self):
        targets={str(i):dict(minutes=50,probability=.2,unseen=True) for i in range(8)}
        targets['starter']=dict(minutes=50,probability=.6)
        plan.price_targets(dict(targets=targets,dependency='d',state='OPEN'),1,'report',{})
        self.assertEqual(targets['starter']['probability'],.6)
        self.assertAlmostEqual(sum(x['probability'] for x in targets.values()),.61)
        other=dict(targets={'q':dict(minutes=50,probability=.08,unseen=True)},dependency='q',state='OPEN')
        plan.price_targets(other,1,'directory',{})
        self.assertEqual(other['targets']['q']['probability'],.08)

    def test_missing_clock_is_not_an_identity_gap(self):
        rows=[dict(role='STARTER',sha256='a',native=str(i)) for i in range(11)]
        rows.append(dict(role='LISTED',sha256='a',native='sub'))
        view=dict(links=[['home','2025-01-01','2026-01-01']],stages={'m':'NOT_SEEN'})
        def need():
            return coverage.needs_sheet({('m','home'):rows},'m',['home','away'],'p',view,'2025-02-01','lineup')
        self.assertEqual(need(),'unseen')
        rows[0]['sha256']='other'
        self.assertEqual(need(),'events')
        rows[0].update(sha256='a',candidates=['p'])
        self.assertEqual(need(),'identity')
        view['stages']['m']='MINUTES'
        self.assertEqual(need(),'minutes')
        view['stages']['m']='LISTED'
        self.assertEqual(need(),'participation')

    def test_probable_duplicate_is_only_a_planning_hint(self):
        game=dict(teams=['Alpha','Example Islands'],score='1-0',day='2025-04-03')
        index={(0,'alpha','1-0'):[('2025-04-04','x','example')]}
        self.assertEqual(coverage.likely_coverage(game,index,{}),'x')
        for change in [dict(score='2-0'),dict(day='2025-04-06'),
                       dict(teams=['Example Islands','Alpha']),dict(teams=['Alpha','Example U21'])]:
            self.assertIsNone(coverage.likely_coverage(dict(game,**change),index,{}))
        index[0,'alpha','1-0'].append(('2025-04-03','y','example'))
        self.assertIsNone(coverage.likely_coverage(game,index,{}))
        self.assertEqual(game['teams'],['Alpha','Example Islands'])

    def test_opponent_calendar_requires_both_dated_ids(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE football_teams(team_key,display_name,team_type,level);
            CREATE TABLE football_team_provider_ids(team_key,provider_team_id,valid_from,end_exclusive,provider,evidence_id);
            INSERT INTO football_teams VALUES ('h','Alpha','NATIONAL','SENIOR'),('a','Bravo','NATIONAL','SENIOR');
            INSERT INTO football_team_provider_ids VALUES ('h','10','2024','2026','FotMob','a'),('a','20','2024','2026','FotMob','b');
        """)
        class Fields:
            paths={'token':True}
            def read(self,*args):
                return dict(matches=[dict(home=dict(id=10,name='Alpha'),away=dict(id=20,name='Bravo'),
                    kickoff='2025-04-23T20:00Z',competition_key='55',provider_match_id='456',source_path='row')])
        inp={'captures':{'https://www.fotmob.com/teams/20/fixtures':'token'}}
        def result():
            return discovery.national_index(db,inp,Fields(),set())
        self.assertEqual(set(result()),{'alpha','bravo'})
        self.assertNotIn('player',result()['alpha'][0])
        queue=defaultdict(list)
        window=['2025-02-01','2025-06-01']
        x=dict(player='p',periods=[[*window,'FIRST_TEAM']],priority=50)
        discovery.national_questions(result(),{'alpha':[window]},x,'unit',3,queue)
        self.assertEqual(list(queue),[('lineup','fotmob:456')])
        row,=queue['lineup','fotmob:456']
        self.assertEqual(row[1],'p')
        self.assertEqual(row[6]['ids'],['10','20'])
        self.assertNotIn('minutes',row[6])
        db.execute("UPDATE football_team_provider_ids SET end_exclusive='2025-04-23' WHERE team_key='h'")
        self.assertEqual(set(result()),{'bravo'})
        db.execute("UPDATE football_team_provider_ids SET end_exclusive='2026'")
        db.execute("INSERT INTO football_team_provider_ids VALUES('h','12','2024','2026','FotMob','x')")
        self.assertEqual(set(result()),{'bravo'})
        self.assertEqual(discovery.national_index(db,inp,Fields(),{'token'}),{})

    def test_schedule_horizon_counts_distinct_pages_only(self):
        lead=dict(url='a',day='2025-08-01')
        rows={'alpha':[lead],'bravo':[lead]}
        self.assertIsNone(discovery.team_horizon(rows))
        rows['bravo'].append(dict(url='b',day='2025-07-03'))
        self.assertEqual(discovery.team_horizon(rows),'2025-07-03')

    def test_pending_summary_debits_other_unit_once(self):
        views={u:{'p':dict(unattributed=[['d','N','x',77,'STARTER'],['d','C','z',0,'LISTED']])}
               for u in ('a','b')}
        keys={('p','N','x'):'key'}
        group=[[dict(unit='b',key='key',reason='IDENTITY_REQUIRED')]]
        info=coverage.management_summary(views,keys,set(),{'b'},group,[])
        self.assertEqual(info,{'DUPLICATE':dict(rows=1,minutes=77),
                               'IDENTITY_REQUIRED':dict(rows=1,minutes=77)})
        paid=coverage.management_summary(views,keys,{'key'},{'b'},group,[])
        self.assertEqual(paid,{'PREVIOUSLY_ACCOUNTED':dict(rows=2,minutes=154)})
