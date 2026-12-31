"""Portable session state. Only the trusted adapter can own an authority."""
from contextlib import closing,contextmanager
from dataclasses import dataclass
from datetime import datetime,timezone
import fcntl,hashlib,json,os,re,sqlite3,subprocess,uuid
from pathlib import Path

from ..cloud.quality import sha,inspect,snapshot,unpack
from . import dump,key,one

def write(path,record):
    tmp=path.with_name(path.name+"."+uuid.uuid4().hex)
    with tmp.open("x") as f:
        f.write(dump(record)+"\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def secure(root):
    root=Path(root).absolute()
    if root.resolve()!=root or not root.is_dir() or root.stat().st_uid!=os.getuid() or root.stat().st_mode&0o077:
        raise PermissionError("private_workspace_required")
    for p in root.rglob("*"):
        if p.is_symlink() or p.stat().st_uid!=os.getuid() or (p.is_file() and p.stat().st_nlink!=1):
            raise PermissionError("external_path")
    return root


@contextmanager
def exclusive(root):
    with (secure(root)/"session.lock").open("a+") as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def git(*args):
    from ..core import ROOT
    return subprocess.check_output(["git",*args],cwd=ROOT,text=True).strip()


def check_code(manifest):
    if git("status","--porcelain") or git("rev-parse","HEAD")!=manifest["app"] or git("rev-parse","HEAD^{tree}")!=manifest["tree"]:
        raise RuntimeError("checkout_mismatch")


@dataclass(frozen=True)
class RunContext:
    origin:str
    authority:object
    app:str
    tree:str
    controller:str
    pointer_commit:str
    version:str
    parent:str
    plan:str
    window:str
    run:str
    attempt:int
    root:Path
    clock:object
    client:object
    objects:object
    delivery:object=None

    def __post_init__(self):
        if self.origin not in ("mac-copy","mac-formal","hosted","takeover"):
            raise ValueError("origin")
        if self.origin=="mac-copy":
            if self.authority is not None or self.delivery is not None:
                raise PermissionError("isolated")
        elif self.authority is None:
            raise PermissionError("writer_required")
        if not re.fullmatch("[A-Za-z0-9_-]+",self.run) or self.attempt<1:
            raise ValueError("run")

    def binding(self):
        return {k:getattr(self,k) for k in ("origin","app","tree","controller","pointer_commit",
                "version","parent","plan","window","run")}


class Cache:
    """Address immutable objects by content. No credentials stored with receipts."""
    def __init__(self,root,assets):
        self.root=root
        self.objects=root/"objects"
        self.objects.mkdir(exist_ok=True)
        self.items={x["tag"]:x for x in assets}
        if len(self.items)!=len(assets):
            raise ValueError("ambiguous_tags")
        for a in assets:
            if not re.fullmatch("[a-f0-9]{64}",a["sha256"]) or not 0<a["size"]<1900000000:
                raise ValueError("object")
        self.checked=set()

    def meter(self,role,digest,size):
        with (self.root/"transfers.jsonl").open("a") as f:
            f.write(dump(dict(role=role,digest=digest,bytes=size))+"\n")

    def load(self,tag,fetch=None):
        r=self.items[tag]
        h=r["sha256"]
        p=self.objects/h
        if not p.exists():
            if not fetch:
                raise FileNotFoundError(h)
            tmp=self.objects/(uuid.uuid4().hex+".part")
            fetch(r["id"],tmp)
            self.meter("download",h,tmp.stat().st_size)
            if tmp.stat().st_size!=r["size"] or sha(tmp)!=h:
                raise ValueError("object_digest")
            tmp.chmod(0o400)
            tmp.replace(p)
        if h not in self.checked:
            if p.stat().st_size!=r["size"] or sha(p)!=h:
                raise ValueError("cached_digest")
            self.checked.add(h)
        return p

    def archive(self,tag,name,checksum):
        r=self.items[tag]
        if r["name"]!=name or r["sha256"]!=checksum:
            raise ValueError("archive_binding")
        return self.load(tag)

    def restore(self,item,fetch=None):
        info=item["database"]
        digest=info["sha256"]
        if not re.fullmatch("[0-9a-f]{64}",digest):
            raise ValueError("database_id")
        path=self.root/(digest+".sqlite")
        if not path.exists():
            obj=self.items[item["tag"]]
            if obj["id"]!=item["asset_id"] or any(obj[k]!=item["compressed"][k] for k in ("size","sha256")):
                raise ValueError("pointer_asset")
            archive=self.load(item["tag"],fetch)
            tmp=self.root/(uuid.uuid4().hex+".part")
            unpack(archive,tmp,max_bytes=info["size"])
            inspect(tmp,info)
            tmp.chmod(0o400)
            tmp.replace(path)
        inspect(path,info)
        return path

    def capture(self,records,root):
        for r in records:
            if not r.get("path"):
                continue
            p=(root/r["path"]).resolve()
            if not p.is_relative_to(root) or sha(p)!=r["sha256"]:
                raise ValueError("evidence_path")
            dest=self.objects/r["sha256"]
            if not dest.exists():
                tmp=self.objects/(uuid.uuid4().hex+".part")
                with tmp.open("xb") as f:
                    f.write(p.read_bytes())
                tmp.replace(dest)
            if sha(dest)!=r["sha256"]:
                raise ValueError("response_digest")


def batch(db,ctx,phase,inputs,execute):
    """Caller migrates schemas before BEGIN. An interrupted transaction leaves no cursor."""
    db.execute("CREATE TABLE IF NOT EXISTS wl_batch(seq INTEGER PRIMARY KEY,identity TEXT UNIQUE,prev TEXT,digest TEXT,receipt TEXT)")
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        binding=ctx.binding()
        identity=key(binding,phase)
        saved=one(db,"SELECT receipt FROM wl_batch WHERE identity=?",(identity,))
        if saved:
            db.rollback()
            old=json.loads(saved)
            if old["input"]!=key(inputs):
                raise ValueError("input_changed")
            return old
        last=db.execute("SELECT seq,digest FROM wl_batch ORDER BY seq DESC LIMIT 1").fetchone()
        seq,prev=(last[0]+1,last[1]) if last else (1,ctx.parent)
        result=execute()
        if not db.in_transaction:
            raise RuntimeError("detached_cursor")
        record=dict(seq=seq,prev=prev,binding=binding,phase=phase,input=key(inputs),attempt=ctx.attempt,result=result)
        db.execute("INSERT INTO wl_batch VALUES(?,?,?,?,?)",(seq,identity,prev,key(record),dump(record)))
        db.commit()
        return record
    except BaseException:
        db.rollback()
        raise


def verify_chain(db,ctx):
    prev=ctx.parent
    count=0
    for seq,identity,parent,digest,raw in db.execute("SELECT * FROM wl_batch ORDER BY seq"):
        record=json.loads(raw)
        count+=1
        if (seq!=count or record["seq"]!=seq or parent!=prev or record["prev"]!=prev or
            identity!=key(record["binding"],record["phase"]) or key(record)!=digest or record["binding"]!=ctx.binding()):
            raise RuntimeError("broken_chain")
        prev=digest
    return count,prev


def fingerprints(db):
    from .update import snapshot as facts
    tables={t for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def rows(table,fields):
        return sorted((list(x) for x in db.execute("SELECT "+fields+" FROM "+table)),key=dump) if table in tables else []
    business=key(facts(db),rows("club_management_events","club_id,player_id,status,effective_from,end_exclusive,observed_on,verification_status"),
        rows("wl_national","pid,team,start,stop"),rows("wl_nt_scope","pid,first_day,last_day"),
        rows("matches","match_id,kickoff,match_state,result"),rows("players","player_id,display_name"))
    from .availability import effective_inputs
    panels=effective_inputs(db)
    if panels:business=key(business,panels)
    outside=rows("wl_external_service","pid,team,start,stop")
    if outside:business=key(business,outside)
    if 'wl_observed' in tables:
        days=sorted((dep,uid) for dep,uid in db.execute("select dependency,detail from wl_observed where parser='prior_club/1'"))
        if days:business=key(business,days)
    recovery=key(rows("wl_gap","id,state,dependency,first_seen,attempts"),rows("wl_retry","*"),
                 rows("wl_scan","kind,subject,stamp,proof,verified"),rows("wl_binding","*"),rows("wl_progress","*"))
    if "wl_need" in tables:
        recovery=key(recovery,rows("wl_need","*"),rows("wl_path_retry","*"),rows("wl_attempt","*"),rows("wl_observed","*"))
    return dict(business=business,recovery=recovery)


def execute_phase(db,scope,live,inputs,clock,attempt,stage=None,atomic=False):
    from .update import run
    result=run(scope,db,inputs,clock,atomic=atomic,live=live,attempt=attempt,stage=stage)
    return result


def incremental_boundary(db,ctx,previous,send):
    """Optional block protection against a verified baseline, never an implicit upload."""
    seq,tip=verify_chain(db,ctx)
    if not (previous["binding"]==ctx.binding() and previous["seq"]+1==seq):
        raise ValueError("unordered_protection")
    before=previous["blocks"]
    image=db.serialize()
    blocks=[]
    for offset in range(0,len(image),4096):
        block=image[offset:offset+4096]
        digest=hashlib.sha256(block).hexdigest()
        i=offset//4096
        if i>=len(before) or before[i]!=digest:
            send(digest,block)
        blocks.append(digest)
    return dict(binding=ctx.binding(),seq=seq,tip=tip,prev=key(previous),blocks=blocks,sha256=hashlib.sha256(image).hexdigest())


def restore_boundary(db,ctx,prior,boundary,read):
    """Recover only into an empty in-memory verifier. Never overwrite working data."""
    if db.execute("PRAGMA database_list").fetchone()[2] or db.execute("SELECT 1 FROM sqlite_master").fetchone():
        raise PermissionError("verification_target")
    if (boundary["binding"]!=ctx.binding() or prior["binding"]!=ctx.binding()
        or key(prior)!=boundary["prev"] or prior["seq"]+1!=boundary["seq"]):
        raise ValueError("boundary_chain")
    blocks=[]
    for digest in boundary["blocks"]:
        data=read(digest)
        if hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError("invalid_block")
        blocks.append(data)
    image=b"".join(blocks)
    if hashlib.sha256(image).hexdigest()!=boundary["sha256"]:
        raise ValueError("boundary_digest")
    db.deserialize(image)
    if (db.execute("PRAGMA integrity_check").fetchone()[0]!="ok" or db.execute("PRAGMA foreign_key_check").fetchone()
        or verify_chain(db,ctx)!=(boundary["seq"],boundary["tip"])):
        raise ValueError("invalid_checkpoint")
    return boundary["seq"]
