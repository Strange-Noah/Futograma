import copy,unittest
from datetime import datetime,timezone
from ops.cloud.mac_coverage import boundary
from squad_pipeline.workload.authority import planned_window
from squad_pipeline.workload.membership import intervals,managed

class IntervalEvidence(unittest.TestCase):
    def setUp(self):
        self.row=dict(teamId=10,participantId=100,teamGender='male',hasUncertainData=False,
                      startDate='2026-07-03',active=True)
        self.d=dict(id=100,primaryTeam={'teamId':10},transfers=[],
                    careerHistory={'careerItems':{'senior':{'teamEntries':[self.row]}}})
    def period(self):
        return boundary(self.d,10,'2026-11-12','2026-07-01','2026-12-01')
    def test_mismatches(self):
        for k,v in [('participantId',101),('hasUncertainData',True),('teamGender','female'),('startDate','2026-11-20'),('active',False),('teamId',11)]:
            prior=self.row[k];self.row[k]=v
            with self.assertRaises(ValueError):self.period()
            self.row[k]=prior
    def test_loan(self):
        self.d['transfers']=[dict(fromClubId=11,toClubId=10,onLoan=True,transferDate='2026-07-04')]
        self.assertEqual(self.period()[:2],('2026-07-04','LOAN_IN'))
        self.d['transfers'].append(dict(fromClubId=10,toClubId=11,onLoan=True,transferDate='2026-07-17'))
        with self.assertRaises(ValueError):self.period()
    def test_competing(self):
        self.d['careerHistory']['careerItems']['senior']['teamEntries'].append(dict(self.row,teamId=11))
        with self.assertRaises(ValueError):self.period()
    def test_cutoff(self):
        self.assertEqual(planned_window(datetime.fromisoformat('2026-12-24T00:16:59+00:00'),[1]),planned_window(datetime.fromisoformat('2026-12-23T08:17:00+08:00'),[1]))
        self.assertNotEqual(planned_window(datetime.fromisoformat('2026-12-24T00:17:00+00:00'),[1]),planned_window(datetime.fromisoformat('2026-12-23T08:17:00+08:00'),[1]))
    def test_no_implicit_return(self):
        events=[dict(event_id='1',effective_from='2026-08-01',end_exclusive=None,status='LOAN_OUT',observed_on='2026-08-01',date_precision='DAY'),
              dict(event_id='2',effective_from='2026-08-02',end_exclusive='2026-09-03',status='FIRST_TEAM',observed_on='2026-12-22',date_precision='BOUNDED_SENIOR_INTERVAL')]
        self.assertFalse(managed(intervals(events,'2026-07-01','2027-01-01'),'2026-08-05'))

class Planning(unittest.TestCase):
    def test_batch_budget(self):
        from squad_pipeline.workload.evidence import Evidence
        from types import SimpleNamespace
        from unittest.mock import patch
        class Source(Evidence):
            def request(self,url,kind):
                if url!='cached':self.client.calls+=1
                return dict(sha256=url),b'x'
        e=Source(None,None,SimpleNamespace(calls=0,budget=100),'t')
        with patch('squad_pipeline.workload.evidence.attempted') as f:
            data=list(e.targeted({'cached':[(1,)],'a':[(2,),(3,)],'b':[(4,)]},1))
            self.assertEqual([x[0]['sha256'] for x in data],['cached','a'])
            self.assertEqual(e.served['a'][0],[2,3])
            self.assertEqual(f.call_count,1)
    def test_identity_before_minutes(self):
        from squad_pipeline.workload.resolve import Registry
        from collections import defaultdict
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('create table players(player_id integer, display_name text)')
            reg=Registry.__new__(Registry)
            reg.db=db
            reg.ids=defaultdict(set)
            reg.names={'example player':{100}}
            from squad_pipeline.workload.sources import norm
            n=norm('Example Player')
            reg.names={n:{100}}
            reg.squad_ids={('200','10'):(n,{100})}
            reg.members={(10,100):[dict(start='2026-07-01',end='2027-01-01')]}
            row=dict(name='Example Player',native='200',shirt='1')
            self.assertEqual(reg.person('FotMob',10,'m','2026-12-23',row,[]),100)
            db.execute("insert into players values(200,'Different')")
            with self.assertRaises(ValueError):reg.person('FotMob',10,'m','2026-12-23',row,[])
