"""Durable field-level work. Normalize tasks without altering the source queues."""
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit
import json

from . import key, dump, instant, one, ENGINE
from .scope import opportunities, PLAYED, ABSENT
from .membership import managed

DDL="""
CREATE TABLE IF NOT EXISTS wl_path_retry(id TEXT,url TEXT,dependency TEXT,retry TEXT,PRIMARY KEY(id,url));
CREATE TABLE IF NOT EXISTS wl_attempt(url TEXT,capability TEXT,dependency TEXT,stamp TEXT,outcome TEXT,digest TEXT,retry TEXT,PRIMARY KEY(url,capability,dependency));
CREATE TABLE IF NOT EXISTS wl_need(id TEXT PRIMARY KEY,field TEXT,subject TEXT,dependency TEXT,affected TEXT,impact INTEGER,reason TEXT,first_seen TEXT);
CREATE TABLE IF NOT EXISTS wl_observed(url TEXT,digest TEXT,parser TEXT,dependency TEXT,detail TEXT,PRIMARY KEY(url,digest,parser,dependency));
CREATE TABLE IF NOT EXISTS wl_management_review(mid TEXT,pid INTEGER,day TEXT,stamp TEXT,classification TEXT,proof TEXT,PRIMARY KEY(mid,pid,stamp));
CREATE TABLE IF NOT EXISTS wl_detail(response TEXT PRIMARY KEY,url TEXT,digest TEXT,acquired TEXT,requested TEXT,returned TEXT,ordered_sides TEXT,competition TEXT,kickoff TEXT,bound INTEGER);
CREATE INDEX IF NOT EXISTS wl_detail_url ON wl_detail(url,acquired);
CREATE TABLE IF NOT EXISTS wl_retry(id TEXT PRIMARY KEY,last_try TEXT,next_try TEXT,attempts INTEGER,dependency TEXT);
CREATE TABLE IF NOT EXISTS wl_transition(id TEXT,stamp TEXT,state TEXT,proof TEXT, PRIMARY KEY(id,stamp,state,proof));
CREATE TABLE IF NOT EXISTS wl_binding(claim TEXT PRIMARY KEY,domain TEXT,mid TEXT,source TEXT,native TEXT);
CREATE INDEX IF NOT EXISTS wl_bound_match ON wl_binding(domain,mid);
CREATE TABLE IF NOT EXISTS wl_scan(kind TEXT,subject TEXT,stamp TEXT,start TEXT,stop TEXT,proof TEXT,items TEXT,verified INTEGER,PRIMARY KEY(kind,subject,stamp));
CREATE TABLE IF NOT EXISTS wl_nt_scope(pid INTEGER,first_day TEXT,last_day TEXT,observed TEXT,proof TEXT,PRIMARY KEY(pid,proof));
CREATE TABLE IF NOT EXISTS wl_national(pid INTEGER,team TEXT,start TEXT,stop TEXT,proof TEXT,PRIMARY KEY(pid,team,start));
CREATE TABLE IF NOT EXISTS wl_superseded(old TEXT PRIMARY KEY,new TEXT,proof TEXT);
CREATE TABLE IF NOT EXISTS wl_merge(old TEXT,new TEXT,stamp TEXT,PRIMARY KEY(old,new));
CREATE TABLE IF NOT EXISTS wl_gap_source(id TEXT,url TEXT,proof TEXT,PRIMARY KEY(id,url,proof));
"""


def migrate(db):
    db.executescript(DDL)
    for source,native,mid,domain,claim in db.execute("SELECT * FROM wl_fixture"):
        db.execute("INSERT OR IGNORE INTO wl_binding VALUES(?,?,?,?,?)",(claim,domain,mid,source,native))


def proved(state,n):
    return state in PLAYED and n is not None or state in ABSENT and n==0


def derive(sides,national):
    """Pure expansion. Both the report and the planner use Audit.compare."""
    for c,pool,games,rows,ranks,exceptions,dimensions in sides:
        for m,d in games.items():
            if not any(mm==m for mm,p in rows):
                yield ["CLUB",m,c,None,"sheet"],0,[d]
            for p,sp in pool.items():
                if not managed(sp,d):
                    continue
                state,n=rows.get((m,p),(None,None))
                starts,load=ranks.get((c,p),(0,0))
                priority=1 if starts>=2 or load>=180 else 3
                fields=[]
                if state=="APPEARED":
                    fields.append(("role",priority))
                if not proved(state,n):
                    fields.append(("minutes",0) if state in PLAYED else ("participation",priority))
                for field,rank in fields:
                    yield ["CLUB",m,c,p,field],rank,[state,n,d,[s["event"] for s in sp if s["start"]<=d<s["end"]]]
        for m,p,status,n in exceptions:
            if status=="pending":
                yield ["CLUB",m,c,int(p),"management"],0 if n else 2,[n,status,games.get(m)]
        for m,d in dimensions.items():
            for target in d["targets"]:
                field=target["field"]
                if field in ("minutes","participation","dated_membership"):
                    continue
                pid=target["player"]
                yield ["CLUB",m,c,int(pid) if pid else None,field],0 if pid else 1,[
                    d["day"],d["duration"],d["reds"],d["difference"],d["identity_review"],d["starters"]]
    yield from national


def expected(db,scope):
    from .dimensions import Audit
    audit=Audit(db,scope)
    sides=[]
    for _,_,_,c,pool,games,rows,ranks,_,exceptions,_ in opportunities(db,scope):
        dims=audit.compare(c,games,rows,exceptions,{})
        sides.append((c,pool,games,rows,ranks,exceptions,dims))
    yield from derive(sides,list(national_fields(db,scope)))


# The daily writer records new fixtures outside the legacy provider register.
# A canonical row can veto a conflicting mapping but cannot supply proof alone.
NATIONAL_BINDINGS = """
    WITH candidates(native,mid,admitted) AS (
        SELECT provider_match_id,match_id,1 FROM international_match_provider_ids
          WHERE provider='FotMob' {legacy}
        UNION ALL SELECT f.native,f.mid,b.claim IS NOT NULL FROM wl_fixture f
          LEFT JOIN wl_binding b ON b.claim=f.evidence AND b.mid=f.mid AND b.domain=f.domain
            AND b.native=f.native AND b.source=f.source
            AND NOT EXISTS (SELECT 1 FROM wl_superseded s WHERE s.old=b.claim)
          WHERE f.domain='NATIONAL' AND f.source='FotMob' {writer}
        UNION ALL SELECT provider_match_id,match_id,0 FROM canonical_fixture_sources
          WHERE domain='NATIONAL' AND provider='FotMob' {legacy}
    ), bound AS (
        SELECT native,min(mid) AS match_id FROM candidates
        GROUP BY native HAVING count(DISTINCT mid)=1 AND max(admitted)=1
    )
"""


def national_fixture(db, native):
    sql = NATIONAL_BINDINGS.format(legacy="AND provider_match_id=?1",writer="AND f.native=?1")
    return one(db,sql+"SELECT match_id FROM bound",(str(native),))


def national_fact(db, native, day, team, pid):
    mid = national_fixture(db, native)
    if not mid:
        return None
    rows = list(db.execute("""SELECT a.participation_status,a.minutes
        FROM international_appearances a JOIN international_matches m USING(match_id)
        JOIN football_team_provider_ids t ON t.team_key=a.represented_team_key
        WHERE a.match_id=? AND m.madrid_date=? AND a.player_id=?
        AND a.represented_team_key IN (m.home_team_key,m.away_team_key)
        AND (t.valid_from IS NULL OR t.valid_from<=m.madrid_date)
        AND (t.end_exclusive IS NULL OR t.end_exclusive>m.madrid_date)
        AND t.provider='FotMob' AND t.provider_team_id=?""",(mid,day,pid,str(team))))
    return rows[0] if len(rows)==1 else None


def national_fields(db,scope):
    from .membership import classify
    for m,t,p,n,day in db.execute("""SELECT a.match_id,represented_team_key,player_id,minutes,madrid_date
            FROM international_appearances a JOIN international_matches USING(match_id)
            WHERE madrid_date BETWEEN ? AND ?""",(scope.start,scope.end)):
        state,proof=classify(db,p,day)
        if state not in ("resolved","outside"):
            yield ["NATIONAL",m,t,p,"management"],0 if n else 2,[n,state,day,proof]
    for m,t,p,n,state in db.execute("""SELECT a.match_id,represented_team_key,player_id,minutes,participation_status
        FROM international_appearances a JOIN international_matches b USING(match_id) WHERE madrid_date BETWEEN ? AND ?""",(scope.start,scope.end)):
        if n is None or state=="APPEARED":
            yield ["NATIONAL",m,t,p,"minutes" if n is None else "role"],1,[state,n]
    bindings = NATIONAL_BINDINGS.format(legacy="",writer="")
    for m,t,p in db.execute(bindings+"""SELECT DISTINCT b.match_id,f.team_key,x.pid FROM wl_national x
      JOIN bound i JOIN international_matches b ON b.match_id=i.match_id
      JOIN football_team_provider_ids f ON f.provider='FotMob' AND f.provider_team_id=x.team
      AND f.team_key IN (b.home_team_key,b.away_team_key)
      AND (f.valid_from IS NULL OR f.valid_from<=b.madrid_date)
      AND (f.end_exclusive IS NULL OR f.end_exclusive>b.madrid_date)
      WHERE b.madrid_date BETWEEN ? AND ? AND x.start<=b.madrid_date AND b.madrid_date<x.stop
      AND NOT EXISTS (SELECT 1 FROM international_appearances a WHERE a.match_id=b.match_id AND a.player_id=x.pid)""",(scope.start,scope.end)):
        yield ["NATIONAL",m,t,p,"participation"],2,[m,p]


def plan_gaps(db,scope):
    expected_keys=set()
    groups=defaultdict(dict)
    prior=dict(db.execute("SELECT id,first_seen FROM wl_need"))
    db.execute("DELETE FROM wl_need")
    for obj,rank,dep in expected(db,scope):
        gid=key("field",obj)
        expected_keys.add(gid)
        domain,m,c,p,field=obj
        subject=["service",p] if field=="management" else obj
        groups[dump(subject)][dump(obj[:4])]=[dep,rank]
        digest=key(ENGINE,dep)
        db.execute("""INSERT INTO wl_gap VALUES(?,'field',?,?,?,?,?,'OPEN',0,?)
          ON CONFLICT(id) DO UPDATE SET state='OPEN',last_seen=excluded.last_seen,
          dependency=excluded.dependency,action=excluded.action
          WHERE wl_gap.state<>'OPEN' OR wl_gap.dependency<>excluded.dependency OR wl_gap.action<>excluded.action""",
          (gid,dump(obj),obj[-1],digest,scope.stamp,scope.stamp,str(rank)))
    for subject,affected in groups.items():
        uid=key(subject)
        obj=json.loads(subject)
        service=obj[0]=="service"
        field="management" if service else obj[-1]
        impact=sum(item[0][0] or 0 for item in affected.values()) if service else 0
        dep=key(ENGINE,affected)
        db.execute("INSERT INTO wl_need VALUES(?,?,?,?,?,?,?,?)",
            (uid,field,subject,dep,dump(affected),impact,"awaiting_"+field,prior.get(uid,scope.stamp)))
    return expected_keys


def reconcile(db,scope,before):
    wanted=plan_gaps(db,scope)
    for gid,raw in db.execute("SELECT id,subject FROM wl_gap WHERE kind='field' AND state='OPEN'").fetchall():
        if gid in wanted:
            continue
        domain,mid,team,pid,field=json.loads(raw)
        if domain=="CLUB":
            rows=db.execute("""SELECT participation_status,minutes FROM player_match_minutes
                WHERE match_id=? AND club_id=? AND (? IS NULL OR player_id=?)""",(mid,team,pid,pid)).fetchall()
        else:
            rows=db.execute("SELECT participation_status,minutes FROM international_appearances WHERE match_id=? AND player_id=?",(mid,pid)).fetchall()
        resolved=bool(rows) and (field=="sheet" or field=="role" and rows[0][0] in PLAYED-{"APPEARED"}
                       or field not in ("management","role") and proved(*rows[0]))
        if field in ("duration_or_event_sheet","recheck_timeline","identity_review"):
            resolved=True
        if field=="management" and domain=="NATIONAL":
            from .membership import classify
            day=one(db,"SELECT madrid_date FROM international_matches WHERE match_id=?",(mid,))
            resolved=day and classify(db,pid,day)[0] in ("outside","resolved")
        if not resolved and domain=="CLUB":
            from .scope import status_at
            from .membership import intervals
            day=one(db,"SELECT local_date FROM matches WHERE match_id=?",(mid,))
            events=list(db.execute("SELECT * FROM club_management_events WHERE club_id=? AND player_id=? AND verification_status='VERIFIED'",(team,pid)))
            if day:
                rel=status_at(intervals(events,day,"9999-12-31"),events,day)
                if rel=="pending":
                    from .predecessor import status
                    rel=status(db,team,mid,pid,day,rel)
                resolved=rel=="outside" or field=="management" and rel=="managed"
        if resolved:
            db.execute("UPDATE wl_gap SET state='CLOSED',last_seen=? WHERE id=?",(scope.stamp,gid))
    # Merge only equivalent open tasks. A conflict or rejected revision is independent.
    for uid,raw,kind,why,stamp,count in db.execute("""SELECT id,subject,kind,reason,first_seen,attempts
        FROM wl_gap WHERE kind IN ('player','minutes') AND state='OPEN'""").fetchall():
        if kind=="player" and why!="unconfirmed_bench":
            continue
        m,t,p=json.loads(raw)
        target=key("field",["CLUB" if type(t)==int else "NATIONAL",m,t,p,
                            "minutes" if kind=="minutes" else "participation"])
        if target not in wanted:
            continue
        db.execute("INSERT OR IGNORE INTO wl_merge VALUES(?,?,?)",(uid,target,scope.stamp))
        db.execute("UPDATE wl_gap SET first_seen=min(first_seen,?),attempts=max(attempts,?) WHERE id=?",(stamp,count,target))
        db.execute("INSERT OR IGNORE INTO wl_gap_source SELECT ?,url,proof FROM wl_gap_source WHERE id=?",(target,uid))
        db.execute("INSERT OR IGNORE INTO wl_retry SELECT ?,last_try,next_try,attempts,dependency FROM wl_retry WHERE id=?",(target,uid))
        db.execute("UPDATE wl_gap SET state='CLOSED',last_seen=? WHERE id=?",(scope.stamp,uid))
        db.execute("INSERT OR IGNORE INTO wl_transition VALUES(?,?,?,?)",(uid,scope.stamp,"MERGED",target))
    for uid,state,dep in db.execute("SELECT id,state,dependency FROM wl_gap"):
        if before.get(uid)!=state:
            db.execute("INSERT OR IGNORE INTO wl_transition VALUES(?,?,?,?)",(uid,scope.stamp,state,dep))


def due(db,scope):
    for row in db.execute("""SELECT g.*,r.next_try,r.dependency last_dep FROM wl_gap g LEFT JOIN wl_retry r USING(id)
        WHERE g.state='OPEN' ORDER BY g.first_seen,g.id"""):
        if not row["next_try"] or row["dependency"]!=row["last_dep"] or instant(row["next_try"])<=scope.until:
            yield row


def national_routes(db):
    """Index retained national sheets. Unidentified peers stay in raw claims.
    Re-evaluate on every plan, so new stable links and aliases wake an old row.
    """
    from .resolve import Registry
    from .sources import norm
    registry=Registry(db,{})
    actors=defaultdict(set)
    for mid,body in db.execute("""SELECT DISTINCT mid,payload FROM wl_binding b JOIN wl_claim c ON c.id=b.claim
        WHERE domain='NATIONAL' AND source='FotMob' AND json_extract(payload,'$.personal') IS NOT 1"""):
        f=json.loads(body)
        for side in f.get('sides',[]):
            for row in side:
                actors[mid,row["name"],row["shirt"]].add(str(row.get("native") or ""))
    def relevant(sub):
        mid,team,provider,name,shirt=sub
        native=actors.get((mid,name,shirt),set())
        if provider!="FotMob" or len(native)!=1 or not next(iter(native)).isdigit():
            return True
        return bool(registry.ids.get((provider,next(iter(native)))) or registry.names.get(norm(name)))
    return relevant


def claim_due(db,scope,*,index_only=False):
    by_mid=defaultdict(set)
    by_native=defaultdict(set)
    for m,url in db.execute("""SELECT b.mid,r.url FROM wl_binding b JOIN wl_claim c ON b.claim=c.id
        JOIN wl_response r ON c.response=r.id WHERE json_extract(c.payload,'$.personal') IS NOT 1"""):
        by_mid[m].add(url)
    for m,url in db.execute("SELECT canonical_match_id,url FROM match_retry_queue WHERE canonical_match_id IS NOT NULL"):
        by_mid[m].add(url)
    for src,native,url in db.execute("""SELECT json_extract(c.payload,'$.provider'),json_extract(c.payload,'$.native'),r.url
            FROM wl_claim c JOIN wl_response r ON c.response=r.id WHERE json_extract(c.payload,'$.personal') IS NOT 1"""):
        by_native[src,str(native)].add(url)
    for raw,proof in db.execute("SELECT items,proof FROM wl_scan WHERE verified=1"):
        for item in json.loads(raw):
            if item.get("native") and item.get("url"):
                by_native["FotMob",str(item["native"])].add(item["url"])
    for m,src,native in db.execute("SELECT match_id,provider,provider_match_id FROM canonical_fixture_sources"):
        by_mid[m].update(by_native[src,str(native)])
    for m,url in db.execute("SELECT match_id,url FROM international_acquisition_queue WHERE match_id IS NOT NULL"):
        by_mid[m].add(url)
    from .routing import Routes
    routes=Routes(db)
    blocked=routes.network
    native_ids=defaultdict(set)
    for pid,native in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        native_ids[pid].add(str(native))
    tables={t for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "validation_player_aliases" in tables:
        for pid,native in db.execute("SELECT player_id,substr(provider_key,8) FROM validation_player_aliases WHERE provider_key LIKE 'fotmob:%'"):
            native_ids[pid].add(str(native))
    if "players" in tables:
        for pid, in db.execute("SELECT player_id FROM players WHERE identity_status='SOURCE_NATIVE_ONLY'"):
            native_ids[pid].add(str(pid))
    from .resolve import reference_ids
    for native,pid in reference_ids(db).items():
        native_ids[pid].add(native)
    queue={}
    mids=set()
    matches_candidate=None
    tasks=db.execute("SELECT * FROM wl_gap WHERE state='OPEN' AND kind='field'").fetchall() if index_only else due(db,scope)
    cooling={(uid,url,dep) for uid,url,dep,retry in db.execute("select * from wl_path_retry") if instant(retry)>scope.until}
    for r in tasks:
        sub=json.loads(r["subject"])
        typ=r["kind"]
        mid=pid=None
        urls=set()
        rank=int(r["action"]) if typ=="field" else 2
        if typ=="actor" and r["reason"]=="stable_id_needed" and len(sub)==5:
            if matches_candidate is None:
                matches_candidate=national_routes(db)
            if not matches_candidate(sub):
                continue
        if typ=="identity_review":
            mid,_,pid=sub
            rank=0
        elif typ=="field":
            _,mid,_,pid,field=sub
        elif typ in ("management","timeline","minutes","player","actor","revision"):
            mid=sub[0]
            if typ!="actor":
                pid=sub[-1]
        elif typ=="fixture":
            urls.update(by_native[sub[0],str(sub[1])])
        elif typ in ("source","fetch") and isinstance(sub,str):
            urls.add(sub)
        elif typ=="profile" and str(sub).isdigit():
            urls.add("https://www.fotmob.com/players/"+str(sub))
        if typ=="management" or typ=="field" and field=="management":
            mid=None
        if mid is not None:
            mids.add(str(mid))
            urls.update(by_mid[mid])
            for u in routes.reuse(mid):
                db.execute("INSERT OR IGNORE INTO wl_gap_source VALUES(?,?,?)",(r["id"],u,r["dependency"]))
        if pid and (not urls-blocked or typ in ("management","player","minutes","timeline","identity_review")
                    or typ=="field" and field in ("management","participation","minutes")):
            if len(native_ids[pid])==1:
                native=next(iter(native_ids[pid]))
                if native.isdecimal() and int(native)>0:
                    profile="https://www.fotmob.com/players/"+native
                    if profile in routes.history and (pid,native) in routes.profiles:
                        db.execute("INSERT OR IGNORE INTO wl_gap_source VALUES(?,?,?)",
                            (r["id"],profile,routes.profiles[pid,native]))
                    urls.add(profile)
        urls.update(u for u, in db.execute("SELECT url FROM wl_gap_source WHERE id=?",(r["id"],)))
        for url in sorted(urls-blocked-{None}):
            if (r['id'],url,r['dependency']) in cooling:continue
            parsed=urlsplit(url)
            if (pid and parsed.hostname=="www.fotmob.com" and parsed.path.startswith("/players/")
                and native_ids[pid]!={parsed.path.split("/")[2]}):
                continue
            if parsed.scheme!="https":
                continue
            db.execute("INSERT OR IGNORE INTO wl_gap_source VALUES(?,?,?)",(r["id"],url,r["dependency"]))
            item=queue.setdefault(url,[rank,r["first_seen"],[]])
            item[0]=min(rank,item[0])
            item[2].append((r["id"],r["dependency"],r["first_seen"]))
    # Bind service jobs to unique raw appearances, never to one report per game.
    weights={}
    if "wl_need" in tables:
        weights={json.loads(subject)[1]:n for subject,n in db.execute(
            "SELECT subject,impact FROM wl_need WHERE field='management'")}
    benefits={"https://www.fotmob.com/players/"+next(iter(ids)):weights[p]
        for p,ids in native_ids.items() if p in weights and len(ids)==1}
    ordered=sorted(queue,key=lambda u:(queue[u][0],-benefits.get(u,0),queue[u][1],u))
    age=sorted(queue,key=lambda u:(queue[u][1],u))
    sequence=[]
    for i,u in enumerate(ordered):
        if i%4==0:
            sequence.append(age[i//4])
        sequence.append(u)
    return mids,{url:queue[url][2] for url in dict.fromkeys(sequence)}


def attempted(db,scope,tasks,url=None):
    for uid,dep,first in tasks:
        age=(scope.until-instant(first)).total_seconds()/3600
        hours=168 if age>=168 else 72 if age>=72 else 24
        if url is not None:
            db.execute("INSERT OR REPLACE INTO wl_path_retry VALUES(?,?,?,?)",
                (uid,url,dep,(scope.until+timedelta(hours=hours)).isoformat()))
            continue
        db.execute("""INSERT INTO wl_retry VALUES(?,?,?,1,?) ON CONFLICT(id) DO UPDATE SET
            last_try=excluded.last_try,next_try=excluded.next_try,attempts=wl_retry.attempts+1,
            dependency=excluded.dependency WHERE wl_retry.last_try<>excluded.last_try""",
            (uid,scope.stamp,(scope.until+timedelta(hours=hours)).isoformat(),dep))

def scan(db,kind,subject,scope,proof,items,verified):
    db.execute("INSERT OR REPLACE INTO wl_scan VALUES(?,?,?,?,?,?,?,?)",
        (kind,str(subject),scope.stamp,scope.start,scope.end,proof,dump(items),int(verified)))


def calendar(db,kind,subject,first,stop,stamp):
    row=db.execute("""SELECT items,verified,proof FROM wl_scan WHERE kind=? AND subject=?
        AND stamp=? AND start<=? AND stop>=? ORDER BY stamp DESC LIMIT 1""",
        (kind,str(subject),stamp,first,(instant(stamp).date().isoformat() if not stop else stop))).fetchone()
    if not row:
        return "UNKNOWN",[],None
    items=[r for r in json.loads(row[0]) if first<=r["date"]<=stop]
    return ("VERIFIED" if items else "VERIFIED_EMPTY") if row[1] else "UNVERIFIED",items,row[2]


def windows(db,pid,spans,first,last,stamp):
    out=[]
    for team,a,b,proof in db.execute("SELECT team,start,stop,proof FROM wl_national WHERE pid=?",(pid,)):
        for span in spans:
            lo=max(first,a,span["start"])
            hi=min(last,(date.fromisoformat(min(b,span["end"]))-timedelta(days=1)).isoformat())
            if lo>hi:
                continue
            state,items,source=calendar(db,"national",team,lo,hi,stamp)
            todo=[]
            for r in items:
                hit=national_fact(db,r["native"],r["date"],team,pid)
                if not hit or not proved(*hit):
                    todo.append(r["native"])
            out.append(dict(team=team,start=lo,through=hi,catalog=state,expected=len(items) if state.startswith("VERIFIED") else None,
                    pending=todo,proof=source,identity=proof,complete=state.startswith("VERIFIED") and not todo))
    return out


def national_status(db,pid,spans,first,last,stamp):
    checks=windows(db,pid,spans,first,last,stamp)
    lo=min(max(first,x["start"]) for x in spans)
    hi=max(min(last,(date.fromisoformat(x["end"])-timedelta(days=1)).isoformat()) for x in spans)
    proof=one(db,"""SELECT proof FROM wl_nt_scope WHERE pid=? AND first_day<=? AND last_day>=?
        AND observed<=? ORDER BY observed DESC LIMIT 1""",(pid,lo,hi,stamp[:10]))
    rows=list(db.execute("""SELECT madrid_date FROM international_appearances JOIN international_matches USING(match_id)
         WHERE player_id=? AND madrid_date BETWEEN ? AND ?""",(pid,lo,hi)))
    overlap=any(managed(spans,d) for d, in rows)
    if proof and (checks or overlap):
        state="CONFLICT"
    elif proof:
        state="NOT_APPLICABLE"
    elif not checks:
        state="INSUFFICIENT"
    elif all(x["catalog"]=="VERIFIED_EMPTY" for x in checks):
        state="CONFLICT" if overlap else "EMPTY"
    else:
        state="APPLICABLE"
    return dict(state=state,scope_proof=proof,windows=checks,
        complete=state in {"NOT_APPLICABLE","EMPTY"} or state=="APPLICABLE" and all(x["complete"] for x in checks))
