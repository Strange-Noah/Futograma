"""Inspect immutable target before building. Never infer success from a timeout."""
import hashlib,json,os,subprocess,urllib.request,urllib.error
from pathlib import Path

FILES=("index.html","app.js","style.css")


def target(manifest,front,web):
    def read(name):
        return web[name] if isinstance(web,dict) else (web/name).read_bytes()
    return dict(frontend=front,manifest=hashlib.sha256(manifest).hexdigest(),
                browser=json.loads(manifest)["browser_sha256"],
                static={name:hashlib.sha256(read(name)).hexdigest() for name in FILES})


def unchanged(expected,fetch):
    try:
        if json.loads(fetch("target.json"))!=expected:
            return False
        if hashlib.sha256(fetch("data/manifest.json")).hexdigest()!=expected["manifest"]:
            return False
        return all(hashlib.sha256(fetch(name)).hexdigest()==digest for name,digest in expected["static"].items())
    except urllib.error.HTTPError as exc:
        if exc.code==404:
            return False
        raise


def main():
    from squad_pipeline.cloud.hosted_guard import require_hosted
    from .pages_generation import delivery
    from datetime import datetime,timezone
    root=require_hosted()
    pointer=json.loads((root/"private-pointer/current.json").read_bytes())
    rev=subprocess.check_output(["git","-C","private-pointer","log","-1","--format=%H","HEAD","--","current.json"],text=True).strip()
    raw=(root/"site-index/data/manifest.json").read_bytes()
    manifest=json.loads(raw)
    if not delivery(pointer,rev,manifest,manifest,datetime.now(timezone.utc))["consistent"]:
        raise RuntimeError("stale_transport")
    front=os.environ["APPROVED_PAGES_SHA"]
    def fetch(path):
        with urllib.request.urlopen("https://strange-noah.github.io/Futograma/"+path,timeout=15) as r:
            return r.read(32 * 1024 * 1024)
    from .club_pages import render
    assets=render(root/"private-pointer/database",pointer)
    same=unchanged(target(raw,front,assets),fetch)
    with open(os.environ["GITHUB_OUTPUT"],"a") as f:
        print("same="+str(same).lower(),file=f)
        print("data_commit="+rev,file=f)
        print("sqlite_sha256="+manifest["version"]["sqlite_sha256"],file=f)


if __name__=="__main__":
    main()
