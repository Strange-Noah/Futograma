"""Compatibility probe. No publication, credentials or network requests."""
import json,subprocess,sys,tempfile
from pathlib import Path
from squad_pipeline.core import ROOT
from squad_pipeline.workload.session import write
from squad_pipeline.cloud.quality import sha

STAGE="""
import sys,json
from pathlib import Path
from ops.cloud.build_pages import stage_data
source,dest,revision,front=sys.argv[1:]
print(json.dumps(stage_data(Path(source),Path(dest),json.load(sys.stdin),revision,front)))
"""


def pair(cwd,front,source,pointer,revision,temp):
    if subprocess.check_output(["git","rev-parse","HEAD"],cwd=cwd,text=True).strip()!=front or subprocess.check_output(["git","status","--porcelain"],cwd=cwd):
        raise ValueError("unreviewed_frontend")
    with tempfile.TemporaryDirectory(dir=temp) as folder:
        stage=Path(folder)/"stage"
        proc=subprocess.run([sys.executable,"-B","-c",STAGE,str(source.resolve()),str(stage),revision,front],
            input=json.dumps(pointer),capture_output=True,text=True,cwd=cwd)
        if proc.returncode:
            return dict(accepted=False,reason=proc.stderr.splitlines()[-1][:200])
        result=subprocess.check_output(["node",str(ROOT/"ops/cloud/render_workload.mjs"),
            str(stage/"data/browser.json")],cwd=cwd,text=True)
        return dict(accepted=True,render=json.loads(result),receipt=json.loads(proc.stdout))


def site_input(root,m,online):
    import re,uuid
    folder=root/"site/data"
    folder.mkdir(parents=True,exist_ok=True)
    rev=m["site_commit"]
    if not re.fullmatch("[0-9a-f]{40}",rev):
        raise ValueError("site_commit")
    for name in ("manifest.json","browser.json"):
        path=folder/name
        if path.exists():
            continue
        if not online:
            raise FileNotFoundError(name)
        tmp=folder/(uuid.uuid4().hex+".part")
        with tmp.open("xb") as out:
            subprocess.run(["gh","api","--method","GET","-H","Accept: application/vnd.github.raw+json",
               "repos/Strange-Noah/Futograma-data/contents/data/"+name+"?ref="+rev],stdout=out,check=True,timeout=180)
        if (name=="manifest.json" and json.loads(tmp.read_bytes())!=m["site_manifest"] or
            name=="browser.json" and sha(tmp)!=m["site_manifest"]["browser_sha256"]):
            raise ValueError("site_input")
        tmp.replace(path)


def matrix(root,m,work):
    freeze=json.loads((work/"freeze.json").read_text())
    rows={}
    for label,source,pointer in [("current",root/"site/data",m["pointer"]),("candidate",work/"export/data",freeze["pointer"])]:
        manifest=json.loads((source/"manifest.json").read_text())
        if manifest!=(m["site_manifest"] if label=="current" else freeze["manifest"]) or sha(source/"browser.json")!=manifest["browser_sha256"]:
            raise ValueError("transport_mismatch")
        for ui,cwd,front in [("old",ROOT.parent/"old-ui",m["site_manifest"]["version"]["code_commit"]),("new",ROOT,m["app"])]:
            item=pair(cwd,front,source,pointer,m["pointer_commit"],work)
            rows[ui+"_"+label]=item
            write(work/"matrix.json",rows)
    if not all(rows[k]["accepted"] for k in ("new_current","new_candidate","old_current")):
        raise ValueError("compatibility")
    old=rows["old_candidate"]
    if not old["accepted"] and "participation" not in old["reason"].lower():
        raise ValueError("unexpected_old_contract_failure")
    return {k:r["accepted"] for k,r in rows.items()}
