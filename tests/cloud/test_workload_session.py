import hashlib,json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from dataclasses import replace
from datetime import datetime,timezone
from squad_pipeline.workload.session import RunContext,Cache,batch,verify_chain,incremental_boundary,restore_boundary,secure
from squad_pipeline.workload.authority import Ledger,StaleWriter,ensure_object,window
from squad_pipeline.cloud.release_gate import require_ci
from ops.cloud.pages_target import target,unchanged
from ops.cloud.daily_outcome import identity


class Shared:
    def __init__(self):
        self.head=1
        self.pointer={"current":{"database":{"sha256":"base"},"version":"one"},"generation":1}
        self.state={}

    def read(self):
        return self.head,self.pointer,self.state

    def swap(self,expected,state,pointer):
        if self.head!=expected:
            raise StaleWriter()
        self.head+=1
        self.state=state
        if pointer:
            self.pointer=pointer
            raise TimeoutError()
        return self.head


class Continuous(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name).resolve()
        self.ctx=RunContext("mac-copy",None,"app","tree","control","pointer","one","base",
                   "plan",window("season",[2,1],"day"),"mac-unique",1,self.path,
                   lambda:datetime.now(timezone.utc),None,None)

    def test_batches_restart_partial_remote(self):
        ctx=self.ctx
        remote={}
        checkpoint=dict(binding=ctx.binding(),seq=0,blocks=[])
        with closing(sqlite3.connect(self.path/"copy")) as db:
            db.execute("CREATE TABLE counts(n)")
            db.execute("INSERT INTO counts VALUES(0)")
            db.commit()
            for off in range(0,len(db.serialize()),4096):
                block=db.serialize()[off:off+4096]
                digest=hashlib.sha256(block).hexdigest()
                remote[digest]=block
                checkpoint["blocks"].append(digest)
            def apply():
                db.execute("UPDATE counts SET n=n+1")
                return {"cursor":db.execute("SELECT n FROM counts").fetchone()[0]}
            batch(db,ctx,"first",[1],apply)
            def send(h,b):
                remote.setdefault(h,b)
            protection=incremental_boundary(db,ctx,checkpoint,send)
            with closing(sqlite3.connect(":memory:")) as clean:
                self.assertEqual(restore_boundary(clean,ctx,checkpoint,protection,remote.get),1)
            batch(db,ctx,"second",[2],apply)
            def broken():
                apply()
                raise InterruptedError()
            with self.assertRaises(InterruptedError):
                batch(db,ctx,"third",[3],broken)
        with closing(sqlite3.connect(self.path/"copy")) as db:
            self.assertEqual(verify_chain(db,ctx)[0],2)
            batch(db,replace(ctx,attempt=2),"second",[2],self.fail)
            batch(db,replace(ctx,attempt=2),"third",[3],apply)
            self.assertEqual(verify_chain(db,ctx)[0],3)
            self.assertEqual(db.execute("SELECT n FROM counts").fetchone()[0],3)
            self.assertEqual(protection["seq"],1)
            with self.assertRaises(ValueError):
                batch(db,ctx,"third",[4],self.fail)

    def test_window_and_fence(self):
        store=Shared()
        ledger=Ledger(store,lambda b:bool(b["app"]))
        pointer=store.pointer
        binding=dict(self.ctx.binding(),origin="hosted")
        owner=ledger.claim(1,pointer,binding)
        with self.assertRaises(StaleWriter):
            ledger.claim(1,pointer,binding)
        with self.assertRaises(StaleWriter):
            ledger.claim(2,pointer,binding)
        new=ledger.claim(2,pointer,dict(binding,run="recovery"),takeover=lambda *args:True)
        with self.assertRaises(StaleWriter):
            ledger.complete(owner,pointer,proof="stale")
        child=dict(generation=2,current=dict(version="two",parent_head=3,code_commit="app",database=dict(sha256="child")),previous=pointer["current"])
        self.assertEqual(ledger.complete(new,pointer,child,"proof"),4)
        self.assertIsNone(ledger.claim(4,child,dict(binding,parent="child")))
        self.assertEqual(store.pointer,child)

    def test_download_once_lost_upload_and_delivery(self):
        data=b"retained"
        h=hashlib.sha256(data).hexdigest()
        items=[dict(tag="a",id=3,size=len(data),sha256=h,name="data")]
        transfers=[]
        def fetch(i,p):
            transfers.append(len(data))
            p.write_bytes(data)
        for _ in range(3):
            cached=Cache(self.path,items).load("a",fetch)
        self.assertEqual(transfers,[len(data)])
        remote={}
        def send(p,digest):
            remote[digest]=dict(size=p.stat().st_size)
            transfers.append(p.stat().st_size)
            raise TimeoutError()
        self.assertTrue(ensure_object(cached,remote.get,send,lambda x:h))
        self.assertTrue(ensure_object(cached,remote.get,self.fail,lambda x:h))
        self.assertEqual(transfers,[8,8])
        with self.assertRaises(ValueError):
            ensure_object(cached,remote.get,self.fail,lambda x:"wrong")

    def test_same_site_no_rebuild(self):
        files={k:k.encode() for k in ("index.html","app.js","style.css")}
        for name,data in files.items():
            (self.path/name).write_bytes(data)
        raw=b'{"browser_sha256":"example"}'
        goal=target(raw,"app",self.path)
        files.update({"data/manifest.json":raw,"target.json":json.dumps(goal).encode()})
        self.assertTrue(unchanged(goal,files.get))
        files["app.js"]=b"other"
        self.assertFalse(unchanged(goal,files.get))
        self.assertFalse(unchanged(dict(goal,frontend="next"),files.get))

    def test_raw_reuse_stays_within_bound_session(self):
        from types import SimpleNamespace
        from ops.cloud.workload_session import ReuseClient,reusable
        source=self.path/("session-"+"a"*64)
        source.mkdir()
        ctx=replace(self.ctx,plan="a"*64,root=source)
        cache=Cache(self.path,[])
        live=SimpleNamespace(calls=0,budget=4,records=[],fetch=self.fail)
        data=b"response"
        digest=hashlib.sha256(data).hexdigest()
        obj=cache.objects/digest
        obj.write_bytes(data)
        rec=dict(transport_mode="REAL_HTTP",purpose="due_detail",url="https://www.fotmob.com/players/7",
                 size=len(data),path="raw/response",sha256=digest,http_status=200,status="SUCCESS")
        path=source/"working.sqlite"
        with closing(sqlite3.connect(path)) as db:
            for stage in ("backfill","daily"):
                batch(db,ctx,stage,[],lambda:dict(captures=[rec]))
        spec=dict(assets=[],reuse=dict(session=source.name,app=ctx.app,tree=ctx.tree,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        target=replace(self.ctx,root=self.path/"other",app="next")
        records=reusable(target,spec)
        client=ReuseClient(live,cache,records["daily"])
        self.assertEqual(client.fetch(rec["url"],"due_detail")[1],data)
        self.assertEqual((live.calls,client.calls,len(client.reused)),(0,0,1))
        with self.assertRaises(ValueError):
            reusable(replace(target,window="changed"),spec)
        obj.write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            client.fetch(rec["url"],"due_detail")

    def test_deferred_fetch_scope(self):
        from types import SimpleNamespace
        from squad_pipeline.workload.evidence import Evidence
        from squad_pipeline.workload.repository import DDL
        from unittest.mock import patch
        import json
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(DDL)
            match="https://www.fotmob.com/matches/a-b/1#2"
            cal="https://www.fotmob.com/teams/1/fixtures"
            for i,(url,reason,state) in enumerate([(match,"budget","OPEN"),(cal,"budget","OPEN"),
                                                  (match,"budget","CLOSED"),(match,"timeout","OPEN")]):
                db.execute("INSERT INTO wl_gap VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (i,"fetch",json.dumps(url),reason,"d","0","0",state,1,
                           "national_calendar" if url==cal else "national_match"))
            live=Evidence(db,SimpleNamespace(end="2026-12-22"),None,"copy")
            requests=[]
            live.request=lambda url,kind: requests.append(url)
            with patch("squad_pipeline.workload.evidence.claim_due",return_value=(set(),{})):
                self.assertEqual(list(live.deferred_national()),[])
            self.assertEqual(requests,[match,cal])
            db.execute("UPDATE wl_gap SET subject=? WHERE action='national_calendar'",(json.dumps("https://invalid.invalid"),))
            with self.assertRaisesRegex(ValueError,"untrusted_calendar"):
                list(live.deferred_national())

    def test_wrong_tree_and_personal_ci(self):
        run=dict(id=1,run_number=1,head_sha="a",head_repository={"full_name":"Strange-Noah/Futograma"},
           event="push",head_branch="main",path=".github/workflows/ci.yml",status="completed",conclusion="success",head_commit={"tree_id":"t"})
        self.assertEqual(require_ci([run],"a",tree="t"),1)
        for change in [dict(head_branch="codex/dev"),dict(event="workflow_dispatch"),dict(head_commit={"tree_id":"other"})]:
            with self.assertRaises(ValueError):
                require_ci([dict(run,**change)],"a",tree="t")

    def test_isolation(self):
        self.assertEqual(identity(self.ctx),("mac-unique","1"))
        with self.assertRaises(PermissionError):
            replace(self.ctx,authority=object())
        with self.assertRaises(PermissionError):
            replace(self.ctx,origin="mac-formal")
        (self.path/"alias").symlink_to(self.path)
        with self.assertRaises(PermissionError):
            secure(self.path)


    def test_promoted_transport_failure_resumes_delivery_only(self):
        from unittest.mock import patch,Mock
        from ops.cloud.production_entry import publish_site
        store=Mock(base="/test")
        store.head.return_value=("promoted",{"generation":2})
        store.api.return_value={"object":{"sha":"previous-site"}}
        with patch("ops.cloud.production_entry.transport",side_effect=[TimeoutError(),{"delivered":True}]) as send:
            self.assertEqual(publish_site(store,self.path/"site","app"),{"delivered":True})
            self.assertEqual([call.args[-1] for call in send.call_args_list],["promoted","promoted"])
            store.publish.assert_not_called()
            store.restore.assert_not_called()
        store.head.side_effect=[("promoted",{}),("another",{})]
        with patch("ops.cloud.production_entry.transport",side_effect=TimeoutError()) as send:
            with self.assertRaises(TimeoutError):
                publish_site(store,self.path/"site","app")
            send.assert_called_once()

    def test_unavailable_retained_evidence_is_not_success(self):
        from ops.cloud.replay_workload import RetainedClient
        client=RetainedClient([({"http_status":503,"url":"https://www.fotmob.com/players/1"},b"error")])
        r,body=client.fetch("https://www.fotmob.com/players/1","due_detail")
        self.assertFalse(body)
        self.assertNotEqual(r["status"],"SUCCESS")

    def test_window_clock_and_denied_writers(self):
        from squad_pipeline.workload.authority import planned_window
        at=lambda minute:datetime(2026,12,22,0,minute,tzinfo=timezone.utc)
        self.assertEqual(planned_window(at(17),[1,2]),window(2026,[2,1],"2026-12-22"))
        self.assertEqual(planned_window(at(16),[1,2]),window(2026,[2,1],"2026-12-21"))
        store=Shared()
        for origin,allow in [("mac-copy",True),("hosted",False)]:
            with self.assertRaises(PermissionError):
                Ledger(store,lambda _:allow).claim(1,store.pointer,dict(self.ctx.binding(),origin=origin))
        self.assertEqual(store.head,1)

    def test_copy_receipt_preserves_prior_production_run(self):
        from ops.cloud.daily_outcome import save
        path=self.path/"working.sqlite"
        with closing(sqlite3.connect(path)) as db,db:
            db.execute("CREATE TABLE live_runs(run_id,finished_at,payload_json)")
            db.execute("INSERT INTO live_runs VALUES('formal','2026-12-21','{}')")
        save(path,self.path,{"club_recovery":{"engine":"workload/2"}},self.ctx)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT payload_json FROM live_runs").fetchone()[0],"{}")
            self.assertEqual(db.execute("SELECT run,attempt FROM daily_outcome").fetchone(),("mac-unique","1"))
