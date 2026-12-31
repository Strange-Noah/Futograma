"""Rebuild current rows from the authoritative English views and controlled periods."""
from collections import defaultdict
import json

from .calendar_status import IN, OUT, UNSPECIFIED, compact, identity
from .scope import roster, sides, status_at
from .predecessor import status as predecessor


def sheet_proofs(db, facts, teams, prior, old):
    """Accept a complete bound squad, never infer an absence from a missing fact alone."""
    rosters = defaultdict(dict)
    for r in facts.values():
        if r["domain"] == "C" and r["role_code"] in IN:
            rosters[r["club_id"], r["match_id"]][r["player_id"]] = r["role_code"] == "STARTER"
    before = defaultdict(dict)
    for r in old.values():
        if r["domain"] == "C" and r["source_role_code"] in IN:
            before[r["club_id"],r["match_id"]][r["player_key"]] = r["source_role_code"] == "STARTER"
    keys = dict(db.execute("SELECT player_id,player_key FROM en_players"))
    result = {}
    for k,rs in rosters.items():
        if k in prior and before[k] == {keys[i]:v for i,v in rs.items()} and prior[k]["day"] == teams[k]:
            result[k] = prior[k]
    def accept(c,m,rows,h,source,provider,ref):
        k = c,m
        if (k not in result and k in teams and len(rows)==len(dict(rows)) and
                dict(rows)==rosters[k] and sum(dict(rows).values())==11 and len(rows)>11
                and h and len(h)==64):
            result[k] = dict(club_id=c,match_id=m,proof=h,count=len(rows),day=teams[k],
                             provider=provider,source=source,reference=ref)
    for table in ("live_sheets","validation_match_sheets"):
        for c,m,p,raw in db.execute("SELECT club_id,match_id,provider,payload_json FROM "+table):
            if (c,m) in result or (c,m) not in teams:
                continue
            o = json.loads(raw)
            if o.get("complete_squad") and all(x.get("player_id") for x in o["players"]):
                accept(c,m,[(int(x["player_id"]),x["role"]=="starters") for x in o["players"]],
                       o["source"]["sha256"],table,p,m)
    closed = defaultdict(list)
    for raw,h in db.execute("""SELECT c.payload,r.digest FROM wl_claim c JOIN wl_response r
              ON c.response=r.id WHERE c.locator LIKE 'closed_squad/%'"""):
        o=json.loads(raw)
        closed[int(o["team"]),o["day"],o["parent"],h,o["method"]].append(
            (int(o["pid"]),o["row"]["role"]=="starters"))
    by_day = defaultdict(list)
    for (c,m),date in teams.items():
        by_day[c,date].append(m)
    for (c,date,ref,h,method),pairs in closed.items():
        matches = by_day[c,date]
        if len(matches)==1:
            accept(c,matches[0],pairs,h,"closed_squad",method,ref)
    return result


def scope(db, players, teams, facts, clubs, fixtures):
    spans = roster(db,*db.execute("SELECT min(start_date),max(end_exclusive) FROM periods").fetchone())
    events = defaultdict(list)
    for e in db.execute("SELECT * FROM club_management_events WHERE verification_status='VERIFIED'"):
        events[e["club_id"],e["player_id"]].append(e)
    selected, pending = {}, []
    for (c,m),day in teams.items():
        for (club,pid),sp in spans.items():
            if club != c:
                continue
            p = players[pid]
            k = "C",m,p["player_key"]
            observed = k in facts and facts[k]["club_id"]==c
            kind = status_at(sp,events[c,pid],day)
            code = next((s["status"] for s in sp if s["start"]<=day<s["end"]),kind.upper())
            if observed and kind=="pending":
                kind = predecessor(db,c,m,pid,day,kind)
            if kind=="managed" or observed:
                if k in selected or (k in facts and not observed):
                    raise ValueError("ambiguous_current_club")
                selected[k] = c,kind,code,clubs[c],day
            elif kind=="pending":
                pending.append(dict(dataset="current",unit=None,club_id=c,club_name=clubs[c],
                                    match_id=m,match_day=day,player_key=k[2],player_name=p["player_name"],
                                    management_code=code))
    for m,p,team in db.execute("""SELECT DISTINCT b.match_id,x.pid,
        CASE WHEN b.home_team_key=f.team_key THEN e.home_team ELSE e.away_team END
        FROM wl_national x JOIN football_team_provider_ids f ON f.provider='FotMob' AND f.provider_team_id=x.team
        JOIN international_matches b ON f.team_key IN (b.home_team_key,b.away_team_key)
        JOIN en_fixtures e ON e.match_id=b.match_id AND e.domain='N'
        WHERE x.start<=b.madrid_date AND b.madrid_date<x.stop AND b.match_state IN ('COMPLETED','FINISHED')"""):
        k = "N",m,players[p]["player_key"]
        if k not in facts:
            entry = None,"review","TEAM_WINDOW",team,fixtures["N",m]["match_day"]
            if selected.setdefault(k,entry)!=entry:
                raise ValueError("ambiguous_national_window")
    for k,r in facts.items():
        default = ("recorded","RECORDED_NATIONAL") if k[0]=="N" else ("pending","NO_PERIOD")
        selected.setdefault(k,(r["club_id"],*default,r["represented_team"],r["match_day"]))
    return selected,pending


def current(db, old, prior, evidence):
    players = {r["player_id"]:r for r in db.execute("SELECT * FROM en_players")}
    names = {r["player_key"]:r["player_name"] for r in players.values()}
    clubs = dict(db.execute("SELECT club_id,club_name FROM en_clubs"))
    fixtures = {(r["domain"],r["match_id"]):r for r in db.execute("SELECT * FROM en_fixtures")}
    facts = {identity(r):dict(r) for r in db.execute("SELECT * FROM en_appearances")}
    workload = set(db.execute("SELECT domain,match_id,player_key FROM en_workload").fetchall())
    workload = {tuple(k) for k in workload}
    teams = {(r["club"],r["mid"]):r["day"] for r in sides(db) if r["finished"]}
    sheets = sheet_proofs(db,facts,teams,prior,old)
    selected,pending = scope(db,players,teams,facts,clubs,fixtures)
    seen = {(e["match_id"],e["player_key"],e["code"]) for e in evidence}
    counter = max((e["evidence_id"] for e in evidence),default=0)
    anchors = {(e["player_key"],e["anchor_day"],e["digest"]) for e in evidence
               if e["source"]=="Verified injury status"}
    for pid,c,date,body in db.execute("""SELECT DISTINCT player_id,club_id,verified_as_of,source_json
            FROM player_eligibility WHERE classification='FIRST_TEAM_INJURED'
            AND verification_status='VERIFIED' AND verified_as_of IS NOT NULL
            ORDER BY player_id,club_id,verified_as_of,source_json"""):
        key = players[pid]["player_key"]
        for report in json.loads(body):
            marker = key,date,report.get("sha256")
            if marker in anchors or not report.get("url") or not marker[2]:
                continue
            anchors.add(marker)
            counter += 1
            evidence.append(dict(evidence_id=counter,player_key=key,anchor_day=date,code="INJURY",
                                 source="Verified injury status",source_url=report["url"],digest=marker[2],
                                 locator="player_eligibility.verified_as_of",match_id=None,club_id=c,
                                 evidence_type="PRIOR_EVIDENCE",external_player_id=None))
    bench = {(m,k) for m,k in db.execute("SELECT match_id,player_key FROM en_matchday_squad")}
    out = []
    for k,(c,kind,management,team,day) in sorted(selected.items()):
        domain,m,p = k
        fixture = fixtures[domain,m]
        fact = facts.get(k,{})
        raw = fact.get("role_code","NO_RECORD")
        prior_row = old.get(k,{})
        minutes = fact.get("minutes")
        absence = fact.get("absence_code","UNOBSERVED")
        stable = bool(prior_row and (c,day,team,raw,minutes,absence)==tuple(prior_row[t] for t in
             ("club_id","match_day","represented_team","source_role_code","source_minutes","source_absence_code")))
        if stable and raw=="NO_RECORD" and domain=="C" and (
                (c,m) not in sheets or prior_row["role_code"]=="UNKNOWN"):
            stable = False
        row = prior_row.copy() if stable else {}
        row.update(dataset="current",domain=domain,match_id=m,match_day=day,player_name=names[p],
                   club_id=c,club_name=clubs.get(c),player_key=p,scope=kind,management_code=management,
                   represented_team=team,unit=fact.get("unit"),allocation_code=fact.get("allocation_code"),
                   observations=int(bool(fact)),in_workload=int(k in workload),source_role_code=raw,
                   source_units=compact([[fact["unit"],fact["allocation_code"]]] if fact else []),
                   sheet_crosscheck="en_matchday_squad" if (m,p) in bench else None,
                   source_minutes=minutes,source_absence_code=absence)
        for col in ("competition_code","competition_name","home_team","away_team","kickoff"):
            if stable and col in ("home_team","away_team","competition_code") and row[col]!=fixture[col]:
                raise ValueError("fixture_identity_changed")
            row[col]=fixture[col]
        if not stable:
            role = (raw if raw in IN else OUT if raw in {OUT,"ABSENT_COMPLETE_SQUAD"} or
                    (raw=="NO_RECORD" and (c,m) in sheets) else "UNKNOWN")
            code = absence if role==OUT and absence not in UNSPECIFIED else "UNKNOWN"
            if role in (OUT,"UNUSED_SUBSTITUTE") and minutes not in (None,0):
                raise ValueError("nonparticipant_minutes")
            if role=="UNKNOWN" and minutes is not None:
                raise ValueError("unknown_participation_with_minutes")
            row.update(source_appearance=raw if fact else "UNKNOWN",role_code=role,
                       minutes=0 if role in (OUT,"UNUSED_SUBSTITUTE") else minutes,
                       minutes_basis="SOURCE" if minutes is not None else "SQUAD_ZERO" if role in (OUT,"UNUSED_SUBSTITUTE") else "UNKNOWN",
                       appearance_basis="DATABASE" if fact else "COMPLETE_TEAM_SHEET" if role==OUT else "PENDING_SHEET",
                       reason_basis="DATABASE" if code!="UNKNOWN" else "UNSPECIFIED",reason_code=code,
                       reason_candidates="[]",team_basis="CLUB" if c else "DATABASE" if fact else "WINDOW")
            if code!="UNKNOWN" and (m,p,code) not in seen:
                counter+=1
                record=db.execute("""SELECT r.url,r.digest,l.id FROM player_match_minutes pm
                    LEFT JOIN wl_claim l ON l.id=json_extract(pm.evidence_json,'$.claims[0]')
                    LEFT JOIN wl_response r ON r.id=l.response WHERE pm.match_id=? AND pm.player_id=?""",
                    (m,fact["player_id"])).fetchone() if c else None
                url,h,loc=record or (None,None,None)
                evidence.append(dict(evidence_id=counter,match_id=m,player_key=p,code=code,anchor_day=day,
                                     source="Production",source_url=url,digest=h,locator=loc or "en_appearances",
                                     club_id=c,evidence_type="DATABASE",external_player_id=None))
        out.append(row)
    from .availability import update
    update(db,out,fixtures,clubs,sheets,evidence)
    return out,pending,list(sheets.values())
