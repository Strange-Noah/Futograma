"""Decide participation independently of the numerical clock and assignment."""
from collections import defaultdict
from squad_pipeline.minute_policy import PLAYED, NOT_PLAYED, select


def index(observations, aliases):
    """Preserve sheet coverage separately from positive and negative facts."""
    sheets = defaultdict(lambda: defaultdict(list))
    for row in observations:
        if not row.get('match') or not row.get('team') or not row.get('sha256'):
            continue
        mid = aliases.get(row['match'],row['match'])
        group = sheets[mid]
        if row['sha256'] not in group['sources']:
            group['sources'].append(row['sha256'])
        if not row.get('player') or row['outcome'] in ('OUTSIDE_SCOPE','OCCURRENCE_REVIEW'):
            continue
        group[str(row['player'])].append({k:row.get(k) for k in
            ('match','source','team','role','minutes','events','sha256','outcome','conditional')})
    return {mid:dict(group) for mid,group in sheets.items()}


def demand(group, pid):
    if not group:
        return 'POSSIBLE'
    claims = group.get(str(pid),[])
    if not claims:
        return 'NOT_SEEN'
    if all(x['role'] in ('DID_NOT_PLAY','LISTED') for x in claims) and any(
            x['role']=='DID_NOT_PLAY' for x in claims):
        return 'NOT_PLAYED'
    if any(x['role'] in PLAYED|{'PLAYED_ROLE_UNKNOWN'} for x in claims):
        return 'APPEARANCE_REVIEW'
    return 'LISTED'


def event_clock(rows,clocks):
    """An explicit change plus a matching stat supersede a missing Sky substitution only."""
    if len(rows)!=1 or clocks[0]['provider']!='SKY_DERIVED':return
    old=clocks[0]
    if (old['status'],old['minutes']) not in (('STARTER',90),('UNUSED_SUBSTITUTE',0)):return
    expected='STARTER' if old['minutes'] else 'SUBSTITUTE_USED'
    for c in clocks[1:]:
        e=c.get('events')
        if not (c['provider']=='FotMob' and c['status']==expected and isinstance(e,dict)
                and e.get('swap') and e.get('stat')==c['minutes'] and e.get('role')==expected):continue
        # Multiple copies of the same incomplete Sky lineup are one
        # derivation, not independent corroboration of a full match.
        others=[x for x in clocks[1:] if not (x['provider']=='Sky' and x['status']==old['status']
                and x['minutes']==old['minutes'] and x.get('events')==[])]
        if all(x['status'] in (expected,'PLAYED_ROLE_UNKNOWN') and
               (x['minutes'] is None or abs(x['minutes']-c['minutes'])<=5) for x in others):
            return c


def goal_clock(clocks):
    """Reject an impossible exit only when two independent sheets agree on a later goal."""
    if not all(c['status']=='STARTER' for c in clocks):return
    def times(c,kind):
        events=c.get('events')
        if not isinstance(events,list):return set()
        return {e['base'] for key,e in events if key==kind and isinstance(e,dict) and type(e.get('base')) is int}
    for bad in clocks:
        if bad['provider']!='DERIVED_CLOCK' or not bad.get('minutes') or times(bad,'sub-off')!={bad['minutes']}:continue
        for good in clocks:
            end=good['minutes']
            if (good['provider']!='Sky' or not end or good.get('token')==bad.get('token')
                    or times(good,'sub-off')!={end} or times(good,'red')):continue
            shared=times(bad,'goal') & times(good,'goal')
            if not any(bad['minutes']<minute<=end for minute in shared):continue
            if times(bad,'red') or any(n>end for n in times(good,'goal')|times(bad,'goal')):continue
            rest=[c for c in clocks if c!=bad]
            if select(rest)['accepted'] and all(c['minutes'] in (end,None) for c in rest):
                return good


def confirmed_frozen_exit(row, clocks, withdrawn):
    """An accepted starter and a direct exit outrank a derived estimate.

    Keep both clocks for replay. An amended official or direct report,
    contradictory role, later play, or withdrawn proof reopens the case.
    """
    _, domain, mid, end, role = row
    if (domain != 'N' or role != 'STARTER' or type(end) not in (int, float)
            or not 0 < end < 120 or clocks[0]['provider'] != 'RETAINED_ACCEPTED'):
        return None
    direct = []
    for clock in clocks:
        if clock['status'] != role or clock['match'] != mid:
            return None
        n = clock['minutes']
        if clock['provider'] != 'DERIVED_CLOCK' and n is not None and abs(n-end) > 5:
            return None
        events = clock.get('events')
        if not isinstance(events, list):
            if events:
                return None
            continue
        exits = []
        for kind, event in events:
            minute = event.get('base') if isinstance(event, dict) else None
            if kind in ('red', 'sub-on') or (kind == 'goal' and (minute is None or minute > end)):
                return None
            if kind == 'sub-off':
                exits.append(minute)
        if clock['provider'] in ('Sky', 'OFFICIAL_REPORTED'):
            if exits and exits != [end]:
                return None
            if (exits == [end] and n == end and clock.get('token')
                    and clock['token'] not in withdrawn):
                direct.append(clock)
    return min(direct, key=lambda c: (c['provider'], c['token'])) if direct else None


def reconcile(facts, aliases, pid, sheets, conflicts, precision, *, club_aliases=None, reviewed=None, withdrawn=(), frozen_rows=()):
    """Keep every clock witness. Never infer a zero from an incomplete report."""
    def physical(kind,mid):
        return (aliases if kind=='N' else club_aliases or {}).get(mid,mid)
    groups=defaultdict(list)
    for row in facts:
        day,domain,mid,minutes,role=row
        groups[domain,physical(domain,mid)].append(row)
    raw=defaultdict(list)
    for a,b in conflicts:
        raw[a[1],physical(a[1],a[2])].append(b)
    result=[]; decisions=[]
    for (domain,mid),rows in groups.items():
        if domain!='N' and len(rows)==1 and not raw[domain,mid]:
            result.extend(rows)
            continue
        proof=sheets.get(mid,{}).get(str(pid),[]) if domain=='N' else []
        clocks=[dict(status=r[4],minutes=r[3],provider=precision.get((r[2],pid,r[3]) if domain=='N' else ('C',r[2],pid,r[3]),'RETAINED_ACCEPTED'),
                     match=r[2],retained=True) for r in rows+raw[domain,mid]]
        for x in proof:
            if x['role'] not in PLAYED|NOT_PLAYED|{'PLAYED_ROLE_UNKNOWN','DID_NOT_PLAY'} or x['outcome'].startswith('REVIEW'):
                continue
            clocks.append(dict(status=x['role'],minutes=x['minutes'],provider={'FotMobHistory':'FotMob','11v11':'DERIVED_CLOCK'}.get(x['source'],x['source']),
                               token=x['sha256'],match=x['match'],events=x['events']))
        # A sheet without a disciplinary section supplies a cross-check,
        # never an independent numerical vote or a default full match.
        tentative={x['conditional'] for x in proof if x.get('conditional') and x['source']=='11v11'
                   and x['role']==rows[0][4] and x['outcome'] in ('EXISTING','ADD','FILL','PARTIAL','RECONCILED')}
        if len(tentative)==1 and len(rows)==1 and rows[0][3] is None and rows[0][4] in PLAYED:
            estimate=next(iter(tentative))
            independent=[c for c in clocks if not c.get('retained') and c['provider'] in ('Sky','FotMob')
                         and c['minutes'] and c['status'] in (rows[0][4],'PLAYED_ROLE_UNKNOWN')]
            if (independent and all(c['status'] in (rows[0][4],'PLAYED_ROLE_UNKNOWN') and
                    (c['minutes'] is None or (c['minutes']>0 and abs(c['minutes']-estimate)<=5)) for c in clocks)):
                choice=select([dict(c,status=rows[0][4]) for c in independent])
                if choice['accepted']:
                    decisions.append(dict(choice,match=mid,domain=domain,conditional=estimate,
                                          observations=clocks,reason='CORROBORATED_END'))
                    result.append([*rows[0][:3],choice['minutes'],rows[0][4]])
                    continue
        clock=event_clock(rows,clocks)
        reason='SKY_DERIVATION_REPLACED'
        if not clock and len(rows)==1:
            clock=goal_clock(clocks)
            reason='EXIT_BEFORE_CONFIRMED_GOAL'
        if clock:
            decisions.append(dict(match=mid,domain=domain,observations=clocks,accepted=True,reason=reason,
                                  selected_source=clock,minutes=clock['minutes']))
            result.append([*rows[0][:3],clock['minutes'],clock['status']])
            continue
        if clocks[0]['provider']=='SKY_DERIVED':clocks[0]['provider']='RETAINED_ACCEPTED'
        roles={r['status'] for r in clocks}
        if len(roles & PLAYED)==1 and 'PLAYED_ROLE_UNKNOWN' in roles:
            roles.discard('PLAYED_ROLE_UNKNOWN')
        if roles<=NOT_PLAYED|{'DID_NOT_PLAY'}:roles={'DID_NOT_PLAY'}
        if len({r['minutes'] for r in clocks if r['minutes'] is not None})<=1 and len(roles)<=1:
            result.extend(rows)
            continue
        # A profile proves playing time but cannot identify a starter. For the
        # shared numerical policy use only a role independently established by
        # the match. Return the source assertion verbatim in the audit trail.
        evidence=clocks
        if len(roles & PLAYED)==1:
            role,=roles & PLAYED
            evidence=[dict(r,status=role) if r['status']=='PLAYED_ROLE_UNKNOWN' else r for r in clocks]
        choice=select(evidence)
        choice['observations']=clocks
        if 'selected_source' in choice:
            choice['selected_source']=clocks[evidence.index(choice['selected_source'])]
        if (choice['reason']=='MATERIAL_MINUTE_SOURCE_CONFLICT' and len(rows)==1
                and rows[0] in frozen_rows and rows[0][2]==mid):
            witness=confirmed_frozen_exit(rows[0], clocks, withdrawn)
            if witness:
                choice.update(accepted=True, minutes=rows[0][3], reason='FROZEN_EXIT_CONFIRMED',
                              selected_source=witness)
        saved=(reviewed or {}).get(mid)
        if saved and domain=='N' and len(rows)==1 and not choice['accepted']:
            from squad_pipeline.international_store import digest
            src=saved['source']
            if (src['sha256'] not in withdrawn and rows[0]==[saved['day'],'N',mid,saved['minutes'],saved['role']]
                    and saved['signal']==digest(dict(match=mid,domain=domain,**choice))):
                choice.update(accepted=True,minutes=saved['minutes'],reason='CONFIRMED_SUBSTITUTION',
                              selected_source=dict(src,status=saved['role'],minutes=saved['minutes']))
        decisions.append(dict(match=mid,domain=domain,**choice))
        if roles & (PLAYED|{'PLAYED_ROLE_UNKNOWN'}) and roles & (NOT_PLAYED|{'DID_NOT_PLAY'}):
            decisions[-1].pop('selected_source',None)
            decisions[-1].update(minutes=None,accepted=False,reason='APPEARANCE_STATUS_CONTRADICTION')
            # Retain both assertions for review. Neither is a verified clock.
            continue
        for day,kind,key,minutes,role in rows:
            result.append([day,kind,key,choice['minutes'],role])
    return result,decisions
