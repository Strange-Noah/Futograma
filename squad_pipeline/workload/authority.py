"""Shared control-head fencing. A claim alone never grants publication authority."""
import base64,json
from . import key,dump
from ..cloud.storage import StaleWriter

LEDGER="workload/windows.json"


def window(season,clubs,day):
    return key(season,sorted(set(clubs)),day)


class Ledger:
    def __init__(self,authority,approval):
        self.store=authority
        self.approval=approval

    def claim(self,expected,pointer,binding,*,takeover=None):
        if self.approval(binding) is not True or binding.get("origin") not in ("mac-formal","hosted","takeover"):
            raise PermissionError("writer_approval")
        head,live,state=self.store.read()
        if head!=expected or live!=pointer or live["current"]["database"]["sha256"]!=binding["parent"]:
            raise StaleWriter("parent_changed")
        if not binding.get("window"):
            raise ValueError("missing_window")
        if binding["window"] in state.get("completed",{}):
            return None
        if binding['window'] in state.get('interrupted',{}):
            raise StaleWriter('resume_preserved_inputs')
        previous=state.get("owner")
        if previous and (not takeover or not takeover(previous,head,binding)):
            raise StaleWriter("active_window")
        n=state.get("generation",0)+1
        updated=dict(state,generation=n,owner=binding)
        try:
            new=self.store.swap(head,updated,None)
        except (OSError,TimeoutError):
            new,actual,seen=self.store.read()
            if actual!=pointer or seen!=updated:raise
        if self.store.read()!=(new,pointer,updated):
            raise StaleWriter("claim_changed")
        return (new,n,binding)

    def interrupt(self,token,pointer,diagnostic):
        expected,n,binding=token
        head,live,state=self.store.read()
        if (head!=expected or live!=pointer or state['generation']!=n or state['owner']!=binding
                or not diagnostic or self.approval(binding) is not True):
            raise StaleWriter('interrupt_fence')
        faults=dict(state.get('interrupted',{}))
        faults[binding['window']]=dict(owner=binding,diagnostic=diagnostic)
        updated=dict(state,owner=None,interrupted=faults)
        try:
            new=self.store.swap(head,updated,None)
        except OSError:
            new,actual,seen=self.store.read()
            if actual!=pointer or seen!=updated:raise
        if self.store.read()!=(new,pointer,updated):raise StaleWriter('interrupt_changed')

    def complete(self,token,pointer,child=None,proof=None,*,calendar=None):
        expected,n,binding=token
        if self.approval(binding) is not True or binding.get("origin") not in ("mac-formal","hosted","takeover"):
            raise PermissionError("writer_approval")
        head,live,state=self.store.read()
        if (head!=expected or live!=pointer or state["generation"]!=n or
            state["owner"]!=binding or not proof):
            raise StaleWriter("lost_generation")
        if child is not None and (child["previous"]!=pointer["current"] or child["generation"]!=pointer["generation"]+1
            or child["current"]["parent_head"]!=head or child["current"]["code_commit"]!=binding["app"]):
            raise StaleWriter("child_binding")
        done=dict(state.get("completed",{}))
        done[binding["window"]]=dict(owner=binding,proof=proof,version=(child or live)["current"]["version"])
        final=dict(state,owner=None,completed=done)
        try:
            after=self.store.swap(head,final,child,**({"calendar":calendar} if calendar is not None else {}))
        except (OSError,TimeoutError):
            after,actual,seen=self.store.read()
            if seen!=final or actual!=(child or live):
                raise
        if self.store.read()!=(after,child or live,final):
            raise StaleWriter("final_readback")
        return after


class GitAuthority:
    """One direct descendant, nonforced ref change, both records in one tree."""
    def __init__(self,store):
        if store.ref!="main" or store.repository!="Strange-Noah/Futograma-data":
            raise PermissionError("authority")
        self.store=store

    def read(self):
        s=self.store
        head,pointer=s.head()
        row=s.api("GET",s.base+"/contents/"+LEDGER+"?ref="+head,allow404=True)
        state=json.loads(base64.b64decode(row["content"])) if row else {}
        return head,pointer,state

    def swap(self,head,ledger,pointer,*,calendar=None):
        s=self.store
        commit=s.api("GET",s.base+"/git/commits/"+head)
        files={LEDGER:ledger}
        if pointer is not None:
            files["current.json"]=pointer
        entries=[dict(path=k,mode="100644",type="blob",content=dump(v)+"\n") for k,v in files.items()]
        if calendar is not None:
            from .calendar_delivery import DATABASE,MANIFEST
            if set(calendar)!={DATABASE,MANIFEST} or ledger.get("owner") is not None:
                raise ValueError("invalid_calendar_transaction")
            entries.extend(dict(path=k,mode="100644",type="blob",sha=v) for k,v in calendar.items())
        elif pointer is not None:
            raise ValueError("calendar_required")
        tree=s.api("POST",s.base+"/git/trees",dict(base_tree=commit["tree"]["sha"],tree=entries))
        new=s.api("POST",s.base+"/git/commits",dict(message="Record workload window",parents=[head],tree=tree["sha"]))
        for path,oid in (calendar or {}).items():
            if s.api("GET",s.base+"/contents/"+path+"?ref="+new["sha"])["sha"]!=oid:
                raise ValueError("calendar_commit_readback")
        s.api("PATCH",s.base+"/git/refs/heads/main",dict(sha=new["sha"],force=False))
        return new["sha"]


def ensure_object(path,lookup,send,readback):
    """A lost response may mean success. Reconcile by digest, never blind retry."""
    from ..cloud.quality import sha
    digest=sha(path)
    remote=lookup(digest)
    if not remote:
        try:
            remote=send(path,digest)
        except (TimeoutError,OSError):
            remote=lookup(digest)
            if not remote:
                raise
    if remote["size"]!=path.stat().st_size or readback(remote)!=digest:
        raise ValueError("asset_readback")
    return remote


def planned_window(at,clubs):
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    if at.tzinfo is None or not clubs:
        raise ValueError("missing_window")
    local=at.astimezone(ZoneInfo("Asia/Shanghai"))
    due=local.replace(hour=8,minute=17,second=0,microsecond=0)
    if due>local:
        due-=timedelta(days=1)
    return window(due.year-int(due.month<7),clubs,due.date().isoformat())


def hosted_claim(store,work):
    """Called before downloading a parent. A stopped owner needs explicit reconciliation."""
    import os
    from datetime import datetime,timezone
    from ..cloud.hosted_guard import require_hosted,require_mode
    from .plans import REPO,WORKFLOW,validate,verify_runtime,read_plan
    from .session import git,write
    root=require_hosted()
    require_mode("update")
    env=os.environ
    event=env["GITHUB_EVENT_NAME"]
    controller=env["FUTOGRAMA_DRIVER_HEAD"]
    application=git("rev-parse","HEAD")
    tree=git("rev-parse","HEAD^{tree}")
    review=json.loads(env["REVIEWED_SOFTWARE"])
    if (event not in ("schedule","workflow_dispatch") or env.get("FUTOGRAMA_WINDOW_PROTOCOL")!="v1"
        or env.get("GITHUB_REPOSITORY")!=REPO or env.get("GITHUB_REF")!="refs/heads/main"
        or env.get("GITHUB_WORKFLOW_REF")!=REPO+"/.github/workflows/"+WORKFLOW+"@refs/heads/main"
        or env.get("EXPECTED_CODE_SHA")!=application or env.get("FUTOGRAMA_MODE")!="update"
        or not env["GITHUB_RUN_ID"].isdigit() or not env["GITHUB_RUN_ATTEMPT"].isdigit()
        or review.get("state")!="approved" or review.get("sha")!=application or review.get("tree")!=tree):
        raise PermissionError("window_approval")
    authority=GitAuthority(store)
    head,pointer,state=authority.read()

    current=pointer["current"]
    clubs=[x["club_id"] for x in json.loads((root/"ops/cloud/clubs.json").read_bytes()) if x["enabled"]]
    at=datetime.now(timezone.utc)
    day=planned_window(at,clubs)
    if event=='schedule':
        receipt=store.api('GET',store.base+'/actions/runs/'+env['GITHUB_RUN_ID'])
        from . import instant
        due=planned_window(instant(receipt['created_at']),clubs)
        if receipt['event']!='schedule' or receipt['head_sha']!=controller:
            raise StaleWriter('schedule_identity')
        if due!=day and due not in state.get('completed',{}):raise StaleWriter('expired_schedule')
        day=due
    if day in state.get("completed",{}):
        return None
    if controller!=head or state.get('owner'):
        raise StaleWriter("controller_changed")
    intent=env.get("FUTOGRAMA_PLAN_ID") or ""
    if event=="workflow_dispatch":
        plan=validate(read_plan(store,head),intent,application,tree,current,clubs,at)
        verify_runtime(head,plan,application)
        if plan.get("window")!=day:
            raise PermissionError("plan_window")
    elif intent:
        raise PermissionError("scheduled_plan")
    binding=dict(origin="hosted",controller=head,parent=current["database"]["sha256"],
                 version=current["version"],app=application,tree=tree,window=day,plan=intent,
                 run=env["GITHUB_RUN_ID"],attempt=env["GITHUB_RUN_ATTEMPT"])
    def check(owner):
        if owner!=binding or json.loads(env["REVIEWED_SOFTWARE"])!=review or git("rev-parse","HEAD")!=application:
            raise PermissionError("owner_changed")
        return True
    ledger=Ledger(authority,check)
    token=ledger.claim(head,pointer,binding)
    if not token:
        return None
    write(work/"window.json",dict(controller=head,claim=token[0],generation=token[1],owner=binding))
    return ledger,token
