"""Authenticated archive reads and bounded discovery. No recovery engine imports."""
import base64
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re
import tarfile
from urllib.parse import urljoin, urlsplit
from datetime import date, timedelta

from .visibility import classify, visible
from ..cloud.quality import sha
from ..core import ROOT
from ..live_sources import Client, HOSTS as PUBLIC_HOSTS, access_challenge
from ..source_redirects import fetch_fixture_discovery
from ..international_discovery import payload
from .discovery import directories, players, team
from .gaps import claim_due, attempted, scan, national_fixture
from .membership import priority, roster
from . import one, dump, key, instant, MADRID


HOSTS=PUBLIC_HOSTS | {"datencenter.dfb.de","www.uefa.com","www.realmadrid.com","www.atleticodemadrid.com"}


def national_order(db, urls):
    """Rotate unverified and oldest calendars before fetching individual matches."""
    seen = dict(db.execute("""SELECT subject,max(stamp) FROM (
        SELECT subject,stamp FROM wl_scan WHERE kind='national'
        UNION ALL
        SELECT substr(id,10),stamp FROM wl_progress WHERE id LIKE 'national:%'
    ) GROUP BY subject"""))
    return sorted(urls, key=lambda u: (seen.get(u.split('/')[-2], ""), u))


def detail_due(db, scope, queue, mid, url, day, since, due):
    """Respect per-path retries even if another path for the match is due."""
    if day >= since or mid is None or url in queue:
        return True
    if str(mid) not in due:
        return False
    for retry, in db.execute("""SELECT p.retry FROM wl_path_retry p JOIN wl_gap g
            ON g.id=p.id AND g.dependency=p.dependency
            WHERE p.url=? AND g.state='OPEN'""", (url,)):
        if instant(retry) > scope.until:
            return False
    return True


def download(store, tag, name, work, checksum=None):
    if not re.fullmatch("(daily-evidence-[0-9]+(?:-[0-9]+)?|club-sources-[0-9]+)",tag):
        raise ValueError("asset_tag")
    from .session import Cache
    if isinstance(store,Cache):
        return store.archive(tag,name,checksum)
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
                if m.get("http_status")==200 and m.get("path") and m.get("status","SUCCESS")=="SUCCESS":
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
                    if not access_challenge(data):
                        yield dict(rec,asset=tag),data
    if refs:
        raise RuntimeError("archive_incomplete")


def reviewed(store, work, assets):
    for item in assets:
        tag,digest=item["tag"],item["sha256"]
        if not tag.startswith("club-sources-"):
            continue
        path=download(store,tag,"club-sources.jsonl.gz",work,digest)
        with gzip.open(path,"rt") as f:
            if json.loads(next(f))["schema"]!=1:
                raise RuntimeError("archive_schema")
            for line in f:
                kind,r,s=json.loads(line)
                if r.get("http_status",200)==200 and r.get("transport_mode")!="TEST_TRANSPORT":
                    data=base64.b64decode(s,validate=True)
                    if not access_challenge(data):
                        yield dict(r,asset=tag),data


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
        if (record.get("http_status",200)!=200 or record.get("transport_mode")=="TEST_TRANSPORT"
                or access_challenge(raw)):
            continue
        yield dict(record,url=url,sha256=digest,asset="cloud_evidence_blobs"),raw


def profile_limit(budget, teams):
    """Allow one canonical redirect per known team without starving profiles."""
    return max(int(budget * .65), min(int(budget * .84), int(budget * .90) - 2 * teams))


def detail_limit(budget, teams):
    """Trim older alternative routes first, preserving the ordinary profile share."""
    share = int(budget*.84) - int(budget*.65)
    # Round up to a whole number of two-hop requests.
    return max(budget//2, min(int(budget*.65), profile_limit(budget,teams) - share - share%2))


def profile_order(candidates):
    # Native-only entries have no internal player id. Use the URL on ties.
    return sorted(candidates, key=lambda url: (*candidates[url][:3], url))


class Evidence:
    def __init__(self,db,scope,client,tag):
        self.db,self.scope,self.client,self.tag=db,scope,client,tag
        self.health=Counter()
        self.calendar={}
        self.seen=set()
        self.served={}
        from .routing import Routes
        self.routes=Routes(db)
        self.done=set()
        self.national={}
        self.directory=[]

    def route(self,url,kind):
        # Also applies before the operator's cached request override.
        independent=(kind=="player_history" and url in self.routes.history or
                     kind=="squad" and url in self.routes.squads)
        if url in self.routes.network and not independent:
            self.health["withheld:"+kind]+=1
            return
        return self.request(url,kind)

    def request(self,url,kind):
        if url in self.seen:
            return
        blocked=getattr(self.client,"blocked",None)
        if isinstance(blocked,(set,frozenset)) and urlsplit(url).netloc in blocked:
            self.health["deferred:host_rejected:"+kind]+=1
            return
        if self.client.calls>=self.client.budget:
            self.health["deferred:"+kind]+=1
            return
        self.seen.add(url)
        try:
            if self.client.calls>=self.client.budget:
                raise ValueError("budget")
            try:
                if kind.startswith('official_') and url.startswith('https://www.psg.fr/content/'):
                    from ..source_redirects import fetch_public_redirects
                    path=url.split('www.psg.fr',1)[1].rstrip('/')
                    r,b=fetch_public_redirects(self.client,url,kind,allowed_hosts={'www.psg.fr'},
                        path_allowed=lambda target:target.rstrip('/')==path)
                    self.seen.add(r['url'])
                else:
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
            reason=classify(self.scope,original)
            if reason:
                self.health['time:'+reason]+=1
                return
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

    def retained_versions(self,url):
        """Read permitted originals only, without spending a network attempt."""
        if url in self.routes.network or url in self.routes.held:return
        import zipfile
        client=self.client
        seen=set()
        for attr in ('previous','by_url','index'):
            row=getattr(client,attr,{}).get(url)
            for row in (row if isinstance(row,list) else [row]):
                if not isinstance(row,dict) or row.get('url')!=url:continue
                if row.get('transport_mode')=='TEST_TRANSPORT' or row.get('http_status')!=200 or row.get('status')!='SUCCESS':continue
                h=row.get('sha256')
                if not h or h in seen or classify(self.scope,row):continue
                if attr=='by_url' and hasattr(client,'path'):
                    with zipfile.ZipFile(client.path) as z:b=z.read('objects/'+h)
                elif attr=='index' and hasattr(client,'archive'):
                    b=client.archive.read('objects/'+h)
                elif attr=='previous' and getattr(client,'root',None) and row.get('path'):
                    path=(client.root/row['path']).resolve()
                    if not path.is_relative_to(client.root) or not path.is_file():continue
                    b=path.read_bytes()
                else:continue
                if len(b)>6000000 or hashlib.sha256(b).hexdigest()!=h:raise RuntimeError('local_digest')
                seen.add(h)
                if access_challenge(b):continue
                self.health['retained:'+attr]+=1
                yield dict(row,asset=self.tag),b
        for h,stamp,asset in self.db.execute("""select digest,acquired,asset from wl_response
                where url=? order by acquired desc""",(url,)):
            if h in seen or not visible(self.scope,stamp):continue
            blob=one(self.db,'select payload_gzip from cloud_evidence_blobs where payload_sha256=?',(h,)) if one(
                self.db,"select 1 from sqlite_master where name='cloud_evidence_blobs'") else None
            if not blob:continue
            b=gzip.decompress(blob)
            if hashlib.sha256(b).hexdigest()!=h:raise RuntimeError('retained_digest')
            seen.add(h)
            if not access_challenge(b):
                yield dict(url=url,sha256=h,acquired_at=stamp,asset=asset),b

    def targeted(self):
        _,queue=claim_due(self.db,self.scope)
        for url,tasks in queue.items():
            if self.client.calls>=self.client.budget:
                break
            if url in self.seen or url in self.routes.network:continue
            before=self.client.calls
            pair=self.route(url,"due_detail")
            if url in self.seen and self.client.calls>before:attempted(self.db,self.scope,tasks,url)
            if pair:
                self.served[url]=([x[0] for x in tasks],pair[0]["sha256"])
                yield pair

    def __iter__(self):
        db,scope=self.db,self.scope
        due,queue=claim_due(db,scope)
        clubs=json.loads((ROOT/"ops/cloud/clubs.json").read_text())
        detail={}
        squad_ids=set()
        end=date.fromisoformat(scope.end)
        since=(end-timedelta(days=3)).isoformat()
        if scope.mode=="backfill":
            since=scope.start
        self.since=since
        for c in clubs:
            if not c["enabled"]:
                continue
            cid=c["club_id"]
            watermark=one(db,"SELECT max(stamp) FROM wl_scan WHERE kind='club' AND subject=? AND verified=1",(str(cid),))
            start=min(since,(watermark or scope.start)[:10])
            urls=[("Sky","https://www.skysports.com/"+c["sky_slug"]+"-scores-fixtures"),
                  ("Torlytics","https://torlytics.de/verein/"+c["torlytics_slug"]),
                  ("FotMob","https://www.fotmob.com/teams/"+str(cid)+"/fixtures")]
            current=end.replace(day=1)
            while current.isoformat()>start:
                current=(current-timedelta(days=1)).replace(day=1)
                urls.append(("Sky",urls[0][1]+"/"+current.isoformat()))
            for provider,url in urls:
                if (provider!='FotMob' and self.client.calls>=self.client.budget//2):
                    self.health['deferred:catalog']+=1
                    continue
                pair=self.route(url,"catalog_"+str(cid))
                if not pair:
                    continue
                yield pair
                raw=pair[1].decode("utf8","replace")
                try:
                    when=url[-10:] if url.endswith("-01") else scope.end
                    errors=sum(self.health.values())
                    entries=list(directories(raw,provider,cid,when,self.health))
                    if provider=="FotMob":
                        verified=sum(self.health.values())==errors and "allFixtures" in team(raw,cid)["fixtures"]
                        scan(db,"club",cid,scope,pair[0]["sha256"],entries,verified and bool(entries or team(raw,cid)["fixtures"].get("hasNoFixtures") is True))
                    if not entries and not (provider=="FotMob" and verified and team(raw,cid)["fixtures"].get("hasNoFixtures") is True):
                        raise ValueError("unverified_directory")
                    selected=[m for m in entries if scope.start<=m["date"]<=scope.end and m["catalog_completed"]]
                    self.calendar.setdefault(str(cid),{})[url]=selected
                    self.directory.extend((cid,m["date"],m["url"],pair[0]["sha256"]) for m in selected)
                    for m in selected:
                        native=m.get("native") or (m["url"].split("/")[-1] if provider=="Sky" else m["url"])
                        mid=one(db,"SELECT match_id FROM canonical_fixture_sources WHERE domain='CLUB' AND provider=? AND provider_match_id=?",(provider,str(native)))
                        if mid is not None and str(mid) in due and detail_due(
                                db,scope,queue,mid,m["url"],m["date"],since,due):
                            detail[m["url"]]=0
                        elif mid is None and m["date"]>=start or m["date"]>=since:
                            detail.setdefault(m["url"],1)
                except (KeyError,ValueError,TypeError,AttributeError,IndexError):
                    self.health["catalog_unverified"]+=1
            if self.client.calls>=self.client.budget*0.6:continue
            pair=self.route("https://www.fotmob.com/teams/"+str(cid)+"/squad","squad")
            if pair:
                yield pair
                try:
                    for native,name in players(pair[1].decode(),cid):
                        squad_ids.add(native)
                except (ValueError,TypeError,KeyError,AttributeError):
                    self.health["squad_unverified"]+=1
        # Reserve budget for the current roster and calendar. Keep unclaimed cursors.
        take=max(0,(self.client.budget-self.client.calls)//3)
        for url,tasks in queue.items():
            if take<=0 or self.client.calls>=self.client.budget:
                break
            if url in self.seen:
                continue
            before=self.client.calls
            pair=self.route(url,"due_detail")
            if url in self.seen and self.client.calls>before:attempted(db,scope,tasks,url)
            take-=1
            if pair:
                yield pair
        known = one(db,"SELECT count(DISTINCT team) FROM wl_national WHERE stop>?",(scope.start,))
        cap = (detail_limit(self.client.budget,known) if scope.mode=='daily'
               else int(self.client.budget*.65))
        for link in sorted(detail,key=detail.get):
            if self.client.calls>=cap:
                break
            if link not in self.done and link not in self.seen:
                pair=self.route(link,"match_detail")
                if pair:
                    yield pair
        members=roster(db,scope.start,(end+timedelta(days=1)).isoformat())
        ranks=priority(db,(end-timedelta(days=27)).isoformat(),scope.end)
        candidates={}
        from .resolve import reference_ids
        refs=reference_ids(db)
        for (cid,pid),spans in members.items():
            if not spans and not one(db,"SELECT 1 FROM club_management_events WHERE club_id=? AND player_id=? AND coalesce(effective_from,observed_on)>=?",(cid,pid,(date.fromisoformat(scope.start)-timedelta(days=28)).isoformat())):
                continue
            ids=list(db.execute("""SELECT CAST(provider_player_id AS TEXT) FROM verified_identity_links
                WHERE player_id=? AND provider='FotMob'
                UNION SELECT CAST(player_id AS TEXT) FROM players
                WHERE player_id=? AND identity_status='SOURCE_NATIVE_ONLY'
                UNION SELECT substr(provider_key,8) FROM validation_player_aliases
                WHERE player_id=? AND provider_key LIKE 'fotmob:%'""",(pid,pid,pid)))
            ids=sorted({(str(row[0]),) for row in ids}|{(n,) for n,p in refs.items() if p==pid})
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
        team_urls={"https://www.fotmob.com/teams/"+str(t)+"/fixtures" for t, in db.execute("SELECT DISTINCT team FROM wl_national WHERE stop>?",(scope.start,))}
        cap = (profile_limit(self.client.budget, known) if scope.mode == 'daily'
               else self.client.budget * .84)
        for url in profile_order(candidates):
            if self.client.calls >= cap:break
            pid=candidates[url][-1]
            if scope.mode=="backfill" and url in self.done:
                self.health["profiles_reused"]+=1
                continue
            pair=self.route(url,"player_history")
            if not pair:
                continue
            yield pair
            try:
                d=payload(pair[1].decode())
                if str(d.get("id"))!=url.split("/")[-1]:
                    raise ValueError("profile_id")
                for entry in d["careerHistory"]["careerItems"].get("national team",{}).get("teamEntries",[]):
                    if entry.get("participantId")==d["id"] and (entry.get("endDate") or scope.end)[:10]>=scope.start:
                        team_urls.add("https://www.fotmob.com/teams/"+str(entry["teamId"])+"/fixtures")
                db.execute("INSERT OR REPLACE INTO wl_progress VALUES(?,?,?)",("profile:"+str(pid if pid is not None else url),scope.stamp,pair[0]["sha256"]))
            except (ValueError,KeyError,TypeError,AttributeError):
                self.health["profile_incomplete"]+=1
        matches = {}
        reserve = min(20, self.client.budget // 10) if getattr(self,'omissions',None) else 0
        # Leave detail capacity, but accommodate teams learned in this batch.
        stop = min(self.client.budget - reserve, int(self.client.budget*.90) +
                   (2*max(0,len(team_urls)-known) if scope.mode=='daily' else 0))
        for url in national_order(db, team_urls):
            if self.client.calls>=stop:break
            calls = self.client.calls
            pair=self.route(url,"national_calendar")
            native=url.split("/")[-2]
            if self.client.calls > calls:
                db.execute("INSERT OR REPLACE INTO wl_progress VALUES(?,?,?)",
                           ("national:"+native,scope.stamp,dump(bool(pair))))
            if pair:
                yield pair
                try:
                    errors=sum(self.health.values())
                    hints=[m for m in directories(pair[1].decode(),"FotMob",native,scope.end,self.health)
                           if scope.start<=m["date"]<=scope.end]
                    directory=team(pair[1].decode(),native)["fixtures"]
                    verified="allFixtures" in directory and errors==sum(self.health.values()) and bool(hints or directory.get("hasNoFixtures") is True)
                    scan(db,"national",native,scope,pair[0]["sha256"],hints,verified)
                    self.national[native]=len(hints)
                    for m in hints:
                        href=m["url"]
                        mid=national_fixture(db,m["native"])
                        if detail_due(db,scope,queue,mid,href,m["date"],since,due):
                            matches[href] = min(matches.get(href, 2),
                                                0 if m["date"] >= since else 1 if mid is None else 2)
                except (ValueError,KeyError,TypeError,AttributeError):
                    self.health["national_unverified"]+=1
        for href in sorted(matches, key=matches.get):
            if self.client.calls >= self.client.budget - reserve:
                break
            if href not in self.seen:
                match = self.route(href, "national_match")
                if match:
                    yield match
