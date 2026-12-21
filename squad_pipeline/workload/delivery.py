"""Read only effective rows. A known sum is always labelled partial."""
from datetime import date,timedelta
import json

from .membership import roster,managed


def totals(rows):
    seen=set()
    counts={"CLUB":0,"NATIONAL":0}
    missing=0
    for r in rows:
        if r.get("pending"):
            continue
        identity=r["match_type"],r["match_id"]
        if identity in seen:
            raise ValueError("duplicate_workload")
        seen.add(identity)
        n=r.get("minutes")
        if n is None:
            missing+=1
        else:
            counts[identity[0]]+=n
    return dict(club=counts["CLUB"],national=counts["NATIONAL"],total=sum(counts.values()),
                unknown=missing,records=len(seen),complete=False)


def project(db,obj,as_of):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='wl_coverage'").fetchone():
        return
    obj["workload"]=[]
    links={(str(m),str(p)):url for m,p,url in db.execute("""
        SELECT s.mid,s.pid,min(r.url) FROM wl_support s JOIN wl_claim c ON c.id=s.claim
        JOIN wl_response r ON r.id=c.response GROUP BY s.mid,s.pid""")}
    for pid,rows in obj["records"].items():
        for r in rows:
            if not r.get("source_url"):
                r["source_url"]=links.get((str(r.get("match_id")),pid))
    for period,start,end in db.execute("SELECT period_id,start_date,end_exclusive FROM periods WHERE start_date<=? ORDER BY start_date DESC",(as_of,)):
        last=min(date.fromisoformat(end)-timedelta(days=1),date.fromisoformat(as_of))
        spans=roster(db,(date.fromisoformat(start)-timedelta(days=28)).isoformat(),
                     (last+timedelta(days=1)).isoformat())
        for club in obj["clubs"]:
            cid=int(club["club_id"])
            entries={}
            row=db.execute("SELECT detail FROM wl_coverage WHERE club=? AND period=?",(cid,period)).fetchone()
            report=json.loads(row[0]) if row else {}
            for member in club["players"]:
                pid=member["player_id"]
                terms=spans.get((cid,int(pid)),[])
                current=[dict(s,start=max(start,s["start"])) for s in terms if s["end"]>start]
                rows=[r for r in obj["records"].get(pid,[]) if not r.get("pending")
                      and r.get("date") and managed(terms,r["date"]) and
                      (r["match_type"]=="NATIONAL" or str(r["club_id"])==str(cid))]
                games=[r for r in rows if start<=r["date"]<=last.isoformat()]
                load=totals(games)
                windows={str(n):totals(r for r in rows if
                         0<=(last-date.fromisoformat(r["date"])).days<n) for n in (7,14,28)}
                entries[pid]=dict(intervals=current,known=load,windows=windows,
                    opportunities=report.get("regulars",{}).get(pid),
                    competitions={k:totals(r for r in games if r["competition"]==k)
                                for k in sorted({r["competition"] for r in games if r["competition"]})})
            obj["workload"].append(dict(club_id=str(cid),period=period,start=start,
                 through=last.isoformat(),players=entries,denominator=report.get("catalog_total"),
                 sides=report.get("observed_sides"),covered=report.get("sides_with_facts")))
