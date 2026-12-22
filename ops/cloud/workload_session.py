"""One foreground command. This adapter has no authority to publish or to dispatch."""
import argparse
from contextlib import closing
from datetime import datetime,timezone,timedelta
import json,os,sqlite3,subprocess,uuid
from pathlib import Path
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import inspect,readonly,sha,snapshot
from squad_pipeline.workload import ENGINE, MADRID, dump,key,one,instant,gaps
from squad_pipeline.workload.session import Cache,RunContext,batch,exclusive,execute_phase,check_code,verify_chain,write,fingerprints
from squad_pipeline.workload.update import RunScope,difference,snapshot as facts,run
from squad_pipeline.workload.repository import DDL
from squad_pipeline.workload.evidence import Client,HOSTS,Evidence,daily,reviewed


def now():
    return datetime.now(timezone.utc)


def download(asset,dest):
    # Existing gh credentials only. The isolated worker never receives a GitHub write client.
    url="repos/Strange-Noah/Futograma-data/releases/assets/"+str(int(asset))
    with dest.open("xb") as f:
        subprocess.run(["gh","api","--method","GET","-H","Accept: application/octet-stream",url],
                       stdout=f,check=True,timeout=300)


def prepare(cache,manifest,fetch=None):
    missing=[]
    for item in manifest["assets"]:
        try:
            cache.load(item["tag"],fetch)
        except FileNotFoundError:
            missing.append(item["id"])
    if missing:
        raise RuntimeError("missing_release_objects "+str(missing))
    return {name:cache.restore(manifest["pointer"][name]) for name in ("current","previous")}


def stream(cache,assets):
    yield from reviewed(cache,cache.root,assets)
    for x in assets:
        if x["tag"].startswith("daily-evidence-"):
            yield from daily(cache.load(x["tag"]),x["tag"])


def replay(ctx,m,paths):
    from ops.cloud.replay_workload import compare,split_replay
    from unittest.mock import patch
    from contextlib import ExitStack
    from squad_pipeline import live_parse,live_ingest,international_incremental
    from squad_pipeline.workload.scope import sides
    root=ctx.root
    if (root/"replayed.json").exists():
        prior=json.loads((root/"replayed.json").read_bytes())
        if all(sha(root/name)==digest for name,digest in prior["files"].items()):
            return prior["summary"]
        raise ValueError("replay_changed")
    inputs=lambda:stream(ctx.objects,m["assets"])
    scope=RunScope("replay",m["season_start"],instant(m["cutoff"]),m["pointer"]["previous"]["database"]["sha256"],ctx.run+"-replay")
    with ExitStack() as stack:
        for module,name in [(live_parse,"finish"),(live_ingest,"run"),(live_ingest,"apply_sheet"),(international_incremental,"acquire")]:
            stack.enter_context(patch.object(module,name,side_effect=AssertionError("legacy_business")))
        stack.enter_context(patch.dict("sys.modules",{name:None for name in ("ops.cloud.season_recovery","ops.cloud.paired_recovery",
                       "ops.cloud.club_reconciliation","ops.cloud.automatic_club_backfill","squad_pipeline.club_duplicate")}))
        out=root/"replay.sqlite"
        if not out.exists():
            snapshot(paths["previous"],out)
        db=stack.enter_context(closing(sqlite3.connect(out)))
        result=run(scope,db,inputs(),ctx.clock,atomic=False)
        with closing(readonly(paths["previous"])) as previous,closing(readonly(paths["current"])) as current:
            score=compare(previous,db,current)
            baseline=list(sides(current))
        write(root/"comparison.json",dict(score=score,result=result,baseline=baseline))
        delayed=root/("delayed-"+str(ctx.attempt)+".sqlite")
        snapshot(paths["previous"],delayed)
        proof=split_replay(delayed,scope,inputs,ctx.clock)
        write(root/"late.json",proof)
        if not proof["verified"]:
            raise RuntimeError("no_late_witness")
        summary=dict(groups=score["counts"],extra=len(score["extra"]),late=len(proof["verified"]))
        write(root/"replayed.json",dict(summary=summary,files={name:sha(root/name) for name in
              ("comparison.json","late.json","replay.sqlite",delayed.name)}))
        return summary


def begin(ctx,m,baseline):
    path=ctx.root/"working.sqlite"
    if not path.exists():
        tmp=ctx.root/(uuid.uuid4().hex+".part")
        snapshot(baseline,tmp)
        with closing(sqlite3.connect(tmp)) as db:
            db.executescript(DDL)
            gaps.migrate(db)
            db.execute("CREATE TABLE IF NOT EXISTS wl_local_binding(binding TEXT PRIMARY KEY)")
            db.execute("INSERT INTO wl_local_binding VALUES(?)",(key(ctx.binding()),))
            db.commit()
        tmp.replace(path)
    with closing(readonly(path)) as db:
        if list(db.execute("SELECT binding FROM wl_local_binding"))!=[(key(ctx.binding()),)]:
            raise ValueError("working_parent_changed")
    return path


def reusable(ctx,m):
    """Reuse successful immutable responses only for the same parent, phase and due window."""
    import re
    from types import SimpleNamespace
    source=m.get("reuse")
    if not source:
        return {}
    if not re.fullmatch(r"session-[0-9a-f]{64}",source["session"]):
        raise ValueError("source_session")
    path=ctx.root.parent/source["session"]/"working.sqlite"
    if path.parent==ctx.root or sha(path)!=source["sha256"]:
        raise ValueError("source_hash")
    phases={}
    with closing(readonly(path)) as db:
        for row, in db.execute("SELECT receipt FROM wl_batch ORDER BY seq"):
            batch_record=json.loads(row)
            binding=batch_record["binding"]
            if (binding["origin"]!="mac-copy" or binding["app"]!=source["app"] or binding["tree"]!=source["tree"]
                or batch_record["input"]!=key(m["assets"]) or "session-"+binding["plan"]!=source["session"]
                or any(binding[k]!=ctx.binding()[k] for k in ("window","parent","version","controller","pointer_commit"))):
                raise ValueError("source_scope")
            record=batch_record["result"]
            phases[batch_record["phase"]]=record["captures"]
        if set(phases)!={"daily","backfill"} or verify_chain(db,SimpleNamespace(parent=ctx.parent,binding=lambda:binding))[0]!=2:
            raise ValueError("unsealed_source")
    return phases


class ReuseClient:
    def __init__(self,live,cache,records):
        self.live=live
        self.cache=cache
        self.index={}
        self.reused=[]
        for rec in records:
            if (rec["transport_mode"]=="REAL_HTTP" and rec["http_status"] in (200,301,302,303,307,308)
                and (rec["http_status"]!=200 or rec.get("status")=="SUCCESS")
                and rec.get("purpose")!="robots" and rec.get("path")):
                self.index[rec["url"]]=rec

    @property
    def budget(self):
        return self.live.budget

    @property
    def calls(self):
        return self.live.calls

    @property
    def records(self):
        return self.live.records

    def fetch(self,url,purpose,conditional=True):
        import re
        rec=self.index.get(url)
        if not rec:
            return self.live.fetch(url,purpose,conditional=conditional)
        digest=rec["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise ValueError("source_digest")
        path=self.cache.objects/digest
        if path.stat().st_size!=rec["size"] or sha(path)!=digest:
            raise ValueError("source_digest")
        reused=dict(rec,path="objects/"+digest,retained_path=rec["path"],reuse_purpose=purpose)
        self.reused.append(reused)
        return reused,path.read_bytes()


def local_phases(ctx,m,path,baseline):
    from ops.cloud.production_entry import with_audits
    from ops.cloud.production_report import supplement
    from squad_pipeline.cloud.driver import validate_monotonic
    root=ctx.root
    prior=reusable(ctx,m)
    def execute(database,work,isolated,at):
        phases=[]
        captures=[]
        with closing(readonly(baseline)) as old,closing(sqlite3.connect(database)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            before=facts(old)
            for mode in ("backfill","daily"):
                def writer():
                    tick=ctx.clock()
                    scope=RunScope(mode,m["season_start"],tick,ctx.parent,ctx.run)
                    year=int(scope.start[:4])
                    for half,a,b in (("H1",scope.start,f"{year+1}-01-01"),("H2",f"{year+1}-01-01",f"{year+1}-07-01")):
                        if a<=scope.end and not one(db,"SELECT 1 FROM periods WHERE start_date=?",(a,)):
                            db.execute("INSERT INTO periods VALUES(?,?,?,?,?,?)",
                              (f"{year}-{(year+1)%100:02}_{half}",f"{year}/{(year+1)%100:02}",half,a,b,"Europe/Madrid"))
                    client=ctx.client(ctx.run+"-"+mode+"-"+str(ctx.attempt),budget=160 if mode=="backfill" else 750,
                          allowed_hosts=set(HOSTS)|{"www.fotmob.com"},storage_root=root)
                    client=ReuseClient(client,ctx.objects,prior.get(mode,[]))
                    live=Evidence(db,scope,client,ctx.run+"-"+mode)
                    def inputs():
                        if mode=="backfill":
                            for r,b in stream(ctx.objects,m["assets"]):
                                yield r,b
                                if "/players/" in r["url"] and r.get("response_timestamp"):
                                    live.done.add("/".join(r["url"].split("/")[:5]))
                        yield from live
                    phase=execute_phase(db,scope,live,inputs(),ctx.clock,ctx.attempt,atomic=True)
                    ctx.objects.capture(client.records,root)
                    all_records=client.records+client.reused
                    phase.update(http_requests=client.live.calls,reused_responses=len(client.reused))
                    if not any(r.get("http_status")==200 for r in all_records):
                        raise RuntimeError("source_access_missing")
                    return dict(phase=phase,captures=all_records)
                record=batch(db,ctx,mode,m["assets"],writer)["result"]
                phases.append(record["phase"])
                captures.extend(record["captures"])
            verify_chain(db,ctx)
            diff=difference(before,facts(db))
            rebuilt=dict(before)
            for stage in phases:
                if stage["delta"]["disappeared"] or stage["gaps"]["disappeared"]:
                    raise ValueError("unexplained_disappearance")
                for name,value in stage["delta"]["added"].items():
                    if name in rebuilt:
                        raise ValueError("duplicate_stage")
                    rebuilt[name]=value
                for name,(original,value) in stage["delta"]["revised"].items():
                    if rebuilt.get(name)!=original:
                        raise ValueError("stage_parent")
                    rebuilt[name]=value
            if rebuilt!=facts(db):
                raise ValueError("stage_difference")
            if diff["disappeared"]:
                raise ValueError("lost_facts")
            conflicts=one(db,"SELECT count(*) FROM wl_gap WHERE state='OPEN' AND reason IN ('prior_minutes','status_conflict','disputed','authorization')")
            complete=phases[-1]["directories"]==one(db,"SELECT count(*) FROM clubs") and not any(k.startswith("failed:") for k in phases[-1]["network"])
            rec=dict(engine=ENGINE,origin=ctx.origin,run=ctx.run,app=ctx.app,parent=ctx.parent,phases=phases,delta=diff,
                     pending=one(db,"SELECT count(*) FROM wl_gap WHERE state='OPEN'"),conflicts=conflicts,
                     collection="COMPLETE" if complete else "PARTIAL")
        return dict(club_recovery=rec,captures=captures,isolated=True,formal_ingestion=False,club_exit=0 if complete else 2)
    folder=root/("attempt-"+str(ctx.attempt))
    folder.mkdir()
    result=with_audits(execute,ctx)(path,folder,isolated=True,at=ctx.clock())
    write(folder/"audit-sources.json",result.pop("audit_sources"))
    if result["audits"]["operational_errors"]:
        raise RuntimeError("audit_incomplete")
    report=dict(recovery_or_retry_actions={},snapshot_publication=dict(published=False))
    supplement(report,baseline,path,result,origin=ctx.origin)
    report["preservation"]=validate_monotonic(baseline,path)
    from .workload_bridge import bridge
    with closing(readonly(path)) as db:
        db.row_factory=sqlite3.Row
        write(root/"bridge.json",bridge(root.parent/"prior",db,report["coverage"]))
    report["binding"]=ctx.binding()
    report["digest"]=sha(path)
    write(root/"report.json",report)
    return dict(phase_counts=[x["changes"] for x in result["club_recovery"]["phases"]],audit=report["status"])


def finalize(ctx,m,path,baseline):
    from squad_pipeline.cloud.all_match_export import export_all_matches
    from squad_pipeline.cloud.export_publish import validate_export
    receipt=json.loads((ctx.root/"report.json").read_text())
    if receipt["binding"]!=ctx.binding() or sha(path)!=receipt["digest"]:
        raise ValueError("unverified_candidate")
    frozen=ctx.root/"frozen.sqlite"
    if not frozen.exists():
        snapshot(path,frozen)
    with closing(readonly(frozen)) as db,closing(readonly(baseline)) as base:
        count,tip=verify_chain(db,ctx)
        old,new=fingerprints(base),fingerprints(db)
        with closing(readonly(path)) as live:
            if verify_chain(live,ctx)!=(count,tip) or fingerprints(live)!=new:
                raise ValueError("stale_freeze")
    if count!=2:
        raise ValueError("missing_phase")
    p=dict(dataset_ref="main",current=dict(version="isolated-"+tip[:16],code_commit=ctx.app,database=inspect(frozen)))
    out=ctx.root/"export"
    if not (out/"data/manifest.json").exists():
        export_all_matches(frozen,out,ctx.pointer_commit,p,receipt["coverage"] and receipt["recovery_or_retry_actions"]["club_recovery"]["phases"][-1]["until"][:10],False)
    manifest=validate_export(frozen,out,p,ctx.pointer_commit)
    obj=json.loads((out/"data/browser.json").read_bytes())
    if len(obj["clubs"])!=6 or len(obj["workload"])<6:
        raise RuntimeError("incomplete_projection")
    for period in obj["workload"]:
        for person in period["players"].values():
            if set(person["windows"])!={"7","14","28"} or any(x["total"]!=x["club"]+x["national"] for x in person["windows"].values()):
                raise ValueError("window")
    write(ctx.root/"freeze.json",dict(pointer=p,manifest=manifest,old=old,new=new,tip=tip))
    return dict(facts_changed=new["business"]!=old["business"],progress_changed=new["recovery"]!=old["recovery"],published=False)


def supplement_copy(ctx,m):
    """A separate, non-publishable snapshot. Keep the sealed parent and its receipts immutable."""
    if ctx.origin!="mac-copy" or not m.get("reuse"):
        raise ValueError("copy_source_required")
    prior=reusable(ctx,m)
    base=ctx.root.parent/m["reuse"]["session"]/"working.sqlite"
    dest=ctx.root/"supplement.sqlite"
    if not dest.exists():
        temp=ctx.root/(uuid.uuid4().hex+".part")
        snapshot(base,temp)
        if sha(base)!=m["reuse"]["sha256"]:
            raise ValueError("source_changed")
        temp.replace(dest)
    with closing(sqlite3.connect(dest)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        existing=one(db,"SELECT result FROM wl_phase WHERE parent=? AND run=? AND phase='supplement'",
                     (ctx.parent,ctx.run))
        if existing:
            result=json.loads(existing)
        else:
            tick=ctx.clock()
            from squad_pipeline.workload.authority import planned_window
            clubs=[r[0] for r in db.execute("SELECT club_id FROM clubs")]
            if planned_window(tick,clubs)!=ctx.window:
                raise ValueError("window_changed")
            scope=RunScope("supplement",m["season_start"],tick,ctx.parent,ctx.run)
            client=ctx.client(ctx.run+"-supplement-"+str(ctx.attempt),budget=120,
                              allowed_hosts=set(HOSTS)|{"www.fotmob.com"},storage_root=ctx.root)
            client=ReuseClient(client,ctx.objects,prior["daily"])
            live=Evidence(db,scope,client,ctx.run+"-supplement")
            result=execute_phase(db,scope,live,live.deferred_national(),ctx.clock,ctx.attempt,atomic=True)
            if result["delta"]["disappeared"] or result["gaps"]["disappeared"]:
                raise ValueError("lost_rows")
            ctx.objects.capture(client.records,ctx.root)
            result.update(binding=ctx.binding(),source=m["reuse"],captures=client.records+client.reused,
                          reused_responses=len(client.reused))
            db.execute("UPDATE wl_phase SET result=? WHERE parent=? AND run=? AND phase='supplement'",
                       (dump(result),ctx.parent,ctx.run))
            db.commit()
        write(ctx.root/"supplement.json",result)
        return dict(origin=ctx.origin,published=False,changes=result["changes"],requests=result["calls"],
                    reused=result["reused_responses"],network=result["network"])


def local_context(root,m,cache):
    cur=m["pointer"]["current"]
    from squad_pipeline.workload.authority import window
    clubs=[row["club_id"] for row in json.loads((ROOT/"ops/cloud/clubs.json").read_bytes()) if row["enabled"]]
    day=datetime.fromisoformat(m["window"].split("/")[-1]).date().isoformat()
    scope=window(int(m["season_start"][:4]),clubs,day)
    run_key=key(m["app"],m["tree"],cur["database"]["sha256"],scope,m["assets"],m["instruction"],m["cutoff"],m["pointer_commit"],m["controller"])
    if m.get("reuse"):
        run_key=key(run_key,m["reuse"])
    folder=root/("session-"+run_key)
    folder.mkdir(mode=0o700,exist_ok=True)
    state=folder/"identity.json"
    identity=json.loads(state.read_text()) if state.exists() else dict(run="mac-"+uuid.uuid4().hex,attempt=0)
    identity["attempt"]+=1
    write(state,identity)
    return RunContext("mac-copy",None,m["app"],m["tree"],m["controller"],m["pointer_commit"],
           cur["version"],cur["database"]["sha256"],run_key,scope,identity["run"],
           identity["attempt"],folder,now,Client,cache)


def local(action,root,m,online=False):
    from squad_pipeline.workload.plans import TASK,INSTRUCTION
    if m["task"]!=TASK or m["instruction"]!=INSTRUCTION or not m["window"] or not m["season_start"]:
        raise PermissionError("reviewed_task_required")
    from .workload_bridge import prior
    if action=="prior":
        return prior(root/"prior")[0]
    cache=Cache(root,m["assets"])
    missing=[x for x in m["assets"] if not (cache.objects/x["sha256"]).exists()]
    if action=="inspect":
        return dict(missing=[x["id"] for x in missing],needed_bytes=sum(x["size"] for x in missing),
                    generation=m["pointer"]["generation"],run_window=m["window"],origin="mac-copy")
    if action=="prepare":
        return {k:p.name for k,p in prepare(cache,m,download if online else None).items()}
    check_code(m)
    if action=="cleanup":
        import re
        removed=[]
        for path in cache.objects.glob("*.part"):
            if re.fullmatch("[a-f0-9]{32}.part",path.name) and path.stat().st_size==0:
                path.unlink()
                removed.append(path.name)
        return dict(removed=removed,retained="Unpromoted work, pending evidence and partial downloads")
    paths=prepare(cache,m,download if online and action=="all" else None)
    ctx=local_context(root,m,cache)
    if action=="supplement":
        if not online:
            raise PermissionError("live_sources_require_online")
        return supplement_copy(ctx,m)
    out={}
    if action in ("replay","all"):
        out["replay"]=replay(ctx,m,paths)
    if action=="replay":
        return out
    if action in ("run","resume","all"):
        path=begin(ctx,m,paths["current"])
        if not (ctx.root/"report.json").exists():
            if not online:
                raise PermissionError("live_sources_require_online")
            out["collection"]=local_phases(ctx,m,path,paths["current"])
    else:
        path=ctx.root/"working.sqlite"
        if not path.is_file():
            raise ValueError("no_session")
    if action in ("verify","finalize","deliver","all"):
        out["verification"]=finalize(ctx,m,path,paths["current"])
    if action in ("deliver","all"):
        from .workload_matrix import matrix,site_input
        site_input(root,m,online)
        out["compatibility"]=matrix(root,m,ctx.root)
        out["delivery"]="ISOLATED_ONLY"
    return out


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["hosted","prior","inspect","prepare","replay","supplement","run","resume","verify","finalize","deliver","all","cleanup"])
    parser.add_argument("--online",action="store_true",help="read missing assets or acquire live football evidence")
    args=parser.parse_args()
    if args.action=="hosted":
        from squad_pipeline.cloud.hosted_guard import require_hosted
        require_hosted()
        from .production_entry import main as dispatch
        return dispatch()
    base=Path.home()/"Desktop"/"Futbol"
    home=ROOT.parent
    if (home.parent!=base/".cloud" or base.resolve()!=base or ROOT.name!="app" or
        ROOT.resolve()!=ROOT or Path.cwd()!=ROOT or ROOT.stat().st_uid!=os.getuid() or
        home.is_symlink() or home.stat().st_mode&0o077):
        raise PermissionError("local_checkout_boundary")
    root=home/"private"
    os.umask(0o077)
    with exclusive(root):
        print(dump(local(args.action,root,json.loads((root/"input.json").read_text()),args.online)))


if __name__=="__main__":
    main()
