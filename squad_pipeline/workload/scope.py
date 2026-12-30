"""One projection of canonical sides, applicable days and effective player facts."""
from collections import defaultdict
from datetime import date, timedelta
from zoneinfo import ZoneInfo
import json
from . import instant, MADRID
from .membership import managed, roster, priority, OUT

from ..core import ROOT

ZONES = {r["club_id"]: ZoneInfo(r["timezone"]).key
         for r in json.loads((ROOT / "ops/cloud/clubs.json").read_text()) if r["enabled"]}
ABSENT={"UNUSED_SUBSTITUTE","NOT_IN_MATCHDAY_SQUAD"}
PLAYED={"STARTER","SUBSTITUTE_USED","APPEARED"}


def match_day(kick,club=None):
    zone=MADRID if club is None else ZoneInfo(ZONES[int(club)])
    return instant(kick).astimezone(zone).date().isoformat()


def status_at(spans,events,day):
    here=[r for r in events if (r["effective_from"] or r["observed_on"])<=day]
    if here:
        latest=max(r["effective_from"] or r["observed_on"] for r in here)
        stamp={r["status"] in OUT for r in here if (r["effective_from"] or r["observed_on"])==latest}
        if len(stamp)>1:
            return "pending"
    if managed(spans,day):
        return "managed"
    out=[r for r in here if r["status"] in OUT]
    if out:
        x=max(out,key=lambda r:r["effective_from"] or r["observed_on"])
        if not x["end_exclusive"] or day<x["end_exclusive"]:
            return "outside"
    return "pending"


def sides(db):
    clubs={f"club:{c}":c for c, in db.execute("SELECT club_id FROM clubs")}
    canonical={}
    for m,h,a,v,state in db.execute("""SELECT f.match_id,home_key,away_key,s.value_json,s.state
        FROM canonical_fixtures f LEFT JOIN canonical_field_values s ON f.match_id=s.match_id
        AND s.field='match_status' WHERE f.domain='CLUB'"""):
        for i,t in enumerate((h,a)):
            if t in clubs:
                canonical[m,clubs[t]]=(i,json.loads(v) if v and state=="VERIFIED" else None)
    legacy={}
    times={}
    canonical_days={m:json.loads(k) for m,k in db.execute("SELECT match_id,value_json FROM canonical_field_values WHERE field='kickoff' AND state='VERIFIED' AND value_json IS NOT NULL")}
    for m,h,a,k,d,s in db.execute("SELECT match_id,home_id,away_id,kickoff,local_date,match_state FROM matches"):
        times[m]=(k,d)
        for i,t in enumerate((h,a)):
            if t in clubs.values():
                legacy[m,t]=(i,s)
    facts=set(map(tuple,db.execute("SELECT DISTINCT match_id,club_id FROM player_match_minutes")))
    for m,c in sorted(canonical.keys()|legacy.keys()|facts,key=str):
        pos,status=canonical.get((m,c),(None,None))
        raw,state=legacy.get((m,c),(None,None))
        k,stored=times.get(m,(None,None))
        official=canonical_days.get(m)
        disagreement=bool(official and k and instant(official)!=instant(k))
        k=official or k
        day=match_day(k,c) if k and c in ZONES else stored
        reg=status in {"COMPLETED","FINISHED"}
        old=state=="COMPLETED"
        conflict=(disagreement or pos is not None and raw is not None and pos!=raw or
                  reg and state in ("SCHEDULED","STARTED","IN_PROGRESS") or
                  old and status in ("SCHEDULED","NOT_STARTED","STARTED","IN_PROGRESS"))
        yield dict(mid=m,club=c,day=day,stored=stored,canonical=reg,legacy=old,
                   status=status,state=state,conflict=conflict,rows=(m,c) in facts,
                   finished=bool((reg or old) and day and not conflict))


def opportunities(db,scope):
    indexed=list(sides(db))
    events=defaultdict(list)
    for e in db.execute("SELECT * FROM club_management_events WHERE verification_status='VERIFIED'"):
        events[e["club_id"],e["player_id"]].append(e)
    for period,first,stop in db.execute("SELECT period_id,start_date,end_exclusive FROM periods WHERE start_date<=? AND end_exclusive>?",(scope.end,scope.start)):
        last=min(date.fromisoformat(stop)-timedelta(days=1),date.fromisoformat(scope.end))
        end=(last+timedelta(days=1)).isoformat()
        members=roster(db,first,end)
        ranks=priority(db,(last-timedelta(days=27)).isoformat(),last.isoformat())
        for cid, in db.execute("SELECT club_id FROM clubs ORDER BY club_id"):
            pool={p:s for (c,p),s in members.items() if c==cid}
            selected=[x for x in indexed if x["club"]==cid and x["day"] and first<=x["day"]<end]
            dates={x["mid"]:x["day"] for x in selected}
            games={x["mid"]:x["day"] for x in selected if x["finished"]}
            bridge={k:0 for k in ("raw","managed","outside","pending","unknown")}
            rows={}
            reasons=[]
            for m,p,state,n in db.execute("SELECT match_id,player_id,participation_status,minutes FROM player_match_minutes WHERE club_id=?",(cid,)):
                if m not in dates:
                    continue
                kind=status_at(pool.get(p,[]),events[cid,p],dates[m]) if m in games else "pending"
                if kind=='pending' and m in games:
                    from .predecessor import status
                    kind=status(db,cid,m,p,dates[m],kind)
                if n is None:
                    bridge["unknown"]+=1
                else:
                    bridge["raw"]+=n
                    bridge[kind]+=n
                if kind!="managed":
                    reasons.append([m,str(p),kind,n])
                if m in games:
                    rows[m,p]=(state,n)
            if bridge["raw"]!=sum(bridge[k] for k in ("managed","outside","pending")):
                raise ValueError("minute_bridge")
            delta=[x for x in selected if x["canonical"]!=x["legacy"] or x["day"]!=x["stored"] or x["conflict"]]
            yield period,first,end,cid,pool,games,rows,ranks,bridge,reasons,delta
