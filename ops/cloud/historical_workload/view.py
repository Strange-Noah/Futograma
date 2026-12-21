"""Day-based working views; the frozen projections never grant membership."""
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from squad_pipeline.managed_roster import POSITIVE, NEGATIVE
from squad_pipeline.international_store import digest
from ops.cloud.historical_batch import unit_window
from .facts import rows


def plus(day, n):
    return (date.fromisoformat(day)+timedelta(days=n)).isoformat()


def active(events, day):
    by_club = defaultdict(list)
    for c, start, end, status, ref in events:
        if start <= day and (not end or day < end or status in NEGATIVE or status == 'LOAN_IN'):
            by_club[c].append((start, status if not end or day < end else 'RETURN_UNVERIFIED', ref))
    result = {}
    for c, values in by_club.items():
        newest = max(v[0] for v in values)
        states = {v[1] for v in values if v[0] == newest}
        result[c] = next(iter(states)) if len(states) == 1 else 'CONFLICT'
    receiving = [c for c in result if result[c] == 'LOAN_IN']
    managed = receiving or [c for c in result if result[c] in POSITIVE]
    if len(managed) > 1:
        return {c:'CONFLICT' if c in managed else v for c,v in result.items()}
    if receiving:
        for c in result:
            if c != receiving[0] and result[c] in POSITIVE:
                result[c] = 'LOAN_OUT'
    return result


def eligibility(records, day):
    possible = [(r.get('verification_status') == 'VERIFIED', r.get('start_date') or r.get('verified_as_of'), r)
                for r in records if (r.get('start_date') or r.get('verified_as_of') or '9999') <= day
                and (not r.get('end_date') or r['end_date'] >= day)]
    return max(possible, key=lambda x:x[:2])[2] if possible else {}


def rolling(entries, on):
    return {str(n):sum(x[3] for x in entries if plus(on,-n) < x[0] <= on and x[3] is not None)
            for n in (7,14,28)}


def person(cid, pid, lo, hi, events, eligibility_rows, observed, facts, possible, links):
    boundaries = {lo,hi}
    for c,start,end,status,ref in events:
        boundaries.update(d for d in (start,end) if d and lo < d < hi)
    for r in eligibility_rows:
        for d in (r.get('start_date') or r.get('verified_as_of'), plus(r['end_date'],1) if r.get('end_date') else None):
            if d and lo < d < hi:
                boundaries.add(d)
    spans = []
    days = sorted(boundaries)
    for a,b in zip(days, days[1:]):
        status = active(events,a).get(cid, 'UNKNOWN')
        e = eligibility(eligibility_rows,a)
        typ = e.get('classification','UNVERIFIED')
        if e.get('verification_status') == 'VERIFIED':
            if typ in NEGATIVE:
                status = 'CONFLICT' if status in POSITIVE else typ
            elif status == 'UNKNOWN' and typ in ('ACADEMY_NOT_CALLED_UP','ACADEMY_CALLED_UP'):
                status = 'YOUTH'
        cohort = ('FIRST_TEAM' if status in POSITIVE else 'EXCLUDED' if status in NEGATIVE
                  else 'YOUTH' if status == 'YOUTH' else 'UNKNOWN')
        spans.append([a,b,cohort,status,typ,e.get('eligibility_id')])
    def membership(day):
        return next(s[2] for s in spans if s[0] <= day < s[1])
    kept, pending, other, unknown = [], [], [], []
    for item in facts:
        day, kind, mid, mins, role = item
        cohort = membership(day)
        if mins is None:
            unknown.append([kind,mid,role])
        if cohort == 'FIRST_TEAM':
            kept.append(item)
        elif cohort == 'UNKNOWN':
            pending.append(item)
        else:
            other.append(item)
    cohorts = {s[2] for s in spans}
    status = ('MANAGED' if 'FIRST_TEAM' in cohorts else 'EXCLUDED' if cohorts == {'EXCLUDED'}
              else 'YOUTH' if 'YOUTH' in cohorts else 'OBSERVED' if observed else 'PENDING')
    known = lambda records,kind:sum(r[3] for r in records if r[1] == kind and r[3] is not None)
    starts = sum(r[4] in ('STARTER','STARTING','START','STARTING_XI') for r in facts)
    recent = rolling(facts,plus(hi,-1))['28']
    priority = starts*90 + sum(r[3] or 0 for r in facts) + recent
    missing = [x for x in possible if membership(x[0]) not in ('YOUTH','EXCLUDED')]
    return dict(player=str(pid),status=status,periods=spans,observed=observed,management=events,
                knownClub=known(facts,'C'),knownNational=known(facts,'N'),Club=known(kept,'C'),
                National=known(kept,'N'),Total=known(kept,'C')+known(kept,'N'),complete_minutes=None,
                rolling=rolling(kept,plus(hi,-1)),included=kept,unattributed=pending,supplementary=other,
                missing_minutes=unknown,possible=missing,links=links,starts=starts,priority=priority)


def views(db, matrix, registrations, previous):
    names = {r[0]:r[1] for r in db.execute('SELECT player_id,display_name FROM players')}
    events, elig, leads = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows(db,'club_management_events'):
        start = r['effective_from'] or r['observed_on']
        end = r['end_exclusive']
        if r.get('date_precision') == 'OBSERVED_SNAPSHOT':
            start = r['observed_on']
            end = plus(start,1) if start else None
        if start and r['verification_status']=='VERIFIED' and r['status'] in POSITIVE|NEGATIVE:
            events[r['player_id']].append([r['club_id'],start,end,r['status'],r['event_id']])
        elif start:
            leads[r['club_id'],r['player_id']].append([start,end,'management',r['event_id']])
    for c,p,start,end,token,*kind in registrations:
        events[p].append([c,start,end,kind[0] if kind else 'FIRST_TEAM',token])
    for r in rows(db,'player_eligibility'):
        elig[r['club_id'],r['player_id']].append(r)
    for table in ('validation_roster_membership','player_affiliations','roster_verification_dossiers'):
        for r in rows(db,table):
            day = r.get('start_date') or r.get('effective_from') or r.get('observed_at') or r.get('verified_as_of') or r.get('observed_on') or r.get('first_seen')
            if day and r.get('player_id') is not None:
                leads[r.get('club_id'),r['player_id']].append([day[:10],r.get('end_exclusive') or r.get('end_date'),table,digest(r)])
    club, national, seen, teams, fixtures = (defaultdict(list) for _ in range(5))
    for r in db.execute('SELECT p.*,m.local_date AS day FROM player_match_minutes p JOIN matches m USING(match_id)'):
        x = dict(r)
        club[r['club_id'],r['player_id']].append([r['day'],'C',r['match_id'],r['minutes'],
                x.get('participation_status') or x.get('role') or x.get('status') or ('STARTER' if x.get('starter') else None)])
    for r in db.execute('SELECT o.*,m.local_date AS day FROM squad_observations o JOIN matches m USING(match_id)'):
        x = dict(r)
        seen[r['club_id'],x.get('player_id')].append([r['day'],r['match_id'],x.get('observation_id') or digest(x)])
    for r in db.execute('SELECT a.*,m.madrid_date AS day FROM international_appearances a JOIN international_matches m USING(match_id)'):
        national[r['player_id']].append([r['day'],'N',r['match_id'],r['minutes'],r['participation_status']])
        teams[r['player_id']].append([r['represented_team_key'],r['day'],None,r['match_id']])
    for r in rows(db,'national_affiliation_events'):
        if r.get('evidence_id'):
            teams[r['player_id']].append([r['team_key'],r['effective_from'] or r['observed_on'],r['end_exclusive'],r['evidence_id']])
    for mid,d,h,a in db.execute('SELECT match_id,madrid_date,home_team_key,away_team_key FROM international_matches'):
        for team in (h,a):
            fixtures[team].append([d,mid,team])
    result, totals, dirty = {}, {}, []
    for row in matrix['units']:
        w = unit_window(row)
        cid, lo, hi = int(w['club_id']),w['start'],w['end_exclusive']
        key = str(cid)+':'+row['unit']
        overlaps = lambda a,b: a and a < hi and (not b or b > lo)
        ids = {p for p,history in events.items() if any(c==cid and overlaps(a,b) for c,a,b,*_ in history)}
        for dataset in (club,seen):
            ids.update(p for (c,p),lst in dataset.items() if c==cid and p is not None and any(x[0] and lo<=x[0]<hi for x in lst))
        ids.update(p for (c,p),lst in elig.items() if c==cid and any(overlaps(e['start_date'] or e['verified_as_of'],
                    plus(e['end_date'],1) if e['end_date'] else None) for e in lst))
        ids.update(p for (c,p),lst in leads.items() if c==cid and any(overlaps(x[0],x[1] or plus(x[0],1)) for x in lst))
        group = []
        for p in sorted(ids):
            k = (cid,p)
            facts = sorted([x for x in club[k]+national[p] if x[0] and lo<=x[0]<hi],key=lambda x:(x[0],x[1],str(x[2])))
            known = {x[2] for x in facts if x[1]=='N'}
            refs = [x for x in teams[p] if overlaps(x[1],x[2])]
            possible = sorted([x for t in sorted({x[0] for x in refs}) for x in fixtures[t]
                               if x[0] and lo<=x[0]<hi and x[1] not in known])
            obs = [x for x in seen[k] if x[0] and lo<=x[0]<hi]
            if not obs:
                obs = [[x[0],x[2]] for x in facts if x[1]=='C']
            args = [cid,p,lo,hi,events[p],elig[k],obs,facts,possible,refs+leads[k]]
            dep = digest([2,names.get(p),args])
            old = previous.get(key,{}).get(str(p))
            if old and old['dependency']==dep:
                group.append(old)
            else:
                group.append(dict(person(*args),name=names.get(p),dependency=dep))
                dirty.append([key,str(p)])
        group.sort(key=lambda x:(-x['priority'],x['player']))
        result[key] = {x['player']:x for x in group}
        totals[key] = dict(ready=bool(row['source_ready']),accepted=bool(row['data_accepted']),
                roster=len(group),states=dict(Counter(x['status'] for x in group)),
                managed_unlisted=sum(x['status']=='MANAGED' and not x['observed'] for x in group),
                gaps=sum(len(x['missing_minutes']) for x in group),
                main_gaps=sum(len(x['missing_minutes'])+len(x['possible']) for x in group[:11]),
                possible=sum(len(x['possible']) for x in group),
                unattributed=sum(len(x['unattributed']) for x in group),
                **{v:sum(x[v] for x in group) for v in ('knownClub','knownNational','Club','National','Total')})
        if not group:
            totals[key]['reason']='NO_DATED_EVIDENCE'
    return result,totals,dirty
