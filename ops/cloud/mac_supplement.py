"""Bounded manual intake. Never claims a clock window or changes ordinary high water."""
import sys,os,fcntl,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import mac_daily as m
from mac_daily import W,read,write,check,sha,key,now,closing,readonly
from coverage_intake import intake

def comparable(path):
    with closing(readonly(path)) as db:
        events=list(map(list,db.execute("select club_id,player_id,status,effective_from,end_exclusive,observed_on,verification_status from club_management_events order by event_id")))
        rows=[list(x) for x in db.execute("""select home_id,away_id,kickoff,competition_id,result,club_id,player_id,participation_status,minutes
            from player_match_minutes join matches using(match_id) order by kickoff,club_id,player_id""")]
        other=[list(x) for x in db.execute('select match_id,player_id,minutes,participation_status from international_appearances order by match_id,player_id')]
        return key(events,rows,other)

def run(s):
    m.activate();m.ID='CUR-20261226-003';m.AUTH='e78a0a6d89ceae807706cded7f2c13c979fb3052';m.TAG='cur-recovery-'+m.ID[4:]
    inv=read(W/'inputs/inventory.json');confirm=read(W/'inputs/confirm.json')
    validated=read(W/'checks/compat.json');test=validated['check']
    control=W.parent/'cur-20261226-002/operator'
    check(validated['passed'] and validated['code']==m.code(control) and validated['app']==[m.A,m.T] and not m.git(control,'status','--porcelain'),'ordinary version')
    pack=read(W/'inputs/intake.json');check(key(pack)==test['intake'],'input change')
    approved=W/'state'/test['window']/'update/candidate.sqlite'
    check(m.fingerprint(approved)==test['fp'] and sha(approved)==validated['supplement']['sha'],'comparison')
    clubs=sorted(x['club_id'] for x in read(m.E/'ops/cloud/clubs.json') if x['enabled'])
    check(len(clubs)==6,'scope')
    m.BASE=inv['head'];authority=m.GitAuthority(s)
    gates=m.guard(s)
    head,ptr,state=authority.read()
    old=inv['ptr'];parent=old['current']['database']['sha256']
    win=key(m.ID,clubs,parent,test['intake'])
    check(win!=m.planned_window(now(),clubs),'collision')
    m.select_window(win);F=m.F;UP=m.UP
    done=state['completed'].get(win)
    if done:
        check(done['owner']['controller']==inv['head'] and not state['owner'],'other claimant')
        if (F/'receipt.json').exists():
            check(read(F/'receipt.json')['site']==s.branch('site') and done['version']==ptr['current']['version'],'superseded')
            print('ALREADY_DELIVERED');return
        return m.finish_window(s,head,ptr,done,extra=True)
    room=lambda:now().astimezone(m.TZ)<m.FIRST-m.timedelta(hours=1)
    check(room() and ptr==old and ptr['current']['code_commit']==m.A and state['completed']==inv['state']['completed'] and gates[6]==confirm['site'],'rebase')
    check(s.get('commits?path=current.json&sha='+head+'&per_page=1')[0]['sha']==inv['data'],'data_commit')
    check(json.loads(s.file('data/manifest.json',gates[6]))['version']['sqlite_sha256']==parent,'site parent')
    src=m.cache_parent(s,old)
    seed=m.continuation(s,ptr,state,src,None)
    check(sha(seed)==read(W/'inputs/archive.json')['recovery'],'original recovery')
    check(m.fingerprint(seed)['business']==m.fingerprint(src)['business'],'business')
    if (F/'plan.json').exists():p=read(F/'plan.json')
    else:
        at=now();p=dict(task=m.ID,instruction=m.AUTH,origin='mac-formal',app=m.A,tree=m.T,control_code=m.code(m.C),controller=m.BASE,
            pointer_commit=inv['data'],clubs=clubs,window=win,version=old['current']['version'],parent=parent,run='coverage-'+win,attempt=1,
            cutoff=at.isoformat(),day=m.roster_day(at),start=str(at.year-int(at.month<7))+'-07-01',daily=True,intake=test['intake'])
        p['plan']=key(p);write(F/'plan.json',p)
    check(p['plan']==key({k:v for k,v in p.items() if k!='plan'}) and p['window']==win and p['parent']==parent and p['controller']==m.BASE and p['intake']==key(pack) and p['instruction']==m.AUTH,'stale')
    b=m.binding(p)
    def approve(obj):return obj==b and room() and m.code(m.C)==p['control_code'] and m.code(m.E)==[m.A,m.T]
    ledger=m.Ledger(authority,approve)
    print('preflight',head,win,flush=True)
    if state['owner']:
        check(state['owner']==b and s.get('git/commits/'+head)['parents'][0]['sha']==m.BASE,'occupied')
        token=(head,state['generation'],b)
    else:
        check(head==m.BASE and state==inv['state'],'changed parent')
        token=ledger.claim(head,ptr,b)
    def held():
        h,par,st=authority.read()
        check((h,st['generation'],st['owner'])==token and par==ptr and approve(b),'fence')
    held()
    print('claimed',token[0],flush=True)
    if not m.archive_for(s,b):
        for k,v in [('claim',list(token)),('parent',old),('delivery-parent',gates[6]),('intake',pack),('compat',validated),
                    ('seed',dict(sha256=sha(seed),business=m.fingerprint(seed)['business'])),('executor',dict(initial=p['control_code'],current=m.code(m.C),time=p['cutoff']))]:
            path=F/(k+'.json')
            if path.exists():check(read(path)==v,'stale '+k)
            else:write(path,v)
        ctx=m.RunContext('mac-formal',ledger,m.A,m.T,m.BASE,inv['data'],p['version'],parent,p['plan'],win,p['run'],1,F,now,m.Client,m.Cache(F,[]))
        if not (F/'verified.json').exists():m.stage(ctx,p,seed,intake)
        check(comparable(approved)==comparable(UP/'candidate.sqlite'),'divergent facts')
        held();m.authorize(s);m.seal(s,p,src)
    report=read(F/'verified.json')
    check(m.guard(s)[6]==gates[6],'site drift')
    target=UP/'candidate.sqlite';UP.mkdir(exist_ok=True)
    m.restore_delta(src,F/'readback.zip',target)
    check(sha(target)==report['candidate'] and comparable(approved)==comparable(target),'remote candidate')
    held()
    if report['business_changed']:
        gz=UP/'database.sqlite.gz'
        if not gz.exists():
            tmp=UP/(m.uuid.uuid4().hex+'.part');m.pack(target,tmp);tmp.replace(gz)
        held()
        print('publishing',sha(target),flush=True)
        m.publish_with_export_preflight(s,target,gz,token[0],m.A,UP,p['day'],acceptance=False,fence=(ledger,token))
    else:ledger.complete(token,ptr,proof=m.proof(report,read(F/'evidence.json')))
    head,ptr,state=authority.read()
    check(state['owner'] is None and state['completed'][win]['owner']==b,'settlement')
    print('settled',head,ptr['generation'],flush=True)
    return m.finish_window(s,head,ptr,state['completed'][win],extra=True)

if __name__=='__main__':
    os.umask(0o077)
    with (W.parent/'cur-20261226-002/state/exclusive').open('r+') as lock,(W/'state/exclusive').open('a') as local:
        for f in (lock,local):fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        result=run(m.Store())
        if result:print('site',result['transport']['commit'])
