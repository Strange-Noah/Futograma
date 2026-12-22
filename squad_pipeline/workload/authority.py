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
        self.approval(binding)
        head,live,state=self.store.read()
        if head!=expected or live!=pointer or live["current"]["database"]["sha256"]!=binding["parent"]:
            raise StaleWriter("parent_changed")
        if binding["window"] in state.get("completed",{}):
            return None
        previous=state.get("owner")
        if previous and (not takeover or not takeover(previous,head,binding)):
            raise StaleWriter("active_window")
        n=state.get("generation",0)+1
        updated=dict(state,generation=n,owner=binding)
        new=self.store.swap(head,updated,None)
        if self.store.read()!=(new,pointer,updated):
            raise StaleWriter("claim_changed")
        return (new,n,binding)

    def complete(self,token,pointer,child=None,proof=None):
        expected,n,binding=token
        self.approval(binding)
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
            after=self.store.swap(head,final,child)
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

    def swap(self,head,ledger,pointer):
        s=self.store
        commit=s.api("GET",s.base+"/git/commits/"+head)
        files={LEDGER:ledger}
        if pointer is not None:
            files["current.json"]=pointer
        tree=s.api("POST",s.base+"/git/trees",dict(base_tree=commit["tree"]["sha"],
             tree=[dict(path=k,mode="100644",type="blob",content=dump(v)+"\n") for k,v in files.items()]))
        new=s.api("POST",s.base+"/git/commits",dict(message="Record workload window",parents=[head],tree=tree["sha"]))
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
