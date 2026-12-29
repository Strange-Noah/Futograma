from datetime import datetime,timedelta,timezone
from unittest import TestCase
from unittest.mock import Mock,patch
import hashlib,sqlite3
from squad_pipeline.workload.update import RunScope
from squad_pipeline.workload.visibility import classify
from squad_pipeline.workload.production import periods
from squad_pipeline.workload.authority import planned_window, Ledger,StaleWriter
from squad_pipeline.workload.evidence import Evidence
from ops.cloud.production_report import advance_latest


class Boundaries(TestCase):
    def setUp(self):
        self.open=datetime(2026,12,31,22,58,tzinfo=timezone.utc)
        self.received=self.open+timedelta(minutes=4)
        self.scope=RunScope('daily','2026-07-01',self.open,'parent','test')
        self.row=dict(response_timestamp=self.received.isoformat())

    def test_live_and_replay(self):
        self.assertEqual(classify(self.scope,self.row),'future')
        self.scope.evidence_clock=lambda:self.received
        self.assertIsNone(classify(self.scope,self.row))
        self.assertEqual(self.scope.end,'2026-12-31')
        self.assertEqual(classify(self.scope,self.row,self.open),'future')
        self.assertEqual(classify(self.scope,{}),'missing_time')
        self.assertEqual(classify(self.scope,dict(acquired_at='2027-01-01')),'invalid_time')
        self.assertEqual(classify(self.scope,dict(self.row,observed_at=self.open.isoformat())),'conflicting_time')
        self.assertEqual(classify(self.scope,dict(self.row,request_timestamp=(self.received+timedelta(seconds=1)).isoformat())),'conflicting_time')

    def test_request_checks_after_return(self):
        db=Mock()
        obj=Evidence.__new__(Evidence)
        obj.db=db
        obj.scope=self.scope
        obj.client=Mock(calls=0,budget=3)
        obj.health=__import__('collections').Counter()
        obj.seen=set()
        obj.done=set()
        obj.tag='tag'
        self.scope.evidence_clock=lambda:self.open
        def response(client,url,kind):
            if url.endswith('a'):self.scope.evidence_clock=lambda:self.received
            return dict(self.row,url=url,status='SUCCESS',http_status=200,sha256=hashlib.sha256(b't').hexdigest()),b't'
        with patch('squad_pipeline.workload.evidence.fetch_fixture_discovery',response):
            self.assertIsNone(obj.request('https://example.org/b','catalog'))
            self.assertEqual(obj.request('https://example.org/a','catalog')[1],b't')
            self.assertIsNone(obj.request('https://example.org/a','catalog'))
            self.assertEqual(obj.health['time:future'],1)

    def test_periods_and_clock(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE periods(id,season,half,start_date,stop,tz)')
        periods(db,self.open)
        self.assertEqual(db.execute('select count(*) from periods').fetchone()[0],1)
        for _ in range(2):periods(db,self.received)
        self.assertEqual(db.execute("select start_date from periods where half='H2'").fetchall(),[('2027-01-01',)])
        self.assertEqual(planned_window(self.received+timedelta(hours=2),[1,2]),planned_window(self.received+timedelta(hours=10),[2,1]))

    def test_late_report(self):
        previous=dict(started_at=self.received.isoformat())
        record=dict(mode='update',started_at=self.open.isoformat(),collection_completed=True)
        self.assertFalse(advance_latest(record,previous))
        self.assertFalse(advance_latest(dict(record,status='WINDOW_ALREADY_COMPLETED'),{}))
        self.assertFalse(advance_latest(dict(record,collection_completed=False),{}))
        self.assertTrue(advance_latest(record,{}))

    def test_lost_reply_and_interruption(self):
        auth=Mock()
        pointer=dict(current=dict(database=dict(sha256='d')))
        state=dict(owner=None,generation=0)
        auth.read.return_value=('a',pointer,state)
        def swap(h,s,p):
            auth.read.return_value=(h+'x',pointer,s)
            raise TimeoutError()
        auth.swap.side_effect=swap
        ledger=Ledger(auth,lambda row:True)
        owner=dict(origin='hosted',parent='d',window='w')
        token=ledger.claim('a',pointer,owner)
        with self.assertRaises(StaleWriter):ledger.claim('ax',pointer,dict(owner,origin='mac-formal'))
        ledger.interrupt(token,pointer,dict(digest='saved'))
        self.assertIsNone(auth.read()[2]['owner'])
        with self.assertRaises(StaleWriter):ledger.claim('axx',pointer,owner)
        with self.assertRaises(StaleWriter):ledger.complete(token,pointer,proof='stale')
