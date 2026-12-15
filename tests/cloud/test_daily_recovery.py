import hashlib
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from ops.cloud.club_reconciliation import daily
from ops.cloud.retained_scope import records
from squad_pipeline.core import ROOT
from squad_pipeline.live_sources import Client


class DailyRecovery(unittest.TestCase):
    def setUp(self):
        self.end=datetime.now(timezone.utc)
        self.start=self.end-timedelta(days=3)
        self.client=Client('test',budget=160)
        self.client.blocked.add('www.uefa.com')
        self.client.calls=158

    def test_remaining_budget_and_scope(self):
        earlier=self.start-timedelta(days=4)
        report={'missed_window_catchup':[{'from_utc':earlier.isoformat()}]}
        def run(db,inputs,cfg,client):
            self.assertEqual(cfg['bounds'],(earlier,self.end))
            self.assertNotIn('extra',cfg)
            self.assertEqual(client.budget,160)
            self.assertEqual(client.fetch('https://www.uefa.com/','test')[0]['error'],'HOST_ACCESS_DENIED_THIS_RUN')
            client.calls+=2
            return [dict(status='OPEN')]
        with patch('ops.cloud.club_reconciliation.apply',side_effect=run):
            r=daily(None,self.client,report,[],{'max_requests':65,'extra':{}},self.start,self.end,'test')
        self.assertEqual((r['requests'],r['budget'],r['state']),(2,2,'OPEN'))

    def test_subcap_and_no_budget(self):
        with patch('ops.cloud.club_reconciliation.apply',return_value=[]) as call:
            daily(None,self.client,{},[],{},self.start,self.end,'test')
            call.assert_not_called()
            daily(None,self.client,{},[],{'max_requests':1},self.start,self.end,'test')
            self.assertEqual(self.client.budget,159)
            with self.assertRaises(ValueError):
                daily(None,self.client,{},[],{'max_requests':-1},self.start,self.end,'test')

    def test_same_run_captures_verify_digest_and_scope(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as parent:
            raw=Path(parent)/'body'
            raw.write_bytes(b'valid')
            row=dict(http_status=200,status='SUCCESS',url='https://example.org/',
                     path=str(raw.relative_to(ROOT)),sha256=hashlib.sha256(b'valid').hexdigest())
            self.assertEqual(list(records([row,row,dict(row,http_status=403)])),[(row,'valid')])
            raw.write_bytes(b'wrong')
            with self.assertRaisesRegex(ValueError,'HASH'):
                list(records([row]))
            with self.assertRaisesRegex(ValueError,'INVALID_SOURCE_BODY'):
                list(records([dict(row,path='../outside')]))
