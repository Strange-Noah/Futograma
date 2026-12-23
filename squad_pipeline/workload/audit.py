"""Post-write measurements. A provider problem is not an appearance."""
from collections import Counter, defaultdict
import json
from datetime import date, timedelta
from . import dump, key, one
from .membership import roster, managed, priority


def reconcile(db):
    # Links are a projection of open legacy tasks, including one-to-many links.
    # Never change their original dispositions, retry ages or source evidence.
    db.execute("DELETE FROM wl_link")
    for r in db.execute("SELECT * FROM match_retry_queue WHERE state!='RESOLVED'"):
        links = db.execute("""SELECT DISTINCT f.mid FROM wl_response r JOIN wl_claim c ON r.id=c.response
                         JOIN wl_binding f ON f.claim=c.id WHERE r.url=? AND f.domain='CLUB'""",
                           (r["url"],)).fetchall()
        mids={s[0] for s in links}
        if r["canonical_match_id"]:
            mids.add(r["canonical_match_id"])
        if not mids:
            mids.add(None)
        for mid in mids:
            count=one(db,"SELECT count(*) FROM player_match_minutes WHERE match_id=? AND club_id=?",
                      (mid,r["club_id"]))
            cid=r["club_id"]
            finding="CHECK_PLAYERS" if count else "NO_SIDE" if mid else "UNBOUND"
            proof=[]
            if mid and len(mids)==1 and count:
                claims=db.execute("""SELECT c.id,c.payload FROM wl_claim c JOIN wl_response x ON c.response=x.id
                           WHERE x.url=? AND json_extract(c.payload,'$.final')=1""",(r["url"],))
                for claim,payload in claims:
                    f=json.loads(payload)
                    if f.get("personal"):
                        continue
                    binding=one(db,"SELECT mid FROM wl_fixture WHERE source=? AND native=? AND domain='CLUB'",
                                (f["provider"],f["native"]))
                    if binding!=mid:
                        continue
                    side=one(db,"SELECT CASE WHEN home_id=? THEN 0 WHEN away_id=? THEN 1 END FROM matches WHERE match_id=?",(cid,cid,mid))
                    if side is None:
                        continue
                    rows=f["sides"][side]
                    if not rows or any(row["issues"] for row in rows):
                        continue
                    matched=one(db,"SELECT count(distinct pid) FROM wl_support WHERE mid=? AND team=? AND claim=?",(mid,str(cid),claim))
                    if matched==len(rows):
                        proof.append(claim)
                if proof:
                    finding="VERIFIED_ASSOCIATION"
            db.execute("INSERT OR REPLACE INTO wl_link VALUES(?,?,?,?,?)",
                       (r["match_key"],dump([mid,cid]),"sheet",finding,dump([count,r["last_error"],proof])))
    for r in db.execute("SELECT * FROM international_acquisition_queue WHERE state!='RESOLVED'"):
        native=r["url"].partition("#")[2]
        mid=one(db,"SELECT match_id FROM international_match_provider_ids WHERE provider=? AND provider_match_id=?",
                (r["provider"],native)) or one(db,"SELECT mid FROM wl_fixture WHERE domain='NATIONAL' AND source=? AND native=?",
                                              (r["provider"],native)) or r["match_id"]
        pid=r["player_id"]
        status="SOURCE_PENDING"
        if mid:
            status="MATCH_UNVERIFIED"
            if one(db,"SELECT 1 FROM international_matches WHERE match_id=?",(mid,)):
                status="FIXTURE_ONLY"
                row=db.execute("SELECT participation_status,minutes FROM international_appearances WHERE match_id=? AND player_id=?",(mid,pid)).fetchone()
                if row:
                    status="MINUTES_UNKNOWN" if row[1] is None else "COVERED"
        if pid and r["entity_type"]=="PLAYER_IDENTITY":
            status="BOUND" if one(db,"SELECT 1 FROM verified_identity_links WHERE provider=? AND player_id=?",(r["provider"],pid)) else "IDENTITY"
        db.execute("INSERT OR REPLACE INTO wl_link VALUES(?,?,?,?,?)",
                   (r["task_key"],dump([mid,str(pid) if pid else None]),r["entity_type"],status,
                    dump([r["state"],r["failure_classification"],r["first_observed_at"]])))


def coverage(db, scope):
    out=[]
    from .scope import opportunities, PLAYED
    from .gaps import national_status, calendar, proved
    from .membership import classify
    national={}
    for period,first,end,cid,pool,games,rows,ranks,bridge,exceptions,delta in opportunities(db,scope):
            last=(date.fromisoformat(end)-timedelta(days=1)).isoformat()
            nt=[(p,d,s,n) for p,d,s,n in db.execute("""SELECT player_id,madrid_date,participation_status,minutes
                  FROM international_appearances JOIN international_matches USING(match_id) WHERE madrid_date>=? AND madrid_date<?""",(first,end))
                if managed(pool.get(p,[]),d)]
            for p,d,_,_ in nt:
                if (p,d) not in national:
                    national[p,d]=classify(db,p,d)[0]
            disputed=sum(national[p,d]=="date_conflict" for p,d,_,_ in nt)
            nt=[x for x in nt if national[x[:2]]=="resolved"]
            regulars={}
            missing=[]
            for p,sp in pool.items():
                starts,load=ranks.get((cid,p),(0,0))
                if not sp or starts<2 and load<180:
                    continue
                opp=[mid for mid,d in games.items() if managed(sp,d)]
                todo=[mid for mid in opp if (mid,p) not in rows or not proved(*rows[mid,p])]
                missing.extend(games[m] for m in todo)
                regulars[str(p)]=dict(starts=starts,known28=load,checked=len(opp)-len(todo),
                                     observed_opportunities=len(opp),pending=todo)
            played=[n for state,n in rows.values() if state not in ("UNUSED_SUBSTITUTE","NOT_IN_MATCHDAY_SQUAD")]
            counts=Counter(m for m,p in rows)
            missing.extend(games[m] for m in games if not counts[m])
            missing.extend(games[m] for (m,p),(s,n) in rows.items() if n is None)
            windows={}
            for p,sp in pool.items():
                if not sp:
                    continue
                checked=one(db,"SELECT stamp FROM wl_progress WHERE id=?",("profile:"+str(p),))
                checks=national_status(db,p,sp,first,last,scope.stamp)
                windows[str(p)]=dict(**checks,checked_at=checked,scanned=bool(checked and checked>=scope.stamp),
                    appearances=sum(1 for q,d,s,n in nt if p==q and s not in ("UNUSED_SUBSTITUTE","NOT_IN_MATCHDAY_SQUAD")),
                    explicit_nonappearance=sum(1 for q,d,s,n in nt if p==q and s in ("UNUSED_SUBSTITUTE","NOT_IN_MATCHDAY_SQUAD")))
            state,directory,proof=calendar(db,"club",cid,first,last,scope.stamp)
            ids={str(r["native"]) for r in directory}
            bound={str(n):m for n,m in db.execute("SELECT provider_match_id,match_id FROM canonical_fixture_sources WHERE domain='CLUB' AND provider='FotMob'")}
            linked={bound[n] for n in ids if n in bound}
            consistent=state.startswith("VERIFIED") and linked==set(games) and len(ids)==len(linked)
            reasons=[]
            mismatch=[]
            if not state.startswith('VERIFIED'):mismatch.append('catalog_'+state.lower())
            if ids-bound.keys():mismatch.append('catalog_unbound')
            if linked-set(games):mismatch.append('catalog_extra_sides')
            if set(games)-linked:mismatch.append('catalog_missing_sides')
            if len(ids&bound.keys())!=len(linked):mismatch.append('catalog_aliases')
            if not consistent:reasons.extend(mismatch)
            if not any(pool.values()) or any(x[2]=="pending" for x in exceptions):reasons.append("membership")
            if missing or len(counts)!=len(games):reasons.append("club_evidence")
            if any(not proved(s,n) for s,n in rows.values()):reasons.append("field_unknown")
            if disputed:reasons.append("national_date_conflict")
            if any(n is None for p,d,s,n in nt):reasons.append("national_minutes")
            if not windows or not all(x["complete"] for x in windows.values()):reasons.append("national_window")
            if any(x["conflict"] for x in delta):reasons.append("side_conflict")
            detail=dict(club=cid,bridge=bridge,exceptions=exceptions,side_differences=delta,
                        catalog_state=state,catalog_proof=proof,catalog_mismatch=mismatch,
                        reverse_missing=sorted(set(games)-linked),extra_sides=sorted(linked-set(games)),unbound=sorted(ids-bound.keys()),
                        reasons=reasons,national_windows=windows,
                        checked_profiles=sum(v["scanned"] for v in windows.values()),
                        pending_profiles=sum(not v["scanned"] for v in windows.values()),period=period,verified=sum(map(bool,pool.values())),
                        unverified=sum(not s for s in pool.values()),catalog_total=len(ids) if consistent else None,
                        observed_sides=len(games),sides_with_facts=len(counts),
                        appeared=len(played),known=sum(n is not None for n in played),
                        unknown=sum(n is None for n in played),club_minutes=bridge["managed"],
                        national_minutes=sum(n for p,d,s,n in nt if n is not None),
                        national_unknown=sum(n is None for p,d,s,n in nt),regulars=regulars,
                        oldest_unresolved=min(missing,default=None),complete=not reasons)
            db.execute("INSERT OR REPLACE INTO wl_coverage VALUES(?,?,?)",(cid,period,dump(detail)))
            out.append(detail)
    return out
