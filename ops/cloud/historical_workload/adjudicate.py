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
            ('match','source','team','role','minutes','events','sha256','outcome')})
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
        if all(x['status'] in (expected,'PLAYED_ROLE_UNKNOWN') and
               (x['minutes'] is None or abs(x['minutes']-c['minutes'])<=5) for x in clocks[1:]):
            return c


def reconcile(facts, aliases, pid, sheets, conflicts, precision, *, club_aliases=None):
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
        clock=event_clock(rows,clocks)
        if clock:
            decisions.append(dict(match=mid,domain=domain,observations=clocks,accepted=True,reason='SKY_DERIVATION_REPLACED',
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
        decisions.append(dict(match=mid,domain=domain,**choice))
        if roles & (PLAYED|{'PLAYED_ROLE_UNKNOWN'}) and roles & (NOT_PLAYED|{'DID_NOT_PLAY'}):
            decisions[-1].pop('selected_source',None)
            decisions[-1].update(minutes=None,accepted=False,reason='APPEARANCE_STATUS_CONTRADICTION')
            # Retain both assertions for review. Neither is a verified clock.
            continue
        for day,kind,key,minutes,role in rows:
            result.append([day,kind,key,choice['minutes'],role])
    return result,decisions
