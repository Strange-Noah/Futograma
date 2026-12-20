"""One bounded pool for reviewed leads and routine source work."""
from collections import Counter
import time


def score(priority, reuse, distance, waits, failures, age):
    return (priority + min(distance,12) - min(12,reuse*2)
            - 3*waits - min(24,int(age//3600)) + 5*failures)


def allowance(previous, remaining, leads):
    # Reserve routine work whenever both classes are runnable. Age changes
    # the allocation without increasing the shared transport ceiling.
    due=[t for t in previous if t['task_type'].endswith('_SOURCE') and
         t['status'] in ('READY','RETRY','DEFERRED') and t['retry_after']<=time.time()]
    if not due:return remaining
    debt=sum(t.get('windows',0) for t in due)//len(due)
    return min(max(0,remaining-2),max(1,remaining//2+min(3,leads)-min(4,debt)))


def scoped_proof(task,tasks):
    """Receipt for the requested side only. Do not certify other sides or the provider response."""
    if not task or task.get('task_type')!='ACQUIRE_SOURCE' or task.get('status')!='BLOCKED':return []
    detail=task.get('result',{}).get('details',{})
    if detail.get('parser')!='INCOMPLETE' or detail.get('outcome')!='FOUND' or not task.get('inputs'):return []
    req,hints=task['inputs']
    if req.get('provider')!='FotMob' or req.get('category')!='match' or req['url']!=task['entity']:return []
    requested=set()
    for h in hints:
        if not h.get('match') or h.get('url')!=req['url'] or str(h.get('provider_match_id'))!=str(req['expected_ids']['match']):return []
        units=h.get('units') or [h.get('unit')]
        if not all(units):return []
        requested.update((h['match'],u) for u in units)
    proofs={}
    for child in tasks:
        if child.get('task_type')!='PARSE_EVIDENCE':continue
        artifact=child.get('capture') or {}
        archived=artifact.get('request')
        if archived!=req and not (archived==dict(req,policy='ARCHIVE_ONLY') and req.get('policy')=='LIVE_ALLOWED'):continue
        checked=child.get('result',{}).get('details',{})
        if child['status']!='DONE' or checked.get('reason')!='ROSTER_IDENTITIES_MATCH':return []
        pair=checked['match'],child['unit']
        if (pair in proofs or checked['missing'] or checked['unexpected'] or not artifact.get('content_sha256')
            or artifact['content_sha256']!=checked['source']):return []
        proofs[pair]=child['task_id']
    return sorted(proofs.values()) if requested and set(proofs)==requested else []


def reconcile(cohort, tasks, past):
    live={x['task_id']:x for x in tasks}
    states={}
    receipts={}
    for row in cohort['tasks']:
        key=row['id']
        if key in states:raise ValueError('DUPLICATE_RESERVATION')
        t=live.get(key)
        if t and t['entity']!=row['url']:raise ValueError('RESERVATION_ID_CHANGED')
        if row.get('closed'):state='CLOSED'
        elif not t:state=past.get(key,'PENDING')
        elif t['status']=='DONE':state='SUPERSEDED' if t.get('transport')=='CACHE' else 'CLOSED'
        elif (verified:=scoped_proof(t,tasks)):
            state='SUPERSEDED'
            receipts[key]=verified
        elif t.get('deferred_reason')=='REQUEST_BUDGET':state='BUDGET'
        elif t['status']=='RETRY' and t.get('attempts'):state='WAIT_SOURCE'
        elif t['status'] in ('BLOCKED','EXHAUSTED','CONFLICT') and (
                t.get('transport')=='REQUESTED' or
                t.get('transport')=='CACHE' and t.get('attempts') and
                t.get('result',{}).get('details',{}).get('parser') in ('MALFORMED','IDENTITY_MISMATCH')):
            state='FAILED'
        elif t.get('deferred_reason') or t['status']=='BLOCKED':state='WAIT_SOURCE'
        else:state='PENDING'
        states[key]=state
    return dict(ref=cohort['ref'],states=states,counts=dict(Counter(states.values())),scoped_rosters=receipts)


def distribute(previous,limit,windows,profiles,reports):
    """Allocate cumulative ceilings. Leave room for robots before each new origin."""
    due=[t for t in previous if t['task_type'].endswith('_SOURCE') and
         t['status'] in ('READY','RETRY','DEFERRED') and t['retry_after']<=time.time()
         and t['attempts']<3]
    if limit<0:raise ValueError('INVALID_LIMIT')
    floor=min(limit,3 if due else 0)
    available=limit-floor
    official=min(available,2+min(windows,3)) if reports else 0
    people=min(available-official,3 if reports else 5) if profiles else 0
    # Split only the unclaimed part of the existing shared ceiling. A typical
    # redirected profile needs two hops in addition to the first robots lookup.
    if not due:
        if profiles:people=available-official
        elif reports:official=available
    return dict(profile=people,review=people+official,routine=limit-people-official,
                total=limit,waiting=len(due),windows=windows)


def detail_priority(base,kind,windows):
    # Cap the adjustment. Ordinary age and retry rules remain in force.
    return base-(min(18,2*windows) if kind=='ACQUIRE_SOURCE' else 0)


def profile_order(work, distances, scope=None):
    """Prioritize distinct dated management gaps before speculative surveys."""
    required={}
    for unit,record in (scope or {}).items():
        for row in record.get('missing',[]):
            if len(row)==2 and row[0]=='PLAYER_HISTORY_REQUIRED':
                required.setdefault(str(row[1]),set()).add(unit)
    def priority(pid):
        demand=work[pid]
        dates={(x['unit'],x['date']) for x in demand if x.get('player') is not None}
        units={x['unit'] for x in demand}
        hits=units & required.get(str(pid),set())
        relevant={u for u,_ in dates} or hits or units
        distance=min((distances.get(k,10000) for k in relevant),default=10000)
        return (-len(dates),not hits,distance,-len(hits),-len(units),pid)
    return sorted(work,key=priority)


def diagnostic_unit(plans, preferred, visits):
    """Hints rank only live plans within a round. Never select a formal audit here."""
    hints=preferred if isinstance(preferred,list) else []
    rank={}
    for unit in hints:
        if isinstance(unit,str) and unit in plans:
            rank.setdefault(unit,len(rank))
    return min(plans,key=lambda k:(visits.get(k,0),rank.get(k,len(rank)),
                                   sum(plans[k]['national']['missing'].values()),k))
