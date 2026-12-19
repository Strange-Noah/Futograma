"""Durable bounded tasks, separated from the immutable release parent."""
from dataclasses import dataclass, field, asdict
import time
from squad_pipeline.international_store import digest

TYPES=['DISCOVER_GAPS','DISCOVER_SOURCE','ACQUIRE_SOURCE','PARSE_EVIDENCE','VERIFY_IDENTITY',
       'RESTORE_MINUTES','RESOLVE_MEMBERSHIP','VERIFY_FIXTURE_SCOPE','VERIFY_NATIONAL_SCOPE',
       'BUILD_ACCEPTANCE_PLAN','RUN_AUDIT','RUN_ACCEPTANCE','STATIC_DELIVERY','VERIFY_DELIVERY']
CLOSED={'DONE','EXHAUSTED','BLOCKED','CONFLICT','RETIRED'}


@dataclass
class Result:
    status:str='DONE'
    facts:int=0
    evidence:int=0
    closed:int=0
    promoted:int=0
    delivered:int=0
    details:dict=field(default_factory=dict)


def task(kind,entity,dependencies,unit=None,priority=None,refs=()):
    if kind not in TYPES:raise ValueError('UNKNOWN_TASK')
    return dict(task_id=digest([kind,entity,unit]),task_type=kind,entity=entity,unit=unit,
                dependency_fingerprint=digest(dependencies),status='READY',attempts=0,retry_after=0,
                priority=priority if priority is not None else TYPES.index(kind),evidence_refs=list(refs))


def audit_sources(followups,plans,previous=()):
    """One exact Sky capture per URL. Keep claim links separate from transport."""
    import re
    from datetime import date
    from squad_pipeline.source_interface import SourceRequest
    groups={}
    def add(url,link):
        if not isinstance(url,str) or not re.fullmatch(
                r'https://www\.skysports\.com/football/[a-z0-9-]+/teams/[0-9]+',url):
            raise ValueError('INVALID_AUDIT_SOURCE')
        if not link['claims'] or not link['fixtures'] or not date.fromisoformat(link['date']):
            raise ValueError('UNBOUND_AUDIT_SOURCE')
        groups.setdefault(url,{})[digest(link)]=link
    for old in previous:
        if not old.get('audit_links'):continue
        links=old['audit_links']
        if (old['task_type']!='ACQUIRE_SOURCE' or old['dependency_fingerprint']!=digest(links)
                or old['task_id']!=task('ACQUIRE_SOURCE',old['entity'],links)['task_id']):
            raise ValueError('AUDIT_TASK_CHANGED')
        for link in links:
            key=link['unit']
            if key not in followups and key in plans and plans[key]['dependency']==link['dependency']:
                add(old['entity'],link)
    for key,requests in followups.items():
        for item in requests:
            add(item['url'],dict(unit=key,dependency=plans[key]['dependency'],date=item['date'],
                worker=item['worker'],claims=sorted(set(item['claims'])),
                fixtures=sorted([list(pair) for pair in item['fixtures']])))
    output=[]
    for url,group in sorted(groups.items()):
        links=[group[k] for k in sorted(group)]
        if len({link['date'] for link in links})!=1:
            raise ValueError('AUDIT_SOURCE_DATE_CONFLICT')
        job=task('ACQUIRE_SOURCE',url,links,priority=0,refs=[url])
        job.update(audit_links=links,reuse=len(links),distance=0)
        request=SourceRequest('Sky','match',url,'Retained audit fixture',
                              expected_ids={'match':url.rsplit('/',1)[1]},policy='LIVE_ALLOWED')
        output.append((job,request))
    return output


def eligible(t,now):
    return t['status'] in ('READY','RETRY','RUNNING') and t['attempts']<3 and t['retry_after']<=now


def transport_count(records):
    """A robots lookup or a locally blocked request is not a target attempt."""
    return sum(bool(r.get('url')) and r.get('purpose')!='robots' for r in records)


def rank(items,now):
    groups={}
    for t in sorted((v for v in items if eligible(v,now)),
                    key=lambda t:(t['attempts']>0,t['priority'],t.get('last',0),t['task_id'])):
        groups.setdefault(t['unit'],[]).append(t)
    return sorted([ (n,t['priority'],t.get('last',0),t['task_id'],t) for g in groups.values()
                    for n,t in enumerate(g)],key=lambda row:row[:-1])


class Queue:
    def __init__(self,prior=None,limit=240,seconds=1000):
        self.tasks={r['task_id']:dict(r)for r in (prior or {}).get('tasks',[])}
        self.limit=limit
        self.until=time.monotonic()+seconds
        self.results=[]
        self.last_unit=None
        self.progress=dict(execution_progress=0,evidence_progress=0,data_progress=0,delivery_progress=0)

    def offer(self,t):
        old=self.tasks.get(t['task_id'])
        if not old or old['dependency_fingerprint']!=t['dependency_fingerprint']:
            self.tasks[t['task_id']]=dict(t)
            return True
        return False

    def phase(self):
        if any(eligible(t,time.time()) for t in self.tasks.values()):
            if len(self.results)>=self.limit or time.monotonic()>=self.until:return 'RESOURCE_CHECKPOINT'
            return 'CONTINUE'
        if any(t['status']=='DEFERRED' for t in self.tasks.values()):return 'RESOURCE_CHECKPOINT'
        if any(t['status']=='RETRY' for t in self.tasks.values()):return 'WAITING_FOR_RETRY'
        if any(t['status']in ('BLOCKED','CONFLICT','EXHAUSTED') for t in self.tasks.values()):return 'WAITING_FOR_EVIDENCE'
        return 'COMPLETE'

    def run(self,discover,handlers,persist):
        seen=set()
        while True:
            for t in discover():self.offer(t)
            if self.phase()!='CONTINUE':break
            ready=rank((x for x in self.tasks.values() if x['task_type'] in handlers),time.time())
            if not ready:break
            t=min(ready,key=lambda row:(row[0],row[1],row[-1]['unit']==self.last_unit,row[2],row[3]))[-1]
            key=(t['task_id'],t['dependency_fingerprint'])
            if key in seen:
                t.update(status='BLOCKED',reason='DEPENDENCY_CYCLE')
                continue
            seen.add(key)
            self.last_unit=t['unit']
            t.update(status='RUNNING',last=time.time())
            persist(self)
            r=handlers[t['task_type']](t)
            source=t['task_type'] in ('ACQUIRE_SOURCE','DISCOVER_SOURCE')
            if source and r.details.get('attempted') is False and not r.details.get('cached') and r.status in ('RETRY','BLOCKED','EXHAUSTED'):
                r.status='DEFERRED'
            if r.status=='DEFERRED':
                t['windows']=t.get('windows',0)+1
                t.setdefault('waiting_since',t['last'])
                t['deferred_reason']=r.details.get('reason','WINDOW')
                t['transport']='UNSENT'
                t.update(status='DEFERRED',result=asdict(r))
                persist(self)
                continue
            if source:
                t.pop('deferred_reason',None)
                t['transport']='CACHE' if r.details.get('cached') else 'REQUESTED'
                if t['transport']=='REQUESTED':
                    t.setdefault('history',[]).append(dict(at=t['last'],outcome=r.details.get('outcome',r.status),
                                                         requests=r.details.get('target_requests',1)))
            if not source or t['transport']=='REQUESTED':t['attempts']+=1
            if r.status=='RETRY':
                if t['attempts']>=3:r.status='EXHAUSTED'
                else:t['retry_after']=int(time.time())+3600*2**max(0,t['attempts']-1)
            if r.status not in CLOSED|{'RETRY'}:raise ValueError('UNKNOWN_TASK_RESULT')
            t.update(status=r.status,result=asdict(r))
            self.results.append(dict(id=t['task_id'],type=t['task_type'],unit=t['unit'],**asdict(r)))
            self.progress['execution_progress']+=int(t['attempts']==1 and r.status=='DONE')
            self.progress['evidence_progress']+=r.evidence
            self.progress['data_progress']+=r.facts+r.closed
            self.progress['delivery_progress']+=r.promoted+r.delivered
            persist(self)
        return self.phase()

    def finish_window(self,index,progress):
        if index<0 or index>3:raise ValueError('UNBOUND_JOB')
        if index<3 and progress:return
        for item in self.tasks.values():
            if item['status']=='DEFERRED' or eligible(item,time.time()):
                budget=item.get('deferred_reason')=='REQUEST_BUDGET'
                # The batch boundary is not a failed network attempt.
                if budget or item['status']!='DEFERRED':
                    item.update(status='RETRY',retry_after=0)
                else:
                    item.update(status='RETRY',retry_after=item.get('retry_after') or int(time.time())+3600)

    def snapshot(self):
        return dict(tasks=[dict(x) for x in self.tasks.values()],progress=self.progress,phase=self.phase(),
                    pending=[x['task_id']for x in self.tasks.values()if eligible(x,time.time()) or x['status']=='DEFERRED'],
                    retry_after=min((x['retry_after'] for x in self.tasks.values() if x['status']=='RETRY'),default=None))


def resume(t, previous, now=None):
    old=previous.get(t['task_id'])
    if not old:return t
    if old.get('deferred_reason')=='REQUEST_BUDGET' and old.get('transport')=='UNSENT':
        old=dict(old,retry_after=0)
    if old['dependency_fingerprint']!=t['dependency_fingerprint']:
        if t['task_type'] in ('DISCOVER_SOURCE','ACQUIRE_SOURCE'):
            fields={k:old[k] for k in ('attempts','history','transport','result','deferred_reason','windows','waiting_since') if k in old}
            if old['status']=='RETRY':
                fields.update(status='RETRY',retry_after=old['retry_after'])
            elif old['attempts']>=3:
                fields.update(status=old['status'] if old['status'] in CLOSED else 'EXHAUSTED')
            return dict(t,**fields)
        return t
    if old['status']=='DEFERRED':
        return dict(old,status='READY')
    # An unattempted budget deferral may have a scheduled wake. Never skip its deadline.
    if old['status']=='RETRY' and old['retry_after']<=(time.time() if now is None else now):
        if old.get('result',{}).get('details',{}).get('reason')=='PROVIDER_PAUSED_OR_BUDGET':
            return dict(old,status='READY')
    return dict(old)


def hint_units(hint,*,require_match=True):
    """Direct matches carry one unit. Linked discoveries carry a group."""
    group=hint.get('units')
    if group is None and hint.get('unit'):group=[hint['unit']]
    if (not isinstance(group,(list,tuple)) or not group or (require_match and not hint.get('match'))
            or any(not isinstance(u,str) or not u for u in group)
            or ('unit' in hint and set(group)!={hint['unit']})):
        raise ValueError('UNBOUND_FIXTURE_TARGET')
    return tuple(dict.fromkeys(group))


def rehydrate_children(prior,parser,active_units,active_pairs=None):
    from squad_pipeline.source_interface import SourceRequest
    for old in prior.values():
        if old['task_type']!='ACQUIRE_SOURCE' or 'inputs' not in old:continue
        req,targets=old['inputs']
        if not any(u in active_units and (active_pairs is None or (h['match'],u) in active_pairs)
                   for h in targets for u in hint_units(h,require_match=active_pairs is not None)):continue
        if digest(old['inputs'])!=old['inputs_sha256']:raise ValueError('CHILD_INPUT_MISMATCH')
        request=SourceRequest(**req)
        if request.url!=old['entity'] or request.provider!='FotMob' or request.category!='match':
            raise ValueError('CHILD_SOURCE_MISMATCH')
        item=task('ACQUIRE_SOURCE',request.url,[targets,parser],priority=9,refs=old['evidence_refs'])
        item.update(inputs=old['inputs'],inputs_sha256=old['inputs_sha256'])
        yield item,(request,targets)


def restore_gap(item,archived):
    """Reattach a scheduled request only to a freshly discovered, identical source."""
    if (not archived.get('catalogue_gap') or archived.get('status')!='RETRY'
            or archived.get('task_type')!='ACQUIRE_SOURCE' or not archived.get('retry_after')
            or not item.get('catalogue_gap') or archived['task_id']!=item['task_id']
            or archived['entity']!=item['entity'] or archived.get('unit')!=item['unit']
            or not item.get('evidence_refs') or sorted(archived['evidence_refs'])!=sorted(item['evidence_refs'])):
        raise ValueError('CATALOGUE_RECOVERY_SCOPE_CHANGED')
    return resume(item,{archived['task_id']:archived})


def recover_unfinished(prior,current,active):
    """Recover lost deferred children only for the same published candidate and workflow."""
    if not all(current.get(k) and current[k]==prior.get(k) for k in ('source_sha256','workflow','code')):
        raise ValueError('RECOVERY_BASE_CHANGED')
    present={t['task_id'] for t in current['tasks']}
    for old in prior['tasks']:
        if (old['task_type']!='ACQUIRE_SOURCE' or old['task_id'] in present
                or old['status']!='RETRY' or old['attempts'] or not old.get('inputs')):continue
        request,targets=old['inputs']
        if not any((h['match'],u) in active for h in targets for u in hint_units(h)):continue
        if (digest(old['inputs'])!=old['inputs_sha256'] or request['url']!=old['entity']
                or request['provider']!='FotMob' or request['category']!='match'
                or old['task_id']!=task('ACQUIRE_SOURCE',request['url'],None)['task_id']
                or not old['retry_after'] or any(h['url']!=request['url'] for h in targets)):
            raise ValueError('RECOVERY_CHILD_INVALID')
        present.add(old['task_id'])
        yield dict(old)


def child_scope(rows):
    return {str(r['club_id'])+':'+r['unit'] for r in rows if not r['source_ready'] and not r['data_accepted']}


def roster_comparison(db,mid,cid,source,body,side):
    """Check one complete provider side against known roles, without certifying a whole season."""
    from squad_pipeline.source_parsing import parse
    from collections import Counter
    observed=parse(source,body)
    if observed.outcome not in ('PARSED','INCOMPLETE'):return Result('BLOCKED',details=dict(reason=observed.outcome))
    native=observed.native
    sheets=[r for r in native.get('sheets',()) if str(r['provider_team_id'])==str(cid) and r['side']==side]
    if len(sheets)!=1 or not sheets[0]['complete_squad']:return Result('BLOCKED',details=dict(reason='INCOMPLETE_PROVIDER_ROSTER'))
    expected=Counter((int(r[0]),r[1])for r in db.execute(
        'SELECT player_id,role FROM squad_observations WHERE match_id=? AND club_id=?',(mid,cid)))
    seen=Counter()
    for player in sheets[0]['players']:
        ids=list(db.execute("SELECT DISTINCT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",
                          (str(player['provider_player_id']),)))
        if len(ids)!=1:return Result('BLOCKED',details=dict(reason='UNVERIFIED_SQUAD_IDENTITY'))
        seen[int(ids[0][0]),player['role']]+=1
    details=dict(source=source.content_sha256,match=mid,missing=sorted((seen-expected).elements()),
                 unexpected=sorted((expected-seen).elements()))
    if seen!=expected:return Result('CONFLICT',details=dict(details,reason='SQUAD_DIFFERENCE'))
    if (not expected or sum(k[1]=='starters' for k in seen)!=11 or len(seen)<=11 or
            len({k[0]for k in seen})!=sum(seen.values())):
        return Result('BLOCKED',details=dict(details,reason='INCOMPLETE_SHEET'))
    return Result(details=dict(details,reason='ROSTER_IDENTITIES_MATCH'))
