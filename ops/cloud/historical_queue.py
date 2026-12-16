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


def eligible(t,now):
    return t['status'] in ('READY','RETRY','RUNNING') and t['attempts']<3 and t['retry_after']<=now


def rank(items,now):
    groups={}
    for t in sorted((v for v in items if eligible(v,now)),
                    key=lambda t:(t.get('last',0),t['priority'],t['task_id'])):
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
            if r.status=='DEFERRED':
                t.update(status='DEFERRED',result=asdict(r))
                persist(self)
                continue
            t['attempts']+=1
            if r.status=='RETRY':
                if t['attempts']>=3:r.status='EXHAUSTED'
                else:t['retry_after']=int(time.time())+3600*2**(t['attempts']-1)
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
                item.update(status='RETRY',retry_after=int(time.time())+3600)

    def snapshot(self):
        return dict(tasks=[dict(x) for x in self.tasks.values()],progress=self.progress,phase=self.phase(),
                    pending=[x['task_id']for x in self.tasks.values()if eligible(x,time.time()) or x['status']=='DEFERRED'],
                    retry_after=min((x['retry_after'] for x in self.tasks.values() if x['status']=='RETRY'),default=None))


def resume(t, previous, now=None):
    old=previous.get(t['task_id'])
    if not old or old['dependency_fingerprint']!=t['dependency_fingerprint']:
        return t
    if old['status']=='DEFERRED':
        return dict(old,status='READY')
    # An unattempted budget deferral may have a scheduled wake. Never skip its deadline.
    if old['status']=='RETRY' and old['retry_after']<=(time.time() if now is None else now):
        if old.get('result',{}).get('details',{}).get('reason')=='PROVIDER_PAUSED_OR_BUDGET':
            return dict(t)
    return dict(old)


def rehydrate_children(prior,parser,active_units):
    from squad_pipeline.source_interface import SourceRequest
    for old in prior.values():
        if old['task_type']!='ACQUIRE_SOURCE' or 'inputs' not in old:continue
        req,targets=old['inputs']
        if not any(active_units.intersection(h['units']) for h in targets):continue
        if digest(old['inputs'])!=old['inputs_sha256']:raise ValueError('CHILD_INPUT_MISMATCH')
        request=SourceRequest(**req)
        if request.url!=old['entity'] or request.provider!='FotMob' or request.category!='match':
            raise ValueError('CHILD_SOURCE_MISMATCH')
        item=task('ACQUIRE_SOURCE',request.url,[targets,parser],priority=9,refs=old['evidence_refs'])
        item.update(inputs=old['inputs'],inputs_sha256=old['inputs_sha256'])
        yield item,(request,targets)
