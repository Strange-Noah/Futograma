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
from .discovery import directories, players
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


def retained(db):
    """Resolve each original task by digest. A second snapshot keeps its own timestamp."""
    for url,ev in db.execute("SELECT url,evidence_json FROM match_retry_queue WHERE state!='RESOLVED'"):
        source=json.loads(ev).get("source") or {}
        digest=source.get("reused_body_sha256") or source.get("sha256")
        if not digest or source.get("url",url)!=url:
            continue
        body=one(db,"SELECT payload_gzip FROM cloud_evidence_blobs WHERE payload_sha256=?",(digest,))
        if not body:
            continue
        raw=gzip.decompress(body)
        if hashlib.sha256(raw).hexdigest()!=digest:
            raise RuntimeError("retained_digest")
        record=source.get("reused_source") or source
        if record.get("http_status",200)!=200 or record.get("transport_mode")=="TEST_TRANSPORT":
            continue
        yield dict(record,url=url,sha256=digest,asset="cloud_evidence_blobs"),raw


def profile_order(candidates):
    # Native-only entries have no internal player id. Use the URL on ties.
    return sorted(candidates, key=lambda url: (*candidates[url][:3], url))


class Evidence:
    def __init__(self,db,scope,client,tag):
        self.db,self.scope,self.client,self.tag=db,scope,client,tag
        self.health=Counter()
        self.calendar={}
        self.seen=set()
        self.done=set()
        self.national={}
        self.directory=[]

    def request(self,url,kind):
        if url in self.seen:
            return
        self.seen.add(url)
        try:
            if self.client.calls>=self.client.budget:
                raise ValueError("budget")
            try:
                r,b=fetch_fixture_discovery(self.client,url,kind)
            except RuntimeError as exc:
                if str(exc)!="NETWORK_BUDGET_EXHAUSTED":
                    raise
                raise ValueError("budget") from exc
            if r.get("status")!="SUCCESS":
                raise ValueError(r.get("error") or "http_"+str(r.get("http_status")))
            original=r.get("reused_source",r)
            if original.get("http_status")!=200 or hashlib.sha256(b).hexdigest()!=original.get("sha256"):
                raise RuntimeError("response_digest")
            self.health[kind]+=1
            self.done.add(url)
            self.db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=?",(key("fetch",url),))
            return dict(original,asset=self.tag),b
        except (OSError,ValueError) as error:
            self.health["failed:"+kind]+=1
            stamp=self.scope.stamp
            self.db.execute("""INSERT INTO wl_gap VALUES(?,?,?,?,?,?,?,'OPEN',1,?)
               ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen,state='OPEN',
               attempts=wl_gap.attempts+1,reason=excluded.reason""",
               (key("fetch",url),"fetch",dump(url),str(error)[:90],key(kind),stamp,stamp,kind))

    def resolved(self,link):
        if self.scope.mode=="daily":
            return False
        return bool(one(self.db,"""SELECT 1 FROM wl_response r JOIN wl_claim c ON c.response=r.id
                        WHERE url=? AND json_extract(c.payload,'$.final')=1
                        AND (json_array_length(c.payload,'$.sides[0]')>0 OR
                             json_array_length(c.payload,'$.sides[1]')>0)""",(link,)))

    def __iter__(self):
        db,scope=self.db,self.scope
        clubs=json.loads((ROOT/"ops/cloud/clubs.json").read_text())
        detail={}
        squad_ids=set()
        end=date.fromisoformat(scope.end)
        cutoff=one(db,"SELECT completed_at FROM pipeline_checkpoints WHERE scope='international'")
        since=min(scope.end,(end-timedelta(days=3)).isoformat(),cutoff[:10] if cutoff else scope.start)
        if scope.mode=="backfill":
            since=scope.start
        self.since=since
        for c in clubs:
            if not c["enabled"]:
                continue
            cid=c["club_id"]
            urls=[("Sky","https://www.skysports.com/"+c["sky_slug"]+"-scores-fixtures"),
                  ("Torlytics","https://torlytics.de/verein/"+c["torlytics_slug"]),
                  ("FotMob","https://www.fotmob.com/teams/"+str(cid)+"/fixtures")]
            current=end.replace(day=1)
            while current.isoformat()>since:
                current=(current-timedelta(days=1)).replace(day=1)
                urls.append(("Sky",urls[0][1]+"/"+current.isoformat()))
            for provider,url in urls:
                pair=self.request(url,"catalog_"+str(cid))
                if not pair:
                    continue
                yield pair
                raw=pair[1].decode("utf8","replace")
                try:
                    when=url[-10:] if url.endswith("-01") else scope.end
                    entries=list(directories(raw,provider,cid,when,self.health))
                    if not entries:
                        raise ValueError("unverified_directory")
                    selected=[m for m in entries if since<=m["date"]<=scope.end and m["catalog_completed"]]
                    self.calendar.setdefault(str(cid),{})[url]=selected
                    self.directory.extend((cid,m["date"],m["url"],pair[0]["sha256"]) for m in selected)
                    for m in selected:
                        exists=one(db,"""SELECT count(*) FROM matches m JOIN player_match_minutes p USING(match_id)
                                   WHERE local_date=? AND club_id=?""",(m["date"],cid))
                        if not exists or m["date"]>=(end-timedelta(days=3)).isoformat():
                            detail[m["url"]]=0 if not exists else 1
                except (KeyError,ValueError,TypeError,AttributeError,IndexError):
                    self.health["catalog_unverified"]+=1
            pair=self.request("https://www.fotmob.com/teams/"+str(cid)+"/squad","squad")
            if pair:
                yield pair
                try:
                    for native,name in players(pair[1].decode(),cid):
                        squad_ids.add(native)
                except (ValueError,TypeError,KeyError,AttributeError):
                    self.health["squad_unverified"]+=1
        for link in sorted(detail,key=detail.get):
            if link not in self.done and link not in self.seen and not self.resolved(link):
                pair=self.request(link,"match_detail")
                if pair:
                    yield pair
        members=roster(db,scope.start,(end+timedelta(days=1)).isoformat())
        ranks=priority(db,(end-timedelta(days=27)).isoformat(),scope.end)
        candidates={}
        for (cid,pid),spans in members.items():
            if not spans:
                continue
            ids=list(db.execute("""SELECT CAST(provider_player_id AS TEXT) FROM verified_identity_links
                WHERE player_id=? AND provider='FotMob'
                UNION SELECT CAST(player_id AS TEXT) FROM players
                WHERE player_id=? AND identity_status='SOURCE_NATIVE_ONLY'
                UNION SELECT substr(provider_key,8) FROM validation_player_aliases
                WHERE player_id=? AND provider_key LIKE 'fotmob:%'""",(pid,pid,pid)))
            if len(ids)!=1:
                self.health["profile_unbound"]+=1
                continue
            starts,load=ranks.get((cid,pid),(0,0))
            url="https://www.fotmob.com/players/"+str(ids[0][0])
            checked=one(db,"SELECT stamp FROM wl_progress WHERE id=?",("profile:"+str(pid),)) or ""
            rank=(checked[:10],-starts,-load,pid)
            if url not in candidates or rank<candidates[url]:
                candidates[url]=rank
        for native in sorted(squad_ids):
            candidates.setdefault("https://www.fotmob.com/players/"+native,("",0,0,None))
        team_urls=set()
        for url in profile_order(candidates):
            pid=candidates[url][-1]
            if scope.mode=="backfill" and url in self.done:
                self.health["profiles_reused"]+=1
                continue
            pair=self.request(url,"player_history")
            if not pair:
                continue
            yield pair
            try:
                d=payload(pair[1].decode())
                if str(d["id"])!=url.split("/")[-1]:
                    raise ValueError("profile_id")
                for entry in d["careerHistory"]["careerItems"].get("national team",{}).get("teamEntries",[]):
                    if entry.get("participantId")==d["id"] and (entry.get("endDate") or scope.end)[:10]>=since:
                        team_urls.add("https://www.fotmob.com/teams/"+str(entry["teamId"])+"/fixtures")
                db.execute("INSERT OR REPLACE INTO wl_progress VALUES(?,?,?)",("profile:"+str(pid if pid is not None else url),scope.stamp,pair[0]["sha256"]))
            except (ValueError,KeyError,TypeError,AttributeError):
                self.health["profile_incomplete"]+=1
        for url in sorted(team_urls):
            pair=self.request(url,"national_calendar")
            if pair:
                yield pair
                try:
                    native=url.split("/")[-2]
                    hints=[m for m in directories(pair[1].decode(),"FotMob",native,scope.end,self.health)
                           if since<=m["date"]<=scope.end]
                    self.national[native]=len(hints)
                    for m in hints:
                        href=m["url"]
                        if not one(db,"SELECT 1 FROM international_match_provider_ids WHERE provider='FotMob' AND provider_match_id=?",(m["native"],)):
                            match=self.request(href,"national_match")
                            if match:
                                yield match
                except (ValueError,KeyError,TypeError,AttributeError):
                    self.health["national_unverified"]+=1
        for row in db.execute("SELECT subject,action FROM wl_gap WHERE kind='fetch' AND state='OPEN' ORDER BY first_seen").fetchall():
            url=json.loads(row[0])
            if row[1] in ("match_detail","national_match") and self.resolved(url):
                continue
            pair=self.request(url,row[1])
            if pair:
                yield pair
