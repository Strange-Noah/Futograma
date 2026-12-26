import unittest,importlib.util,sys,tempfile,json,zipfile
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
# Test the actual control source. The installed application resides in a
# separate checkout on the operator host. Synthetic tests use the CI import path.
spec=importlib.util.spec_from_file_location("daily_control",ROOT/'ops/cloud/mac_daily.py')
d=importlib.util.module_from_spec(spec)
with patch.object(sys,'path',sys.path.copy()):spec.loader.exec_module(d)

class RecoveryTest(unittest.TestCase):
    def test_lost_reply(self):
        refs=['original']
        def put():
            refs.append('child')
            raise OSError('disconnected')
        d.reconcile_ref(lambda:refs[-1],put,'original','child')
        with self.assertRaises(ValueError):d.reconcile_ref(lambda:refs[-1],put,'original','other')
        self.assertEqual(refs,['original','child'])
    def test_ambiguous_write(self):
        with self.assertRaises(OSError):d.reconcile_ref(lambda:'old',lambda:(_ for _ in ()).throw(OSError()),'old','new')
    def test_after_commit(self):
        self.assertEqual(d.status_of(True,None,'x',False,False),'settled')
        self.assertEqual(d.status_of(True,None,'x',False,True),'pending_readback')
        self.assertEqual(d.status_of(True,None,'x',True,True),'complete')
        self.assertEqual(d.status_of(False,None,'x',False,False),'unclaimed')
        self.assertEqual(d.status_of(False,{'run':'x'},'x',False,False),'in_flight')
        with self.assertRaises(ValueError):d.status_of(False,{'run':'y'},'x',False,False)
    def test_receipt_order_and_date(self):
        self.assertFalse(d.latest_ok('2026-12-24',{'control':{'day':'2026-12-26'}}))
        r=dict(version='same',as_of='2026-12-25')
        self.assertEqual(d.delivery_mode(r,'2026-12-26','same'),'send')
        self.assertEqual(d.delivery_mode(r,'2026-12-25','same'),'verify')
        with self.assertRaises(ValueError):d.delivery_mode(r,'2026-12-24','same')
        with self.assertRaises(ValueError):d.delivery_mode(r,'2026-12-26','other')
    def test_proof(self):
        e={'name':'x'}
        v={'business_changed':False,'candidate':'not-formal'}
        self.assertEqual(d.proof(v,e),d.key(v,e))
        self.assertNotEqual(d.proof(v,e),d.proof(dict(v,transport=True),e))
        self.assertEqual(d.proof(dict(v,business_changed=True),e),'not-formal')
    def test_bad_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'base').write_bytes(b'x')
            with zipfile.ZipFile(p/'archive','w') as z:z.writestr('boundary.json',json.dumps(dict(parent='other')))
            with self.assertRaises(ValueError):d.restore_delta(p/'base',p/'archive',p/'out')
    def test_no_future(self):
        self.assertEqual(d.admit_next({'completed':{}},'future',datetime.now(timezone.utc)),'DENIED')
        self.assertNotIn("glob('*/publishing.json')",(ROOT/'ops/cloud/mac_schedule.py').read_text())


class WindowHandoff(unittest.TestCase):
    def test_extra_does_not_advance_daily_watermark(self):
        clubs = [3, 4]
        day = d.planned_window(d.FIRST, clubs)
        row = dict(owner=dict(window=day,run='mac-'+d.TERM['task'].split('-')[1]+'-1-'+'a'*32))
        state = dict(completed={day:row,d.supplement_key(clubs):dict(owner={})})
        self.assertIsNone(d.last_daily(state,clubs,d.FIRST-d.timedelta(seconds=1)))
        self.assertEqual(d.last_daily(state,clubs,d.FIRST+d.timedelta(hours=2)),row)
        row['owner']['window']='unrelated'
        with self.assertRaisesRegex(ValueError,'unknown predecessor'):
            d.last_daily(state,clubs,d.FIRST)

    def test_missing_child_proof_precedes_claim(self):
        state=dict(completed={},owner=None)
        parent=dict(current=dict(version='b',database=dict(sha256='x'),code_commit=d.A))
        with patch.object(d,'sha',return_value='x'),patch.object(d.Ledger,'claim') as claim:
            with self.assertRaisesRegex(ValueError,'missing intervening'):
                d.continuation(None,parent,state,None,dict(version='a'),[1])
            claim.assert_not_called()

    def test_acquire_refuses_before_claim(self):
        head='a'*40
        now=d.FIRST
        state=dict(completed={},owner=None)
        with patch.object(d,'now',return_value=now),patch.object(d,'PREFIX','mac-123-',create=True), \
                patch.object(d,'cache_parent',return_value='local'),patch.object(d,'BASE',head,create=True), \
                patch.object(d,'continuation',side_effect=ValueError('proof rejected')),patch.object(d.Ledger,'claim') as claim:
            with self.assertRaisesRegex(ValueError,'proof rejected'):
                d.acquire(None,None,head,{},state,[1],d.planned_window(now,[1]),None)
            claim.assert_not_called()

    def test_changed_parent_invalidates_supplement(self):
        p=dict(current=dict(code_commit=d.PREVIOUS,database=dict(sha256=d.PARENT)))
        self.assertTrue(d.eligible_supplement(p))
        p['current']['database']['sha256']='0'*64
        self.assertFalse(d.eligible_supplement(p))
