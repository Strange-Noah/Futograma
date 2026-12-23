"""Time-limited macOS foreground and launchd operator. Never changes software pins."""
from pathlib import Path
import sys,os,subprocess,json,hashlib,base64,gzip,zipfile,re,time,uuid,sqlite3,fcntl
from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from contextlib import closing
C=Path(__file__).resolve().parents[2]
W=C.parent
E=W/'app'
ID='CUR-20261223-002'
AUTH='1ccb826878a662d86c160c95617954a3ccab0052'
TAG='cur-recovery-20261223-002'
A='2c4a30c1c5d26ac7c1ae3d15af2fffc6ed829c0d'
T='4107241793b92ed616e3fc56e735834f794fd5dd'
REPO='Strange-Noah/Futograma'
D=REPO+'-data'
def check(ok,msg):
    if not ok: raise ValueError(msg)
def git(root,*args):
    return subprocess.check_output(['git',*args],cwd=root,text=True).strip()
def code(root):
    return git(root,'rev-parse','HEAD','HEAD^{tree}').splitlines()
def guardpath(path):
    check(path.resolve()==path and path.is_dir() and not path.stat().st_mode&0o077 and path.stat().st_uid==os.getuid(),'unsafe_root')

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
def download(s,a,path):
    if not path.exists():
        tmp=path.with_name(uuid.uuid4().hex+'.part')
        s.download(a['id'],tmp)
        check(tmp.stat().st_size==a['size'] and sha(tmp)==a['digest'][7:],'asset_download')
        tmp.replace(path)
    check(path.stat().st_size==a['size'] and sha(path)==a['digest'][7:],'download_mismatch')
    return sha(path)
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
from squad_pipeline.workload import ENGINE
from squad_pipeline.workload import gaps
from squad_pipeline.workload.repository import DDL
from squad_pipeline.cloud.all_match_export import export_all_matches
from urllib.parse import urlsplit
TZ=ZoneInfo('Asia/Shanghai')
def authorize(s):
    h=s.branch('communication',False)
    j=json.loads(s.file('current-season/STATUS.json',h,False))
    t=j['tasks'][ID]
    check(j['next_task']==ID and t['version']==1 and t['instruction_commit']==AUTH and t['status'] in ('READY','RUNNING','CHECKPOINT'),'revoked')
    for k in ['instruction','decision']:
        path='current-season/'+t[k]
        check(s.file(path,h,False)==s.file(path,AUTH,False),'changed '+k)
    return h

def guard(s):
    global PUB
    PUB=s.branch('main',False)
    check(ROOT==E and code(E)==[A,T] and not git(E,'status','--porcelain'),'engine')
    check(not git(C,'status','--porcelain') and code(C)==read(W/'state/pin-final.json'),'control')
    check(sys.version_info[:2]==(3,14) and not sys.flags.optimize,'python')
    guardpath(W)
    v=parallel(lambda fn:fn(),[lambda:authorize(s),lambda:queues(s,True),lambda:queues(s,False),
        lambda:gate(s),lambda:s.api('GET','/user')['login'],lambda:s.branch('production-reports'),lambda:s.branch('site')])
    check(v[4]=='Strange-Noah','actor')
    return v

def in_term(clock):
    return '2026-12-23'<=clock.astimezone(TZ).date().isoformat()<'2026-12-27'

def cache_parent(s,ptr):
    cur=ptr['current']
    target=W/'cache'/(str(ptr['generation'])+'.sqlite')
    if not target.exists():
        z=target.with_suffix('.gz')
        if not z.exists():s.download(cur['asset_id'],z)
        check(sha(z)==cur['compressed']['sha256'],'compressed')
        unpack(z,target)
    inspect(target,cur['database'])
    return target

def restore_delta(parent,archive,dest):
    with zipfile.ZipFile(archive) as z:
        m=json.loads(z.read('boundary.json'))
        check(m['parent']==sha(parent) and m['pages']==sorted(set(m['pages'])),'delta base')
        check(0<m['length']<1900000000 and all(0<=i*4096<m['length'] for i in m['pages']),'page number')
        if dest.exists():
            check(sha(dest)==m['after'],'existing boundary')
            return dest
        b=bytearray(parent.read_bytes())
        with z.open('pages') as f:
            for i in m['pages']:
                block=f.read(4096)
                check(len(block)==4096,'short page')
                b[i*4096:(i+1)*4096]=block
            check(not f.read(1),'extra page')
        tmp=dest.with_name(uuid.uuid4().hex+'.part')
        tmp.write_bytes(b[:m['length']])
        inspect(tmp,{'sha256':m['after']})
        tmp.replace(dest)
        return dest

def retained_boundary(s,ptr,state,src):
    latest=s.branch('production-reports')
    info=s.get('contents/reports/production/latest.json?ref='+latest)
    report=json.loads(base64.b64decode(s.get('git/blobs/'+info['sha'])['content']))
    row=state.get('completed',{}).get(report.get('window'))
    if not row or report.get('status')!='WINDOW_COMPLETE_NO_CHANGE' or report['after']!=ptr['current']:return src
    check(row['owner']['run']==report['run_id'] and report['control']['task']==ID,'boundary owner')
    a=report['evidence']
    folder=W/'state'/report['window']
    folder.mkdir(exist_ok=True)
    source=folder/'readback.zip'
    download(s,a,source)
    with zipfile.ZipFile(source) as z:
        check(key(json.loads(z.read('verified.json')),a)==row['proof'],'ledger proof')
    candidate=folder/'update/candidate.sqlite'
    return restore_delta(src,source,candidate if candidate.exists() else folder/'restored.sqlite')

def old_chain(db):
    rows=db.execute('select * from wl_batch order by seq').fetchall()
    if not rows:return []
    binding=json.loads(rows[0][-1])['binding']
    prev=binding['parent']
    for i,(seq,identity,parent,digest,raw) in enumerate(rows,1):
        r=json.loads(raw)
        check(r['binding']==binding and seq==i==r['seq'] and r['prev']==parent==prev and digest==key(r) and identity==key(binding,r['phase']),'old_chain')
        prev=digest
    return [list(x) for x in rows]

def short(url):
    return re.sub(r'(/players/\d+)/[^/]+$',r'\1',url)
class Indexed(Evidence):
    def __init__(self,*args):
        super().__init__(*args)
        self.index={}
        self.hits={}
        for url,h,stamp,asset in self.db.execute("SELECT url,digest,acquired,asset FROM wl_response ORDER BY acquired"):
            if stamp and self.scope.until-datetime.fromisoformat(stamp)<timedelta(hours=24):
                self.index[short(url)]=(url,h,stamp,asset)
    def request(self,url,kind):
        if url in self.seen:return
        hit=self.index.get(short(url))
        if hit and kind in ('due_detail','national_match','match_detail','player_history') and '/fixtures' not in url:
            original,h,stamp,asset=hit
            path=W/'cache/objects'/h
            if path.is_file() and sha(path)==h:
                self.hits[url]=h
                self.seen.add(url);self.done.add(url)
                self.health['reused:'+kind]+=1
                return dict(url=original,sha256=h,acquired_at=stamp,asset=asset),path.read_bytes()
        if self.client.calls%20==0:print('network',self.client.calls,kind,len(self.hits),flush=True)
        return super().request(url,kind)

from http.client import IncompleteRead
class Resumable(Client):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.previous={}
        self.reused=0
        log=self.output_dir/'http_requests.jsonl'
        if log.exists():
            for line in log.read_text().splitlines():
                r=json.loads(line)
                path=(self.root/r['path']).resolve()
                check(r['run_id']==self.run_id and path.is_relative_to(self.root) and sha(path)==r['sha256'],'replay')
                self.records.append(r)
                if r['http_status'] in (200,301,302,303,307,308) and r['size']<=6000000:
                    self.previous[r['url']]=r
    def _request(self,*a,**kw):
        try:return super()._request(*a,**kw)
        except IncompleteRead as e:raise OSError('incomplete response') from e
    def raw(self,url,purpose,conditional=True):
        if url in self.previous:
            r=self.previous[url]
            self.reused+=1
            return r,(self.root/r['path']).read_bytes()
        return super().raw(url,purpose,conditional)

def supplement_phase(db,ctx,p,scope,live):
    import importlib.util
    spec=importlib.util.spec_from_file_location('mac_coverage',C/'ops/cloud/mac_coverage.py')
    adapter=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    daily=W/'state'/p['daily']
    base=W/'cache/objects'
    for path in (daily/'objects').iterdir():
        if re.fullmatch('[0-9a-f]{64}',path.name) and not (base/path.name).exists():
            check(sha(path)==path.name,'object integrity')
            import shutil
            shutil.copyfile(path,base/path.name)
    metrics=adapter.metric(db,scope)
    proposal=adapter.plan(db,scope,base)
    review=adapter.fixture_review(db,scope,base,base)
    aliases=adapter.apply_catalog(db,review)
    ids=adapter.accept(db,proposal)
    pending=adapter.metric(db,scope)['pending']
    added=adapter.absences(db,scope,base,base,pending)
    check(not adapter.plan(db,scope,base)['tasks'],'duplicate management')
    check(not adapter.absences(db,scope,base,base,pending),'duplicate absence')
    touched={t['player'] for t in proposal['tasks']}
    by_match=set()
    for uid,raw in db.execute("SELECT id,subject FROM wl_gap WHERE kind='management' AND reason='match_day' AND state='OPEN'"):
        mid,pid=json.loads(raw)
        if pid in touched:by_match.add(mid)
    # Reuse stored fixture claims immediately for a new management proof.
    # An interval change invalidates the old prerequisite, never its attempt history.
    for mid in by_match:
        for uid,raw in db.execute("SELECT id,subject FROM wl_gap WHERE kind='management' AND reason='match_day' AND state='OPEN' AND json_extract(subject,'$[0]')=?",(mid,)):
            if json.loads(raw)[1] in touched:
                db.execute('UPDATE wl_gap SET dependency=? WHERE id=?',(key('effective management',mid,ids),uid))
    daily_meta=read(daily/'result.json')['club_recovery']['phases'][-1]
    live.calendar={str(x['club']):{} for x in daily_meta['coverage'] if x['catalog_proof']}
    live.health['prior_calendar_proofs']=len(live.calendar)
    live.national=daily_meta['national_calendar']
    result=execute_phase(db,scope,live,(),now,1,atomic=True)
    result['replayed_from']=p['daily']
    result['reuse_count']=len(by_match)
    result['budget_exhausted']=False
    result['response_bytes']=0
    report=dict(plan=proposal,events=ids,aliases=aliases,review=review,absence_facts=added,
                before=metrics,after=adapter.metric(db,scope),replayed=sorted(by_match))
    write(F/'coverage-proof.json',report)
    print('coverage',len(ids),len(aliases),len(added),len(by_match),flush=True)
    return dict(phase=result,captures=[])

def collect(db,ctx,p,scope):
    client=Resumable(ctx.run,budget=1800,allowed_hosts=set(HOSTS)|{'www.fotmob.com'},storage_root=F)
    live=Indexed(db,scope,client,TAG)
    if p.get('precursor'):
        import importlib.util
        spec=importlib.util.spec_from_file_location('mac_revisit',C/'ops/cloud/mac_revisit.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        daily=read(W/'state'/p['daily']/'result.json')['club_recovery']['phases'][-1]
        live.calendar={str(x['club']):{} for x in daily['coverage'] if x['catalog_proof']}
        live.national=daily['national_calendar']
        docs=list(module.retained(db,W/'cache/objects',scope.stamp))
        check(docs and len(live.calendar)==len(p['clubs']),'no retained evidence')
        write(F/'inputs.json',[r for r,b in docs])
        live.health['retained_national']=len(docs)
        phase=execute_phase(db,scope,live,docs,now,1,atomic=True)
        phase.update(replayed_from=p['precursor'],reuse_count=len(docs),budget_exhausted=False,response_bytes=0)
        return dict(phase=phase,captures=[])
    if p.get('daily'):return supplement_phase(db,ctx,p,scope,live)
    result=execute_phase(db,scope,live,iter(live),now,1,atomic=True)
    result['reuse_count']=len(live.hits);result['resumed']=client.reused;result['calls']=len(client.records)
    result['response_bytes']=sum((F/x['path']).stat().st_size for x in client.records if x.get('path'))
    result['budget_exhausted']=client.calls>=client.budget
    check(result['directories']==len(p['clubs']) and not result['delta']['disappeared'],'daily_incomplete')
    ctx.objects.capture(client.records,F)
    write(F/'hits.json',live.hits)
    return dict(phase=result,captures=client.records)

def stage(ctx,p,src):
    path=F/'work.sqlite'
    if not path.exists():
        seed=src
        if p.get('daily'):
            day=W/'state'/(p.get('precursor') or p['daily'])
            daily=read(day/'verified.json')
            seed=day/'update/candidate.sqlite'
            check(sha(seed)==daily['candidate'] and sha(day/'readback.zip')==read(day/'evidence.json')['digest'][7:],'verified seed')
            with closing(readonly(seed)) as one,closing(readonly(src)) as two:
                check(fingerprints(one)['business']==fingerprints(two)['business'],'seed mismatch')
        elif p.get('boundary'):
            seed=W/p['boundary']
            check(seed.resolve().is_relative_to(W/'state') and sha(seed)==p['boundary_sha'],'seed')
        snapshot(seed,F/'copy.sqlite')
        with closing(sqlite3.connect(F/'copy.sqlite')) as db:
            write(F/'parent-chain.json',old_chain(db))
            db.execute('delete from wl_batch')
            db.commit();db.executescript(DDL);gaps.migrate(db);db.commit()
        (F/'copy.sqlite').replace(path)
    scope=RunScope('incremental' if p.get('daily') else 'daily',p['start'],datetime.fromisoformat(p.get('evidence_cutoff',p['cutoff'])),ctx.parent,ctx.run,tuple(p['clubs']))
    with closing(sqlite3.connect(path)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        i=batch(db,ctx,scope.mode,[p['plan']],lambda:collect(db,ctx,p,scope))
        check(verify_chain(db,ctx)[0] in (1,2),'chain')
        phase=i['result']['phase'];records=i['result']['captures']
        import importlib.util
        spec=importlib.util.spec_from_file_location('mac_identity_review',C/'ops/cloud/mac_identity_review.py')
        screening=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(screening)
        with closing(readonly(src)) as parent:
            prior=facts(parent)
        def review():
            item=screening.screen(db,prior,scope,phase)
            return dict(review=item,phase=phase)
        decision=batch(db,ctx,'identity_review',[key(i),key(prior)],review)
        phase=decision['result']['phase']
        write(F/'identity-review.json',decision['result']['review'])
        check(verify_chain(db,ctx)[0]==2,'review chain')
        write(F/'records.json',records)
        db.execute('INSERT OR IGNORE INTO mac_recovery_assets VALUES(?,?,?)',(ctx.run,TAG,ctx.run+'.zip'))
        db.commit()
        print('phase',phase['network'],phase['changes'],flush=True)
    if not (F/'audit.json').exists():
        audit,more=run_audits(path,F/('audits-'+uuid.uuid4().hex),records,(scope.until-timedelta(days=4)).date().isoformat(),
                              (scope.until+timedelta(days=1)).date().isoformat(),ctx)
        audit['audit_tool_commit']=A
        ctx.objects.capture(more,F)
        write(F/'audit-records.json',more);write(F/'audit.json',audit)
    audit=read(F/'audit.json')
    check(not audit['operational_errors'],'audit')
    with closing(readonly(src)) as parent,closing(readonly(path)) as db:
        net=difference(facts(parent),facts(db))
        check(not net['disappeared'] and db.execute('pragma foreign_key_check').fetchone() is None,'facts')
        pending=db.execute("SELECT count(*) FROM wl_gap WHERE state='OPEN'").fetchone()[0]
        conflicts=db.execute("SELECT count(*) FROM wl_gap WHERE state='OPEN' AND reason IN ('prior_minutes','status_conflict','disputed','authorization')").fetchone()[0]
        changed=fingerprints(parent)['business']!=fingerprints(db)['business']
    rec=dict(engine=ENGINE,run=ctx.run,app=A,parent=ctx.parent,phases=[phase],delta=net,pending=pending,conflicts=conflicts,
             collection='PARTIAL' if phase['budget_exhausted'] or any(k.startswith('failed:') for k in phase['network']) else 'COMPLETE',
             coverage_complete=all(x['complete'] for x in phase['coverage']),chain=key(decision),origin='mac-formal')
    result=dict(club_recovery=rec,audits=audit,club_exit=0 if rec['coverage_complete'] else 2)
    if not (F/'daily-outcome.json').exists():save(path,F,result,ctx)
    write(F/'result.json',result)
    UP.mkdir(exist_ok=True)
    target=UP/'candidate.sqlite'
    if not target.exists():snapshot(path,target)
    with closing(readonly(target)) as db:
        check(verify_chain(db,ctx)[0]==2 and db.execute('pragma integrity_check').fetchone()[0]=='ok','freeze')
    report=dict(recovery_or_retry_actions={},snapshot_publication={'published':False},business_changed=changed)
    supplement(report,src,target,result,origin='mac-formal')
    report['preservation']=validate_monotonic(src,target)
    report['candidate']=sha(target)
    write(F/'verified.json',report)
    print('audited',changed,report['match_counts']['TOTAL'],flush=True)

def seal(s,p,src):
    out=F/(p['run']+'.zip')
    if not out.exists():
        tmp=out.with_suffix('.part')
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for f in list(F.glob('*.json'))+list(F.glob('audits-*/*.json')):
                z.write(f,f.relative_to(F))
            for path in (F/'objects').iterdir():
                check(sha(path)==path.name,'object')
                z.write(path,'objects/'+path.name)
            if not read(F/'verified.json')['business_changed']:
                db=UP/'candidate.sqlite'
                with src.open('rb') as a,db.open('rb') as b:
                    changed=[];i=0
                    with z.open('pages','w') as delta:
                        while chunk:=b.read(4096):
                            if a.read(4096)!=chunk:
                                changed.append(i);delta.write(chunk)
                            i+=1
                    z.writestr('boundary.json',dump(dict(parent=sha(src),after=sha(db),length=db.stat().st_size,pages=changed)))
        tmp.replace(out)
    rel=s.get('releases/tags/'+TAG,opt=True)
    if not rel:
        rel=s.api('POST',s.base+'/releases',dict(tag_name=TAG,name=ID+' evidence',target_commitish=BASE,prerelease=True,make_latest='false'))
    saved=next((x for x in rel['assets'] if x['name']==out.name),None)
    dest=F/'readback.zip'
    a=ensure_object(out,lambda h:saved,lambda f,h:s.upload(rel['id'],f),lambda v:download(s,v,dest))
    with zipfile.ZipFile(dest) as z:
        check(z.testzip() is None,'zip')
        if 'boundary.json' in z.namelist():
            m=json.loads(z.read('boundary.json'))
            check(sha(src)==m['parent'],'base')
            b=bytearray(src.read_bytes())
            with z.open('pages') as diff:
                for i in m['pages']:b[i*4096:(i+1)*4096]=diff.read(4096)
            check(hashlib.sha256(b[:m['length']]).hexdigest()==m['after'],'boundary')
    write(F/'evidence.json',{k:a[k] for k in ['name','size','id','digest']})

def finish(s,p,ptr,h):
    rep=read(F/'verified.json')
    changed=rep['business_changed']
    cur=ptr['current']
    check(s.head()==(h,ptr),'head moved')
    data_head=h if changed else p['pointer_commit']
    if changed:
        source=UP/'candidate.sqlite'
        inspect(source,cur['database'])
        dest=W/'cache'/(str(ptr['generation'])+'.sqlite')
        if not dest.exists():
            import shutil
            shutil.copyfile(source,dest)
        check(sha(dest)==cur['database']['sha256'],'child')
    else:source=cache_parent(s,ptr)
    pointer=dict(ptr,dataset_ref='main')
    folder=UP/'site'
    if not (folder/'data/manifest.json').exists():export_all_matches(source,folder,data_head,pointer,p['day'],False)
    m=validate_export(source,folder,pointer,data_head)
    ui=pair(E,A,folder/'data',pointer,data_head,F)
    check(ui['accepted'],'render')
    browser=read(folder/'data/browser.json')
    for period in browser['workload']:
        for v in period['players'].values():
            check(set(v['windows'])=={'7','14','28'} and all(k['total']==k['club']+k['national'] for k in v['windows'].values()),'projection')
    site=s.branch('site')
    before=json.loads(s.file('data/manifest.json',site))
    if site==SITE and (changed or before['as_of']!=m['as_of']):
        site=transport(s,F/('transport-'+uuid.uuid4().hex),A,h)['commit']
    real=json.loads(s.file('data/manifest.json',site))
    check(real['version']==m['version'] and real['as_of']==m['as_of'],'site version')
    body=subprocess.check_output(['gh','api','--method','GET','-H','Accept: application/vnd.github.raw+json','repos/'+D+'/contents/data/browser.json?ref='+site])
    actual=json.loads(body)
    check(actual.get('generated_at')==real['exported_at'],'export stamp')
    if site==SITE and not changed:browser['generated_at']=actual['generated_at']
    check(hashlib.sha256(body).hexdigest()==real['browser_sha256'] and actual==browser,'browser')
    pub=json.loads(s.file('publication.json',site))
    check(pub['data_commit']==data_head and pub['version']==m['version'] and s.branch('site')==site,'publication')
    transport_info=dict(commit=site,publication=pub,manifest=real,ui=ui,records=sum(map(len,browser['records'].values())))
    write(F/'site.json',transport_info)
    rep.update(operation='supplement' if p.get('daily') else 'daily',executor=read(F/'executor.json'),run_id=p['run'],run_attempt=1,started_at=p['cutoff'],finished_at=now().isoformat(),execution_origin='mac-formal',
        formal_ingestion=True,application_code_commit=A,control=p,window=p['window'],before=read(F/'parent.json')['current'],after=cur,
        status='PUBLISHED_PARTIAL_COVERAGE' if changed else 'WINDOW_COMPLETE_NO_CHANGE',
        snapshot_publication=dict(published=changed,head=data_head,generation=ptr['generation']),transport=transport_info,
        deployment='PENDING_INDEPENDENT_PAGES' if site!=SITE else 'UNCHANGED',publishable=True,evidence=read(F/'evidence.json'),
        delivery_target=dict(data_commit=data_head,version=cur['version'],sha256=real['browser_sha256']),next_action='VERIFY' if site!=SITE else 'RESUME_DUE_SCOPES')
    raw=(dump(rep)+'\n').encode()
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


def run(s,cmd):
    global BASE,F,SITE,REPORT,UP
    clock=now()
    check(in_term(clock),'expired')
    authority=GitAuthority(s)
    head,ptr,state=authority.read()
    clubs=sorted(r['club_id'] for r in read(E/'ops/cloud/clubs.json') if r['enabled'])
    win=planned_window(clock,clubs)
    daily=win if cmd in ('supplement','revisit') else None
    if daily:
        folder=W/'state'/daily
        prior=state.get('completed',{}).get(daily)
        check(prior and (folder/'receipt.json').exists() and read(folder/'claim.json')[2]==prior['owner'],'daily required')
        original=read(folder/'plan.json')
        win=key(ID,'senior_and_fixture',daily,read(folder/'verified.json')['candidate'])
        precursor=None
        if cmd=='revisit':
            precursor=win
            folder=W/'state'/precursor
            prior=state.get('completed',{}).get(precursor)
            check(prior and (folder/'receipt.json').exists() and read(folder/'claim.json')[2]==prior['owner'],'membership required')
            win=key(ID,'national_claims',precursor,read(folder/'verified.json')['candidate'])
        check(win in state['completed'] or prior['version']==ptr['current']['version'],'refresh baseline')
    F=W/'state'/win;UP=F/'update'
    F.mkdir(exist_ok=True)
    plan=F/'plan.json'
    completed=state.get('completed',{}).get(win)
    if completed and (not plan.exists() or (F/'receipt.json').exists() or completed['owner']['run']!=read(plan)['run']):
        print('WINDOW_COMPLETE_NO_WRITE',win);return
    BASE=head
    v=guard(s)
    if cmd=='inspect':
        print(head,ptr['generation'],bool(state.get('owner')),win,v[:3]);return
    if not plan.exists():
        check(not state.get('owner'),'occupied')
        latest=s.get('commits?path=current.json&sha='+head+'&per_page=1')[0]['sha']
        cur=ptr['current']
        check(cur['code_commit']==A and len(clubs)==6,'pins')
        p=dict(task=ID,instruction=AUTH,review=v[3],control_code=code(C),origin='mac-formal',app=A,tree=T,controller=head,
            pointer_commit=latest,window=win,clubs=clubs,parent=cur['database']['sha256'],version=cur['version'],run='mac-'+uuid.uuid4().hex,
            attempt=1,cutoff=clock.isoformat(),day=roster_day(clock),start=str(clock.year-int(clock.month<7))+'-07-01',
            reports=v[5],site=v[6],observed=v[:3],actor=v[4],expires='2026-12-27T00:00:00+08:00')
        if daily:p.update(daily=daily,precursor=precursor,evidence_cutoff=original['cutoff'],evidence_receipt=read(folder/'receipt.json'))
        else:
            src=cache_parent(s,ptr)
            prev=retained_boundary(s,ptr,state,src)
            if prev!=src:p.update(boundary=str(prev.relative_to(W)),boundary_sha=sha(prev))
        p['plan']=key(p)
        write(F/'parent.json',ptr);write(plan,p)
    p=read(plan)
    check(p['plan']==key({k:x for k,x in p.items() if k!='plan'}) and p['window']==win and p['instruction']==AUTH,'plan')
    BASE=p['controller'];REPORT=p['reports'];SITE=p['site']
    binding={k:p[k] for k in ('origin','controller','parent','version','app','tree','window','plan','run','attempt')}
    if daily and not completed:
        hour=clock.astimezone(TZ)
        check(not (7,45)<=(hour.hour,hour.minute)<(8,17),'yield to daily')
    def approve(b):
        return b==binding and (p['control_code']==code(C) or (p['control_code']==['98460891d21c10d9ef77df77027bdb42a4e8bda7','fbf210f24375494e82e15fa5d35e0710227354fe'] and (F/'claim.json').is_file() and read(F/'claim.json')[2]==b)) and p['app']==A and p['tree']==T and in_term(now()) and planned_window(now(),clubs)==(daily or win)
    ledger=Ledger(authority,approve)
    if not completed:
        check(ptr==read(F/'parent.json') and v[5:]==[REPORT,SITE],'parent')
        src=cache_parent(s,ptr)
        if not state.get('owner'):
            check(cmd!='release-failed','nothing to release')
            check(BASE==head and not (F/'claim.json').exists(),'stale')
            token=ledger.claim(BASE,ptr,binding)
        else:
            check(state['owner']==binding and s.get('git/commits/'+head)['parents'][0]['sha']==BASE,'occupied')
            token=(head,state['generation'],binding)
        check(token and approve(binding),'token')
        write(F/'claim.json',token)
        def held():
            h,par,st=authority.read()
            check(par==ptr and (h,st['generation'],st['owner'])==token and approve(binding),'lost')
        held()
        if (F/'executor.json').exists() and not (F/'predecessor.json').exists():
            write(F/'predecessor.json',read(F/'executor.json'))
        write(F/'executor.json',dict(initial=p['control_code'],current=code(C),time=now().isoformat()))
        print('claimed',token[0],flush=True)
        ctx=RunContext('mac-formal',ledger,A,T,BASE,p['pointer_commit'],p['version'],p['parent'],p['plan'],win,p['run'],1,F,now,Client,Cache(F,[]))
        if not (F/'identity-review.json').exists() and (F/'verified.json').exists():
            check(not (F/'publishing.json').exists() and not (F/'evidence.json').exists(),'publication started')
            # Immutable original stage and an audit of the screened candidate.
            for name in ('audit.json','audit-records.json','daily-outcome.json','result.json','verified.json'):
                if (F/name).exists():(F/name).rename(F/('unscreened-'+name))
            if (UP/'candidate.sqlite').exists():(UP/'candidate.sqlite').rename(F/'unscreened.sqlite')
        if cmd=='release-failed':
            check(not (F/'publishing.json').exists() and (F/'failed.json').exists(),'uncertain publication')
            held()
            free=dict(state,owner=None)
            new=authority.swap(token[0],free,None)
            check(authority.read()==(new,ptr,free),'release')
            write(F/'released.json',dict(head=new,time=now().isoformat()))
            return
        try:
            if not (F/'verified.json').exists():stage(ctx,p,src)
        except Exception as error:
            write(F/'failed.json',dict(at=now().isoformat(),phase='stage',error=type(error).__name__))
            raise
        if daily:
            rec=read(F/'verified.json')
            if p.get('precursor'):
                delta=rec['recovery_or_retry_actions']['club_recovery']['delta']
                check(delta['added'] and all(json.loads(k)[0]=='NATIONAL' for k in delta['added']) and not delta['revised'],'national additions only')
            check(rec['business_changed'] and not rec['recovery_or_retry_actions']['club_recovery']['delta']['disappeared'],'no recovery benefit')
        check(guard(s)[5:]==[REPORT,SITE],'delivery changed');held()
        check((F/'identity-review.json').exists(),'screening required')
        if daily:
            evidence=read(folder/'evidence.json')
            check(s.get('releases/assets/'+str(evidence['id']))['digest']==evidence['digest'],'missing daily source')
        if not (F/'evidence.json').exists():seal(s,p,src)
        rep=read(F/'verified.json')
        target=UP/'candidate.sqlite'
        check(sha(target)==rep['candidate'] and not (F/'publishing.json').exists(),'reconcile publication')
        authorize(s);held()
        write(F/'publishing.json',dict(expected=token[0],at=now().isoformat()))
        if rep['business_changed']:
            compressed=UP/'database.sqlite.gz'
            if not compressed.exists():pack(target,compressed)
            publish_with_export_preflight(s,target,compressed,token[0],A,UP,p['day'],acceptance=False,fence=(ledger,token))
        else:ledger.complete(token,ptr,proof=key(rep,read(F/'evidence.json')))
        head,ptr,state=authority.read()
        completed=state['completed'][win]
    check(completed['owner']==binding and not state['owner'] and completed['version']==ptr['current']['version'],'window')
    if read(F/'verified.json')['business_changed']:
        check(ptr['previous']==read(F/'parent.json')['current'] and completed['proof']==read(F/'verified.json')['candidate'],'child')
    authorize(s)
    finish(s,p,ptr,head)
    print('DONE',head,ptr['generation'])

if __name__=='__main__':
    os.umask(0o077)
    check(sys.argv[1] in ('run-due','resume','inspect','supplement','revisit','release-failed'),'command')
    with (W/'state/exclusive').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(Store(),sys.argv[1])
