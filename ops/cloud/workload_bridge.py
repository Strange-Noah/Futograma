"""Read-only reconciliation. Prior review rows never supply engine input."""
from collections import Counter
import json
from squad_pipeline.workload import key
from squad_pipeline.workload.membership import classify
from squad_pipeline.workload.scope import sides


def prior(folder):
    def read(name):
        return json.loads((folder/name).read_bytes())
    def parts(prefix):
        return [r for path in sorted(folder.glob(prefix+"*.json")) for r in read(path.name)]
    review=read("triage.json")
    old=read("baseline.json")
    tasks=parts("tasks")
    links=parts("links")
    index={tuple(row[0]):row[1] for row in old["comparisons"]}
    if (len(index)!=len(old["comparisons"]) or len({row["id"] for row in tasks})!=len(tasks)
        or any(index[tuple(row["key"])]!=row["expected"] for row in review["pairs"])):
        raise ValueError("prior_conflict")
    stats=dict(targets=len(index),differences=len(review["pairs"]),extras=len(old["extra"]),
               opportunities=len(review["mapping"]),old_tasks=len(tasks),links=len(links),
               management=sum(t["kind"]=="management" for t in tasks))
    return stats,review,tasks,links


def bridge(folder,db,coverage):
    counts,review,tasks,links=prior(folder)
    status={}
    for row in tasks:
        uid=row["id"]
        entry=db.execute("SELECT state,reason,dependency FROM wl_gap WHERE id=?",(uid,)).fetchone()
        result=dict(state=entry[0] if entry else "UNMATCHED",history=list(entry) if entry else None)
        if row["kind"]=="management" and row["reason"]=="match_day":
            mid,pid=json.loads(row["raw"])
            day=db.execute("SELECT madrid_date FROM international_matches WHERE match_id=?",(mid,)).fetchone()
            result["management"]=classify(db,pid,day[0]) if day and day[0] else ("unbound",{})
        status[uid]=result
    opportunities=[]
    for r in review["mapping"]:
        team,mid,pid=r["team"],r["mid"],int(r["player"])
        value=db.execute("""SELECT participation_status,minutes FROM player_match_minutes
                         WHERE club_id=? AND match_id=? AND player_id=?""",(team,mid,pid)).fetchone()
        remaining=[]
        for field in ("minutes","role","participation","management"):
            uid=key("field",["CLUB",mid,team,pid,field])
            if db.execute("SELECT 1 FROM wl_gap WHERE id=? AND state='OPEN'",(uid,)).fetchone():
                remaining.append([uid,field])
        opportunities.append([team,mid,str(pid),list(value) if value else None,remaining])
    cases=[]
    for s in sides(db):
        if s["canonical"] or s["legacy"] or s["rows"]:
            minutes=db.execute("SELECT sum(minutes) FROM player_match_minutes WHERE match_id=? AND club_id=?",
                               (s["mid"],s["club"])).fetchone()[0]
            cases.append(dict(s,minutes=minutes))
    sources={}
    for uid,*_ in links:
        sources[uid]=[list(r) for r in db.execute("SELECT object,field,finding FROM wl_link WHERE source=?",(uid,))]
    return dict(prior=counts,assignments=status,states=dict(Counter(r["state"] for r in status.values())),
                old_opportunities=opportunities,sources=sources,sides=cases,
                totals={k:dict(count=len(rows),minutes=sum(x["minutes"] or 0 for x in rows))
                        for k in ("canonical","legacy","finished","rows")
                        for rows in [[r for r in cases if r[k]]]},
                by_period=[[x["club"],x["period"],x["bridge"]] for x in coverage])
