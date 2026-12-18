import hashlib
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from ops.cloud import pages_readiness as ready, software_pins as pins


class OrdinaryPins(unittest.TestCase):
    def setUp(self):
        self.sha='a'*40
        self.tree='b'*40
        self.ci=dict(id=17,run_number=2,head_sha=self.sha,status='completed',conclusion='success',
                     head_repository=dict(full_name='Strange-Noah/Futograma'),path='.github/workflows/ci.yml')
        self.review=dict(sha=self.sha,tree=self.tree,workflow=self.ci['path'],python='3.14',
                         run=17,conclusion='success',state='proposed')

    def test_draft_and_exact_gates(self):
        render=lambda run,review:pins.render(self.sha,self.tree,[run],review)
        files=render(self.ci,self.review)
        self.assertEqual(len(files),2)
        self.assertEqual(files['data-platform.yml']['on']['schedule'],[dict(cron='17 0 * * *')])
        for obj in files.values():
            self.assertEqual(obj['concurrency'],{'group':'futograma-data-authority-and-recovery',
                                                'cancel-in-progress':False,'queue':'max'})
            self.assertNotIn('push',obj['on'])
            self.assertEqual(json.loads(obj['env']['REVIEWED_SOFTWARE']),self.review)
            self.assertNotIn('__APPROVED_SHA__',json.dumps(obj))
        for run,review in [(dict(self.ci,head_sha=self.tree),self.review),
                           (dict(self.ci,conclusion='failure'),self.review),
                           (self.ci,dict(self.review,tree=self.sha)),
                           (self.ci,dict(self.review,state='revoked'))]:
            with self.assertRaises(ValueError):
                render(run,review)

    def test_no_mixed_pages_version(self):
        ref='${{ env.APPROVED_PAGES_SHA }}'
        job=lambda ref:dict(steps=[{'with':dict(ref=ref)}])
        flow=dict(env={},jobs=dict(publish=job(ref),health=job(ref)))
        pointer=dict(current=dict(version='one',code_commit=self.sha,database=dict(sha256='hash')))
        v=dict(data_commit=self.tree,sqlite_sha256='hash',data_version='one',code_commit=self.sha)
        body=json.dumps(dict(version=v,schema_version=3)).encode()
        manifest=dict(version=v,schema_version=3,browser_sha256=hashlib.sha256(body).hexdigest())
        args=(pointer,self.tree,manifest,body)
        approved=dict(self.review,state='approved')
        result=pins.pages(flow,approved,*args)
        self.assertEqual(result['env']['APPROVED_PAGES_SHA'],self.sha)
        with self.assertRaises(ValueError):
            pins.pages(flow,self.review,*args)
        with self.assertRaises(ValueError):
            pins.pages(flow,dict(approved,sha='c'*40),*args)
        flow['jobs']['health']=job('main')
        with self.assertRaises(ValueError):
            pins.pages(flow,approved,*args)

    @patch('ops.cloud.pages_readiness.time.sleep')
    @patch('ops.cloud.pages_readiness.urllib.request.urlopen')
    def test_authenticated_visibility(self,read,sleep):
        url='https://api.github.com/'
        row=dict(name='github-pages',expired=False,size_in_bytes=3)
        read.side_effect=[HTTPError(url,429,'',{'Retry-After':'8'},None),
                          io.BytesIO(json.dumps(dict(artifacts=[row])).encode())]
        ready.wait_visible(url,'example')
        self.assertEqual(sleep.call_args.args,(8,))
        self.assertEqual(read.call_args.args[0].get_header('Authorization'),'Bearer example')
        read.side_effect=HTTPError(url,403,'',{},None)
        with self.assertRaisesRegex(RuntimeError,'HTTP_403'):
            ready.wait_visible(url,'example')
        self.assertEqual(read.call_count,3)
        with self.assertRaises(ValueError):
            ready.ready([row,row])
