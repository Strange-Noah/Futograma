"""Schema additions contain only proof, scoped decisions and recovery information."""
import json
import sqlite3
from contextlib import contextmanager

from . import dump, key, one, ENGINE
from .sources import START, SUB, UNUSED

DDL = """
CREATE TABLE IF NOT EXISTS wl_external_service(pid INTEGER,team INTEGER,start TEXT,stop TEXT,proof TEXT,PRIMARY KEY(pid,team,start,stop));
CREATE TABLE IF NOT EXISTS wl_response(
 id TEXT PRIMARY KEY, url TEXT, digest TEXT, acquired TEXT, asset TEXT, parser TEXT);
CREATE INDEX IF NOT EXISTS wl_url ON wl_response(url, acquired);
CREATE TABLE IF NOT EXISTS wl_claim(
 id TEXT PRIMARY KEY, response TEXT REFERENCES wl_response, locator TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS wl_support(
 domain TEXT, mid TEXT, team TEXT, pid INTEGER, claim TEXT, rule TEXT,
 PRIMARY KEY(domain,mid,team,pid,claim,rule));
CREATE TABLE IF NOT EXISTS wl_gap(
 id TEXT PRIMARY KEY, kind TEXT, subject TEXT, reason TEXT, dependency TEXT,
 first_seen TEXT, last_seen TEXT, state TEXT, attempts INTEGER, action TEXT);
CREATE TABLE IF NOT EXISTS wl_link(
 source TEXT, object TEXT, field TEXT, finding TEXT, proof TEXT,
 PRIMARY KEY(source,object,field));
CREATE TABLE IF NOT EXISTS wl_progress(
 id TEXT PRIMARY KEY, stamp TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS wl_phase(
 parent TEXT, run TEXT, phase TEXT, result TEXT, PRIMARY KEY(parent, run, phase));
CREATE TABLE IF NOT EXISTS wl_fixture(
 source TEXT, native TEXT, mid TEXT, domain TEXT, evidence TEXT,
 PRIMARY KEY(source,native,domain));
CREATE TABLE IF NOT EXISTS wl_coverage(
 club INTEGER, period TEXT, detail TEXT, PRIMARY KEY(club,period));
"""


@contextmanager
def group(db):
    db.execute("SAVEPOINT local_fact")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO local_fact")
        raise
    finally:
        db.execute("RELEASE local_fact")


def record(db, rec, loc, obj):
    cid = key(rec["id"], loc, obj)
    db.execute("INSERT OR IGNORE INTO wl_claim VALUES(?,?,?,?)",
               (cid,rec["id"],loc,dump(obj)))
    return cid


def fact(db, domain, mid, team, pid):
    club = domain=="CLUB"
    table = "player_match_minutes" if club else "international_appearances"
    hits = db.execute("SELECT * FROM "+table+" WHERE match_id=? AND player_id=?",(mid,pid)).fetchall()
    if len(hits)>1 or hits and str(hits[0]["club_id" if club else "represented_team_key"]) != str(team):
        raise ValueError("opposing_teams")
    return hits[0] if hits else None


def apply(db, domain, mid, team, pid, state, n, mode, claims, day, stamp):
    old = fact(db,domain,mid,team,pid)
    from .scope import ABSENT,PLAYED
    if state not in ABSENT|PLAYED:
        raise ValueError("participation")
    if state in ABSENT and n != 0 or n is not None and (type(n) not in (int,float) or not 0<=n<=130):
        raise ValueError("invalid_minutes")
    if old:
        was = old["participation_status"]
        if was != state and not ({was,state} <= {START,SUB,"APPEARED"} and "APPEARED" in (was,state)):
            raise ValueError("status_conflict")
        if state=="APPEARED":
            state=was
        if old["minutes"] is not None and n not in (None,old["minutes"]):
            # An accepted external decision cannot be silently displaced. Only replace
            # our own earlier report when every supporting claim has an explicit successor.
            from . import one
            prior=json.loads(old["evidence_json" if domain=="CLUB" else "metadata_json"] or "{}")
            previous=prior.get("claims",[]) if isinstance(prior,dict) else []
            def authorized(uid):
                seen=set()
                while uid not in seen:
                    seen.add(uid)
                    uid=one(db,"SELECT new FROM wl_superseded WHERE old=?",(uid,))
                    if not uid:
                        return False
                    if uid in claims:
                        return True
                return False
            if (not previous or prior.get("parser")!=ENGINE or mode!="reported" or set(previous)&set(claims) or
                not one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='wl_superseded'") or
                not all(authorized(x) for x in previous)):
                raise ValueError("prior_minutes")
        if n is None:
            n=old["minutes"]
    for claim in claims:
        db.execute("INSERT OR IGNORE INTO wl_support VALUES(?,?,?,?,?,?)",
                   (domain,mid,team,pid,claim,ENGINE))
    if old and (was,old["minutes"]) == (state,n):
        return "same"
    proof = dump(dict(parser=ENGINE,claims=claims,source=mode))
    version = old["revision"]+1 if old else 1
    report,derive = (None,n) if mode=="interval" else (n,None)
    if old and old['minutes']==n:
        report,derive=old['reported_minutes'],old['derived_minutes']
    if domain=="CLUB":
        db.execute("""INSERT INTO player_match_minutes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(club_id,match_id,player_id) DO UPDATE SET minutes=excluded.minutes,
          minutes_status=excluded.minutes_status,participation_status=excluded.participation_status,
          revision=excluded.revision,method=excluded.method,evidence_json=excluded.evidence_json,
          reported_minutes=excluded.reported_minutes,derived_minutes=excluded.derived_minutes""",
          (team,mid,pid,n,"UNKNOWN" if n is None else "RESOLVED",int(state in PLAYED),None,
           state,report,derive,mode,proof,version))
    else:
        db.execute("""INSERT INTO international_appearances VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(match_id,player_id) DO UPDATE SET minutes=excluded.minutes,
          participation_status=excluded.participation_status,reported_minutes=excluded.reported_minutes,
          revision=excluded.revision,metadata_json=excluded.metadata_json,derived_minutes=excluded.derived_minutes""",
          (mid,pid,team,state,n,report,derive,"REPORTED" if n is not None else "UNKNOWN",
           "VERIFIED_IDENTITY",mode,version,proof))
        for claim in claims:
            r=db.execute("SELECT r.* FROM wl_response r JOIN wl_claim c ON c.response=r.id WHERE c.id=?",(claim,)).fetchone()
            provider='Sky' if r['url'].startswith('https://www.skysports.com/') else 'FotMob'
            db.execute("INSERT OR IGNORE INTO persistent_source_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (claim,provider,r["url"],r["acquired"],r["digest"],r["asset"],claim,
                        mode,"VERIFIED",1,proof))
            db.execute("INSERT OR IGNORE INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)",
                       (mid,pid,claim,"appearance",proof,1,ENGINE))
    if old:
        before=dump(dict(old))
        after=dump(dict(fact(db,domain,mid,team,pid)))
        rid=key(before,after)
        if domain=="CLUB":
            db.execute("INSERT INTO validation_fact_revisions VALUES(?,?,?,?,?,?,?,?)",
                       (rid,team,mid,pid,day,"WORKLOAD_PROVEN_FIELD",before,after))
        else:
            db.execute("INSERT INTO international_fact_revisions VALUES(?,?,?,?,?,?,?)",
                       (rid,mid,pid,before,after,proof,stamp))
    return "revised" if old else "added"
