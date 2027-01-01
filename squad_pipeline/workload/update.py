"""The same per-claim writer handles archive replay, catch-up and daily updates."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import re
import sqlite3
from urllib.parse import urlsplit

from .visibility import classify, limit, visible
from . import ENGINE, MADRID, instant, dump, one, key
from . import sources as src
from .membership import roster, managed, observe
from .resolve import Registry, decide
from .repository import DDL, group, record, apply, fact


@dataclass
class RunScope:
    mode: str
    start: str
    until: datetime
    parent: str
    run: str
    clubs: tuple = ()
    evidence_clock: object = None

    @property
    def stamp(self):
        return self.until.isoformat()

    @property
    def end(self):
        return self.until.astimezone(MADRID).date().isoformat()


def conflicting_shirt(side, pid, items):
    """A second identity on an occupied number needs review, never an automatic alias."""
    numbers = {str(row.get("shirt") or "") for _, _, row, _ in items
               if row.get("role") in ("starters", "bench")}
    return {other for other, _, shirt in side if other != pid and shirt in numbers
            and shirt.isdecimal() and int(shirt)>0}


def snapshot(db):
    result={dump([domain,m,str(t),str(p)]):[s,n] for domain,m,t,p,s,n in db.execute("""
        SELECT 'CLUB',match_id,club_id,player_id,participation_status,minutes FROM player_match_minutes
        UNION ALL SELECT 'NATIONAL',match_id,represented_team_key,player_id,participation_status,minutes
        FROM international_appearances""")}

    # Preserve the old logical key as an explicit audited revision. Physical
    # participation and website exports include only its surviving peer.
    from .duplicate import revisions
    result.update(revisions(db))
    return result


def difference(old,new):
    return dict(added={k:new[k] for k in sorted(new.keys()-old.keys())},
                revised={k:[old[k],new[k]] for k in sorted(old.keys()&new.keys()) if old[k]!=new[k]},
                disappeared=sorted(old.keys()-new.keys()))


def run(scope, db, evidence, clock, *, atomic=False, live=None, attempt=None, stage=None):
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    from . import gaps
    if not atomic:
        db.executescript(DDL)
        gaps.migrate(db)
    elif not db.in_transaction:
        raise RuntimeError("batch_transaction_required")
    token=(scope.parent,scope.run,scope.mode)
    prior=one(db,"SELECT result FROM wl_phase WHERE parent=? AND run=? AND phase=?",token)
    if prior:
        return json.loads(prior)
    if one(db,"SELECT 1 FROM sqlite_master WHERE name='club_management_events'"):
        db.execute("CREATE INDEX IF NOT EXISTS wl_membership_day ON club_management_events(player_id,club_id)")
    until=scope.end
    from .routing import Routes
    routes=Routes(db)
    previous=dict(db.execute("SELECT id,state FROM wl_gap"))
    before=snapshot(db)
    gaps.plan_gaps(db,scope)
    revisiting={json.loads(r["subject"])[0 if r["kind"]!="field" else 1] for r in gaps.due(db,scope)
                if r["kind"] in {"management","actor","minutes","timeline","player","field"}}
    if not atomic:db.commit()
    seen=set()
    failures=Counter()
    club_ids={str(x[0]) for x in db.execute("SELECT club_id FROM clubs")}
    catalog={}
    pending_sky=[]
    observations=[]
    profiles={}
    squad={}
    touched=set()
    checks=Counter()
    changes=Counter()

    def gap(kind,subject,reason,dep):
        uid=key(kind,subject)
        seen.add(uid)
        failures[kind+":"+reason]+=1
        db.execute("""INSERT INTO wl_gap VALUES(?,?,?,?,?,?,?,'OPEN',1,?)
           ON CONFLICT(id) DO UPDATE SET reason=excluded.reason,dependency=excluded.dependency,
           last_seen=excluded.last_seen,state='OPEN',attempts=wl_gap.attempts+1
           WHERE wl_gap.dependency<>excluded.dependency OR wl_gap.state<>'OPEN'""",
           (uid,kind,dump(subject),reason,key(dep,ENGINE),scope.stamp,scope.stamp,
            "resolve "+kind+" from new evidence"))

    def retain(rec, f, loc):
        if not f:
            return
        if f.get("personal") and not f.get("national") and not set(f["ids"]) & club_ids:
            return
        panel=f.pop("absence_panel",None)
        f["source"]=rec
        f["claim"]=record(db,rec,loc,f)
        if panel and f["provider"]=="FotMob" and loc=="content.lineup":
            record(db,rec,"unavailability/"+f["claim"],dict(panel=panel))
        observations.append(f)

    from .offers import Feedback
    from .evidence import Evidence
    flow=Feedback(db,scope,live) if isinstance(live,Evidence) else None
    verified_profiles={}
    rounds=[]
    reviews={}

    intake=[]
    def inputs(items):
        for meta,b in items:
            url=meta["url"]
            digest=hashlib.sha256(b).hexdigest()
            if digest!=meta["sha256"]:
                raise RuntimeError("SOURCE_DIGEST")
            acquired=meta.get("response_timestamp") or meta.get("acquired_at") or meta.get("observed_at")
            item=dict(seq=meta.get('archive_seq'),purpose=meta.get('purpose'),source_run=meta.get('source_run',meta.get('run_id')),
                      digest=digest,url=url,received=acquired)
            intake.append(item)
            reason=classify(scope,meta)
            if reason:
                item['result']=reason
                checks[reason]+=1
                continue
            if url in routes.held or url in routes.wrong:
                item['result']='withheld'
                checks['withheld']+=1
                continue
            rid=key(url,digest,acquired)
            item.update(response=rid,result='observed')
            if rid in touched:
                item['result']='duplicate'
                checks['duplicate']+=1
                continue
            touched.add(rid)
            rec=dict(id=rid,url=url,sha256=digest,acquired_at=acquired)
            db.execute("INSERT OR IGNORE INTO wl_response VALUES(?,?,?,?,?,?)",
                       (rid,url,digest,acquired,meta.get("asset"),ENGINE))
            raw=b.decode("utf8","replace")
            host=urlsplit(url).hostname
            if flow:flow.observe(rec,raw)
            try:
                if host=="www.skysports.com" and "scores-fixtures" in url:
                    for m in re.findall(r'data-state="([^"<>]*&quot;matchURL&quot;[^"<>]*)"',raw):
                        try:
                            j=json.loads(src.html.unescape(m))
                            head,last=j["matchURL"].rsplit("/",1)
                            dest="https://www.skysports.com"+head+"/teams/"+last
                            labels=[dict(id=str(t["id"]),full=t["name"]["full"],short=t["name"].get("short")) for t in (j["teams"]["home"],j["teams"]["away"])]
                            if str(j["id"])==last and labels[0]["id"]!=labels[1]["id"]:
                                catalog[dest]=labels
                        except (ValueError,TypeError,KeyError):
                            continue
                elif host=="www.skysports.com" and "/teams/" in url:
                    if not flow or not any(url in sheets for sheets in flow.international.values()):
                        pending_sky.append((rec,raw))
                elif host=="torlytics.de" and "/spiel/" in url:
                    retain(rec,src.tor(raw,url),"lineup-col")
                elif host=="www.psg.fr" and "/matches/" in url:
                    retain(rec,src.official(raw,url),"official.lineUp")
                elif host=="www.fotmob.com" and "/matches/" in url:
                    routes.observe(rec,raw)
                    retain(rec,src.fot(raw,url),"content.lineup")
                elif host=="www.fotmob.com" and "/squad" in url:
                    from .discovery import players
                    cid=urlsplit(url).path.split("/")[2]
                    if cid in club_ids:
                        for native,name in players(raw,cid):
                            squad[native,cid]=(name,rec)
                            record(db,rec,"squad/"+native,dict(id=native,name=name,club=cid))
                elif host=="www.fotmob.com" and "/players/" in url:
                    d=src.payload(raw)
                    native=str(d["id"])
                    if urlsplit(url).path.split("/")[2]!=native:
                        raise ValueError("profile_id")
                    if native not in profiles or (acquired or "")>(profiles[native][0]["acquired_at"] or ""):
                        profiles[native]=(rec,d)
                    recent=(d.get("recentMatches") or [])+((d.get("initialMatchesPage") or {}).get("matches") or [])
                    for i,m in enumerate(recent):
                        try:
                            day=m["matchDate"]["utcTime"][:10]
                            if scope.start<=day<=until:
                                retain(rec,src.personal(d,m),"history/"+str(i))
                        except (KeyError,ValueError,TypeError,AttributeError):
                            gap("row",[url,i],"invalid",digest)
                checks[host]+=1
            except (ValueError,TypeError,KeyError,StopIteration,AttributeError,IndexError) as exc:
                gap("source",url,str(exc)[:70] or type(exc).__name__,digest)
            if len(touched)%25==0:
                if not atomic:db.commit()
        if not atomic:db.commit()

    def observe_and_apply(items,initial=False):
        nonlocal routes
        routes=Routes(db)
        observations.clear()
        inputs(items)
        routes=Routes(db)
        if flow:live.routes=routes
        if flow and flow.dirty:
            revisiting.update(flow.dirty)
            flow.dirty.clear()
        if not initial and not observations and not revisiting and not pending_sky and not any('/players/' in meta['url'] for meta,_ in items):
            return
        # A verified directory can arrive after the corresponding team sheet.
        for rec,raw in pending_sky:
            try:
                retain(rec,src.sky(raw,rec["url"],catalog),"team-lineup")
            except (ValueError,TypeError,KeyError,StopIteration,AttributeError,IndexError) as exc:
                gap("source",rec["url"],str(exc)[:70] or type(exc).__name__,rec["sha256"])
        pending_sky.clear()
        # Load all admitted versions on affected matches, even from another provider.
        touched_sources={(f["provider"],f["native"]) for f in observations}
        prior_ids={f["claim"] for f in observations}
        related=set(revisiting)
        related.update(m for m in routes.local if routes.reuse(m) and
            db.execute("SELECT 1 FROM wl_gap WHERE state='OPEN' AND kind='field' AND json_extract(subject,'$[1]')=?",(m,)).fetchone())
        for m,source,native in db.execute("SELECT mid,source,native FROM wl_binding"):
            if (source,native) in touched_sources:
                related.add(m)
        for cid,raw,m in db.execute("SELECT c.id,c.payload,w.mid FROM wl_claim c LEFT JOIN wl_binding w ON c.id=w.claim WHERE json_extract(c.payload,'$.provider') IS NOT NULL"):
            if cid in prior_ids:
                continue
            old=json.loads(raw)
            if (m in related or (old["provider"],old["native"]) in touched_sources) and (
                    visible(scope,old.get('source',{}).get('acquired_at'))):
                observations.append(dict(old,claim=cid))
                prior_ids.add(cid)
        stop=(scope.until.astimezone(MADRID).date()+timedelta(days=1)).isoformat()
        members=roster(db,scope.start,stop)
        reg=Registry(db,members)
        for native,(rec,d) in profiles.items():
            pids=reg.ids["FotMob",native]
            if not pids and native.isdecimal() and 0<int(native)<2**63:
                primary=d.get("primaryTeam") or {}
                team=str(primary.get("teamId") or primary.get("id"))
                name=d.get("name") or ""
                listed=squad.get((native,team))
                if flow and not listed and name and rec['url'] not in routes.network:
                    from .field_review import match_anchor
                    listed=match_anchor(db,scope,routes,native,team,name)
                    if listed:checks['anchored_actor']+=1
                if (name and listed and src.norm(listed[0])==src.norm(name)
                        and d.get("isCoach") is not True and not reg.names[src.norm(name)]
                        and not one(db,"SELECT 1 FROM players WHERE player_id=?",(int(native),))):
                    db.execute("INSERT INTO players VALUES(?,?,?)",(int(native),name,"SOURCE_NATIVE_ONLY"))
                    reg.names[src.norm(name)].add(int(native))
                    pids.add(int(native))
            if len(pids)!=1:
                gap("profile",native,"binding",rec["id"])
                continue
            db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",(key("profile",native),))
            pid=next(iter(pids))
            day=(rec.get("acquired_at") or "")[:10]
            if not day or day>until:
                continue
            from .membership import ingest_events
            verified_profiles[pid]=d,dict(rec,acquired=rec["acquired_at"])
            affected=ingest_events(db,pid,d,rec,day,set(reg.clubs.values()))
            if affected:
                changes["membership"]+=len(affected)
                for claim,raw in db.execute("SELECT id,payload FROM wl_claim WHERE json_extract(payload,'$.provider') IS NOT NULL"):
                    if claim not in prior_ids and native in raw:
                        observations.append(dict(json.loads(raw),claim=claim))
                        prior_ids.add(claim)
            primary=d.get("primaryTeam") or {}
            for t in (d.get("careerHistory") or {}).get("careerItems",{}).get("senior",{}).get("teamEntries",[]):
                cid=t.get("teamId")
                if (cid in reg.clubs.values() and str(t.get("participantId"))==native and
                    t.get("active") is True and not t.get("hasUncertainData") and t.get("teamGender")=="male"
                    and str(primary.get("teamId") or primary.get("id"))==str(cid)
                    and not t.get("endDate") and (t.get("startDate") or "")[:10]<=day):
                    if not observe(db,cid,pid,day,dict(rec,squad=(squad.get((native,str(cid))) or (None,None))[1])):
                        gap("management",[cid,pid],"return_or_youth",rec["id"])
                    else:
                        db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",
                                   (key("management",[cid,pid]),))
        from .bounded import extend
        intervals=extend(db,scope,verified_profiles)
        if intervals:changes["bounded_membership"]+=len(intervals)
        reg.members=roster(db,scope.start,stop)
        if not atomic:db.commit()
        batches=defaultdict(list)
        def order(f):
            has_ids=bool(catalog.get(f["source"]["url"])) if f["provider"]=="Sky" else bool(f["ids"])
            return (not has_ids, bool(f.get("personal")), f["provider"]!="Sky")
        for f in sorted(observations,key=order):
            if not routes.admissible(f):
                checks['restricted_sheet']+=1
                continue
            if f["provider"]=="Sky" and f["source"]["url"] in catalog:
                f["ids"]=[t["id"] for t in catalog.get(f["source"]["url"],[])]
            try:
                with group(db):
                    bound=reg.bind(f,scope)
                if bound:
                    domain,mid,teams,day=bound
                    if f['provider']=='FotMob' and not f.get('personal'):
                        db.execute('UPDATE wl_detail SET bound=1 WHERE response=?',(f['source']['id'],))
                    if f["source"]["url"] not in routes.wrong or f["source"]["id"] in touched:
                        db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",(key("source",f["source"]["url"]),))
                    if domain=="CLUB":
                        slot=reg.by_time[instant(f["kickoff"])]
                        if not any(x["match_id"]==mid for x in slot):
                            slot.append(dict(db.execute("SELECT * FROM matches WHERE match_id=?",(mid,)).fetchone()))
                    batches[domain,mid,day].append((f,teams))
                    db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",(key("fixture",[f["provider"],f["native"]]),))
            except (ValueError,TypeError,KeyError) as exc:
                gap("fixture",[f["provider"],f["native"]],str(exc),f["claim"])
        if not atomic:db.commit()
        from .membership import classify
        reviews.clear()
        def review(mid,pid,day):
            if (mid,pid) in reviews:
                return reviews[mid,pid]
            result,proof=classify(db,pid,day)
            reviews[mid,pid]=result
            db.execute("INSERT OR REPLACE INTO wl_management_review VALUES(?,?,?,?,?,?)",
                       (mid,pid,day,scope.stamp,result,dump(proof)))
            if result in {"resolved","outside"}:
                db.execute("UPDATE wl_gap SET state='CLOSED',last_seen=? WHERE id=? AND state='OPEN'",
                           (scope.stamp,key("management",[mid,pid])))
            else:
                gap("management",[mid,pid],"match_day",[day,result,proof])
            return result
        for m,p,d in db.execute("""select match_id,player_id,madrid_date from international_appearances
                 join international_matches using(match_id) where madrid_date between ? and ?""",(scope.start,scope.end)):
            review(m,p,d)
        for raw, in db.execute("SELECT subject FROM wl_gap WHERE kind='management' AND reason='match_day'").fetchall():
            m,p=json.loads(raw)
            d=one(db,"SELECT madrid_date FROM international_matches WHERE match_id=?",(m,))
            if d:
                review(m,p,d)
        from .resolve import complete_schedule
        for (domain,mid,day),batch in sorted(batches.items()):
            if domain=="CLUB":
                complete_schedule(db,mid,batch)
            batch.sort(key=lambda x: (x[0]["provider"]!="FotMob",bool(x[0].get("personal"))))
            anchors=defaultdict(list)
            people=defaultdict(list)
            for f,teams in batch:
                for team,side in zip(teams,f["sides"]):
                    if team:
                        for r in side:
                            if routes.protected(f,r):continue
                            ids=reg.ids.get((f["provider"],r["native"]),set())
                            if len(ids)==1:
                                anchors[team].append((next(iter(ids)),src.norm(r["name"]),r["shirt"]))
            for f,teams in batch:
                for team,side in zip(teams,f["sides"]):
                    if not team:
                        continue
                    for i,r in enumerate(side):
                        try:
                            if routes.protected(f,r):
                                checks['held_actor']+=1
                                raise ValueError('identity_quarantined')
                            pid=reg.person(f["provider"],team,mid,day,r,anchors[team])
                        except ValueError as exc:
                            gap("actor",[mid,team,f["provider"],r["name"],r["shirt"]],str(exc),f["claim"])
                            continue
                        if f["claim"] in routes.allowed:checks["retained_actor"]+=1
                        if domain=="NATIONAL":
                            # Keep first-hand stable identities with a six-club link.
                            # The workload projection independently resolves the date.
                            if review(mid,pid,day)!="resolved" and not (
                                len(reg.ids.get((f["provider"],str(r.get("native"))),set()))==1
                                and any(p==pid and c in reg.clubs.values() for c,p in reg.members)):
                                continue
                        people[pid].append((team,f,r,i))
            for pid,items in people.items():
                team=items[0][0]
                claims=sorted({x[1]["claim"] for x in items})
                try:
                    if any(x[0]!=team for x in items) or len(claims)<len(items):
                        raise ValueError("duplicate_or_opponent")
                    if domain=="CLUB" and not fact(db,domain,mid,team,pid) and one(db,
                        "SELECT 1 FROM wl_gap WHERE id=? AND kind='identity_review' AND state='OPEN'",
                        (key("identity_review",[mid,team,pid]),)):
                        # The raw peer claims remain available for an explicit identity decision.
                        continue
                    if domain=='CLUB' and not fact(db,domain,mid,team,pid):
                        from .duplicate import retired
                        from .peer import confirmed
                        if confirmed(db,team,mid,pid,items):
                            checks['confirmed_peer']+=1
                            continue
                        if retired(db,team,mid,pid):
                            checks['retired_duplicate']+=1
                            continue
                        peers = conflicting_shirt(reg.sides[team,mid],pid,items)
                        if any(fact(db,domain,mid,team,p) for p in peers):
                            gap('identity_review',[mid,team,pid],'occupied_shirt',[claims,sorted(peers)])
                            continue
                    rows=select_actor_versions(db,items)
                    state,n,method=decide(rows)
                    claims=[k for k in claims if not one(db,"SELECT 1 FROM wl_superseded WHERE old=?",(k,))]
                    if not claims:
                        raise ValueError("no_active_claim")
                    with group(db):
                        state_change=apply(db,domain,mid,team,pid,state,n,method,claims,day,scope.stamp)
                    changes[domain+"_"+state_change]+=1
                    db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",
                               (key("player",[mid,team,pid]),))
                    for _,orig,actor,_ in items:
                        db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",
                             (key("actor",[mid,team,orig["provider"],actor["name"],actor["shirt"]]),))
                    if fact(db,domain,mid,team,pid)["minutes"] is None:
                        gap("minutes",[mid,team,pid],method,claims)
                    else:
                        db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=? AND state='OPEN'",
                                   (key("minutes",[mid,team,pid]),))
                    if not any(r["issues"] for r in rows) and method=="interval":
                        db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=?",(key("timeline",[mid,team,pid]),))
                    if any(r["issues"] for r in rows):
                        gap("timeline",[mid,team,pid],",".join(sorted({i for r in rows for i in r["issues"]})),claims)
                except (ValueError,sqlite3.IntegrityError) as exc:
                    gap("player",[mid,team,pid],str(exc),claims)
            db.execute("INSERT OR IGNORE INTO wl_progress VALUES(?,?,?)",
                       (key(ENGINE,mid,sorted(f["claim"] for f,_ in batch)),scope.stamp,dump([domain,mid])))
            if not atomic:db.commit()

    def refresh_affected():
        # Rebuild both domains before the next offer, including superseded sides.
        from .membership import classify
        for m,p,d in db.execute("""select match_id,player_id,madrid_date from international_appearances
                join international_matches using(match_id) where madrid_date between ? and ?""",(scope.start,scope.end)):
            result,proof=classify(db,p,d)
            reviews[m,p]=result
            db.execute("INSERT OR REPLACE INTO wl_management_review VALUES(?,?,?,?,?,?)",
                       (m,p,d,scope.stamp,result,dump(proof)))
            if result in {"resolved","outside"}:
                db.execute("UPDATE wl_gap SET state='CLOSED',last_seen=? WHERE id=? AND state='OPEN'",
                           (scope.stamp,key("management",[m,p])))
            else:gap("management",[m,p],"match_day",[d,result,proof])
        gaps.reconcile(db,scope,previous)
        if flow:live.routes=Routes(db)

    if flow and atomic:
        observe_and_apply((),True)
        revisiting.clear()
        refresh_affected()
    if scope.mode in ("backfill","replay"):
        from .evidence import retained
        import itertools
        evidence=itertools.chain(retained(db),evidence)
    batch_items=evidence
    while True:
        start_count=len(touched)
        observe_and_apply(batch_items,not rounds)
        revisiting.clear()
        refresh_affected()
        if not flow:break
        from .reports import apply_reports
        stats=apply_reports(flow,verified_profiles)
        from .paths import fingerprint
        passes=set()
        while (changed:=fingerprint(stats)):
            signature=key(changed,[tuple(r) for r in db.execute('select id,dependency from wl_need order by id')])
            if signature in passes:break
            passes.add(signature)
            changes.update(changed)
            refresh_affected()
            follow=apply_reports(flow,verified_profiles)
            if not fingerprint(follow):break
            rounds.append(dict(received=len(touched)-start_count,outcomes=dict(stats),needs=one(db,"select count(*) from wl_need")))
            start_count=len(touched)
            stats=follow
        rounds.append(dict(received=len(touched)-start_count,outcomes=dict(stats),
                           needs=one(db,"select count(*) from wl_need")))
        batch_items=flow.next()
        if not batch_items and not flow.dirty:break
    from .audit import reconcile, coverage
    reconcile(db)
    gaps.reconcile(db,scope,previous)
    gaps.claim_due(db,scope,index_only=True)
    if flow:
        for row in list(db.execute('select id,field,subject,dependency from wl_need')):
            uid,field,subject,dep=row
            reason=('budget' if live.client.calls>=live.client.budget else
                    'identity_conflict' if field=='identity_review' else
                    'term_or_corroboration' if field=='management' else 'unproved_'+field)
            db.execute("update wl_need set reason=? where id=?",(dump(dict(reason=reason,
                attempts=sorted(flow.reasons[uid]),reopen="new proof, changed binding or path due")),uid))
    matrix=coverage(db,scope)
    after=snapshot(db)
    diff=difference(before,after)
    if diff["disappeared"]:
        raise RuntimeError("fact_loss")
    current=dict(db.execute("SELECT id,state FROM wl_gap"))
    transitions=dict(new=sorted(current.keys()-previous.keys()),
        closed=sorted(k for k,v in current.items() if v=="CLOSED" and previous.get(k)=="OPEN"),
        reopened=sorted(k for k,v in current.items() if v=="OPEN" and previous.get(k)=="CLOSED"),
        disappeared=sorted(previous.keys()-current.keys()),remaining=sorted(k for k,v in current.items() if v=="OPEN"))
    frozen=limit(scope)
    requests=getattr(getattr(live,'client',None),'records',[])
    business=[r for r in requests if r.get('http_status')==200 and r.get('purpose')!='robots']
    reason_counts=Counter(x['result'] for x in intake)
    metrics=dict(requests=len(requests),business=len(business),distinct_urls=len({r['url'] for r in business}),
                 outcomes=dict(reason_counts),histories=sum(x['purpose']=='player_history' and x['result']=='observed' for x in intake))
    accepted={(x['url'],x['digest']) for x in intake if x['result']=='observed'}
    discarded=business and not any((r.get('url'),r.get('sha256')) in accepted for r in business)
    if scope.evidence_clock and (discarded or (business or intake) and not touched):
        raise RuntimeError('recoverable_input_loss '+dump(metrics))
    result=dict(evidence_until=frozen.isoformat(),intake=intake,metrics=metrics,management=dict(Counter(reviews.values())),gaps=transitions,side_scope='canonical+legacy',engine=ENGINE,phase=scope.mode,run=scope.run,parent=scope.parent,
                start=scope.start,until=scope.stamp,finished=clock().isoformat(),
                coverage=matrix,observed=len(touched),profiles=len(profiles),sources=dict(checks),
                failures=dict(failures),changes=dict(changes),delta=diff)
    if flow:
        if getattr(live, 'omissions', None):
            from .omissions import review_leads
            result['calendar_review'] = review_leads(flow)
        result.update(rounds=rounds,official_requests=flow.trace,field_evaluations=flow.ledger)
    if live is not None:
        result.update(checkpoint=stage.tag if stage else None,national_calendar=live.national,directory=live.directory,
                      attempt=attempt,network=dict(live.health),calls=live.client.calls,
                      since=getattr(live,"since",None),directories=len(live.calendar))
    db.execute("INSERT INTO wl_phase VALUES(?,?,?,?)",(*token,dump(result)))
    if not atomic:db.commit()
    return result


def select_actor_versions(db,items):
    by_source=defaultdict(list)
    for team,f,r,i in items:
        by_source[f["provider"],f["native"],f["source"]["url"],f.get("personal",False)].append((f,r))
    rows=[]
    for versions in by_source.values():
        # No timestamp-only replacement. A source must identify the corrected snapshot.
        # Parser upgrades can refine a single immutable history row. Retain every
        # distinct field instead of choosing whichever version ran last.
        variants=defaultdict(dict)
        for f,r in versions:
            h=f["source"]["sha256"]
            variants[h][dump(r)]=(f,r)
        revisions={h:group[min(group)] for h,group in variants.items()}
        removed=set()
        for f,r in versions:
            if f.get("revision") and f.get("replaces_revision") and f["revision"]!=f["replaces_revision"]:
                matches=[v for v in revisions.values() if v[0].get("revision")==f["replaces_revision"]
                    and v[0]["ids"]==f["ids"] and v[0]["kickoff"]==f["kickoff"]
                    and v[0]["source"].get("acquired_at") and f["source"].get("acquired_at")
                    and instant(v[0]["source"]["acquired_at"])<instant(f["source"]["acquired_at"])]
                if len(matches)==1:
                    f=dict(f,replaces=matches[0][0]["source"]["sha256"],revision_verified=True)
            old=revisions.get(f.get("replaces"))
            if old and old[0]["claim"]!=f["claim"] and f.get("revision_verified") is True:
                db.execute("INSERT OR IGNORE INTO wl_superseded VALUES(?,?,?)",
                           (old[0]["claim"],f["claim"],dump(f["source"])))
                removed.add(old[0]["claim"])
        for h,group in variants.items():
            if revisions[h][0]['claim'] in removed:continue
            for _,(f,r) in sorted(group.items()):
                if f['claim'] not in removed:
                    rows.append(dict(r,provider=f['provider']))
    return rows
