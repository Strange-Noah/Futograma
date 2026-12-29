"""Day-based working views; the frozen projections never grant membership."""
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from squad_pipeline.managed_roster import POSITIVE, NEGATIVE
from squad_pipeline.international_store import digest
from ops.cloud.historical_batch import unit_window
from .facts import rows


def plus(day, n):
    return (date.fromisoformat(day[:10])+timedelta(days=n)).isoformat()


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


def person(cid, pid, lo, hi, events, eligibility_rows, observed, facts, possible, links, reviewed=None):
    boundaries = {lo,hi}
    for c,start,end,status,ref in events:
        boundaries.update(d for d in (start,end) if d and lo < d < hi)
    for r in eligibility_rows:
        for d in (r.get('start_date') or r.get('verified_as_of'), plus(r['end_date'],1) if r.get('end_date') else None):
            if d and lo < d < hi:
                boundaries.add(d)
    # A decision has day scope. Never create a continuing departure or a youth contract.
    annotations={}
    for day,entry in (reviewed or {}).items():
        if not lo<=day<hi or sorted(entry['signals'])!=sorted(r for r in facts if r[0]==day):
            continue
        status=entry['review']['status']
        if status=='LOAN_OUT' and not any(c==entry['review']['borrower'] and c!=cid and a<=day and b and day<b and k=='LOAN_IN'
                and token==entry['review']['registration'] for c,a,b,k,token in events):
            continue
        if status=='BEFORE_JOIN' and (not day<entry['review']['joined'] or not any(
                c==cid and k=='FIRST_TEAM' and a>=entry['review']['joined'] for c,a,b,k,t in events)):
            continue
        if status=='OTHER_CLUB_ON_DAY':
            x=entry['review']
            if not any(c==x['other'] and c!=cid and k==x['kind'] and token==x['sha256']
                       and a<=day and (not b or day<b) for c,a,b,k,token in events):
                continue
            if active(events,day).get(x['other'])!=x['kind']:
                continue
        annotations[day]=status
        boundaries.update((day,plus(day,1)))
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
        if status=='FIRST_TEAM' and a in annotations and annotations[a]=='YOUTH':
            # A same-day reserve bulletin can supersede only its own overlapping
            # career projection, never a separate first-team registration.
            proof=reviewed[a]['review']
            current={(k,t) for c,start,end,k,t in events if c==cid and start<=a and (not end or a<end)}
            if (proof.get('bulletin') and proof.get('day')==a and typ=='UNVERIFIED'
                    and current=={('FIRST_TEAM',proof.get('profile'))}):
                status='YOUTH'
        if status=='UNKNOWN' and a in annotations:
            status=annotations[a]
        cohort = ('FIRST_TEAM' if status in POSITIVE else 'EXCLUDED' if status in NEGATIVE or status in ('BEFORE_JOIN','OTHER_CLUB_ON_DAY')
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
    ranked = kept+[r for r in pending if r[1]=='C']
    starts = sum(r[4] in ('STARTER','STARTING','START','STARTING_XI') for r in ranked)
    recent = rolling(ranked,plus(hi,-1))['28']
    priority = starts*90 + sum(r[3] or 0 for r in ranked) + recent
    missing = [x for x in possible if membership(x[0]) not in ('YOUTH','EXCLUDED')]
    return dict(player=str(pid),status=status,periods=spans,observed=observed,management=events,
                knownClub=known(facts,'C'),knownNational=known(facts,'N'),Club=known(kept,'C'),
                National=known(kept,'N'),Total=known(kept,'C')+known(kept,'N'),complete_minutes=None,
                rolling=rolling(kept,plus(hi,-1)),included=kept,unattributed=pending,supplementary=other,
                missing_minutes=unknown,possible=missing,links=links,starts=starts,priority=priority)


def frozen_input(obj):
    values = obj.get('facts',{})
    dates, facts = {}, defaultdict(list)
    for kind,domain,field in [('C','club','local_date'),('N','national','madrid_date')]:
        for m in values.get(domain+'_fixtures',[]):
            dates[kind,m['match_id']] = m[field]
        for r in values.get(domain+'_appearances',[]):
            mid = r['match_id']
            facts[r['player_id']].append([dates[kind,mid],kind,mid,r['minutes'],r['participation_status']])
    ids = set(obj.get('frozen_roster',{}).get('player_ids',[]))
    return ids,facts,{r['player_id']:r['display_name'] for r in values.get('players',[])}


def combine(original, live):
    merged = {(x[1],x[2]):x for x in original}
    conflicts, additions = [], []
    for x in live:
        k = (x[1],x[2])
        prior = merged.get(k)
        if prior is None:
            additions.append(x)
        elif prior != x:
            if prior[:3]!=x[:3] or prior[4]!=x[4] or None not in (prior[3],x[3]):
                conflicts.append([prior,x])
                continue
            if x[3] is None:
                continue
            additions.append(x)
        merged[k] = x
    return sorted(merged.values(),key=lambda x:(x[0],x[1],str(x[2]))),additions,conflicts


def occurrence_context(db,frozen):
    from squad_pipeline.canonical_fixture import instant
    info,roles = {},defaultdict(dict)
    def add(kind,r,labels):
        mid = r['match_id']
        native = ('home_id','away_id') if kind=='C' else ('home_team_key','away_team_key')
        sides = [str(r.get(k) or '') for k in native]
        if kind=='N':
            from .identity import team
            sides = [team(labels[x]) if labels.get(x) else x for x in sides]
        try:
            stamp = instant(r.get('kickoff' if kind=='C' else 'kickoff_utc'))
        except (ValueError,TypeError,AttributeError):
            stamp = None
        day=r.get('madrid_date')
        if kind=='N' and stamp:
            from .identity import madrid
            day=madrid(r['kickoff_utc'])
        score = str(r.get('score' if kind=='N' else 'result') or '').replace(' ','').replace(':','-')
        # An older date-only frozen listing must not erase a verified kickoff.
        if not stamp and info.get((kind,mid),{}).get('time'):
            return
        info[kind,mid] = dict(time=stamp,sides=sides,score=score,competition=r.get('competition_key' if kind=='N' else 'competition_id'),
                              day=day or r.get('local_date'),kickoff=r.get('kickoff_utc') or r.get('kickoff'),
                              names=[json.loads(r.get('metadata_json') or '{}').get(s+'_team') for s in ('home','away')],
                              duration=r.get('duration_minutes'))
        if kind=='N' and r.get('match_state') in ('FINISHED','COMPLETED'):
            info[kind,mid]['team_keys']=[r.get(k) for k in native]
    def observe(kind,r):
        roles[kind,r['match_id'],str(r.get('club_id',''))][str(r['player_id'])] = r.get('participation_status')
    labels = {r['team_key']:r['display_name'] for r in rows(db,'football_teams')}
    for kind,table in [('C','matches'),('N','international_matches')]:
        for r in rows(db,table):
            add(kind,r,labels)
    for r in db.execute('SELECT club_id,match_id,player_id,participation_status FROM player_match_minutes'):
        observe('C',dict(r))
    for obj in frozen.values():
        facts = obj['facts']
        original = {r['team_key']:r['display_name'] for r in facts.get('national_teams',[])}
        for kind,domain in [('C','club'),('N','national')]:
            for r in facts.get(domain+'_fixtures',[]):
                add(kind,r,original)
        for r in facts.get('club_appearances',[]):
            if 'club_id' in r:
                observe('C',r)
    from .physical import attach
    attach(db,info)
    return info,roles


def physical_keys(context):
    from .physical import groups
    return groups(context,'N')


def club_keys(context,squads):
    from .physical import groups
    return groups(context,'C',squads)


def separate_overlaps(facts,frozen,info,roles,club=None,*,club_aliases=None):
    """Do not count simultaneous appearances twice. Preserve both claims for audit."""
    groups = defaultdict(list)
    links={'C':club_aliases or {},'N':physical_keys({(x[1],x[2]):info[x[1],x[2]] for x in facts
           if x[1]=='N' and (x[1],x[2]) in info and info[x[1],x[2]].get('sides')})}
    # Align unambiguous mirror pairs before grouping by kickoff. Never
    # chain the time tolerance through a third fixture.
    from .physical import friendly_orientation
    mirrored=defaultdict(list)
    for x in facts:
        meta=info.get((x[1],x[2]),{})
        if x[1]=='N' and meta.get('team_keys') and all(meta['team_keys']):
            mirrored[tuple(sorted(meta['team_keys']))].append((x[2],meta))
    stamps={}
    for matches in mirrored.values():
        for mid,a in matches:
            near=[(key,b) for key,b in matches if friendly_orientation(a,b)]
            if len(near)!=2:continue
            for key,b in near:
                if a['team_keys'][::-1]!=b['team_keys']:continue
                if sum(bool(friendly_orientation(b,c)) for _,c in matches)!=2:continue
                stamps[mid]=info['N',min(mid,key)].get('time') or info['N',min(mid,key)]['kickoff']
    for x in facts:
        rep=links[x[1]].get(x[2],x[2])
        stamp=info.get((x[1],rep),{}).get('time') or info.get((x[1],x[2]),{}).get('time')
        groups[stamps.get(x[2],stamp) or x[0],x[1]].append(x)
    keep,review = [],[]
    for (_,kind),items in groups.items():
        if len(items)==1:
            keep.extend(items)
            continue
        # Scope the reversed order to this player. Do not redirect global
        # provider IDs or transfer the original evidence between matches.
        if kind=='N' and len(items)==2:
            from squad_pipeline.minute_policy import select,PLAYED
            x,y=items
            a,b=[info.get((kind,r[2]),{}) for r in items]
            if (x[2] in stamps and y[2] in stamps and x[4]==y[4] and x[4] in PLAYED and all(r[3] is None or 0<r[3]<=90 for r in items) and a.get('team_keys') and all(a['team_keys'])
                    and a['team_keys'][::-1]==b.get('team_keys')
                    and friendly_orientation(a,b)=='REVERSED'):
                decision=select([dict(status=r[4],minutes=r[3],match=r[2],
                    provider='RETAINED_ACCEPTED' if (kind,r[2]) in frozen else 'DERIVED_CLOCK') for r in items])
                if decision['reason'] in ('MATERIAL_MINUTE_SOURCE_CONFLICT','NO_VALID_NUMERICAL_MINUTES'):
                    # The two appearances agree. Retain that fact while
                    # reopening the disputed clock, including both witnesses.
                    preferred=min(items,key=lambda r:((kind,r[2]) not in frozen,r[2]))
                    pending=[*preferred[:3],None,preferred[4]]
                    keep.append(pending)
                    for r in items:
                        review.append(dict(retained=pending,other=r,reason='MINUTES_CONFLICT',
                                           first=info[kind,r[2]],second=None,common_roles=1,clock=decision))
                    continue
                if decision['accepted']:
                    saved,other=sorted(items,key=lambda r:r[2]!=decision['selected_source']['match'])
                    keep.append(saved)
                    review.append(dict(retained=saved,other=other,reason='REVERSED_ORDER',
                                       first=info[kind,saved[2]],second=info[kind,other[2]],
                                       common_roles=1,clock=decision))
                    continue
        choices = []
        clocks={x[3] for x in items if x[3] is not None}
        disputed=len(clocks)>1 and len({info.get((kind,x[2]),{}).get('time') for x in items})==1
        if disputed and all(info.get((kind,x[2]),{}).get('time') for x in items):
            for x in items:
                review.append(dict(retained=None,other=x,reason='MINUTES_CONFLICT',first=info[kind,x[2]],second=None,common_roles=0))
            continue
        for x in sorted(items,key=lambda x:x[3] is None):
            b = info.get((kind,x[2]),{})
            for y in choices:
                a = info.get((kind,y[2]),{})
                same = bool(a.get('time') and a['time']==b.get('time'))
                sides = bool(a.get('sides') and all(a['sides']) and a['sides']==b.get('sides'))
                score = bool(a.get('score') and a['score']==b.get('score'))
                first = roles.get((kind,y[2],str(club)),{})
                second = roles.get((kind,x[2],str(club)),{})
                overlap = sum(1 for p in first.keys() & second.keys() if first[p] and first[p]==second[p])
                if not same and links[kind].get(x[2],x[2])!=links[kind].get(y[2],y[2]) and not (kind=='C' and overlap>=9):
                    continue
                exact = same and sides and score or links[kind].get(x[2],x[2])==links[kind].get(y[2],y[2])
                if kind=='C' and club_aliases is not None:
                    exact=club_aliases.get(x[2],x[2])==club_aliases.get(y[2],y[2])
                if exact and kind=='N':
                    # A time collision may prevent double counting without
                    # establishing equivalence of the two source fixtures.
                    aliases=physical_keys({('N',y[2]):a,('N',x[2]):b})
                    exact=aliases.get(y[2],y[2])==aliases.get(x[2],x[2])
                reason = ('PHYSICAL_ALIAS' if exact else 'SIMULTANEOUS_REVIEW' if same else 'SQUAD_OVERLAP_REVIEW')
                # For a confirmed alias keep the independent lineup role when
                # the clock is tied. Do not promote a mere time collision.
                if (exact and x[3]==y[3] and y[4]=='PLAYED_ROLE_UNKNOWN'
                        and x[4] in ('STARTER','SUBSTITUTE_USED')):
                    choices[choices.index(y)]=x
                    review.append(dict(retained=x,other=y,reason=reason,first=b,second=a,common_roles=overlap))
                else:
                    review.append(dict(retained=y,other=x,reason=reason,first=a,second=b,common_roles=overlap))
                break
            else:
                choices.append(x)
        keep.extend(x for x in items if x in choices)
    return keep,review


def merge_management(current,retained):
    # The full database can contain verified events absent from a reduced archive.
    # Only a different version of the same event is a binding conflict.
    originals={r[4]:r for r in current}
    for row in retained:
        if row[4] in originals and originals[row[4]]!=row:
            raise ValueError('CURRENT_MANAGEMENT_CHANGED')
        if row not in current:
            current.append(row)


def views(db, matrix, registrations, previous, frozen=None, careers=None, *, retained_management=None):
    context,squads = occurrence_context(db,frozen or {})
    names = {r[0]:r[1] for r in db.execute('SELECT player_id,display_name FROM players')}
    events, elig, leads = defaultdict(list), defaultdict(list), defaultdict(list)
    frozen = frozen or {}
    evidence = list(rows(db,'club_management_events'))
    for obj in frozen.values():
        evidence.extend(obj['events'])
    for r in evidence:
        start = r['effective_from'] or r['observed_on']
        end = r['end_exclusive']
        if r.get('date_precision') == 'OBSERVED_SNAPSHOT':
            start = r['observed_on']
            end = plus(start,1) if start else None
        if start and r['verification_status']=='VERIFIED' and r['status'] in POSITIVE|NEGATIVE:
            item = [r['club_id'],start,end,r['status'],r['event_id']]
            if item not in events[r['player_id']]:
                events[r['player_id']].append(item)
        elif start:
            leads[r['club_id'],r['player_id']].append([start,end,'management',r['event_id']])
    if retained_management is not None:
        for pid,rows_ in retained_management.items():
            merge_management(events[int(pid)],rows_)
    for c,p,start,end,token,*kind in registrations:
        row=[c,start,end,kind[0] if kind else 'FIRST_TEAM',token]
        if row not in events[int(p)]:events[int(p)].append(row)
    for r in rows(db,'player_eligibility'):
        elig[r['club_id'],r['player_id']].append(r)
    evidence_rows = [r for items in elig.values() for r in items]
    for obj in frozen.values():
        evidence_rows.extend(obj['facts'].get('eligibility',[]))
        for r in obj['facts'].get('management',[]):
            start = r.get('effective_from') or r.get('first_seen')
            if start:
                leads[r['club_id'],r['player_id']].append([start[:10],r.get('effective_to'),'frozen_membership',digest(r)])
    for r in evidence_rows:
        status = r['classification']
        if not (r.get('verification_status')=='VERIFIED' and status in POSITIVE|NEGATIVE and
                r.get('source_json') and json.loads(r['source_json'])):
            continue
        start = r.get('start_date') or r.get('verified_as_of')
        if start:
            end = r.get('end_date') if r.get('start_date') else plus(start,1)
            item = [r['club_id'],start,end,status,r['eligibility_id']]
            if item not in events[r['player_id']]:
                events[r['player_id']].append(item)
    for table in ('validation_roster_membership','player_affiliations','roster_verification_dossiers'):
        for r in rows(db,table):
            day = r.get('start_date') or r.get('effective_from') or r.get('observed_at') or r.get('verified_as_of') or r.get('observed_on') or r.get('first_seen')
            if day and r.get('player_id') is not None:
                leads[r.get('club_id'),r['player_id']].append([day[:10],r.get('end_exclusive') or r.get('end_date'),table,digest(r)])
    club, national, seen, teams, fixtures = (defaultdict(list) for _ in range(5))
    representatives={'C':club_keys(context,squads),'N':physical_keys(context)}
    def dated(x):
        mid=representatives[x[1]].get(x[2],x[2])
        return [context.get((x[1],mid),{}).get('day') or x[0],*x[1:]]
    precision={}
    snapshot_rows=defaultdict(list)
    for unit,obj in frozen.items():
        for p,rows_ in frozen_input(obj)[1].items():
            for x in rows_:
                if x[1]=='N':snapshot_rows[int(unit.split(':')[0]),p].append(dated(x))
    for r in db.execute('SELECT p.*,m.local_date AS day FROM player_match_minutes p JOIN matches m USING(match_id)'):
        x = dict(r)
        if x.get('reported_minutes') is not None or x.get('derived_minutes') is not None:
            precision['C',r['match_id'],r['player_id'],r['minutes']]=(
                'RETAINED_ACCEPTED' if x.get('reported_minutes') is not None else 'DERIVED_CLOCK')
        club[r['club_id'],r['player_id']].append([r['day'],'C',r['match_id'],r['minutes'],
                x.get('participation_status') or x.get('role') or x.get('status') or ('STARTER' if x.get('starter') else None)])
    for r in db.execute('SELECT o.*,m.local_date AS day FROM squad_observations o JOIN matches m USING(match_id)'):
        x = dict(r)
        seen[r['club_id'],x.get('player_id')].append([r['day'],r['match_id'],x.get('observation_id') or digest(x)])
    from .engine import resume
    from .identity import invalidated
    from .adjudicate import demand,reconcile
    aliases=representatives['N']
    has_state=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_workload_state'").fetchone()
    decisions_book=resume(db,'event-reviews') if has_state else {}
    reviewed=decisions_book.get('clocks',{})
    sheets=resume(db,'sheet-index') if has_state else {}
    withdrawn=set(resume(db,'withdrawn-proofs')) if has_state else set()
    for r in db.execute('SELECT a.*,m.madrid_date AS day FROM international_appearances a JOIN international_matches m USING(match_id)'):
        if withdrawn and 'metadata_json' in r.keys():
            meta=json.loads(r['metadata_json'] or '{}')
            if isinstance(meta,dict) and isinstance(meta.get('source'),dict) and (
                    meta.get('policy')=='workload-v1' or 'previous' in meta):
                proof=meta['source']
                if (proof.get('sha256') in withdrawn or (proof['career'].get('source') if isinstance(proof.get('career'),dict) else None) in withdrawn
                        or invalidated(proof.get('identity_proof'),withdrawn)):
                    independent=sheets.get(aliases.get(r['match_id'],r['match_id']),{}).get(str(r['player_id']),[])
                    if not any(x['sha256'] not in withdrawn and x['team']==r['represented_team_key']
                        and x['role']==r['participation_status'] and x['minutes']==r['minutes']
                        and x['outcome'] in ('EXISTING','FILL','ADD','RECONCILED') for x in independent):
                        if not meta.get('previous'):continue
                        r=dict(r,**meta['previous'])
        day=context['N',r['match_id']]['day'] or r['day']
        if 'minutes_precision' in r.keys() and r['minutes_precision'] in ('DERIVED_CLOCK','SOURCE_REPORTED_INTEGER','OFFICIAL_REPORTED'):
            precision[r['match_id'],r['player_id'],r['minutes']]={'SOURCE_REPORTED_INTEGER':'FotMob'}.get(r['minutes_precision'],r['minutes_precision'])
        if ({'derived_minutes','reported_minutes','metadata_json'}<=set(r.keys()) and r['derived_minutes']==r['minutes'] and r['reported_minutes'] is None
                and r['minutes'] in (0,90) and json.loads(r['metadata_json'] or '{}').get('source_provider')=='Sky'
                and context['N',r['match_id']].get('duration')==90):
            precision[r['match_id'],r['player_id'],r['minutes']]='SKY_DERIVED'
        national[r['player_id']].append([day,'N',r['match_id'],r['minutes'],r['participation_status']])
        teams[r['player_id']].append([r['represented_team_key'],day,plus(day,1),r['match_id']])
    for r in rows(db,'national_affiliation_events'):
        start = r['effective_from'] or r['observed_on']
        if start and r.get('evidence_id'):
            try:
                start = date.fromisoformat(start[:10]).isoformat()
            except ValueError:
                continue
            end = r['end_exclusive'] if r['effective_from'] and str(r.get('verification_status')).startswith('VERIFIED') else None
            teams[r['player_id']].append([r['team_key'],start,end[:10] if end else plus(start,1),r['evidence_id']])
    if careers:
        from .identity import team as canon
        labels = defaultdict(list)
        for team,label in db.execute("SELECT team_key,display_name FROM football_teams WHERE level='SENIOR'"):
            labels[canon(label)].append(team)
        for p,items in careers.items():
            for x in items:
                options = labels[canon(x['team'])]
                if len(options)==1:
                    teams[int(p)].append([options[0],x['lo'],plus(x['hi'],1),x['source']])
    for mid,d,h,a in db.execute('SELECT match_id,madrid_date,home_team_key,away_team_key FROM international_matches'):
        for team in (h,a):
            fixtures[team].append([context['N',mid]['day'] or d,mid,team])
    club_aliases=representatives['C']
    for t,items in fixtures.items():
        grouped={}
        for day,mid,team in items:
            grouped.setdefault(aliases.get(mid,mid),[day,mid,team])
        fixtures[t]=list(grouped.values())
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
        obj = frozen.get(key,{})
        roster,original,labels = frozen_input(obj)
        ids.update(roster | original.keys())
        ids.update(p for (owner,p),group in snapshot_rows.items() if owner==cid and any(lo<=x[0]<hi for x in group))
        extras = defaultdict(list)
        for e in obj.get('facts',{}).get('eligibility',[]):
            extras[e['player_id']].append(e)
        group = []
        for p in sorted(ids):
            k = (cid,p)
            signed=[dated(x) for x in original[p] if x[1]=='C']+[x for x in snapshot_rows[k] if lo<=x[0]<hi]
            facts,added,conflicts = combine(signed,[x for x in map(dated,club[k]+national[p]) if x[0] and lo<=x[0]<hi])
            facts,decisions=reconcile(facts,aliases,p,sheets,conflicts,precision,club_aliases=club_aliases,
                reviewed=reviewed.get(key,{}).get(str(p),{}),withdrawn=withdrawn,frozen_rows=signed)
            known = {aliases.get(x[2],x[2]) for x in facts if x[1]=='N'}
            refs = [x for x in teams[p] if overlaps(x[1],x[2])]
            possible = sorted([x for t in sorted({x[0] for x in refs}) for x in fixtures[t]
                               if x[0] and lo<=x[0]<hi and aliases.get(x[1],x[1]) not in known
                               and any(team==t and a<=x[0] and (not b or x[0]<b) for team,a,b,_ in refs)])
            # Nearby fixtures are exploratory leads, never obligations.
            explore = sorted({tuple(x) for t,a,b,_ in refs for x in fixtures[t]
                              if x[0] and lo<=x[0]<hi and aliases.get(x[1],x[1]) not in known and x not in possible
                              and lo[:4]<=a[:4]<=hi[:4] and plus(a,-12)<=x[0]<=plus(a,12)})
            explore = [list(x) for x in explore]
            stages={m:demand(sheets.get(aliases.get(m,m)),p) for _,m,_ in possible+explore}
            for _,kind,m,value,role in facts:
                stages[m]=('NOT_PLAYED' if role in ('UNUSED_SUBSTITUTE','NOT_IN_MATCHDAY_SQUAD','ABSENT_COMPLETE_SQUAD')
                           else 'MINUTES' if value is None else 'PLAYED')
            obs = [x for x in seen[k] if x[0] and lo<=x[0]<hi]
            if not obs:
                obs = [[x[0],x[2]] for x in facts if x[1]=='C']
            unique,overlaps_review = separate_overlaps(facts,{(r[1],r[2]) for r in original[p]},context,squads,cid,club_aliases=club_aliases)
            for review in overlaps_review:
                if review['reason']=='MINUTES_CONFLICT':
                    target=review['retained'] or review['other']
                    stages[target[2]]='MINUTES'
            args = [cid,p,lo,hi,events[p],elig[k]+extras[p],obs,unique,possible,refs+leads[k]]
            reviewed_days={d:v for d,v in decisions_book.get('scope',{}).get(key,{}).get(str(p),{}).items()
                           if v['token'] not in withdrawn and digest(v['review'])==v['token']}
            from ..historical_membership import confirm_outside
            from ..historical_club_bulletin import reserve_day
            for day in {f[0] for f in unique if f[1]=='N'}:
                # A new observation invalidates the old signal set. Re-evaluate a
                # separately proven assignment instead of reusing a stale review.
                current=[r for r in unique if r[0]==day]
                if day in reviewed_days and sorted(reviewed_days[day]['signals'])==sorted(current):
                    continue
                if any(r[1]!='N' for r in current):
                    continue
                proof=confirm_outside(db,cid,p,day,withdrawn) if has_state else None
                if proof:
                    reviewed_days[day]=dict(review=dict(proof,status='OTHER_CLUB_ON_DAY'),
                                              signals=[r for r in unique if r[0]==day])
                elif has_state and len(current)==1:
                    reserve=reserve_day(db,cid,int(p),day,withdrawn)
                    if reserve and reserve['match']==current[0][2] and reserve['minutes']==current[0][3]:
                        reviewed_days[day]=dict(review=dict(reserve,status='YOUTH'),signals=current)
            if reviewed_days:
                args.append(reviewed_days)
            name = names.get(p) or labels.get(p)
            dep = digest(['dated-v5',stages,decisions,overlaps_review,obj.get('facts_sha256'),obj.get('frozen_roster',{}).get('freeze_sha256'),
                          name,args,conflicts,added,explore])
            old = previous.get(key,{}).get(str(p))
            if old and old['dependency']==dep:
                group.append(old)
            else:
                item = dict(person(*args),stages=stages,clock_review=decisions,name=name,dependency=dep,frozen=p in roster,baseline=original[p],
                            dynamic=added,conflicts=conflicts,explore=explore,overlaps=overlaps_review)
                # Keep raw known totals comparable with the candidate matrix.
                for key_name,kind in [('knownClub','C'),('knownNational','N')]:
                    item[key_name] += sum(r['other'][3] or 0 for r in overlaps_review if r['other'][1]==kind)
                group.append(item)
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
        totals[key].update(frozen=sum(x['frozen'] for x in group),dynamic_members=len(ids-roster),
                           overlaps=sum(len(x['overlaps']) for x in group),
                           conflicts=sum(len(x['conflicts']) for x in group))
        if not group:
            totals[key]['reason']='MISSING_SNAPSHOT' if row['data_accepted'] else 'NO_DATED_EVIDENCE'
    return result,totals,dirty


def trace_scope(records,dated):
    """Evidence for non-projection is independent of a formal exclusion decision."""
    spells = defaultdict(list)
    for c,p,a,b,token,kind in dated['spells']:
        spells[str(p)].append([c,a,b,kind,token])
    for r in records:
        if r['reason'] not in ('MISSING_ROSTER','NO_DATED_LINK','MANAGEMENT_PENDING'):
            continue
        p,day = r['player_id'],r['day']
        target = spells[p]
        active = [x for x in target if day and x[1]<=day<x[2]]
        other = [x for x in dated.get('external',{}).get(p,[]) if day and x[1]<=day<x[2]]
        state = ('DATE_UNKNOWN' if not day else 'CONFLICTING_SPELLS' if (active and other) or len({x[0] for x in active})>1 else
                 'TARGET_PERIOD_NOT_PROJECTED' if active else
                 'EXTERNAL_SENIOR_EVIDENCE' if len({x[0] for x in other})==1 else
                 'CONFLICTING_SPELLS' if other else 'OTHER_PERIOD_ONLY' if target else
                 'NO_VERIFIED_PROFILE' if p not in dated['covered'] else 'NO_DATED_SPELL')
        if other and any(x[3] in ('FIRST_TEAM','LOAN_IN','CONFLICT') for x in r.get('candidates',[])):
            state='CONFLICTING_SPELLS'
        edge=any(day in (x[1],x[2]) for x in target+dated.get('external',{}).get(p,[]))
        external=(state=='EXTERNAL_SENIOR_EVIDENCE' and not edge and
                  all(x[3] in ('FIRST_TEAM','LOAN_IN') and x[4] for x in other))
        r['scope_check']=dict(state=state,targets=target,external=other,boundary=edge,
            loan_review=any(x[3]=='LOAN_IN' for x in other),
            route='LOW_FREQUENCY' if external else 'REVIEW' if not active or other or edge else 'TARGET',
            dependency=digest([p,day,r.get('evidence'),state,active,other,edge]))


def destinations(db, view, domains, previous, *, retained=False, dated=None):
    reverse, indexed, ledger = defaultdict(list), defaultdict(list), {}
    def index(groups):
        result = {}
        for unit,people in groups.items():
            for p,x in people.items():
                for d,kind,mid,v,role in x['included']:
                    k = (kind,mid,p)
                    if k in result:
                        raise ValueError('DOUBLE_WORKLOAD')
                    result[k] = [unit,v]
        return result
    before,after = index(previous),index(view)
    for unit,people in view.items():
        for p,x in people.items():
            reverse[p].extend([a,b,unit,status] for a,b,status,*_ in x['periods'])
            for r in x.get('overlaps',[]):
                d,kind,mid,v,role = r['other']
                indexed[kind,mid,p].append(['overlap',unit])
            for field in ('included','unattributed','supplementary'):
                for d,kind,mid,v,role in x[field]:
                    indexed[kind,mid,p].append([field,unit])
    dates = {}
    for kind,table,field in [('C','matches','local_date'),('N','international_matches','madrid_date')]:
        columns={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
        clock='kickoff_utc' if kind=='N' and 'kickoff_utc' in columns else 'NULL'
        from .identity import madrid
        for mid,d,stamp in db.execute('SELECT match_id,'+field+','+clock+' FROM '+table):
            dates[kind,mid] = madrid(stamp) if stamp else d
    fresh = set()
    records = []
    for domain,part in domains.items():
        kind = 'C' if domain=='club' else 'N'
        for op,mid,p,team,role,mins in part['facts']:
            p = str(p)
            k = kind,mid,p
            fresh.add(k)
            day = dates.get((kind,mid))
            options = sorted([e for e in reverse[p] if day and e[0]<=day<e[1]
                              and (kind=='N' or e[2].split(':')[0]==str(team))])
            paths = indexed[k]
            if k in after:
                reason = 'INCLUDED'
            elif any(t=='overlap' for t,u in paths):
                reason = 'OVERLAP_REVIEW'
            elif any(t=='unattributed' for t,u in paths):
                reason = 'MANAGEMENT_PENDING'
            elif paths:
                reason = 'VERIFIED_OUTSIDE' if options and all(x[3]=='EXCLUDED' for x in options) else 'SUPPLEMENTARY'
            else:
                reason = 'MISSING_ROSTER' if not reverse[p] else 'NO_DATED_LINK'
            table = 'player_match_minutes' if kind=='C' else 'international_appearances'
            evidence = db.execute('SELECT * FROM '+table+' WHERE match_id=? AND player_id=?',(mid,p)).fetchone()
            original_minutes = mins
            if retained and evidence and mins is None and op=='ADD':
                mins = evidence['minutes']
            if not evidence or evidence['minutes']!=mins or evidence['participation_status']!=role or (
                    str(evidence['club_id' if kind=='C' else 'represented_team_key'])!=str(team)):
                raise ValueError('CHANGE_KEY_NOT_RESTORED')
            records.append(dict(domain=domain,match_id=mid,player_id=p,day=day,minutes=mins,original_minutes=original_minutes,team=team,role=role,
                                candidates=options,destination=after.get(k),reason=reason,evidence=digest(dict(evidence)),
                                follow=[] if reason in ('INCLUDED','SUPPLEMENTARY','VERIFIED_OUTSIDE','OVERLAP_REVIEW') else ['management',p]))
    changes = []
    for k in sorted(before.keys()|after.keys(),key=str):
        a,b = before.get(k),after.get(k)
        if a!=b:
            changes.append([*k,a,b,'NEW' if k in fresh and not a else 'WITHDRAWN' if not b else 'REALLOCATED',
                            ((b and b[1]) or 0)-((a and a[1]) or 0)])
    if dated is not None:
        trace_scope(records,dated)
    return dict(records=records,changes=changes,net=sum(x[-1] for x in changes),
                breakdown=dict(Counter(x['reason'] for x in records)))
