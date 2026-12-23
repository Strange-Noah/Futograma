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
