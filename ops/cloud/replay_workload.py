"""Private-copy verification. The target is only read after independent production."""
from collections import Counter,defaultdict
from datetime import timedelta
import json
import sqlite3

from squad_pipeline.workload import instant
from squad_pipeline.workload.update import run, RunScope, snapshot
from squad_pipeline.workload.sources import canon


def rows(conn):
    out={}
    for r in conn.execute("""SELECT p.club_id,p.player_id,p.match_id,m.kickoff,p.participation_status,
            p.minutes,m.metadata_json,m.competition_id,m.home_id,m.away_id
            FROM player_match_minutes p JOIN matches m USING(match_id)"""):
        meta=json.loads(r[6] or '{}')
        teams=[str(r[8+i]) if r[8+i] else canon(meta.get(side+'_team') or '') for i,side in enumerate(('home','away'))]
        k=(str(r[7]),instant(r[3]).isoformat(),*teams,str(r[0]),str(r[1]))
        if k in out:
            raise ValueError('duplicate_identity')
        out[k]=(r[2],list(r[4:6]))
    return out


def sources(conn):
    result=defaultdict(set)
    for m,p,n in conn.execute("SELECT match_id,provider,provider_match_id FROM canonical_fixture_sources WHERE domain='CLUB'"):
        result[m].add((p,str(n)))
    return result


def compare(previous,actual,target):
    old,found,ref=map(rows,(previous,actual,target))
    a,b=sources(actual),sources(target)
    extra=set(found)-set(ref)
    pairs=[]
    totals=Counter()
    for k,(m,expected) in sorted(ref.items()):
        if k in old:
            continue
        alt=[x for x in extra if x[:2]==k[:2] and x[4:]==k[4:] and
             (k[2]==x[2]==k[4] or k[3]==x[3]==k[4]) and a[found[x][0]]&b[m]]
        linked=k if k in found else alt[0] if len(alt)==1 else None
        mid,value=found.get(linked,(None,None))
        if linked:
            extra.discard(linked)
        if value==expected:
            tag='exact' if linked==k else 'alias'
        elif not value:
            tag='conflict' if len(alt)>1 else 'missing_zero' if expected[1]==0 else 'missing'
        elif value[1]==expected[1]:
            tag='role'
        elif value[0]==expected[0]:
            tag='minutes'
        else:
            tag='conflict'
        totals[tag]+=1
        evidence=[]
        if mid:
            evidence=list(map(list,actual.execute("""SELECT DISTINCT c.id,r.digest,c.locator,s.rule
                FROM wl_support s JOIN wl_claim c ON s.claim=c.id JOIN wl_response r ON c.response=r.id
                WHERE s.mid=? AND s.pid=?""",(mid,int(k[-1])))))
        pairs.append(dict(identity=k,expected=expected,actual=value,matched=linked,tag=tag,
            evidence=evidence,reference_sources=sorted(b[m]),observed_sources=sorted(a[mid])))
    return dict(counts=dict(totals),pairs=pairs,extra=[(k,found[k]) for k in sorted(extra)],
                prior_same=sum(found.get(k)==v for k,v in old.items()),
                prior_diff=[(k,v,found.get(k)) for k,v in old.items() if found.get(k)!=v])


class RetainedClient:
    """No network. Serve only requested, digest-matching observations."""
    def __init__(self,stream):
        import hashlib
        self.index={}
        self.calls=0
        self.budget=10000
        self.requests=[]
        for r,b in stream:
            if r.get("http_status",200)!=200 or r.get("transport_mode")=="TEST_TRANSPORT":
                continue
            if hashlib.sha256(b).hexdigest()!=r["sha256"]:
                raise ValueError("archive_digest")
            url=r.get("requested_url") or r["url"]
            from urllib.parse import urlsplit
            part=urlsplit(url)
            if part.hostname=="www.fotmob.com" and part.path.startswith("/players/"):
                url="https://www.fotmob.com/players/"+part.path.split("/")[2]
            self.index.setdefault(url,[]).append((r,b))

    def fetch(self,url,purpose,conditional=True):
        self.calls+=1
        self.requests.append(url)
        if url not in self.index:
            return {"status":"FAILED","error":"not_retained"},b""
        r,b=max(self.index[url],key=lambda x:x[0].get("response_timestamp") or x[0].get("acquired_at") or "")
        return dict(r,status="SUCCESS",http_status=200),b


def split_replay(path,scope,stream,clock):
    """Delay all profile bodies, without consulting the target or selecting players."""
    import contextlib
    from squad_pipeline.workload.gaps import claim_due
    def subset(late):
        for meta,body in stream():
            if ('/players/' in meta['url'])==late:
                yield meta,body
    with contextlib.closing(sqlite3.connect(path)) as db:
        first=RunScope("replay",scope.start,scope.until,scope.parent,"initial")
        run(first,db,subset(False),clock)
        before=snapshot(db)
        pending={}
        for uid,kind,raw,reason in db.execute("SELECT id,kind,subject,reason FROM wl_gap WHERE state='OPEN'"):
            if kind=="field":
                pending[uid]=json.loads(raw)
            elif (kind=="player" and reason=="unconfirmed_bench") or kind=="minutes":
                mid,team,pid=json.loads(raw)
                if isinstance(team,int):
                    pending[uid]=["CLUB",mid,team,pid,"minutes" if kind=="minutes" else "participation"]
        daily=RunScope("daily",scope.start,scope.until+timedelta(days=1),scope.parent,"late")
        _,queue=claim_due(db,daily)
        due={uid for batch in queue.values() for uid,_,_ in batch}
        from squad_pipeline.workload.evidence import Evidence
        client=RetainedClient(subset(True))
        selected=Evidence(db,daily,client,"retained")
        resumed=run(daily,db,selected.targeted(),clock)
        after=snapshot(db)
        verified=[]
        for uid in sorted(set(resumed["gaps"]["closed"]) & pending.keys() & due):
            domain,m,t,p,f=pending[uid]
            if domain!="CLUB" or f not in {"participation","minutes"}:
                continue
            match=db.execute("SELECT local_date FROM matches WHERE match_id=?",(m,)).fetchone()
            if not match or match[0]>=(daily.until-timedelta(days=3)).date().isoformat():
                continue
            for k,v in {**resumed["delta"]["added"],**resumed["delta"]["revised"]}.items():
                from squad_pipeline.workload.gaps import proved
                if json.loads(k)==[domain,m,str(t),str(p)] and proved(*after[k]):
                    for url,(tasks,digest) in selected.served.items():
                        if uid in tasks and db.execute("""SELECT 1 FROM wl_support s JOIN wl_claim c ON s.claim=c.id
                            JOIN wl_response r ON c.response=r.id WHERE s.mid=? AND s.pid=? AND r.digest=?""",
                            (m,p,digest)).fetchone():
                            verified.append((uid,pending[uid],match[0],before.get(k),after[k],url,digest))
        if run(daily,db,(),clock)!=resumed:
            raise AssertionError("receipt_restart")
    with contextlib.closing(sqlite3.connect(path)) as db:
        daily.run="repeat"
        repeat=run(daily,db,Evidence(db,daily,client,"retained").targeted(),clock)
        if snapshot(db)!=after or any(repeat["delta"].values()):
            raise AssertionError("duplicate_on_replay")
    return dict(verified=verified,requests=client.requests,served=selected.served,delta=resumed['delta'],repeat=repeat['delta'])
