import json
import unittest
from datetime import datetime
from pathlib import Path

from ops.cloud.production_report import schedule_check
from squad_pipeline import international_retry, pending_matches
from squad_pipeline.production_reliability import timeline
from squad_pipeline.production_schedule import PLAN, cron


def run(i, when, **kw):
    return dict(id=i, created_at=when, event='schedule', head_branch='main',
                conclusion='success', **kw)


class ProductionClock(unittest.TestCase):
    def test_single_clock(self):
        def read(path):
            return json.loads(Path(path).read_text())
        for path, pages in [('ops/cloud/templates/daily.yml', False),
                            ('ops/cloud/workflows/data-platform.json', False),
                            ('.github/workflows/pages.yml', True)]:
            daily = cron(pages)
            if path.startswith('ops/cloud/templates/'):
                self.assertEqual(read(path)['on']['schedule'], [{'cron': daily}])
            else:
                clock = ' '.join(daily.split()[:2])
                self.assertEqual(read(path)['on'], {'schedule': [
                    {'cron': clock + ' ' + part} for part in ('* 1-11 *','1-30 12 *','31 12 *')]})
        self.assertEqual((cron(), cron(True)), ('17 0 * * *', '47 0,1,2 * * *'))
        self.assertEqual(PLAN['first_formal_run'], '2026-10-31T16:00:00+08:00')
        policy = read('ops/cloud/retry-policy.json')
        for key in ('daily_hour', 'daily_minute', 'timezone'):
            self.assertEqual(policy[key], PLAN[key])
        self.assertEqual([policy[k] for k in ('initial_hours', 'alternative_after_hours',
                                             'escalate_after_hours')], [24, 72, 168])

    def test_both_queues(self):
        for queue in (pending_matches, international_retry):
            for moment, day in [('00:16:59', 19), ('00:17:00', 20), ('08:00:00', 20)]:
                at = datetime.fromisoformat('2026-12-19T' + moment + '+00:00')
                self.assertEqual(queue.next_slot(at, queue.policy()),
                                 f'2026-12-{day}T00:17:00+00:00')

    def test_cutover(self):
        before = run(1, '2026-12-18T23:50:00Z')
        after = run(2, '2026-12-19T00:18:02Z')
        self.assertEqual(timeline(before)['expected_trigger'], '2026-12-18T08:00:00+00:00')
        self.assertEqual(timeline(after)['pre_creation_delay_seconds'], 62)
        self.assertEqual(schedule_check(after, [before])['state'], 'OBSERVED')
        late = dict(after, schedule='0 8 * * *')
        self.assertEqual(timeline(late)['expected_trigger'], timeline(before)['expected_trigger'])
        self.assertEqual(schedule_check(late, [before])['state'], 'AMBIGUOUS_SLOT')
        self.assertIsNone(timeline(dict(before, schedule=cron()))['expected_trigger'])
        self.assertIsNone(timeline(dict(after, run_attempt=2))['expected_trigger'])
        self.assertIsNone(timeline(dict(after, event='workflow_dispatch'))['expected_trigger'])

    def test_real_gap_and_exclusions(self):
        a = run(1, '2026-12-17T14:47:01Z')
        b = run(2, '2026-12-18T08:01:00Z')
        c = run(3, '2026-12-19T00:17:01Z')
        rows = [a, dict(b, event='workflow_dispatch'), dict(b, head_branch='other'),
                dict(b, run_attempt=2)]
        self.assertEqual(schedule_check(c, rows)['missing_visible_slots'], 1)

    def test_pages_lower_bound(self):
        for stamp, delay in [('2026-12-18T10:30:02Z', 2), ('2026-12-19T01:47:03Z', 3)]:
            result = timeline(run(1, stamp, path='.github/workflows/pages.yml'))
            self.assertEqual(result['pre_creation_delay_seconds'], delay)
            self.assertIn('ORIGIN_UNKNOWN', result['attribution'])
