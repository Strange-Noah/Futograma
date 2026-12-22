"""Checkpoints remain outside the production pointer. A retry must prove its exact inputs."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tarfile

from ..cloud.quality import pack, unpack, inspect, sha
from ..core import ROOT
from . import dump, key, one


def archive(work,name,records,report=None):
    packed={}
    path=work/name
    with tarfile.open(path,"x:gz") as tar:
        for i,r in enumerate(records):
            if not r.get("path"):
                continue
            raw=(ROOT/r["path"]).resolve()
            if not raw.is_relative_to(ROOT) or sha(raw)!=r["sha256"]:
                raise RuntimeError("evidence_digest")
            if r["sha256"] not in packed:
                packed[r["sha256"]]=r["path"]
                tar.add(raw,arcname=r["path"])
            else:
                r=dict(r,source_path=r["path"],path=packed[r["sha256"]])
            meta=work/(name+"-"+str(i)+".metadata.json")
            meta.write_text(dump(r))
            tar.add(meta,arcname="metadata/"+meta.name)
        if report:
            tar.add(report,arcname="workload.json")
    return path


class Checkpoint:
    def __init__(self,store,work,app,base,parent,plan,phase="backfill"):
        self.phase=phase
        self.store,self.work=store,work
        self.work.mkdir(parents=True,exist_ok=True)
        self.binding=dict(app=app,base=base,parent=parent,plan=plan,phase=phase)
        self.tag="workload-stage-"+key(self.binding)

    def check_head(self):
        h,p=self.store.head()
        if h!=self.binding["base"] or p["current"]["database"]["sha256"]!=self.binding["parent"]:
            raise RuntimeError("stage_parent_changed")

    def restore(self,target,rid):
        self.check_head()
        remote=self.store.api("GET",self.store.base+"/releases/tags/"+self.tag,allow404=True)
        if not remote:
            return False
        m=json.loads(remote["body"])
        if (remote["draft"] or remote["tag_name"]!=self.tag or
            m["binding"]!=self.binding or m["run"]!=rid):
            raise RuntimeError("resume_original_attempt_only")
        for name in ("stage.sqlite.gz","stage.tar.gz"):
            asset,=[a for a in remote["assets"] if a["name"]==name]
            path=self.work/("resumed-"+name)
            self.store.download(asset["id"],path)
            if asset["digest"]!="sha256:"+sha(path) or sha(path)!=m[name]:
                raise RuntimeError("stage_integrity")
        path=self.work/"verified-stage.sqlite"
        unpack(self.work/"resumed-stage.sqlite.gz",path)
        if sha(path)!=m["sqlite"] or sha(self.work.parent/"restored.sqlite" if self.phase=="daily" else self.work/"restored.sqlite")!=self.binding["parent"]:
            raise RuntimeError("stage_digest")
        with closing(sqlite3.connect(path)) as db:
            receipt=one(db,"SELECT result FROM wl_phase WHERE parent=? AND run=? AND phase=?",
                        (self.binding["parent"],rid,self.phase))
            if not receipt or json.loads(receipt)["checkpoint"]!=self.tag:
                raise RuntimeError("missing_stage")
        self.check_head()
        path.replace(target)
        return True

    def save(self,database,records,rid):
        self.check_head()
        zipped=self.work/"stage.sqlite.gz"
        pack(database,zipped)
        raw=archive(self.work,"stage.tar.gz",records)
        m=dict(binding=self.binding,sqlite=inspect(database)["sha256"],run=rid)
        for path in (zipped,raw):
            m[path.name]=sha(path)
        remote=self.store.api("POST",self.store.base+"/releases",dict(
            tag_name=self.tag,target_commitish=self.binding["base"],prerelease=True,
            name="Workload phase checkpoint",body=dump(m),draft=True))
        for path in (zipped,raw):
            asset=self.store.upload(remote["id"],path)
            check=self.work/("verify-"+path.name)
            self.store.download(asset["id"],check)
            if sha(check)!=m[path.name] or asset.get("digest")!="sha256:"+m[path.name]:
                raise RuntimeError("stage_readback")
        self.check_head()
        self.store.api("PATCH",self.store.base+"/releases/"+str(remote["id"]),dict(draft=False))
