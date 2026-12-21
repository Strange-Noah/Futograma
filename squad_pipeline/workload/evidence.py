"""Authenticated archive reads and bounded discovery. No recovery engine imports."""
import base64
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re
import tarfile
from urllib.parse import urljoin
from datetime import date, timedelta

from ..cloud.quality import sha
from ..core import ROOT
from ..live_sources import Client, HOSTS
from ..source_redirects import fetch_fixture_discovery
from ..international_discovery import payload
from ..live_parse import catalogs
from .membership import priority, roster
from . import one, dump, key, instant, MADRID


def download(store, tag, name, work, checksum=None):
    if not re.fullmatch("(daily-evidence|club-sources)-[0-9]+",tag):
        raise ValueError("asset_tag")
    release=store.api("GET",store.base+"/releases/tags/"+tag)
    matches=[x for x in release["assets"] if x["name"]==name]
    if not matches:
        raise FileNotFoundError(tag)
    asset,=matches
    digest=asset.get("digest","")
    if (release["draft"] or release["tag_name"]!=tag or not 0<asset["size"]<1900000000
            or not re.fullmatch("sha256:[a-f0-9]{64}",digest)
            or checksum and "sha256:"+checksum!=digest):
        raise RuntimeError("asset_metadata")
    path=work/digest[7:]
    if not path.exists():
        store.download(asset["id"],path)
    if sha(path)!=digest[7:] or path.stat().st_size!=asset["size"]:
        raise RuntimeError("asset_digest")
    return path


def daily(path,tag):
    refs={}
    with tarfile.open(path,"r|*") as tar:
        for f in tar:
            if f.isfile() and f.name.startswith("metadata/") and f.name.endswith(".metadata.json"):
                m=json.load(tar.extractfile(f))
                if m.get("http_status")==200 and m.get("path"):
                    refs.setdefault(m["path"],[]).append(m)
    with tarfile.open(path,"r|*") as tar:
        for f in tar:
            if f.name in refs:
                if not f.isfile() or f.size>6000000:
                    raise RuntimeError("archive_size")
                data=tar.extractfile(f).read()
                for rec in refs.pop(f.name):
                    if hashlib.sha256(data).hexdigest()!=rec["sha256"]:
                        raise RuntimeError("archive_digest")
                    yield dict(rec,asset=tag),data
    if refs:
        raise RuntimeError("archive_incomplete")


def reviewed(store, work):
    for tag,digest in [["club-sources-50619869268","db4eaffa3b42c7d3ed7ab117c30fb26b7d63b8dd5ee200ae013f536b1e3c62b8"],["club-sources-50612677643","08a0b8daa04b6ec02035d736b93dc2a839e901ae7fd2f9b133d465ca5e898ee1"]]:
        path=download(store,tag,"club-sources.jsonl.gz",work,digest)
        with gzip.open(path,"rt") as f:
            if json.loads(next(f))["schema"]!=1:
                raise RuntimeError("archive_schema")
            for line in f:
                kind,r,s=json.loads(line)
                if r.get("http_status",200)==200 and r.get("transport_mode")!="TEST_TRANSPORT":
                    yield dict(r,asset=tag),base64.b64decode(s,validate=True)
