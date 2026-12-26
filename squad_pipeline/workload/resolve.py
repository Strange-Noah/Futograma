"""Resolve only dependencies of the requested field. No side completeness gate."""
from collections import defaultdict
import json
import re

from . import ENGINE, MADRID, instant, key, one, dump
from .sources import norm, canon, START, SUB, UNUSED, COMP
from .membership import managed
from .repository import group, apply


def score(s):
    m = re.fullmatch(r"\s*(\d+)\s*[-:–]\s*(\d+)\s*",str(s))
    return "-".join(m.groups()) if m else None


def reference_ids(db):
    """A verified reference can supply identity only, never dates or participation."""
    needed={"verified_baseline_membership","official_membership","official_snapshots"}
    if not needed.issubset({r[0] for r in db.execute("SELECT name FROM sqlite_master")}):
        return {}
    found=defaultdict(set)
    for p,n,name,body,c in db.execute("""SELECT b.player_id,o.fotmob_player_id,p.display_name,o.provenance,b.club_id
        FROM verified_baseline_membership b JOIN official_snapshots s USING(snapshot_id,club_id,period_id)
        JOIN official_membership o USING(snapshot_id) JOIN players p ON p.player_id=b.player_id
        WHERE s.acquisition_status='ACQUIRED' AND s.parse_status='VERIFIED' AND o.fotmob_player_id IS NOT NULL"""):
        try:
            info=json.loads(body)
            if (isinstance(info,dict) and info.get("identity_status")=="CONFIRMED_MANUAL"
                    and info.get("player_id")==p and info.get("club_id")==c
                    and norm(info.get("display_name") or "")==norm(name) and str(n).isdecimal()
                    and int(n)>0 and (info.get("source") or {}).get("sha256")):
                found[str(n)].add(p)
        except (AttributeError,TypeError,ValueError):
            continue
    return {n:next(iter(v)) for n,v in found.items() if len(v)==1}


class Registry:
    def __init__(self, db, members):
        self.db, self.members = db, members
        self.names = defaultdict(set)
        self.ids = defaultdict(set)
        self.clubs = {canon(n):c for c,n in db.execute("SELECT club_id,name FROM clubs")}
        self.clubs.update({canon(n):c for c,n in db.execute("SELECT club_id,club_key FROM clubs")})
        for pid, name in db.execute("""SELECT player_id,display_name FROM players UNION
                SELECT player_id,source_name FROM verified_name_aliases UNION
                SELECT player_id,source_name FROM squad_observations"""):
            if name:
                self.names[norm(name)].add(pid)
        for provider,native,pid in db.execute("SELECT provider,provider_player_id,player_id FROM verified_identity_links"):
            self.ids[provider,str(native)].add(pid)
        for native,pid in db.execute("SELECT provider_key,player_id FROM validation_player_aliases"):
            if native.startswith("fotmob:"):
                self.ids["FotMob",native[7:]].add(pid)
            if native.startswith("https://torlytics.de/spieler/"):
                self.ids["Torlytics",native].add(pid)
        self.sides = defaultdict(list)
        self.team_names=defaultdict(set)
        for alias,entity in db.execute("SELECT alias,entity_id FROM canonical_entity_aliases WHERE kind='TEAM'"):
            self.team_names[norm(canon(alias))].add(entity)
        for p,n in db.execute("SELECT player_id,display_name FROM players WHERE identity_status='SOURCE_NATIVE_ONLY'"):
            self.ids["FotMob",str(p)].add(p)
        for native,p in reference_ids(db).items():
            self.ids["FotMob",native].add(p)
        for c,m,p,n,shirt in db.execute("SELECT club_id,match_id,player_id,source_name,shirt_number FROM squad_observations"):
            self.sides[c,m].append((p,norm(n),str(shirt)))
        self.by_time=defaultdict(list)
        for r in db.execute("SELECT * FROM matches"):
            if r["kickoff"]:
                self.by_time[instant(r["kickoff"])].append(dict(r))

    def person(self, provider, team, mid, day, row, peers):
        stable = self.ids.get((provider,str(row.get("native"))),set())
        name = norm(row["name"])
        if stable:
            if len(stable)!=1:
                raise ValueError("ambiguous_id")
            pid=next(iter(stable))
            if name and self.names.get(name) and pid not in self.names[name]:
                raise ValueError("id_name_conflict")
            if any(p!=pid and n==name and shirt and shirt==row.get("shirt")
                   for p,n,shirt in peers):
                raise ValueError("peer_id_conflict")
            return pid
        if provider=="FotMob" and isinstance(team,int) and name and row["role"] in {"starters","bench"}:
            native=str(row.get("native") or "")
            # Native ID and independent statistical row, no permanent cross-provider link.
            if native.isdecimal() and 0<int(native)<2**63 and not self.names[name]:
                exists=one(self.db,"SELECT display_name FROM players WHERE player_id=?",(int(native),))
                if not exists and row["reported"] is not None:
                    self.db.execute("INSERT INTO players VALUES(?,?,?)",(int(native),row["name"],"SOURCE_NATIVE_ONLY"))
                    self.ids[provider,native].add(int(native))
                    self.names[name].add(int(native))
                    return int(native)
        if provider!='FotMob':
            from .field_review import bridge
            pid=bridge(self,team,mid,day,row,peers)
            if pid is not None:return pid
        if not name or not isinstance(team,int):
            raise ValueError("stable_id_needed")
        # A same-match alias has no authority over future fixtures.
        hits = {p for p,n,s in self.sides[team,mid] if n == name}
        if not hits:
            # A profile without a shirt number can corroborate one unique, exact
            # verified name only within this fixture and this ordered team.
            aligned={p for p,n,s in peers if n==name}
            if (len(aligned)==1 and aligned==self.names[name] and provider!="FotMob"
                    and row["role"] in {"starters","bench"} and row.get("shirt")
                    and not any(p not in aligned and s==row["shirt"] for p,n,s in peers)):
                verified={p for p, in self.db.execute("SELECT player_id FROM verified_name_aliases WHERE source_name=?",(row["name"],))}
                if verified==aligned:
                    return next(iter(aligned))
        if not hits:
            hits = {p for p in self.names[name] if managed(self.members.get((team,p),[]),day)}
        if not hits and len(row["name"].split())>1:
            hits={p for p,n,shirt in peers if n==name and shirt and shirt==row["shirt"]}
        if len(hits)==1 and len(row["name"].split())==1:
            from ..identity_registry import lookup
            if lookup(self.db,team,{"name":row["name"]}) in hits:
                return next(iter(hits))
        if len(hits)==1 and len(row["name"].split())>1:
            return next(iter(hits))
        shirt = row["shirt"]
        if shirt:
            exact = {p for p,n,s in self.sides[team,mid] if s==shirt and
                     (n==name or p in self.names[name])}
            exact.update(p for p,n,s in peers if s==shirt and (p in self.names[name] or n==name))
            if len(exact)==1:
                return next(iter(exact))
        raise ValueError("ambiguous_name" if hits else "identity")

    def missing_fixture(self,mid,provider,ids,teams,comp,kick,final_score):
        # A canonical fixture may have been registered before the match projection.
        db=self.db
        row=db.execute("""SELECT home_key,away_key,competition_key FROM canonical_fixtures
            WHERE domain='CLUB' AND match_id=?""",(mid,)).fetchone()
        if not row or str(row[2])!=comp or len(ids)!=2 or not final_score:
            return False
        fields={k:json.loads(v) for k,v in db.execute("""SELECT field,value_json
            FROM canonical_field_values WHERE match_id=? AND state='VERIFIED' AND value_json IS NOT NULL""",(mid,))}
        if (not fields.get("kickoff") or instant(fields["kickoff"])!=kick
            or fields.get("match_status") not in ("COMPLETED","FINISHED")):
            return False
        for i,k in enumerate(("home","away")):
            if k+"_score" in fields and str(fields[k+"_score"])!=final_score.split("-")[i]:
                return False
            mapped=one(db,"SELECT entity_id FROM canonical_provider_entities WHERE kind='TEAM' AND provider=? AND provider_id=?",
                       (provider,str(ids[i])))
            if mapped and mapped!=row[i]:
                return False
            if teams[i] is not None:
                if row[i]!="club:"+str(teams[i]):
                    return False
            elif mapped!=row[i]:
                return False
        return True

    def aligned_sheets(self,mid,f):
        # Scoped to one fixture, never infer an enduring team synonym.
        if f.get("personal") or not score(f.get("score")):
            return False
        def starters(rows):
            return {(norm(x["name"]),str(x["shirt"])) for x in rows if x["role"]=="starters"
                    and x["shirt"] and x["name"]}
        sides=list(map(starters,f["sides"]))
        if len(sides)!=2 or min(map(len,sides))<7:
            return False
        db=self.db
        for raw, in db.execute("""SELECT c.payload FROM wl_binding b JOIN wl_claim c ON c.id=b.claim
                        WHERE b.domain='CLUB' AND b.mid=? AND b.source!=?""",(mid,f["provider"])):
            other=json.loads(raw)
            if (other.get("personal") or not other.get("final") or
                score(other.get("score"))!=score(f["score"]) or
                instant(other["kickoff"])!=instant(f["kickoff"]) or str(other["comp"])!=str(f["comp"])):
                continue
            anchors=list(map(starters,other["sides"]))
            if (len(anchors)==2 and all(len(sides[i]&anchors[i])>=7 and not sides[i]&anchors[1-i]
                                        for i in (0,1))):
                return True
        return False

    def bind(self, f, scope):
        db=self.db
        provider,native=f["provider"],f["native"]
        kick=instant(f["kickoff"])
        day=kick.astimezone(MADRID).date().isoformat()
        if kick>scope.until or not f["final"]:
            return
        if len(f["names"])!=2 or not all(f["names"]) or not f["comp"]:
            raise ValueError("fixture_fields")
        names=list(map(canon,f["names"]))
        if names[0]==names[1]:
            raise ValueError("opponents")
        comp=str(f["comp"])
        national=f.get("national",False)
        domain="NATIONAL" if national else "CLUB"
        ids=f["ids"]
        args=(provider,native,domain)
        registered=one(db,"SELECT mid FROM wl_fixture WHERE source=? AND native=? AND domain=?",args)
        known=one(db,"SELECT match_id FROM canonical_fixture_sources WHERE provider=? AND provider_match_id=? AND domain=?",args)
        if known and registered and known!=registered:
            raise ValueError("fixture_binding")
        prior=known or registered
        if comp=="222":
            from ..competition_identity import italian_supercup
            personal=bool(f.get("personal"))
            if national or (provider=="Sky" and f.get("label")!="Italian Super Cup"):
                raise ValueError("competition")
            if provider=="FotMob":
                if not italian_supercup(comp,f.get("label"),country=f.get("country"),personal=personal):
                    raise ValueError("competition_context")
                if personal:
                    if not prior or not score(f.get("score")) or len(ids)!=2:
                        raise ValueError("personal_fixture_unbound")
                    supported=False
                    for body, in db.execute("""SELECT c.payload FROM wl_binding b JOIN wl_claim c ON b.claim=c.id
                            WHERE b.domain='CLUB' AND b.mid=? AND b.source=? AND b.native=?""",(prior,provider,native)):
                        ref=json.loads(body)
                        if (not ref.get("personal") and ref.get("final") and ref.get("ids")==ids
                            and str(ref.get("comp"))==comp and ref.get("country")=="ITA"
                            and instant(ref["kickoff"])==kick and score(ref.get("score"))==score(f["score"])):
                            supported=True
                            break
                    if not supported:raise ValueError("personal_fixture_unbound")
            elif provider!="Sky" or personal:
                raise ValueError("competition_context")
        if national:
            if not scope.start<=day<=scope.end:
                return
            teams=[one(db,"SELECT team_key FROM football_team_provider_ids WHERE provider=? AND provider_team_id=? AND (valid_from IS NULL OR valid_from<=?) AND (end_exclusive IS NULL OR end_exclusive>?)",(provider,t,day,day)) for t in ids]
            if len(teams)!=2 or not all(teams) or teams[0]==teams[1]:
                raise ValueError("national_team_id")
            prior=prior or one(db,"SELECT match_id FROM international_match_provider_ids WHERE provider=? AND provider_match_id=?",(provider,native))
            options=[r for r in db.execute("SELECT * FROM international_matches WHERE home_team_key=? AND away_team_key=?",teams)
                     if instant(r["kickoff_utc"])==kick or r["match_id"]==prior]
            if len(options)>1:
                raise ValueError("national_duplicate")
            if options:
                t=options[0]
                if instant(t["kickoff_utc"])!=kick or str(t["competition_key"])!=comp or score(t["score"]) and score(f["score"]) and score(t["score"])!=score(f["score"]):
                    raise ValueError("national_dispute")
                mid=t["match_id"]
            elif prior:
                raise ValueError("national_order")
            else:
                if not any(managed(sp,day) for (c,p),sp in self.members.items()
                           if any(p in self.ids["FotMob",r["native"]] for side in f["sides"] for r in side)):
                    return
                mid="nt_w_"+key(teams,comp,kick.isoformat())[:28]
                db.execute("INSERT INTO international_matches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (mid,*teams,kick.isoformat(),day,comp,None,"COMPLETED",score(f["score"]),
                    f["duration"],"UNKNOWN","PROVIDER_IDS",dump({"competition":f["label"]})))
        else:
            teams=[self.clubs.get(n) for n in names]
            if provider=="FotMob":
                for i,t in enumerate(ids):
                    cid=int(t)
                    if teams[i] and teams[i]!=cid:
                        raise ValueError("club_id")
                    if cid in self.clubs.values():
                        teams[i]=cid
            if not any(teams) or scope.clubs and not any(t in scope.clubs for t in teams):
                return
            from .scope import match_day
            day=match_day(f["kickoff"],next(c for c in teams if c))
            if not scope.start<=day<=scope.end:
                return
            # The provider's generic Super Cup label is not globally unique.
            # Permit this alias only against an existing exact DFL fixture.
            if provider=='FotMob' and comp=='8924' and f.get('label')=='Super Cup':
                linked=[g for g in self.by_time[kick] if g['competition_id']=='DFL_SUPERCUP'
                     and g['match_state']=='COMPLETED' and score(g['result']) and score(g['result'])==score(f['score'])
                     and any(teams) and all((teams[i] is not None and teams[i]==g[k+'_id']) or
                         (not teams[i] and norm(json.loads(g['metadata_json']).get(k+'_team') or '')==norm(f['names'][i]))
                         for i,k in enumerate(('home','away')))]
                if len(linked)!=1:raise ValueError('competition_context')
                comp='DFL_SUPERCUP'
            if comp not in set(map(str,COMP.values())) | {"FIFA_INTERCONTINENTAL_CUP"} and not prior:
                raise ValueError("competition")
            here=[r for r in self.by_time[kick] if set(teams).intersection(
                {r["home_id"],r["away_id"]}-{None})]
            options=[]
            for r in here:
                meta=json.loads(r["metadata_json"] or "{}")
                if comp!=str(r["competition_id"]):
                    continue
                ok=True
                for i,k in enumerate(("home","away")):
                    if teams[i]:
                        ok &= r[k+"_id"]==teams[i]
                    elif norm(canon(meta.get(k+"_team") or ""))!=norm(names[i]):
                        team_id=one(db,"SELECT "+k+"_key FROM canonical_fixtures WHERE match_id=?",(r["match_id"],))
                        alias=one(db,"SELECT entity_id FROM canonical_entity_aliases WHERE kind='TEAM' AND provider=? AND alias=?",(provider,f["names"][i]))
                        if not (team_id and (team_id==alias or self.team_names[norm(names[i])]=={team_id}) or r["match_id"]==prior):
                            if not self.aligned_sheets(r["match_id"],f):
                                ok=False
                if ok:
                    options.append(r)
            recover=prior and not here and self.missing_fixture(prior,provider,ids,teams,comp,kick,score(f["score"]))
            if len(options)>1 or (prior or here) and not options and not recover:
                raise ValueError("order_or_kickoff")
            if options:
                r=options[0]
                mid=r["match_id"]
                if score(r["result"]) and score(f["score"]) and score(r["result"])!=score(f["score"]):
                    raise ValueError("score")
                # Keep the scoped date. The original row is immutable.
            else:
                if not ids and not all(teams):
                    raise ValueError("directory_ids")
                if not score(f["score"]):
                    raise ValueError("final_score")
                period=one(db,"SELECT period_id FROM periods WHERE start_date<=? AND end_exclusive>?",(day,day))
                if not period:
                    raise ValueError("period")
                for rows in self.by_time.values():
                    for r in rows:
                        if r["local_date"]==day and set(teams).intersection({r["home_id"],r["away_id"]}-{None}):
                            raise ValueError("schedule_change")
                mid=prior if recover else "fx_w_"+key(comp,names,kick.isoformat())[:28]
                meta=dict(home_team=names[0],away_team=names[1],competition=f["label"],
                          source_evidence=[f["source"]],duration_minutes=f["duration"])
                db.execute("INSERT OR IGNORE INTO competitions(competition_id,name) VALUES(?,?)",(f["comp"],f["label"]))
                db.execute("INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (mid,*teams,kick.isoformat(),day,period,f["comp"],score(f["score"]),None,
                            scope.stamp,None,kick.isoformat(),"COMPLETED",dump(meta)))
                # Index only after the fixture group commits.
        if prior and prior!=mid:
            raise ValueError("source_overlap")
        if not one(db,"SELECT 1 FROM canonical_fixtures WHERE match_id=?",(mid,)):
            proof=dump(dict(claim=f["claim"],engine=ENGINE))
            entities=[]
            for i,team in enumerate(teams):
                entity=team if national else "club:"+str(team) if team else None
                if not entity and ids:
                    entity=one(db,"SELECT entity_id FROM canonical_provider_entities WHERE kind='TEAM' AND provider=? AND provider_id=?",(provider,ids[i])) or "team_"+key(provider,ids[i])[:32]
                if not entity:
                    raise ValueError("entity")
                entities.append(entity)
                db.execute("INSERT OR IGNORE INTO canonical_entities VALUES('TEAM',?,?)",(entity,f["names"][i]))
                if ids:
                    db.execute("INSERT OR IGNORE INTO canonical_provider_entities VALUES('TEAM',?,?,?,?)",(provider,ids[i],entity,proof))
            db.execute("INSERT OR IGNORE INTO canonical_entities VALUES('COMPETITION',?,?)",(comp,f["label"] or comp))
            db.execute("INSERT INTO canonical_fixtures VALUES(?,?,?,?,?,?,?)",(mid,domain,*entities,comp,one(db,"SELECT season FROM periods WHERE start_date<=? AND end_exclusive>?",(day,day)),None))
            fields=dict(kickoff=kick.isoformat(),match_status="COMPLETED",duration_minutes=f["duration"])
            if score(f["score"]):
                fields["home_score"],fields["away_score"]=map(int,score(f["score"]).split("-"))
            for field,value in fields.items():
                if value is not None:
                    db.execute("INSERT INTO canonical_field_values VALUES(?,?,?,?,?)",(mid,field,dump(value),"VERIFIED",proof))
        db.execute("INSERT OR IGNORE INTO canonical_fixture_sources VALUES(?,?,?,?,?)",
                   (domain,provider,native,mid,dump(dict(claim=f["claim"],engine=ENGINE))))
        db.execute("INSERT OR IGNORE INTO wl_fixture VALUES(?,?,?,?,?)",
                   (provider,native,mid,domain,f["claim"]))
        db.execute("INSERT OR IGNORE INTO wl_binding VALUES(?,?,?,?,?)",(f["claim"],domain,mid,provider,native))
        return domain,mid,teams,day


def complete_schedule(db,mid,batch):
    """Project a corroborated final score, retaining the original scheduled decision."""
    state,result,kickoff=db.execute("SELECT match_state,result,kickoff FROM matches WHERE match_id=?",(mid,)).fetchone()
    if state not in ("SCHEDULED","NOT_STARTED"):
        return
    evidence=[f for f,_ in batch if f["final"] and instant(f["kickoff"])==instant(kickoff) and score(f["score"])]
    scores={score(f["score"]) for f in evidence}
    if len(scores)!=1 or len({f["provider"] for f in evidence})<2 or not any(not f.get("personal") for f in evidence):
        return
    final=scores.pop()
    if result and score(result)!=final:
        return
    old={field:(raw,state,decision) for field,raw,state,decision in db.execute(
        "SELECT field,value_json,state,decision_json FROM canonical_field_values WHERE match_id=?",(mid,))}
    if not old or any(item[1]=="SOURCE_CONFLICT" for item in old.values()):
        return
    if "kickoff" not in old or old["kickoff"][1]!="VERIFIED" or instant(json.loads(old["kickoff"][0]))!=instant(kickoff):
        return
    values=dict(match_status="COMPLETED",home_score=int(final.split("-")[0]),away_score=int(final.split("-")[1]))
    for field,value in values.items():
        if field in old:
            raw,quality,_=old[field]
            if quality!="VERIFIED" or not raw:
                return
            prior=json.loads(raw)
            if prior!=value and not (field=="match_status" and prior in ("SCHEDULED","NOT_STARTED","FINISHED")):
                return
    proof=dump(dict(engine=ENGINE,claims=sorted({f["claim"] for f in evidence}),old_state=state,old_result=result,
                    previous={k:old[k] for k in values if k in old}))
    with group(db):
        db.execute("CREATE TABLE IF NOT EXISTS wl_completion(mid TEXT PRIMARY KEY,proof TEXT NOT NULL)")
        db.execute("INSERT INTO wl_completion VALUES(?,?)",(mid,proof))
        for field,value in values.items():
            if field not in old or json.loads(old[field][0]) in ("SCHEDULED","NOT_STARTED"):
                db.execute("INSERT OR REPLACE INTO canonical_field_values VALUES(?,?,?,?,?)",
                           (mid,field,dump(value),"VERIFIED",proof))
        db.execute("UPDATE matches SET match_state='COMPLETED',result=? WHERE match_id=?",(final,mid))


def decide(rows):
    states = {r["state"] for r in rows if r["state"]}
    if len(states)>1:
        if states-{START,SUB,"APPEARED"} or START in states and SUB in states:
            raise ValueError("participation")
        states.discard("APPEARED")
    if "APPEARED" in states:
        roles={r["role"] for r in rows if r["role"] in {"starters","bench"}}
        if len(roles)>1:
            raise ValueError("role")
        if roles:
            states={START if "starters" in roles else SUB}
    if not states:
        raise ValueError("unconfirmed_bench")
    state=states.pop()
    reports={r["reported"] for r in rows if r["reported"] is not None
             and not (r["role"]=="bench" and r["reported"]==0 and not r["state"])}
    derived={r["derived"] for r in rows if r["derived"] is not None and not r["issues"]}
    if any(type(n) not in (int,float) or not 0<=n<=130 for n in reports):
        raise ValueError("minutes_range")
    if len(reports)>1:
        # A paired 45' interval plus an independent explicit 45-minute report
        # can disambiguate a different source's 46' event-derived convention.
        half="out" if state==START else "in" if state==SUB else None
        edge=46 if state==START else 44
        if (half and reports=={45,edge} and derived<={45,edge}
            and any(r["reported"]==45 and r.get("provider")=="FotMob" for r in rows)
            and any(r.get("provider")=="Sky" and r["derived"]==45 and not r["issues"]
                    and list(map(tuple,r["events"]))==[(half,45)] for r in rows)
            and all(r.get("provider")=="Torlytics" and r["derived"]==edge and not r["issues"]
                    and list(map(tuple,r["events"]))==[(half,46)] for r in rows if r["reported"]==edge)):
            return state,45,"corroborated_interval"
        return state,None,"disputed"
    if len(reports)==1 and not any(abs(v-next(iter(reports)))>=5 for v in derived):
        return state,reports.pop(),"reported"
    if not reports and len(derived)==1 and not any(r["issues"] for r in rows):
        return state,derived.pop(),"interval"
    return state,None,"disputed" if reports or derived else "unknown"
