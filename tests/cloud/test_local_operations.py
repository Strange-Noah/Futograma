import copy
import json
import os
from datetime import date,timedelta
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ops.cloud import phase3_ci_gate, release_ops, software_pins
from ops.cloud.dispatch_workload import api
from ops.repository.local_ci import CHECKS, fingerprint, validate


class LocalEvidence(unittest.TestCase):
    def setUp(self):
        self.sha, self.tree = 'a'*40, 'b'*40
        evidence=dict(sha=self.sha,tree=self.tree,repository='Strange-Noah/Futograma',
                      python='3.14',tests=100,skipped=8,checks=list(CHECKS),test_log_sha256='c'*64)
        self.review=dict(source='local',state='approved',sha=self.sha,tree=self.tree,python='3.14',
                         conclusion='success',digest=fingerprint(evidence),evidence=evidence)
        self.context=dict(GITHUB_REPOSITORY='Strange-Noah/Futograma-data',GITHUB_REF='refs/heads/main',
                          GITHUB_EVENT_NAME='schedule')

    def test_software_pins_and_runtime(self):
        files=software_pins.render(self.sha,self.tree,[],self.review)
        self.assertEqual(list(files), ['data-platform.yml'])
        r=json.loads(files['data-platform.yml']['env']['REVIEWED_SOFTWARE'])
        self.assertNotIn('run',r)
        self.assertEqual(phase3_ci_gate.verify([],self.sha,self.tree,r,self.context,'3.14'),(r['digest'],'local'))
        for bad in [dict(GITHUB_REF='refs/heads/dev'),dict(GITHUB_EVENT_NAME='workflow_dispatch')]:
            with self.assertRaises(ValueError):
                phase3_ci_gate.verify([],self.sha,self.tree,r,dict(self.context,**bad),'3.14')

    def test_reject_forged_or_missing_evidence(self):
        for change in (dict(state='proposed'),dict(state='revoked'),dict(digest='c'*64),
                       dict(tree='d'*40),dict(sha='f'*40),dict(python='3.15'),dict(run=1)):
            with self.assertRaises(ValueError):
                validate(dict(self.review,**change),self.sha,self.tree,'3.14')
        for change in (dict(checks=['stdlib']),dict(tests=0),dict(skipped=100),
                       dict(sha='a'*39),dict(repository='unrelated'),dict(test_log_sha256='')):
            r=copy.deepcopy(self.review)
            r['evidence'].update(change)
            r['digest']=fingerprint(r['evidence'])
            with self.assertRaises(ValueError):
                validate(r,self.sha,self.tree,'3.14')

    def test_local_frontend_approval(self):
        from pages_samples import sample
        m,p,b=sample('c'*40,self.tree)
        flow=json.loads(Path('.github/workflows/pages.yml').read_bytes())
        r=software_pins.pages(flow,self.review,p,self.tree,m,b,runs=[],tree=self.tree)
        self.assertEqual(json.loads(r['env']['FRONTEND_REVIEW']),self.review)
        with self.assertRaises(ValueError):
            software_pins.pages(flow,self.review,p,self.tree,m,b+b' ',runs=[],tree=self.tree)

    @patch('subprocess.run')
    def test_network_dispatch_is_read_only(self, run):
        with self.assertRaises(PermissionError):
            api('POST','/dispatches',{})
        run.assert_not_called()

    def test_release_requires_local_approval_and_origin(self):
        a=SimpleNamespace(operation='promote',source_ref='acceptance/demo',apply=True,
                          expected_production_head='a'*40,expected_source_head='b'*40,
                          expected_code_sha='c'*40,expected_sqlite_sha256='d'*64,approval='')
        with patch.dict(os.environ,{'GITHUB_ACTIONS':''}):
            with self.assertRaises(RuntimeError):
                release_ops.check_input(a)
            a.approval='PROMOTE_REVIEWED_PHASE3'
            release_ops.check_input(a)
            a.source_ref='main'
            with self.assertRaises(RuntimeError):
                release_ops.check_input(a)
            a.operation='rollback'
            with self.assertRaises(RuntimeError):
                release_ops.check_input(a)
            a.approval='ROLLBACK_REVIEWED_PHASE3'
            release_ops.check_input(a)
        with patch.dict(os.environ,{'GITHUB_ACTIONS':'true'}), self.assertRaises(RuntimeError):
            release_ops.check_input(a)

    def test_stale_or_duplicate_snapshot(self):
        def entry(app,digest):
            return dict(code_commit=app,database=dict(sha256=digest))
        old=dict(current=entry(self.sha,'1'*64), previous=entry(self.sha,'0'*64))
        new=dict(current=entry(self.sha,'2'*64), previous=old['current'])
        self.assertEqual(release_ops.checked_parent(old,new,self.sha,False),new['current'])
        self.assertEqual(release_ops.checked_parent(old,old,self.sha,True),old['previous'])
        for bad in [dict(new,previous=old['previous']),dict(new,current=old['current']),
                    dict(new,current=entry('d'*40,'2'*64))]:
            with self.assertRaises(RuntimeError):
                release_ops.checked_parent(old,bad,self.sha,False)

    def test_daily_only_calendar(self):
        for name,job,slots,limit in [('ops/cloud/workflows/data-platform.json','operate','17 0',324),
                                    ('.github/workflows/pages.yml','publish','47 0,1,2',79)]:
            w=json.loads(Path(name).read_bytes())
            self.assertEqual(list(w['on']),['schedule'])
            self.assertNotIn('inputs.',json.dumps(w))
            self.assertNotIn('workflow_dispatch',json.dumps(w))
            self.assertEqual(w['env']['FUTOGRAMA_CLOUD_FROM'],'2027-01-01T00:00:00Z')
            condition=w['jobs'][job]['if']
            self.assertIn("github.event_name == 'schedule'",condition)
            self.assertIn(f"github.event.schedule == '{slots} 31 12 *' && fromJSON(github.run_number) > {limit}",condition)
            self.assertIn('20270101',w['jobs'][job]['steps'][1]['run'])
            def covered(d):
                return sum(1 for expr in w['on']['schedule'] if
                           expr['cron'] == slots+' '+('* 1-11 *' if d.month<12 else
                               '1-30 12 *' if d.day<31 else '31 12 *'))
            for offset in range(1462):
                self.assertEqual(covered(date(2026,12,31)+timedelta(days=offset)),1)
        self.assertEqual(list(Path('.github/workflows').glob('*.yml')), [Path('.github/workflows/pages.yml')])
