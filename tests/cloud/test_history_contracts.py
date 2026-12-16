"""Regressions reduced to public competition attributes and synthetic identities."""
import unittest
from ops.cloud.historical_queue import Queue, task, Result, resume, eligible

class HistoricalContracts(unittest.TestCase):
    def test_no_charge_before_transport(self):
        for status,reason in [('RETRY','RATE_LIMITED'),('BLOCKED','ACCESS_RESTRICTED'),('DEFERRED','REQUEST_BUDGET')]:
            with self.subTest(reason=reason):
                job=task('DISCOVER_SOURCE','url',['same'])
                job['attempts']=1
                q=Queue()
                q.run(lambda:[job],{'DISCOVER_SOURCE':lambda t:Result(status,details=dict(attempted=False,reason=reason))},lambda q:None)
                self.assertEqual(q.tasks[job['task_id']]['attempts'],1)

    def test_resume_preserves_real_history(self):
        job=task('ACQUIRE_SOURCE','url',['same'])
        old=dict(job,status='RETRY',attempts=1,retry_after=100,
                 result=dict(details=dict(reason='PROVIDER_PAUSED_OR_BUDGET',attempted=False)))
        for now in (99,100,101):
            t=resume(job,{job['task_id']:old},now)
            self.assertEqual(t['attempts'],1)
            self.assertEqual(eligible(t,now),now>=100)

    def test_native_season_and_mapping(self):
        from ops.cloud.historical_scope import edition
        world=edition('FotMob','78','2024/25','2025')
        self.assertEqual(world['native_season'],'2025')
        self.assertEqual(world['canonical_edition'],'2025')
        self.assertEqual(edition('FotMob','134','2024/25','2024-2025','Coupe de France')['canonical_id'],141)
        with self.assertRaises(ValueError):edition('FotMob','78','2024/25','2024')
        with self.assertRaises(ValueError):edition('FotMob','134','2024/25','2024-2025','Wrong')
        with self.assertRaises(ValueError):edition('FotMob','47','2024/25','2025')

    def test_exclusion_requires_positive_scope(self):
        from ops.cloud.historical_coverage import complete_sheet
        for bad in ('INCOMPLETE','INCOMPLETE_SHEET','NOT_COMPLETE',None,''):
            self.assertFalse(complete_sheet(bad))
        self.assertTrue(complete_sheet('COMPLETE_SHEET'))

    def test_scope_requires_proof(self):
        from ops.cloud.historical_scope import applicability
        self.assertEqual(applicability([], '2024-07-01','2025-01-01',False),'UNPROVEN')
        self.assertEqual(applicability(['2025-01-05'],'2024-07-01','2025-01-01',True),'OUTSIDE_WINDOW')
        self.assertEqual(applicability(['2025-01-05'],'2025-01-01','2025-07-01',True),'APPLICABLE')
        self.assertEqual(applicability([], '2025-07-01','2026-07-01',True,not_held=True),'NOT_HELD')
