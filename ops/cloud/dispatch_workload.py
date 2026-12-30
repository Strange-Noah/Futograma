"""Read-only recovery for earlier workload tickets. New jobs run locally."""
import argparse
import base64
from datetime import datetime,timezone
import json
import re
import subprocess
import time

from squad_pipeline.workload.plans import REPO,WORKFLOW,PLAN,validate
from squad_pipeline.workload import dump

PUBLIC="Strange-Noah/Futograma"
BASE="/repos/"+REPO
PATH=BASE+"/actions/workflows/"+WORKFLOW


def api(method,path,body=None):
    if method != "GET":
        raise PermissionError("LOCAL_OPERATIONS_ONLY")
    args=["gh","api","--method",method,path]
    if body is not None:
        args+=["--input","-"]
    result=subprocess.run(args,input=dump(body) if body is not None else None,text=True,capture_output=True,timeout=40)
    if result.returncode:
        if method=="GET" and "/releases/tags/" in path and "HTTP 404" in result.stderr:
            return None
        raise RuntimeError("GitHub request failed: "+method+" "+path.split("?")[0])
    return json.loads(result.stdout) if result.stdout.strip() else {}


def content(call,repo,path,head):
    obj=call("GET","/repos/"+repo+"/contents/"+path+"?ref="+head)
    return json.loads(base64.b64decode(obj["content"]))


def preflight(call,intent,at):
    who=call("GET","/user")["login"]
    head=call("GET",BASE+"/git/ref/heads/main")["object"]["sha"]
    app=call("GET","/repos/"+PUBLIC+"/git/ref/heads/main")["object"]["sha"]
    tree=call("GET","/repos/"+PUBLIC+"/git/commits/"+app)["tree"]["sha"]
    plan=content(call,REPO,PLAN,head)
    pointer=content(call,REPO,"current.json",head)
    clubs=[c["club_id"] for c in content(call,PUBLIC,"ops/cloud/clubs.json",app) if c["enabled"]]
    validate(plan,intent,app,tree,pointer["current"],clubs,at)
    if who!=plan["actor"] or call("GET",PATH)["state"]!="active":
        raise RuntimeError("actor_or_workflow")
    if call("GET",BASE+"/releases/tags/workload-intent-"+intent):
        raise RuntimeError("claimed_check_receipts")
    for wf in [WORKFLOW,"release-operations.yml"]:
        flow=content(call,REPO,".github/workflows/"+wf,head)
        rev=json.loads(flow["env"]["REVIEWED_SOFTWARE"])
        if (flow["env"]["EXPECTED_CODE_SHA"]!=app or rev["sha"]!=app or rev["tree"]!=tree or
            rev["state"]!="approved" or rev["conclusion"]!="success" or
            flow["concurrency"]!={"group":"futograma-data-authority-and-recovery","queue":"max","cancel-in-progress":False}):
            raise RuntimeError("pins")
        if wf==WORKFLOW and "plan_id" not in flow["on"]["workflow_dispatch"]["inputs"]:
            raise RuntimeError("plan_input")
    for repo in (REPO,PUBLIC):
        p="/repos/"+repo
        page=1
        while True:
            branches=call("GET",p+"/branches?per_page=100&page="+str(page))
            if any(re.search(r"(?:^|[./_-])(?:write|writer|production)?locks?(?:$|[./_-])",x["name"],re.I) for x in branches):
                raise RuntimeError("check_locks")
            if len(branches)<100:
                break
            page+=1
        for state in ("queued","in_progress","waiting","pending","requested"):
            if call("GET",p+"/actions/runs?branch=main&per_page=1&status="+state)["total_count"]:
                raise RuntimeError("busy")
    baseline=[x["id"] for x in recent(call)]
    if head!=call("GET",BASE+"/git/ref/heads/main")["object"]["sha"]:
        raise RuntimeError("controller_moved")
    return dict(id=intent,head=head,app=app,actor=who,baseline=baseline,
                workflow=WORKFLOW,ref="main",created=at.isoformat())


def recent(call):
    return call("GET",PATH+"/runs?branch=main&event=workflow_dispatch&per_page=100")["workflow_runs"]


def locate(call,ticket):
    hits=[x for x in recent(call) if x["id"] not in ticket["baseline"]
          and x["head_sha"]==ticket["head"] and x["actor"]["login"]==ticket["actor"]
          and x["display_title"]=="Workload "+ticket["id"] and x["event"]=="workflow_dispatch"]
    if len(hits)>1:
        raise RuntimeError("duplicate_dispatch")
    return hits[0] if hits else None


def dispatch(call,intent,at,submit=False,recover=False,wait=0):
    if len(intent)!=64 or set(intent)-set("0123456789abcdef"):
        raise ValueError("intent")
    tag="workload-request-"+intent
    record=call("GET",BASE+"/releases/tags/"+tag)
    if record:
        ticket=json.loads(record["body"])
        if ticket["id"]!=intent or not recover or submit:
            raise RuntimeError("existing_request_reconcile_only")
    else:
        if recover:
            raise RuntimeError("request_missing")
        ticket=preflight(call,intent,at)
        if not submit:
            return dict(state="DRY_RUN",**ticket)
        # Unique prerelease creation wins before any POST to Actions. Never retry an ambiguous POST.
        record=call("POST",BASE+"/releases",dict(tag_name=tag,target_commitish=ticket["head"],
                    name="Manual workload request",body=dump(ticket),prerelease=True))
        saved=call("GET",BASE+"/releases/tags/"+tag)
        if record["id"]!=saved["id"] or json.loads(saved["body"])!=ticket:
            raise RuntimeError("intent_readback")
        check=preflight(call,intent,datetime.now(timezone.utc))
        if any(ticket[k]!=check[k] for k in ("head","actor","app","baseline")):
            raise RuntimeError("dispatch_state_changed")
        try:
            call("POST",PATH+"/dispatches",dict(ref="main",inputs=dict(mode="update",plan_id=intent)))
        except (RuntimeError,subprocess.TimeoutExpired,OSError):
            pass
    until=time.monotonic()+wait
    while True:
        found=locate(call,ticket)
        if found:
            ticket["actual"]={k:found[k] for k in ("id","event","head_sha","run_attempt","status","conclusion")}
            if found["status"]=="completed":
                claim=call("GET",BASE+"/releases/tags/workload-intent-"+intent)
                proof=json.loads(claim["body"]) if claim else {}
                current=content(call,REPO,"current.json","main")["current"]
                ticket["promotion_confirmed"]=bool(proof.get("id")==intent and proof.get("state")=="CONSUMED"
                    and str(proof.get("run"))==str(found["id"]) and proof.get("version")==current["version"]
                    and proof.get("sha256")==current["database"]["sha256"])
                receipt=content(call,REPO,"reports/production/latest.json","production-reports")
                actions=receipt.get("recovery_or_retry_actions") if isinstance(receipt,dict) else None
                ticket["verified"]=bool(ticket["promotion_confirmed"] and isinstance(actions,dict)
                    and str(receipt.get("run_id"))==str(found["id"]) and
                    str(receipt.get("run_attempt"))==str(found["run_attempt"]) and
                    receipt.get("application_code_commit")==ticket["app"] and
                    receipt.get("recovery_or_retry_actions",{}).get("club_recovery",{}).get("intent")==intent and
                    receipt.get("snapshot_publication",{}).get("published"))
                if ticket["verified"]:
                    current=content(call,REPO,"current.json","main")["current"]
                    ticket["verified"]=current["version"]==receipt["after"]["version"] and current["database"]["sha256"]==receipt["after"]["database"]["sha256"]
            if submit or recover:
                saved=call("PATCH",BASE+"/releases/"+str(record["id"]),dict(body=dump(ticket)))
                if json.loads(saved["body"])!=ticket:
                    raise RuntimeError("run_link_readback")
            if found["status"]=="completed":
                return dict(state="PUBLISHED" if ticket.get("verified") else "CHECK_DELIVERY_ONLY" if ticket["promotion_confirmed"] else "RECONCILE",**ticket)
        if time.monotonic()>=until:
            return dict(state="TRACK" if found else "UNCONFIRMED_NO_REDISPATCH",**ticket)
        time.sleep(min(30,max(0,until-time.monotonic())))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--plan-id",required=True)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--submit",action="store_true")
    modes.add_argument("--recover",action="store_true")
    parser.add_argument("--wait",type=int,default=0)
    args=parser.parse_args()
    if args.submit:
        parser.error("Manual Actions dispatch retired. Use local operations.")
    result=dispatch(api,args.plan_id,datetime.now(timezone.utc),args.submit,args.recover,args.wait)
    print(dump(result))
    if result["state"] not in ("PUBLISHED","DRY_RUN"):
        raise SystemExit(2)
