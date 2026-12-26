"""Intersect verified event boundaries with a period. Never infer a departure."""
import json
from collections import defaultdict

from . import dump, key, one, ENGINE

IN = {"FIRST_TEAM", "FIRST_TEAM_INJURED", "LOAN_IN", "CLUB_MANAGED_DEVELOPMENT"}
OUT = {"LOAN_OUT", "TRANSFERRED_OUT", "MANAGEMENT_ENDED"}


def intervals(rows, start, stop):
    changes = sorted({start, stop} | {x for r in rows for x in
                     (r["effective_from"] or r["observed_on"], r["end_exclusive"])
                     if x and start < x < stop})
    spans = []
    for a, b in zip(changes, changes[1:]):
        prior = [r for r in rows if (r["effective_from"] or r["observed_on"]) <= a]
        left = max((r["effective_from"] or r["observed_on"] for r in prior
                    if r["status"] in OUT), default=None)
        if left and not any(r["status"] in IN and r["date_precision"] in
                            ("EXPLICIT_RETURN_DAY", "EXPLICIT_SIGNING_DAY") and
                            (r["effective_from"] or r["observed_on"]) > left for r in prior):
            continue
        positive = [r for r in prior if r["status"] in IN and
                    (not left or (r["effective_from"] or r["observed_on"]) > left)
                    and (not r["end_exclusive"] or r["end_exclusive"] > a)]
        if not positive:
            continue
        event = max(positive, key=lambda r: (r["effective_from"] or r["observed_on"],
                                            r["observed_on"], r["event_id"]))
        if spans and spans[-1]["end"] == a and spans[-1]["status"] == event["status"]:
            spans[-1].update(end=b, last_observed=event["observed_on"])
        else:
            spans.append(dict(start=a, end=b, status=event["status"],
                              observed=event["observed_on"], last_observed=event["observed_on"],
                              precision=event["date_precision"], event=event["event_id"]))
    return spans


def roster(db, start, stop):
    events = defaultdict(list)
    for row in db.execute("SELECT * FROM club_management_events WHERE verification_status='VERIFIED'"):
        events[row["club_id"], row["player_id"]].append(row)
    for row in db.execute("SELECT club_id,player_id FROM roster_cohort_current UNION SELECT club_id,player_id FROM player_match_minutes"):
        events.setdefault(tuple(row), [])
    return {k: intervals(rows, start, stop) for k, rows in events.items()}


def managed(spans, day):
    return any(s["start"] <= day < s["end"] for s in spans)


def observe(db, cid, pid, day, source):
    # Apply a dated squad assertion only for a verified first team identity.
    from ..managed_roster import decision
    current = decision(db, cid, pid, day)
    if current["state"] == "EXCLUDED" or current["status"] == "RETURN_UNVERIFIED":
        return False
    if current["included"]:
        return True
    if not source.get("squad"):
        return False
    if one(db, "SELECT cohort FROM roster_cohort_current WHERE club_id=? AND player_id=?",
           (cid, pid)) == "YOUTH":
        return False
    db.execute("INSERT OR IGNORE INTO club_management_events VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (key(cid, pid, day, source), cid, pid, "FIRST_TEAM", None, None, day,
                "VERIFIED", "OBSERVED_SNAPSHOT", dump([source]), ENGINE))
    return True


def priority(db, first, last):
    ranks = {}
    for c, p, starts, load in db.execute("""
          SELECT club_id,player_id,sum(participation_status='STARTER'),sum(minutes)
          FROM player_match_minutes JOIN matches USING(match_id)
          WHERE local_date BETWEEN ? AND ? GROUP BY club_id,player_id""", (first, last)):
        ranks[c,p] = (starts, load or 0)
    return ranks


def ingest_events(db,pid,profile,source,day,clubs):
    from .sources import dated_events
    from datetime import date,timedelta
    changed=set()
    for native,cid,when,status,precision,row in dated_events(profile,day):
        if cid not in clubs:
            continue
        tag=key("movement",pid,cid,str(native) if native else [when,status])
        uid=key(tag,when,status)
        if one(db,"SELECT 1 FROM club_management_events WHERE event_id=?",(uid,)):
            continue
        prior=list(db.execute("""SELECT event_id,observed_on FROM club_management_events WHERE player_id=?
           AND club_id=? AND reason=? AND verification_status='VERIFIED'""",(pid,cid,tag)))
        if prior and (not native or not row.get("isCorrection") or any(r[1]>=day for r in prior)):
            continue
        for old,_ in prior:
            db.execute("UPDATE club_management_events SET verification_status='SUPERSEDED' WHERE event_id=?",(old,))
            db.execute("INSERT INTO wl_superseded VALUES(?,?,?)",(old,uid,dump(source)))
        db.execute("INSERT INTO club_management_events VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (uid,cid,pid,status,when,None,day,"VERIFIED",precision,dump([source,row]),tag))
        changed.add((cid,pid))
    teams=((profile.get("careerHistory") or {}).get("careerItems") or {}).get("national team",{})
    # Only an explicit negative statement with a bounded, fully checked period.
    # Missing history, an empty array or a failed request is never an exclusion.
    scope=teams.get("coverage") or {}
    if (scope.get("verified") is True and scope.get("noApplicableWindow") is True
        and scope.get("allLevels") is True and not teams.get("hasUncertainData")
        and str(scope.get("participantId"))==str(profile["id"]) and source.get("sha256")):
        try:
            a,b=[date.fromisoformat(scope[k]).isoformat() for k in ("from","through")]
        except (KeyError,TypeError,ValueError):
            pass
        else:
            if a<=b<=day:
                db.execute("INSERT OR IGNORE INTO wl_nt_scope VALUES(?,?,?,?,?)",(pid,a,b,day,source["id"]))
    for row in teams.get("teamEntries",[]):
        if str(row.get("participantId"))!=str(profile["id"]) or not row.get("teamId") or row.get("hasUncertainData"):
            continue
        try:
            start=date.fromisoformat(row["startDate"][:10]).isoformat()
            stop=(date.fromisoformat(row["endDate"][:10])+timedelta(days=1)).isoformat() if row.get("endDate") else "9999-12-31"
        except (TypeError,ValueError,KeyError):
            continue
        if start<stop:
            db.execute("INSERT OR REPLACE INTO wl_national VALUES(?,?,?,?,?)",(pid,str(row["teamId"]),start,stop,source["id"]))
    return changed


def classify(db,pid,day):
    """Classify management separately from identity and retain attribution proof."""
    from .scope import status_at
    by_club=defaultdict(list)
    for row in db.execute("""SELECT * FROM club_management_events WHERE player_id=?
        AND verification_status='VERIFIED' AND coalesce(effective_from,observed_on)<=?""",(pid,day)):
        by_club[row["club_id"]].append(row)
    proof={}
    included=0
    for club,events in by_club.items():
        latest=max(e["effective_from"] or e["observed_on"] for e in events)
        flags={e["status"] in OUT for e in events if (e["effective_from"] or e["observed_on"])==latest}
        state=status_at(intervals(events,day,"9999-12-31"),events,day)
        proof[str(club)]=["conflict" if len(flags)>1 else state,sorted(e["event_id"] for e in events)]
        included+=int(state=="managed")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='wl_external_service'").fetchone():
        external=list(db.execute("SELECT team,proof FROM wl_external_service WHERE pid=? AND start<=? AND stop>?",(pid,day,day)))
        if external:
            for team,evidence in external:
                proof["external:"+str(team)]=["outside",[key(evidence)]]
            if included or len({t for t,e in external})>1:
                return "date_conflict",proof
    if included>1 or any(x[0]=="conflict" for x in proof.values()):
        return "date_conflict",proof
    if included:
        return "resolved",proof
    if proof and all(x[0]=="outside" for x in proof.values()):
        return "outside",proof
    return "insufficient",proof
