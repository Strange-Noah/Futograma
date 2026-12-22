"""CUR-20261223-001. Explicit Mac operations, no hosted impersonation."""
from pathlib import Path
import sys,os,subprocess,json,hashlib,base64,gzip,zipfile,re,time,uuid,sqlite3,fcntl
from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from contextlib import closing
C=Path(__file__).resolve().parents[2]
H=Path('/Users/strangenoah/Desktop/Futbol/.cloud')
O=H/'cur-20261222-002'
W=H/'cur-20261223-001'
E=O/'review'
P=O/'private'
A='2c4a30c1c5d26ac7c1ae3d15af2fffc6ed829c0d'
T='4107241793b92ed616e3fc56e735834f794fd5dd'
BASE='69c6cc61b33bbbbf6fe053adfc34bfd96ca6c320'
PUB='da9a4d4d23b36508d1788f51c23e66fda9c2c9a6'
SITE='0660c39769495908566197b65e69447208b5b20e'
REPORT='e7c01936ddf98554f9e0968252c0c283e2d6e5d2'
AUTH='fa46e017fa2eca4f0b63fdebc2363c5f474753e5'
ID='CUR-20261223-001'
REPO='Strange-Noah/Futograma'
D=REPO+'-data'
TAG='cur-recovery-20261223-001'
def check(ok,msg):
    if not ok: raise ValueError(msg)
def git(root,*args):
    return subprocess.check_output(['git',*args],cwd=root,text=True).strip()
def code(root):
    return git(root,'rev-parse','HEAD','HEAD^{tree}').splitlines()
def guardpath(path):
    check(path.resolve()==path and path.is_dir() and not path.stat().st_mode&0o077 and path.stat().st_uid==os.getuid(),'unsafe_root')
def engine():
    for root in [O,W]: guardpath(root)
    check(code(E)==[A,T] and not git(E,'status','--porcelain'),'unreviewed_engine')
    check(sys.version_info[:2]==(3,14) and not sys.flags.optimize,'runtime')
if __name__=='__main__':
    engine()
    sys.path.insert(0,str(E))
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha,readonly,snapshot,inspect,pack,unpack
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.workload import key,dump
from squad_pipeline.workload.session import Cache,write,RunContext,verify_chain,fingerprints,execute_phase
from squad_pipeline.workload.authority import GitAuthority,Ledger,planned_window,ensure_object
from squad_pipeline.workload.update import snapshot as facts,difference,RunScope
if __name__=='__main__':check(ROOT==E,'wrong_module_path')
def now():return datetime.now(timezone.utc)
def read(path):return json.loads(path.read_bytes())
def parallel(fn,items,n=6):
    with ThreadPoolExecutor(n) as pool:return list(pool.map(fn,items))
class Store(GitHubStore):
    def __init__(self):
        super().__init__(D,subprocess.check_output(['gh','auth','token'],text=True).strip())
    def api(self,method,path,data=None,allow404=False):
        check(path.startswith(self.base+'/') or method=='GET','repo')
        if method=='POST' and path.endswith('/git/commits') and data.get('message','').startswith('site:'):
            check(data['parents']==[SITE],'stale_site')
        for i in range(3):
            try:return super().api(method,path,data,allow404)
            except (OSError,RuntimeError):
                if method!='GET' or i==2:raise
                time.sleep(2)
    def get(self,p,d=True,opt=False):
        return self.api('GET',(self.base if d else '/repos/'+REPO)+'/'+p,allow404=opt)
    def branch(self,b,d=True):return self.get('git/ref/heads/'+b,d)['object']['sha']
    def file(self,k,h,d=True):
        item=self.get('contents/'+k+'?ref='+h,d)
        return base64.b64decode(item['content'])
def active(s):
    h=s.branch('communication',False)
    j=json.loads(s.file('current-season/STATUS.json',h,False))
    t=j['tasks'][ID]
    check(j['next_task']==ID and t['version']==1 and t['instruction_commit']==AUTH and t['status'] in ('RUNNING','CHECKPOINT'),'revoked')
    for k in ('instruction','decision'):
        f='current-season/'+t[k]
        check(s.file(f,h,False)==s.file(f,AUTH,False),'changed '+k)
    return h
def inventory(root):
    out={}
    for x in sorted(root.rglob('*')):
        check(not x.is_symlink() and x.stat().st_dev==root.stat().st_dev and not x.is_mount(),'nonlocal')
        if x.is_dir():continue
        check(x.is_file(),'unexpected_file')
        out[str(x.relative_to(root))]=[x.stat().st_size,sha(x),x.stat().st_blocks*512]
    return out
def backup():
    m=read(P/'input-2c4a.json')
    out=W/'packs';out.mkdir(exist_ok=True)
    inv=inventory(O)
    write(W/'inventory.json',inv)
    ext={x['sha256']:x for x in m['assets']}
    omit=set(ext)|{m['pointer'][k]['database']['sha256'] for k in ['current','previous']}
    seen=set();files={};parts=[];z=None
    for name,(size,digest,_) in inv.items():
        if not name.startswith(('private/','verification/')) or digest in omit or name.startswith('private/tmp/'):continue
        if name.endswith(('-wal','-journal')):raise ValueError('active_db')
        blocks=[]
        with (O/name).open('rb') as f:
            for b in iter(lambda:f.read(131072),b''):
                k=hashlib.sha256(b).hexdigest()
                blocks.append(k)
                if k in seen:continue
                seen.add(k)
                if z is None or z.fp.tell()>24000000:
                    if z:z.close()
                    path=out/('block-%03d.zip'%len(parts));parts.append(path)
                    z=zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED,compresslevel=5)
                z.writestr(zipfile.ZipInfo(k),b,compress_type=zipfile.ZIP_DEFLATED,compresslevel=5)
        files[name]=[size,digest,blocks]
    z.close()
    with gzip.GzipFile(str(out/'map.json.gz'),'wb',mtime=0) as f:
        f.write(dump(dict(files=files,inputs=m['assets'],pointer=m['pointer'],inventory=inv)).encode())
    print(len(files),len(parts),sum(x.stat().st_size for x in out.iterdir()))
def download(s,a,path):
    if not path.exists():
        tmp=path.with_name(uuid.uuid4().hex+'.part')
        s.download(a['id'],tmp)
        check(tmp.stat().st_size==a['size'] and sha(tmp)==a['digest'][7:],'asset_download')
        tmp.replace(path)
    check(path.stat().st_size==a['size'] and sha(path)==a['digest'][7:],'download_mismatch')
    return sha(path)
def preserve(s):
    check(s.api('GET',s.base)['private'] and s.head()[0]==BASE,'private_parent')
    active(s)
    r=s.get('releases/tags/'+TAG,opt=True)
    if not r:
        r=s.api('POST',s.base+'/releases',dict(tag_name=TAG,target_commitish=BASE,prerelease=True,make_latest='false',name=ID+' private recovery',body='Independent recovery assets only. Retain evidence and all referenced inputs.'))
    check(r['target_commitish']==BASE and r['prerelease'],'wrong_recovery')
    saved={x['name']:x for x in r['assets']}
    dest=W/'isolated';dest.mkdir(exist_ok=True)
    def send(path):
        def lookup(h):
            a=saved.get(path.name)
            if a:check(a['digest']=='sha256:'+h,'duplicate_name')
            return a
        def upload(p,h):
            a=s.upload(r['id'],p)
            saved[p.name]=a
            print('stored',p.name,a['size'],flush=True)
            return a
        a=ensure_object(path,lookup,upload,lambda asset:download(s,asset,dest/path.name))
        print('verified',path.name,flush=True)
        return {k:a[k] for k in ('id','name','size','digest')}
    parts=parallel(send,sorted((W/'packs').iterdir()),3)
    write(W/'assets.json',dict(release=r['id'],tag=TAG,parts=parts))

R=W/'restore'
def external(s,inputs):
    R.mkdir(exist_ok=True)
    cache=Cache(R,inputs)
    def fetch(x):
        asset=s.get('releases/assets/'+str(x['id']))
        check(asset['size']==x['size'] and asset['digest']=='sha256:'+x['sha256'],'original_asset')
        rel=s.get('releases/tags/'+x['tag'])
        check(x['id'] in {v['id'] for v in rel['assets']},'tag_binding')
        path=cache.load(x['tag'],s.download)
        print('verified input',x['id'],flush=True)
        return dict(x,release=rel['id'])
    write(W/'inputs.json',parallel(fetch,inputs,3))

def verifydb(path):
    with closing(readonly(path)) as db:
        check(db.execute('pragma integrity_check').fetchone()[0]=='ok' and not db.execute('pragma foreign_key_check').fetchone(),'sqlite')
        return fingerprints(db)
def phases(folder):
    b=read(folder/'report.json')['binding']
    with closing(readonly(folder/'working.sqlite')) as db:
        count,tip=verify_chain(db,SimpleNamespace(parent=b['parent'],binding=lambda:b))
        check(count==2 and tip==read(folder/'freeze.json')['tip'],'immutable_chain')
        return [json.loads(r[0])['result'] for r in db.execute('select receipt from wl_batch order by seq')]
def session(prefix):
    rows=list((R/'private').glob('session-'+prefix+'*'))
    check(len(rows)==1,'session')
    return rows[0]
def safe(base,name):
    dest=base/name
    check(not Path(name).is_absolute() and dest.resolve()==dest and dest.is_relative_to(base) and '..' not in dest.parts,'unsafe_path')
    return dest
def restore(s):
    a=read(W/'assets.json')
    check(a['tag']==TAG,'assets')
    folder=W/'isolated'
    folder.mkdir(exist_ok=True)
    for x in a['parts']:download(s,x,safe(folder,x['name']))
    meta=json.loads(gzip.decompress((folder/'map.json.gz').read_bytes()))
    if not (W/'inputs.json').exists():external(s,meta['inputs'])
    cache=Cache(R,meta['inputs'])
    for x in meta['inputs']:cache.load(x['tag'])
    cur,prev=[cache.restore(meta['pointer'][k]) for k in ['current','previous']]
    blocks=R/'blocks';blocks.mkdir(exist_ok=True)
    for part in a['parts']:
        if not part['name'].endswith('.zip'):continue
        with zipfile.ZipFile(folder/part['name']) as archive:
            for k in archive.namelist():
                check(re.fullmatch('[0-9a-f]{64}',k),'block')
                data=archive.read(k)
                check(hashlib.sha256(data).hexdigest()==k,'block_hash')
                (blocks/k).write_bytes(data)
    for name,(size,digest,chunks) in meta['files'].items():
        dest=safe(R,name)
        dest.parent.mkdir(parents=True,exist_ok=True)
        if not dest.exists():
            with dest.open('xb') as f:
                for k in chunks:
                    check(re.fullmatch('[0-9a-f]{64}',k),'chunk_key')
                    f.write((blocks/k).read_bytes())
        check(dest.stat().st_size==size and sha(dest)==digest,'restore_bytes')
    print('restored files',len(meta['files']),flush=True)
    original='reports/production/20261222/local-002/'
    old='61296841f6234cff076a3f3ae9c9afdaa4151ed8'
    live,delivery=[json.loads(s.file(original+k+'.json',old)) for k in ('live23','delivery23')]
    q=session('77f3');u=session('648f');raw=session('f28c')
    for k,v in live['proof'].items():check(sha(safe(q,k))==v,'proof '+k)
    for k in ['checked','supplement']:check(sha(u/(k+'.sqlite'))==delivery['supplement'][k],k)
    check(sha(raw/'working.sqlite')==live['prior']['sha256'],'capture_source')
    fingerprints_by_path={}
    for path in R.rglob('*.sqlite'):
        if path.parent in (q,u,raw) or 'verification' in path.parts:
            fingerprints_by_path[str(path.relative_to(R))]=verifydb(path)
    for sub in (q,raw):
        for k in ['working','frozen']:
            check(fingerprints_by_path[str((sub/(k+'.sqlite')).relative_to(R))]==read(sub/'freeze.json')['new'],'freeze')
    ps=phases(q)
    check([v['phase']['phase'] for v in ps]==['backfill','daily'],'stage_order')
    records=[r for v in ps+phases(raw)+[read(u/'supplement.json')] for r in v['captures']]
    for r in records:
        if r.get('path'):
            check(sha(safe(R/'private/objects',r['sha256']))==r['sha256'],'capture')
    with closing(readonly(cur)) as base,closing(readonly(q/'frozen.sqlite')) as db:
        before=facts(base);after=facts(db)
        delta=difference(before,after)
        for row in ps:
            step=row['phase']['delta']
            check(not step['revised'] and not step['disappeared'] and not set(before)&set(step['added']),'phase_delta')
            before.update(step['added'])
        check(before==after and len(delta['added'])==32,'parent_delta')
        local=[d for d, in db.execute("select digest from wl_response where asset like 'mac-%'")]
        check(all((R/'private/objects'/d).is_file() for d in local),'object_lookup')
    replay=next((R/'verification').glob('session-*'))
    check(all(sha(safe(replay,k))==v for k,v in read(replay/'replayed.json')['files'].items()),'replay')
    row=dict(verified_at=now().isoformat(),inputs=read(W/'inputs.json'),files=len(meta['files']),records=len(records),delta=delta,local_objects=len(local),databases=fingerprints_by_path,assets=sha(W/'assets.json'),phases=[x['phase']['phase'] for x in phases(q)])
    write(W/'restore.json',row)
    print('verified',len(records),len(local),len(fingerprints_by_path))

from squad_pipeline.cloud.release_gate import require_ci,verify_frontend
from squad_pipeline.cloud.export_publish import publish_with_export_preflight,validate_export
from squad_pipeline.cloud.driver import validate_monotonic
from squad_pipeline.workload.session import batch
from squad_pipeline.workload.evidence import Evidence,Client,HOSTS
from squad_pipeline.workload.gaps import claim_due,scan
from squad_pipeline.workload.discovery import directories,team
from ops.cloud.production_entry import run_audits,transport,roster_day
from ops.cloud.production_report import supplement
from ops.cloud.daily_outcome import save
from ops.cloud.workload_matrix import pair
from ops.cloud.workload_bridge import bridge
from ops.cloud import platform
from zoneinfo import ZoneInfo
AUDIT='codex/current-cup-audit-20261217'
DEV='codex/current-workload-20261221'
PROOF='dde811e13e8a1f3c4aca18cb2bdca80a12305444'
DIR='reports/production/20261223/local-001/'
F=W/'formal'
PLAN=W/'plan.json'
LOCK=W/'claim.json'
UP=F/'update'
def read_proof(s):
    for name in ('restore.json','assets.json'):
        check(s.file(DIR+name,PROOF)==(W/name).read_bytes(),'unconfirmed recovery')
def queues(s,d):
    refs=s.get('branches?per_page=100',d)
    check(len(refs)<100 and not any(re.search(r'(^|[./_-])(?:writer?|production)?locks?($|[./_-])',r['name'],re.I) for r in refs),'other_lock')
    runs=s.get('actions/runs?per_page=15',d)['workflow_runs']
    check(not any(r['status']!='completed' for r in runs),'busy')
    return runs[0]['id']
def gate(s):
    review=dict(sha=A,tree=T,workflow='.github/workflows/ci.yml',python='3.14',state='approved',conclusion='success',run=51123073248)
    for name in ['data-platform','release-operations']:
        wf=json.loads(s.file('.github/workflows/'+name+'.yml',BASE))
        check(wf['env']['EXPECTED_CODE_SHA']==A and json.loads(wf['env']['REVIEWED_SOFTWARE'])==review and wf['concurrency']=={'group':'futograma-data-authority-and-recovery','queue':'max','cancel-in-progress':False},'pins')
        if name=='data-platform':check(wf['jobs']['operate']['env']['FUTOGRAMA_WINDOW_PROTOCOL']=='v1','protocol')
    check(json.loads(s.file('.github/workflows/pages.yml',PUB,False))['env']['APPROVED_PAGES_SHA']==A,'pages_pin')
    runs=s.get('actions/runs?head_sha='+A+'&per_page=100',False)
    check(len(runs['workflow_runs'])==runs['total_count'] and require_ci(runs['workflow_runs'],A,tree=T)==review['run'],'ci')
    return review
def boundary(s,initial=False):
    engine()
    check(not git(C,'status','--porcelain') and C==O/'app','controller')
    tests=[lambda:active(s),lambda:queues(s,True),lambda:queues(s,False),lambda:s.branch('main',False),
           lambda:s.branch(DEV,False),lambda:s.branch('production-reports'),lambda:s.branch('site'),
           lambda:s.api('GET','/user')['login'],lambda:gate(s),lambda:read_proof(s)]
    v=parallel(lambda f:f(),tests,10)
    check(v[3]==PUB and v[4]==code(C)[0] and v[7]=='Strange-Noah','head_or_actor')
    if initial:check(v[5:7]==[REPORT,SITE],'delivery_parent')
    return v
def valid(plan,clock):
    check(plan['id']==key({k:v for k,v in plan.items() if k!='id'}) and plan['task']==ID and plan['instruction']==AUTH and
          plan['origin']=='mac-formal' and plan['operator']=='Strange-Noah' and plan['application']==[A,T] and plan['controller']==BASE
          and datetime.fromisoformat(plan['created'])<=clock<datetime.fromisoformat(plan['expires']) and
          planned_window(clock,plan['clubs'])==plan['window'],'expired_or_invalid')
def binding(p):
    return {k:p[k] for k in ('origin','run','attempt','window','controller','parent','version','app','tree')}|dict(plan=p['id'])
def approve(plan,b):
    valid(plan,now())
    return (b==binding(plan) and code(C)==plan['control_code'] and code(E)==plan['application']
            and plan['restore']==sha(W/'restore.json') and plan['assets']==sha(W/'assets.json')
            and plan['candidate']==sha(session('77f3')/'frozen.sqlite') and plan==read(PLAN))
def parent():
    return read(R/'private/input-2c4a.json')['pointer']
def basepath():
    return R/(parent()['current']['database']['sha256']+'.sqlite')
def window_state(state,win):
    if win in state.get('completed',{}):return 'deliver'
    check(not state.get('owner'),'occupied')
    return 'claim'
def prepare(s):
    v=boundary(s,True)
    h,p,state=GitAuthority(s).read()
    m=read(R/'private/input-2c4a.json')
    check(h==BASE and p==parent() and sha(basepath())==p['current']['database']['sha256'],'wrong_parent')
    check(s.get('commits?path=current.json&sha='+h+'&per_page=1')[0]['sha']==m['pointer_commit'],'pointer_commit')
    clubs=sorted(r['club_id'] for r in read(E/'ops/cloud/clubs.json') if r['enabled'])
    clock=now()
    q=session('77f3')
    b=read(q/'report.json')['binding']
    win=planned_window(clock,clubs)
    check(len(clubs)==6 and b['window']==win and b['app']==A and b['tree']==T and b['parent']==p['current']['database']['sha256'] and window_state(state,win)=='claim','reconcile_first')
    check(not PLAN.exists(),'existing_plan')
    plan=dict(origin='mac-formal',task=ID,instruction=AUTH,decision='current-season/decisions/20261223-mac-formal-production.md',
        operator=v[7],review=v[8],app=A,tree=T,application=[A,T],control_code=code(C),controller=h,public=PUB,
        pointer_commit=m['pointer_commit'],parent=b['parent'],version=p['current']['version'],clubs=clubs,window=win,
        candidate=sha(q/'frozen.sqlite'),evidence=PROOF,assets=sha(W/'assets.json'),restore=sha(W/'restore.json'),
        source=b,source_since=phases(q)[0]['phase']['until'],cutoff=clock.isoformat(),created=clock.isoformat(),expires=(clock+timedelta(hours=2)).isoformat(),
        run='mac-'+uuid.uuid4().hex,attempt=1,reports=REPORT,site=SITE,observed=v[:3])
    plan['id']=key(plan)
    write(PLAN,plan)
    print('prepared',plan['id'])
def mac_claim(s,p):
    authority=GitAuthority(s)
    ledger=Ledger(authority,lambda b:approve(p,b))
    h,ptr,state=authority.read()
    check(ptr==parent() and window_state({**state,'owner':None},p['window'])=='claim','delivery_only')
    b=binding(p)
    if state.get('owner'):
        check(state['owner']==b and s.get('git/commits/'+h)['parents'][0]['sha']==BASE,'occupied')
        token=(h,state['generation'],b)
    else:
        check(h==BASE and not LOCK.exists(),'stale_control')
        write(W/'intent.json',dict(binding=b,generation=state.get('generation',0)+1,expected=h))
        token=ledger.claim(h,ptr,b)
    check(token and (not LOCK.exists() or read(LOCK)==list(token)),'claim_mismatch')
    write(LOCK,list(token))
    held(s,p)
    return ledger,token
def held(s,p):
    token=read(LOCK)
    h,parent_now,state=GitAuthority(s).read()
    check([h,state['generation'],state.get('owner')]==token and parent_now==parent() and approve(p,token[2]),'lost_owner')
def formal_context(p,ledger):
    return RunContext('mac-formal',ledger,A,T,BASE,p['pointer_commit'],p['version'],p['parent'],p['id'],p['window'],p['run'],1,F,now,Client,Cache(F,[]))

def increment(db,ctx,scope):
    tag=TAG
    client=Client(ctx.run+'-refresh',budget=90,allowed_hosts=set(HOSTS)|{'www.fotmob.com'},storage_root=F)
    live=Evidence(db,scope,client,tag)
    supplement=read(session('648f')/'supplement.json')
    due,queue=claim_due(db,scope)
    def inputs():
        # Accept original responses only, not the personal engine's parsed facts.
        for r in supplement['captures']:
            if r['http_status']!=200 or r['status']!='SUCCESS':continue
            body=safe(R/'private/objects',r['sha256']).read_bytes()
            check(hashlib.sha256(body).hexdigest()==r['sha256'],'capture_digest')
            yield dict(r,asset=tag),body
            url=r['url']
            if '/teams/' in url and '/fixtures' in url:
                native=url.split('/teams/')[1].split('/')[0]
                native=native.split('-')[0]
                # Redirect final URL can have a slug instead of the native id.
                payload=team(body.decode(),native) if native.isdigit() else None
                if payload:
                    live.national[native]=len(payload['fixtures'].get('allFixtures',[]))
                    hints=[m for m in directories(body.decode(),'FotMob',native,scope.end,live.health) if scope.start<=m['date']<=scope.end]
                    scan(db,'national',native,scope,r['sha256'],hints,'allFixtures' in payload['fixtures'] and bool(hints or payload['fixtures'].get('hasNoFixtures') is True))
        for raw,uid in db.execute("SELECT subject,id FROM wl_gap WHERE kind='fetch' AND state='OPEN' AND reason='budget'").fetchall():
            url=json.loads(raw)
            records={r['url']:r for r in supplement['captures']}
            for _ in range(5):
                r=records.get(url)
                if not r:break
                if r['http_status']==200 and r['status']=='SUCCESS':
                    db.execute("UPDATE wl_gap SET state='CLOSED' WHERE id=?",(uid,));break
                from urllib.parse import urljoin
                url=urljoin(url,r['headers'].get('location') or r['headers'].get('Location') or '')
        # Re-evaluate still-current, independently verified national directories
        # at this cutoff only if their Madrid day and original response agree.
        last=db.execute("SELECT subject,proof,items,stamp FROM wl_scan WHERE kind='national' AND verified=1 AND stamp<? ORDER BY stamp DESC",(scope.stamp,)).fetchall()
        checked=set(live.national)
        for subject,proof,items,stamp in last:
            if subject in checked or datetime.fromisoformat(stamp).astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()!=scope.end:continue
            checked.add(subject)
            if db.execute("SELECT 1 FROM wl_scan WHERE kind='national' AND subject=? AND stamp=?",(subject,scope.stamp)).fetchone():continue
            path=safe(R/'private/objects',proof)
            if not path.is_file() or sha(path)!=proof:continue
            rows=[m for m in directories(path.read_text(),'FotMob',subject,scope.end,live.health) if scope.start<=m['date']<=scope.end]
            if rows==json.loads(items) and not any(r['date']==scope.end for r in rows):
                scan(db,'national',subject,scope,proof,rows,True)
                live.national[subject]=len(rows)
        # Same Madrid day. Only refresh clubs, and any fixtures crossing the cutoff.
        for club in read(PLAN)['clubs']:
            for kind in ('fixtures','squad'):
                item=live.request('https://www.fotmob.com/teams/'+str(club)+'/'+kind,'refresh_'+kind)
                if not item:continue
                yield item
                if kind=='fixtures':
                    raw=item[1].decode()
                    rows=[m for m in directories(raw,'FotMob',club,scope.end,live.health) if scope.start<=m['date']<=scope.end]
                    if rows:
                        live.calendar[str(club)]=rows
                        scan(db,'club',str(club),scope,item[0]['sha256'],rows,'allFixtures' in team(raw,club)['fixtures'])
                        for m in rows:
                            if m['date']==scope.end and m['catalog_completed']:
                                match=live.request(m['url'],'new_match')
                                if match:yield match
        live.health['due_urls_reviewed']=len(queue)
        for url,tasks in queue.items():
            if url in live.seen or client.calls>=client.budget:continue
            recent=db.execute('SELECT max(acquired) FROM wl_response WHERE url=?',(url,)).fetchone()[0]
            if recent and recent>=read(PLAN)['source_since']:continue
            if any(db.execute('SELECT 1 FROM wl_retry WHERE id=? AND next_try<=?',(task[0],scope.stamp)).fetchone() for task in tasks):
                pair=live.request(url,'due_detail')
                if pair:yield pair
    result=execute_phase(db,scope,live,inputs(),now,1,atomic=True)
    ctx.objects.capture(client.records,F)
    return dict(phase=result,captures=client.records)

def stage(s,p,ledger):
    held(s,p)
    F.mkdir(exist_ok=True)
    ctx=formal_context(p,ledger)
    q=session('77f3')
    old=phases(q)
    path=F/'formal.sqlite'
    if not path.exists():
        tmp=F/'accept.sqlite'
        if tmp.exists():check(verifydb(tmp)==read(q/'freeze.json')['new'],'partial')
        else:snapshot(q/'frozen.sqlite',tmp)
        check(verifydb(tmp)==read(q/'freeze.json')['new'],'equivalence')
        with closing(sqlite3.connect(tmp)) as db,db:
            db.execute('PRAGMA secure_delete=ON')
            db.execute('DROP TABLE IF EXISTS wl_batch')
            db.execute('DROP TABLE IF EXISTS wl_local_binding')
            for table in ['wl_phase','daily_outcome']:
                db.execute('DELETE FROM '+table+' WHERE run=?',(p['source']['run'],))
        tmp.replace(path)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        receipts=[]
        for src in old:
            r=src['phase']
            def accept():
                return dict(accepted_at=now().isoformat(),basis='verified frozen snapshot',source_run=r['run'],
                    source_digest=key(src),stage=r['phase'],changes=r['changes'],delta=r['delta'],
                    tasks=key(r['gaps']),until=r['until'],proof=p['restore'],capture_count=len(src['captures']))
            receipts.append(batch(db,ctx,r['phase'],[p['candidate'],key(src)],accept))
        scope=RunScope('incremental',read(R/'private/input.json')['season_start'],datetime.fromisoformat(p['cutoff']),ctx.parent,ctx.run)
        def refresh():
            return increment(db,ctx,scope)
        item=batch(db,ctx,'incremental',[p['cutoff'],sha(session('648f')/'supplement.json')],refresh)
        extra=item['result']['phase']
        records=item['result']['captures']
        check(verify_chain(db,ctx)[0]==3,'formal_chain')
        check(not extra['delta']['disappeared'] and not extra['gaps']['disappeared'],'lost')
        closed=[i for i in read(session('648f')/'supplement-check.json')['checked_gaps'] if db.execute("select state from wl_gap where id=?",(i,)).fetchone()[0]=='CLOSED']
        check(len(closed)==10,'supplement_incomplete')
        check(extra['directories']==6,'directory')
        db.execute('CREATE TABLE IF NOT EXISTS mac_recovery_assets(asset TEXT PRIMARY KEY,release_tag TEXT,manifest TEXT)')
        for a, in db.execute("SELECT DISTINCT asset FROM wl_response WHERE asset LIKE 'mac-%' OR asset=?",(TAG,)):
            db.execute("INSERT OR IGNORE INTO mac_recovery_assets VALUES(?,?,?)",(a,TAG,'map.json.gz' if a!=TAG else ctx.run+'.zip'))
        db.commit()
        pending=db.execute("SELECT count(*) FROM wl_gap WHERE state='OPEN'").fetchone()[0]
        conflicts=db.execute("SELECT count(*) FROM wl_gap WHERE state='OPEN' AND reason IN ('prior_minutes','status_conflict','disputed','authorization')").fetchone()[0]
        with closing(readonly(basepath())) as base:
            net=difference(facts(base),facts(db))
        verified=read(W/'restore.json')['delta']['added']
        check(not net['disappeared'] and all(net['added'].get(k)==v for k,v in verified.items()),'fact_mismatch')
        br=bridge(R/'private/prior',db,extra['coverage'])
        write(F/'bridge.json',br)
        check(len(br['old_opportunities'])==84,'bridge')
        management=dict(db.execute("SELECT state,count(*) FROM wl_gap WHERE kind='management' GROUP BY state"))
    held(s,p)
    # with_audits' context adapter explicitly accepts only mac-copy. Use its exact
    # audit implementation and outcome writer with the real formal context.
    if (F/'audit.json').exists():audit=read(F/'audit.json')
    else:
        captures=records+[dict(x,path='objects/'+x['sha256']) for x in read(session('648f')/'supplement.json')['captures'] if x.get('path')]
        captures+=[dict(x,path='objects/'+x['sha256']) for a in old for x in a['captures'] if x.get('path')]
        for r in captures:
            if r.get('path') and r['path'].startswith('objects/'):
                loc=F/r['path']
                if not loc.exists():loc.write_bytes((R/'private'/r['path']).read_bytes())
                check(sha(loc)==r['sha256'],'audit_source')
        audit,more=run_audits(path,F/'audits',captures,(scope.until-timedelta(days=4)).date().isoformat(),
                             (scope.until+timedelta(days=1)).date().isoformat(),ctx)
        audit['audit_tool_commit']=A
        check(not audit['operational_errors'],'audit')
        ctx.objects.capture(more,F)
        write(F/'audit-records.json',more)
        write(F/'audit.json',audit)
    from squad_pipeline.workload import ENGINE
    phases_out=[dict(x['result'],phase=x['phase'],network=old[i]['phase']['network'],directories=old[i]['phase']['directories']) for i,x in enumerate(receipts)]
    phases_out.append(extra)
    rec=dict(engine=ENGINE,run=p['run'],app=A,parent=p['parent'],phases=phases_out,delta=net,pending=pending,conflicts=conflicts,
             collection='PARTIAL' if any(k.startswith('failed:') for k in extra['network']) else 'COMPLETE',
             coverage_complete=all(x['complete'] for x in extra['coverage']),management=management,closed_fetch=closed,
             chain=key(item),origin='mac-formal',accepted=receipts)
    result=dict(club_recovery=rec,audits=audit,club_exit=0 if rec['coverage_complete'] else 2)
    if not (F/'daily-outcome.json').exists():save(path,F,result,ctx)
    write(F/'result.json',result)
    UP.mkdir(exist_ok=True)
    target=UP/'candidate.sqlite'
    if not target.exists():snapshot(path,target)
    check(verifydb(target)==verifydb(path),'freeze')
    with closing(readonly(target)) as db:check(verify_chain(db,ctx)[0]==3,'snapshot_chain')
    data=target.read_bytes()
    check(not any(v in data for v in (b'/Users/',b'mac-copy',b'isolated-')),'local_marker')
    report=dict(recovery_or_retry_actions={},snapshot_publication={'published':False})
    supplement(report,basepath(),target,result,origin='mac-formal')
    report['preservation']=validate_monotonic(basepath(),target)
    report['candidate']=sha(target)
    write(F/'verified.json',report)
    print(report['match_counts']['TOTAL'],rec['management'],extra['network'],pending)
    seal(s,p,records)
def seal(s,p,records):
    held(s,p)
    path=W/(p['run']+'.zip')
    if not path.exists():
        tmp=path.with_suffix('.part')
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for file in (PLAN,LOCK,F/'verified.json',F/'result.json',F/'daily-outcome.json',F/'bridge.json',F/'audit-records.json'):
                z.write(file,file.name)
            z.writestr('records.json',dump(records))
            seen=set()
            for x in records+read(F/'audit-records.json'):
                if not x.get('path') or x['sha256'] in seen:continue
                seen.add(x['sha256'])
                item=F/'objects'/x['sha256']
                check(sha(item)==x['sha256'],'object')
                if not (R/'private/objects'/item.name).exists():z.write(item,'objects/'+item.name)
            for file in (F/'audits').rglob('*.json'):z.write(file,str(file.relative_to(F)))
        tmp.replace(path)
    rel=s.get('releases/tags/'+TAG)
    saved=next((x for x in rel['assets'] if x['name']==path.name),None)
    def upload(f,h):return s.upload(rel['id'],f)
    a=ensure_object(path,lambda h:saved,upload,lambda v:download(s,v,W/'isolated'/path.name))
    with zipfile.ZipFile(W/'isolated'/path.name) as z:check(z.testzip() is None,'archive')
    write(F/'evidence.json',{k:a[k] for k in ['name','size','id','digest']})
    print('evidence verified',a['id'])
def commit(s,p,fence):
    target=UP/'candidate.sqlite'
    compressed=UP/'database.sqlite.gz'
    check(not (F/'publishing.json').exists(),'reconcile_first')
    check(sha(target)==read(F/'verified.json')['candidate'],'unverified_candidate')
    check(s.get('releases/assets/'+str(read(F/'evidence.json')['id']))['digest']==read(F/'evidence.json')['digest'],'evidence')
    if not compressed.exists():pack(target,compressed)
    boundary(s,True);held(s,p)
    write(F/'publishing.json',dict(time=now().isoformat(),expected=fence[1][0],candidate=sha(target)))
    h,pointer,m=publish_with_export_preflight(s,target,compressed,fence[1][0],A,UP,roster_day(),acceptance=False,fence=fence)
    write(F/'published.json',dict(head=h,pointer=pointer,manifest=m))
    print('generation',pointer['generation'],h)
def promoted(s,p):
    head,ptr,state=GitAuthority(s).read()
    row=state['completed'][p['window']]
    check(not state.get('owner') and row['owner']==binding(p) and row['proof']==read(F/'verified.json')['candidate']
          and ptr['generation']==parent()['generation']+1 and ptr['previous']==parent()['current']
          and ptr['current']['database']['sha256']==row['proof'] and ptr['current']['parent_head']==read(LOCK)[0]
          and ptr['current']['code_commit']==A,'promotion')
    check(s.get('git/commits/'+head)['parents'][0]['sha']==read(LOCK)[0],'commit')
    return head,ptr
def deliver(s,p):
    boundary(s)
    h,ptr=promoted(s,p)
    source=UP/'candidate.sqlite'
    from squad_pipeline.cloud.all_match_export import export_all_matches
    pointer=dict(ptr,dataset_ref='main')
    if not (UP/'site/data/manifest.json').exists():export_all_matches(source,UP/'site',h,pointer,roster_day(),False)
    m=validate_export(source,UP/'site',pointer,h)
    ui=pair(E,A,UP/'site/data',pointer,h,F)
    check(ui['accepted'],'render')
    browser=read(UP/'site/data/browser.json')
    for period in browser['workload']:
        for v in period['players'].values():
            check(set(v['windows'])=={'7','14','28'} and all(k['total']==k['club']+k['national'] for k in v['windows'].values()),'projection')
    site=s.branch('site')
    if site==SITE:
        tr=transport(s,F/('transport-'+uuid.uuid4().hex),A,h)
        site=tr['commit']
    check(s.get('git/commits/'+site)['parents'][0]['sha']==SITE,'unexpected_site')
    for n in ('data/manifest.json','data/browser.json','publication.json'):
        raw=subprocess.check_output(['gh','api','--method','GET','-H','Accept: application/vnd.github.raw+json','repos/'+D+'/contents/'+n+'?ref='+site])
        if n=='publication.json':
            pub=json.loads(raw)
            check(pub['data_commit']==h and pub['version']==m['version'] and pub['code_commit']==A,'publication')
        else:check(raw==(UP/'site'/n).read_bytes(),'site bytes')
    check(s.branch('site')==site and s.head()==(h,ptr),'delivery drift')
    write(F/'site.json',dict(commit=site,publication=pub,manifest=m,ui=ui,records=sum(map(len,browser['records'].values()))))
    print('site',site,ui['render'])
def report(s,p):
    boundary(s)
    h,ptr=promoted(s,p)
    transport_info=read(F/'site.json')
    check(s.branch('site')==transport_info['commit'] and s.branch('production-reports')==REPORT,'newer_receipt')
    record=read(F/'verified.json')
    record.update(run_id=p['run'],run_attempt=1,started_at=read(F/'verified.json')['recovery_or_retry_actions']['club_recovery']['accepted'][0]['result']['accepted_at'],
        finished_at=now().isoformat(),execution_origin='mac-formal',formal_ingestion=True,application_code_commit=A,
        control=p,window=p['window'],before=parent()['current'],after=ptr['current'],status='PUBLISHED_PARTIAL_COVERAGE',
        snapshot_publication=dict(published=True,head=h,generation=ptr['generation']),transport=transport_info,
        deployment='PENDING_INDEPENDENT_PAGES',publishable=True,evidence=read(F/'evidence.json'))
    raw=(dump(record)+'\n').encode()
    root='reports/production/'
    files={root+k+'.json':raw for k in ['latest','runs/'+p['run'],'attempts/'+p['run']+'-1']}
    check(s.head()==(h,ptr) and s.branch('production-reports')==REPORT,'receipt_parent')
    blob=s.api('POST',s.base+'/git/blobs',dict(content=base64.b64encode(raw).decode(),encoding='base64'))
    tree=s.api('POST',s.base+'/git/trees',dict(base_tree=s.get('git/commits/'+REPORT)['tree']['sha'],
         tree=[dict(path=k,mode='100644',type='blob',sha=blob['sha']) for k in files]))
    commit_id=s.api('POST',s.base+'/git/commits',dict(message='report: '+p['run']+' attempt 1',parents=[REPORT],tree=tree['sha']))['sha']
    s.api('PATCH',s.base+'/git/refs/heads/production-reports',dict(sha=commit_id,force=False))
    check(s.branch('production-reports')==commit_id,'report_ref')
    for path in files:check(s.get('contents/'+path+'?ref='+commit_id)['sha']==blob['sha'],'report_path')
    check(base64.b64decode(s.get('git/blobs/'+blob['sha'])['content'])==raw,'report_readback')
    print('reports',commit_id,len(raw))
    write(F/'receipt.json',dict(commit=commit_id,digest=hashlib.sha256(raw).hexdigest()))

def main(cmd,apply):
    if cmd=='backup':return backup()
    s=Store()
    if cmd=='inputs':return external(s,read(P/'input-2c4a.json')['assets'])
    if cmd=='restore-check':return restore(s)
    if cmd=='inspect':
        print(s.head()[0],active(s),code(E))
        return
    check(apply,'explicit_apply_required')
    if cmd=='preserve':return preserve(s)
    if cmd=='prepare':return prepare(s)
    p=read(PLAN)
    if cmd in ('stage','commit'):
        boundary(s,True)
        check(approve(p,binding(p)),'approval')
        fence=mac_claim(s,p)
        if cmd=='stage':return stage(s,p,fence[0])
        return commit(s,p,fence)
    if cmd=='deliver':return deliver(s,p)
    if cmd=='report':return report(s,p)
    raise ValueError('unsupported_action')
if __name__=='__main__':
    os.umask(0o077)
    with (W/'control.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        main(sys.argv[1] if len(sys.argv)>1 else 'inspect',sys.argv[2:]==['--apply'])
