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


def stages(plan,event,app,parent,run_id,attempt,*,intent=""):
    if event=="schedule" or not intent:
        return ("daily",)
    if (event!="workflow_dispatch" or not plan or plan.get("id")!=intent
        or plan.get("parent")!=parent or plan.get("application")!=app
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
    from .plans import validate,verify_runtime,read_plan,claim,advance
    intent=plan.get("id","") if isolated and plan else os.environ.get("FUTOGRAMA_PLAN_ID","")
    if event=="schedule":
        intent=""
    owner=rid
    if intent:
        if not isolated:
            plan=read_plan(store,base)
            verify_runtime(base,plan,app)
        clubs=[c["club_id"] for c in json.loads((ROOT/"ops/cloud/clubs.json").read_text()) if c["enabled"]]
        tree=os.environ["EXPECTED_TREE"] if isolated else json.loads(os.environ["REVIEWED_SOFTWARE"])["tree"]
        validate(plan,intent,app,tree,pointer["current"],clubs,at or now())
    modes=stages(plan,event,app,parent,rid,attempt,intent=intent)
    if intent and not isolated:
        owner=claim(store,plan,base,rid,attempt)["original"]
    asset="daily-evidence-"+rid+("-"+attempt if intent and attempt!="1" else "")
    uid="workload-"+rid+"-"+attempt
    began=(at or now()).isoformat()
    from .resume import Checkpoint,archive as pack_evidence
    checkpoint=final_checkpoint=None
    restored_daily=False
    resumed_phases=[]
    if not isolated and "backfill" in modes:
        checkpoint=Checkpoint(store,work,app,base,parent,plan)
        final_checkpoint=Checkpoint(store,work/"daily-checkpoint",app,base,parent,plan,"daily")
        restored_daily=final_checkpoint.restore(Path(database),owner)
        if not restored_daily:
            checkpoint.restore(Path(database),owner)
    phases=[]
    records=[]
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.executescript(DDL)
        db.execute("CREATE TABLE IF NOT EXISTS pipeline_checkpoints(scope TEXT PRIMARY KEY,completed_at TEXT)")
        before=snapshot(db)
        for mode in modes:
            resumed=one(db,"SELECT result FROM wl_phase WHERE parent=? AND run=? AND phase=?",(parent,owner,mode))
            if resumed:
                phases.append(json.loads(resumed))
                resumed_phases.append(phases[-1])
                continue
            tick=now() if mode=="daily" and intent else (at or now())
            year=tick.astimezone(MADRID).date()
            season=year.year-int(year.month<7)
            first=str(season)+"-07-01"
            for half,a,b in (("H1",first,str(season+1)+"-01-01"),("H2",str(season+1)+"-01-01",str(season+1)+"-07-01")):
                if a<=year.isoformat() and not one(db,"SELECT 1 FROM periods WHERE start_date=?",(a,)):
                    db.execute("INSERT INTO periods VALUES(?,?,?,?,?,?)",
                               (f"{season}-{(season+1)%100:02}_{half}",f"{season}/{(season+1)%100:02}",half,a,b,"Europe/Madrid"))
            scope=RunScope(mode,first,tick,parent,owner)
            client=Client(uid+"-"+mode,budget=160 if mode=="backfill" else 750,
                          allowed_hosts=set(HOSTS)|{"www.fotmob.com"})
            stage=checkpoint if mode=="backfill" else final_checkpoint
            live=Evidence(db,scope,client,stage.tag if stage else asset)
            def inputs():
                if mode=="backfill":
                    # Current scope, then prior response bodies, before requesting missing detail.
                    yield from reviewed(store,work,plan["assets"])
                    asset_info,=[x for x in plan["assets"] if x["tag"].startswith("daily-evidence-")]
                    tag=asset_info["tag"]
                    archive=download(store,tag,"daily-with-audits.tar.gz",work,asset_info["sha256"])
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
            result.update(checkpoint=stage.tag if stage else None,national_calendar=live.national,directory=live.directory,
                          attempt=attempt,network=dict(live.health),calls=client.calls,
                          since=getattr(live,"since",None),directories=len(live.calendar))
            # Each successful scope records its own watermark in wl_scan/wl_progress.
            db.execute("UPDATE wl_phase SET result=? WHERE parent=? AND run=? AND phase=?",
                       (dump(result),parent,owner,mode))
            db.commit()
            if stage:
                stage.save(database,records if mode=="daily" else client.records,owner)
                advance(store,intent,rid,mode.upper(),checkpoint=stage.tag)
            phases.append(result)
            print("WORKLOAD_END",mode,client.calls,result["changes"],flush=True)
        final=snapshot(db)
        rebuilt=dict(before)
        for stage in reversed(resumed_phases):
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
        delivered=dict(intent=intent,run=rid,attempt=attempt,engine=ENGINE,app=app,parent=parent,phases=phases,delta=difference(before,final),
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
    if checkpoint and resumed_phases:
        restored=(final_checkpoint if restored_daily else checkpoint).work/"resumed-stage.tar.gz"
        combined=work/"merged-evidence.tar.gz"
        with tarfile.open(combined,"x:gz") as out:
            for origin,path in enumerate((restored,archive)):
                with tarfile.open(path,"r:gz") as src:
                    for item in src:
                        data=src.extractfile(item) if item.isfile() else None
                        if item.name.startswith("metadata/"):
                            item.name="metadata/"+str(origin)+"-"+item.name.split("/")[-1]
                        out.addfile(item,data)
        archive=combined
    if store.head()!=(base,pointer):
        raise RuntimeError("parent_changed")
    return dict(club_exit=0 if status=="SUCCESS" else 2,club_recovery=delivered,
                evidence_archive=str(archive),evidence_tag=asset,isolated=isolated,formal_ingestion=not isolated)
