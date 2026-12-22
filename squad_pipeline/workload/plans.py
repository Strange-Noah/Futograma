"""Validated, one-use intent. No credentials or arbitrary source locations."""
import base64
from datetime import datetime,timezone,timedelta
import json
import os
import re
import subprocess
from . import dump, key, instant

REPO="Strange-Noah/Futograma-data"
TASK="CUR-20261222-002"
INSTRUCTION="14e06a57f49fcfb0cbb8c5b000fc6be838a6603c"
PLAN="reports/production/"+TASK[4:12]+"/local-"+TASK[-3:]+"/plan.json"
WORKFLOW="data-platform.yml"


def read_plan(store,base):
    obj=store.api("GET",store.base+"/contents/"+PLAN+"?ref="+base,allow404=True)
    if not obj:
        raise ValueError("missing_plan")
    return json.loads(base64.b64decode(obj["content"]))


def validate(plan,intent,app,tree,current,clubs,at):
    if not plan or not re.fullmatch("[0-9a-f]{64}",intent or ""):
        raise ValueError("plan_required")
    body={k:v for k,v in plan.items() if k!="id"}
    if intent!=plan.get("id") or intent!=key(body):
        raise ValueError("plan_id")
    fixed=dict(schema=1,ticket=TASK,instruction=INSTRUCTION,application=app,tree=tree,
               event="workflow_dispatch",mode="update",repo=REPO,ref="main",workflow=WORKFLOW,
               version=current["version"],parent=current["database"]["sha256"],clubs=sorted(clubs))
    for k,v in fixed.items():
        if plan.get(k)!=v:
            raise ValueError("plan_"+k)
    if not re.fullmatch("[0-9a-f]{40}",app) or not re.fullmatch("[0-9a-f]{40}",tree):
        raise ValueError("plan_checkout")
    a,b=instant(plan["created"]),instant(plan["expires"])
    if not a<=at<b<=a+timedelta(hours=24):
        raise ValueError("expired_plan")
    assets=plan.get("assets",[])
    tags=set()
    for x in assets:
        tag=x["tag"]
        if (set(x)!={"tag","sha256"} or not re.fullmatch("(club-sources-[0-9]+|daily-evidence-[0-9]+(?:-[0-9]+)?)",tag)
                or not re.fullmatch("[0-9a-f]{64}",x["sha256"]) or tag in tags):
            raise ValueError("plan_asset")
        tags.add(tag)
    if not tags or sum(t.startswith("daily-evidence-") for t in tags)!=1:
        raise ValueError("plan_daily_asset")
    if not re.fullmatch("[a-zA-Z0-9-]{1,39}",plan["actor"]):
        raise ValueError("plan_actor")
    return plan


def verify_runtime(base,plan,app):
    if (os.environ.get("GITHUB_REPOSITORY")!=REPO or os.environ.get("GITHUB_REF")!="refs/heads/main"
        or os.environ.get("GITHUB_WORKFLOW_REF")!=REPO+"/.github/workflows/"+WORKFLOW+"@refs/heads/main"
        or os.environ.get("FUTOGRAMA_DRIVER_HEAD")!=base or os.environ.get("GITHUB_ACTOR")!=plan["actor"]
        or os.environ.get("GITHUB_TRIGGERING_ACTOR",plan["actor"])!=plan["actor"]
        or os.environ.get("GITHUB_EVENT_NAME")!="workflow_dispatch" or os.environ.get("FUTOGRAMA_MODE")!="update"):
        raise ValueError("controller_binding")
    actual=subprocess.check_output(["git","rev-parse","HEAD","HEAD^{tree}"],text=True).splitlines()
    review=json.loads(os.environ["REVIEWED_SOFTWARE"])
    if actual!=[app,plan["tree"]] or review["sha"]!=app or review["tree"]!=plan["tree"] or review["state"]!="approved":
        raise ValueError("application_checkout")


def record(store,plan):
    return store.api("GET",store.base+"/releases/tags/workload-intent-"+plan["id"],allow404=True)


def claim(store,plan,base,run,attempt):
    """Called inside the existing serialized writer. Creation is a single-use tag."""
    if store.head()[0]!=base:
        raise RuntimeError("parent_changed")
    old=record(store,plan)
    if old:
        body=json.loads(old["body"])
        if body.get("state")=="CONSUMED":
            raise RuntimeError("plan_consumed")
        if body["base"]!=base or body["id"]!=plan["id"]:
            raise RuntimeError("claim_binding")
        if run!=body["run"]:
            prev=store.api("GET",store.base+"/actions/runs/"+body["run"])
            if (prev["status"]!="completed" or prev["conclusion"] not in {"failure","cancelled","timed_out"}
                or prev["head_sha"]!=base or prev["event"]!="workflow_dispatch" or prev["actor"]["login"]!=plan["actor"]
                or prev["path"]!=".github/workflows/"+WORKFLOW):
                raise RuntimeError("resume_not_authorized")
        elif int(attempt)<=int(body["attempt"]):
            raise RuntimeError("duplicate_attempt")
        body.update(run=run,attempt=attempt)
        store.api("PATCH",store.base+"/releases/"+str(old["id"]),dict(body=dump(body)))
    else:
        body=dict(id=plan["id"],base=base,run=run,attempt=attempt,original=run,state="CLAIMED")
        store.api("POST",store.base+"/releases",dict(tag_name="workload-intent-"+plan["id"],
            prerelease=True,target_commitish=base,name="Manual workload receipt",body=dump(body)))
    if json.loads(record(store,plan)["body"])!=body:
        raise RuntimeError("claim_readback")
    return body


def advance(store,intent,run,state,**fields):
    existing=record(store,dict(id=intent))
    body=json.loads(existing["body"])
    if body["run"]!=run or body["id"]!=intent or body["state"]=="CONSUMED":
        raise RuntimeError("claim_owner")
    body.update(fields,state=state)
    store.api("PATCH",store.base+"/releases/"+str(existing["id"]),dict(body=dump(body)))
    if json.loads(record(store,dict(id=intent))["body"])!=body:
        raise RuntimeError("receipt_readback")
