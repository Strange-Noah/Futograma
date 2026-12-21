"""Production adapter. One writer, one verified parent, one pending publication."""
import json
import os
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tarfile

from ..core import ROOT, BASE
from ..cloud.quality import sha
from ..cloud.hosted_guard import require_hosted
from . import ENGINE, MADRID, dump, one
from .update import run, RunScope, snapshot, difference
from .evidence import Client, HOSTS, Evidence, reviewed, download, daily
from .repository import DDL


def now():
    return datetime.now(timezone.utc)


def stages(plan, event, app, parent, run_id, attempt):
    if not plan or event!="workflow_dispatch":
        return ("daily",)
    if plan.get("parent")!=parent:
        return ("daily",)
    if (plan.get("application")!=app or plan.get("ticket")!="CUR-20261221-002"
          or plan.get("event")!=event or plan.get("mode")!="update"
          or not run_id.isdigit() or not attempt.isdigit()):
        raise RuntimeError("invalid_manual_scope")
    return ("backfill","daily")


def preflight(work):
    require_hosted()
    client=Client("preflight-"+os.environ["GITHUB_RUN_ID"],budget=40)
    for row in json.loads((ROOT/"ops/cloud/clubs.json").read_text()):
        if row["enabled"]:
            client.fetch("https://www.skysports.com/"+row["sky_slug"]+"-scores-fixtures","catalog")
    return 0 if all(r.get("status")=="SUCCESS" for r in client.records) and client.records else 2


def process(database,work,*,store,pointer,base,isolated=False,plan=None,at=None):
    require_hosted()
    if isolated:
        if (os.environ.get("FUTBOL_CLOUD_ENABLED")!="false" or
            os.environ.get("FUTBOL_AUTHORITY_HANDOVER")!="UNCONFIRMED" or
            not os.environ.get("FUTBOL_DATA_REF","").startswith("acceptance/")):
            raise RuntimeError("isolated_scope")
    elif os.environ.get("FUTBOL_CLOUD_ENABLED")!="true" or os.environ.get("FUTBOL_AUTHORITY_HANDOVER")!="CONFIRMED":
        raise RuntimeError("production_scope")
    work=Path(work)
    app=os.environ["REVIEWED_APP"] if isolated else os.environ["EXPECTED_CODE_SHA"]
    if not isolated and (os.environ["GITHUB_SHA"]!=app or os.environ.get("FUTOGRAMA_MODE")!="update"):
        raise RuntimeError("application")
    parent=pointer["current"]["database"]["sha256"]
    event="workflow_dispatch" if isolated and plan else os.environ["GITHUB_EVENT_NAME"]
    rid,attempt=os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_RUN_ATTEMPT"]
    if not isolated and event=="workflow_dispatch":
        plan=read_plan(store,base)
    if plan and plan.get("version") and plan["version"]!=pointer["current"]["version"]:
        plan=None
    modes=stages(plan,event,app,parent,rid,attempt)
    asset="daily-evidence-"+rid
    uid="workload-"+rid+"-"+attempt
    began=(at or now()).isoformat()
    from .resume import Checkpoint,archive as pack_evidence
    checkpoint=None
    if not isolated and "backfill" in modes:
        checkpoint=Checkpoint(store,work,app,base,parent,plan)
        checkpoint.restore(Path(database),rid)
    phases=[]
    records=[]
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.executescript(DDL)
        db.execute("CREATE TABLE IF NOT EXISTS pipeline_checkpoints(scope TEXT PRIMARY KEY,completed_at TEXT)")
        before=snapshot(db)
        for mode in modes:
            resumed=one(db,"SELECT result FROM wl_phase WHERE parent=? AND run=? AND phase=?",(parent,rid,mode))
            if resumed:
                phases.append(json.loads(resumed))
                continue
            tick=at or now()
            year=tick.astimezone(MADRID).date()
            season=year.year-int(year.month<7)
            first=str(season)+"-07-01"
            for half,a,b in (("H1",first,str(season+1)+"-01-01"),("H2",str(season+1)+"-01-01",str(season+1)+"-07-01")):
                if a<=year.isoformat() and not one(db,"SELECT 1 FROM periods WHERE start_date=?",(a,)):
                    db.execute("INSERT INTO periods VALUES(?,?,?,?,?,?)",
                               (f"{season}-{(season+1)%100:02}_{half}",f"{season}/{(season+1)%100:02}",half,a,b,"Europe/Madrid"))
            scope=RunScope(mode,first,tick,parent,rid)
            client=Client(uid+"-"+mode,budget=160 if mode=="backfill" else 750,
                          allowed_hosts=set(HOSTS)|{"www.fotmob.com"})
            live=Evidence(db,scope,client,checkpoint.tag if checkpoint and mode=="backfill" else asset)
            def inputs():
                if mode=="backfill":
                    # Current scope, then prior response bodies, before requesting missing detail.
                    yield from reviewed(store,work)
                    tag=plan["evidence"]
                    archive=download(store,tag,"daily-with-audits.tar.gz",work)
                    for r,b in daily(archive,tag):
                        if r["url"] in live.seen:
                            continue
                        yield r,b
                        if "/players/" in r["url"] and r.get("response_timestamp"):
                            live.done.add("/".join(r["url"].split("/")[:5]))
                yield from live
            print("WORKLOAD",ENGINE,app,mode,rid,attempt,flush=True)
            result=run(scope,db,inputs(),now)
            records.extend(client.records)
            result.update(checkpoint=checkpoint.tag if checkpoint else None,national_calendar=live.national,directory=live.directory,
                          attempt=attempt,network=dict(live.health),calls=client.calls,
                          since=getattr(live,"since",None),directories=len(live.calendar))
            # Each successful scope records its own watermark in wl_scan/wl_progress.
            db.execute("UPDATE wl_phase SET result=? WHERE parent=? AND run=? AND phase=?",
                       (dump(result),parent,rid,mode))
            db.commit()
            if mode=="backfill" and checkpoint:
                checkpoint.save(database,client.records,rid)
            phases.append(result)
            print("WORKLOAD_END",mode,client.calls,result["changes"],flush=True)
        final=snapshot(db)
        rebuilt=dict(before)
        for stage in reversed([s for s in phases if s.get("attempt")!=attempt]):
            for k in stage["delta"]["added"]:
                rebuilt.pop(k,None)
            for k,(old,new) in stage["delta"]["revised"].items():
                rebuilt[k]=old
        before=dict(rebuilt)
        for stage in phases:
            for k,v in stage["delta"]["added"].items():
                if k in rebuilt:
                    raise RuntimeError("duplicate_stage")
                rebuilt[k]=v
            for k,(old,new) in stage["delta"]["revised"].items():
                if rebuilt.get(k)!=old:
                    raise RuntimeError("revision_parent")
                rebuilt[k]=new
        if rebuilt!=final:
            raise RuntimeError("stage_difference")
        delivered=dict(engine=ENGINE,app=app,parent=parent,phases=phases,delta=difference(before,final),
                       pending=one(db,"SELECT count(*) FROM wl_gap WHERE state='OPEN'"),
                       source_keys=dict(db.execute("SELECT finding,count(distinct source) FROM wl_link GROUP BY finding")))
        matrix=phases[-1]["coverage"]
        delivered["coverage_complete"]=bool(matrix) and all(x["complete"] for x in matrix)
        delivered["conflicts"]=one(db,"SELECT count(*) FROM wl_gap WHERE state='OPEN' AND (reason LIKE '%conflict%' OR reason IN ('prior_minutes','disputed','authorization'))")
        delivered["collection"]="COMPLETE" if phases[-1]["directories"]==one(db,"SELECT count(*) FROM clubs") and not any(k.startswith("failed:") for k in phases[-1]["network"]) else "PARTIAL"
        delivered["publication"]="AWAIT_VERIFY"
        status="SUCCESS" if delivered["coverage_complete"] and not delivered["conflicts"] and delivered["collection"]=="COMPLETE" else "PARTIAL"
        finished=now().isoformat()
        report=dict(run_id=uid,started_at=began,finished_at=finished,origin=event,status=status,
                    club_recovery=delivered,requests=len(records),catalogs=[],results=[])
        db.execute("INSERT INTO live_runs VALUES(?,?,?,?,?,?)",(uid,began,finished,event,status,dump(report)))
        db.commit()
    latest=BASE/"audit/live_deployment/latest_run.json"
    latest.parent.mkdir(parents=True,exist_ok=True)
    latest.write_text(dump(report))
    archive=pack_evidence(work,"daily-evidence.tar.gz",records,latest)
    if store.head()!=(base,pointer):
        raise RuntimeError("parent_changed")
    return dict(club_exit=0 if status=="SUCCESS" else 2,club_recovery=delivered,
                evidence_archive=str(archive),evidence_tag=asset,isolated=isolated,formal_ingestion=not isolated)




def read_plan(store,base):
    import base64  # GitHub Contents JSON
    path="reports/production/20261221/workload-002/plan.json"
    obj=store.api("GET",store.base+"/contents/"+path+"?ref="+base,allow404=True)
    return json.loads(base64.b64decode(obj["content"],validate=False)) if obj else None
