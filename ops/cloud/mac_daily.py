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
OLD='CUR-20261223-002'
ID='CUR-20261226-001'
AUTH='40018503762838263193e3c01d7dc9cd1f76e805'
OLD_AUTH='1ccb826878a662d86c160c95617954a3ccab0052'
TAG='cur-recovery-20261223-002'
R=W/'reconcile26'
A='755c1696427b22c1eee1420dc9fff520745419ce'
T='899a2ebe1c46c4125a539a8685863f650cd079c6'
BASE_APP=['1c5118fe59aee90a7b1c76f3fa838c5e995a4b75', '014ff70ddcc85fcc1559007021c2fa398e9f55d2']
BASE_OPERATOR=['db577a08d7a65196fbc4ce4b9a68e55c8c18b2ed', '7ff577b359317e6db0dcecb040f05b08738e6397']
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
        if method=='POST' and path==self.base+'/git/blobs' and len(data.get('content',''))>1000000:
            # The installed transport sends a base64 browser bundle. A slow link
            # may exceed the generic small-object timeout. No ref retry here.
            import urllib.request
            request=urllib.request.Request('https://api.github.com'+path,method=method,data=json.dumps(data).encode(),
                headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json','User-Agent':'FutogramaMac/1'})
            with urllib.request.urlopen(request,timeout=300) as response:
                result=json.load(response)
            check(result['sha']==oid(base64.b64decode(data['content'])),'large blob')
            return result
        return super().api(method,path,data,allow404)
    def get(self,p,d=True,opt=False):
        return self.api('GET',(self.base if d else '/repos/'+REPO)+'/'+p,allow404=opt)
    def branch(self,b,d=True):return self.get('git/ref/heads/'+b,d)['object']['sha']
    def file(self,k,h,d=True):
        item=self.get('contents/'+k+'?ref='+h,d)
        if not item.get('content') and item.get('sha'):item=self.get('git/blobs/'+item['sha'],d)
        return base64.b64decode(item['content'])
def download(s,a,path):
    if not path.exists():
        started=time.monotonic()
        for attempt in range(3):
            tmp=path.with_name(uuid.uuid4().hex+'.part')
            try:
                s.download(a['id'],tmp)
                break
            except (OSError,IncompleteRead) as exc:
                print(dump(dict(stage='asset',host='github-release',error=type(exc).__name__,
                      reason=type(getattr(exc,'reason',exc)).__name__,attempt=attempt+1,
                      elapsed=round(time.monotonic()-started,2))),file=sys.stderr)
                if attempt==2:raise
                time.sleep(2**attempt)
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
    if any(r['status']!='completed' for r in runs):raise BlockingIOError('busy')
    for status in ('queued','in_progress','waiting','requested','pending'):
        if s.get('actions/runs?status='+status+'&per_page=1',d)['total_count']:raise BlockingIOError('busy')
    return runs[0]['id']
def gate(s):
    runs=s.get('actions/runs?head_sha='+A+'&per_page=100',False)
    check(len(runs['workflow_runs'])==runs['total_count'],'incomplete CI history')
    ci=require_ci(runs['workflow_runs'],A,tree=T)
    review=dict(sha=A,tree=T,workflow='.github/workflows/ci.yml',python='3.14',state='approved',conclusion='success',run=ci)
    for name in ['data-platform','release-operations']:
        wf=json.loads(s.file('.github/workflows/'+name+'.yml',BASE))
        check(wf['env']['EXPECTED_CODE_SHA']==A and json.loads(wf['env']['REVIEWED_SOFTWARE'])==review and wf['concurrency']=={'group':'futograma-data-authority-and-recovery','queue':'max','cancel-in-progress':False},'pins')
        if name=='data-platform':check(wf['jobs']['operate']['env']['FUTOGRAMA_WINDOW_PROTOCOL']=='v1','protocol')
    check(json.loads(s.file('.github/workflows/pages.yml',PUB,False))['env']['APPROVED_PAGES_SHA'] in (PREVIOUS,A),'pages_pin')
    return review
from squad_pipeline.workload import ENGINE
from squad_pipeline.workload import gaps
from squad_pipeline.workload.repository import DDL
from squad_pipeline.cloud.all_match_export import export_all_matches
from urllib.parse import urlsplit
TZ=ZoneInfo('Asia/Shanghai')
def authorize(s):
    check(ORDINARY and ID==TERM['task']==EXTRA and AUTH==TERM['authority'],'task')
    h=s.branch('communication',False)
    j=json.loads(s.file('current-season/STATUS.json',h,False))
    t=j['tasks'][ID]
    check(t['status'] in ('RUNNING','CHECKPOINT') and t['version']==1 and t['instruction_commit']==AUTH and
          t['supersedes'] is None and j['channel']=='current-season','revoked')
    for k,path in [('instruction','instructions/'+ID+'.md'),('decision',TERM['decision'])]:
        check(t[k]==path and s.file('current-season/'+path,h,False)==s.file('current-season/'+path,AUTH,False),'approval drift')
    return h

def guard(s):
    global PUB
    PUB=s.branch('main',False)
    check(Path(execute_phase.__code__.co_filename).resolve().is_relative_to(E) and Path(transport.__code__.co_filename).resolve().is_relative_to(E),'imports')
    check(ROOT==E and code(E)==[A,T] and not git(E,'status','--porcelain'),'engine')
    check(not git(C,'status','--porcelain') and code(C)==read(W/'state/pin-control.json'),'control')
    check(sys.version_info[:2]==(3,14) and not sys.flags.optimize,'python')
    guardpath(W)
    v=parallel(lambda fn:fn(),[lambda:authorize(s),lambda:queues(s,True),lambda:queues(s,False),
        lambda:gate(s),lambda:s.api('GET','/user')['login'],lambda:s.branch('production-reports'),lambda:s.branch('site')])
    check(v[4]=='Strange-Noah','actor')
    return v

def in_term(clock):
    local=clock.astimezone(TZ)
    return ORDINARY and FIRST<=clock<END and (local.hour,local.minute)>=(16,30)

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
        from squad_pipeline.workload.visibility import limit,visible
        self.index={}
        self.hits={}
        for url,h,stamp,asset in self.db.execute("SELECT url,digest,acquired,asset FROM wl_response ORDER BY acquired"):
            if visible(self.scope,stamp) and timedelta(0)<=limit(self.scope)-datetime.fromisoformat(stamp)<timedelta(hours=24):
                self.index[short(url)]=(url,h,stamp,asset)
    def request(self,url,kind):
        if url in self.seen:return
        if isinstance(self.client,Archived):
            pair=self.client.lookup(url,kind)
            if pair:
                self.seen.add(url);self.done.add(url)
                self.health['archived:'+kind]+=1
            return pair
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

import shutil, socket
from unittest.mock import patch
from datetime import date
from squad_pipeline.workload.update import run as update_run

def digest(b):return hashlib.sha256(b).hexdigest()
def status_of(completed,owner,run,receipt,delivered):
    if completed:
        check(not owner,'unexpected current owner')
        return 'complete' if receipt and delivered else 'settled' if not delivered else 'pending_readback'
    if owner:
        check(owner['run']==run,'foreign owner')
        return 'in_flight'
    return 'unclaimed'

def proof(v,e):return v['candidate'] if v['business_changed'] else key(v,e)
def origin(row):
    folder=W/'state'/row['window']
    p=read(folder/'plan.json')
    check(p['task']==OLD and p['instruction']==OLD_AUTH and p['app']==A and p['tree']==T,'old authorization')
    check(p['plan']==key({k:x for k,x in p.items() if k!='plan'}) and p['window']==row['window']
          and p['run']==row['run'] and p['day']==row['day'] and p['attempt']==1,'original binding')
    return folder,p

def checkpoint(row,inventory):
    f,p=origin(row)
    zpath=f/'readback.zip'
    check(sha(zpath)==row['evidence']['digest'][7:],'zip')
    with zipfile.ZipFile(zpath) as archive:
        for k in ('verified','plan','claim','records','hits','executor','identity-review','result','audit','parent'):
            check(archive.read(k+'.json')==(f/(k+'.json')).read_bytes(),'archive '+k)
    v=read(f/'verified.json')
    c=read(f/'claim.json')
    r=inventory['state']['completed'][p['window']]
    check(c==row['binding'] and c[2]==r['owner']=={k:p[k] for k in c[2]} and proof(v,row['evidence'])==r['proof'],'receipt proof')
    check(r['version']==inventory['ptr']['current']['version'] and p['controller']==row['binding'][2]['controller'],'generation')
    check((read(f/'parent.json')['current']==inventory['ptr']['previous'] if v['business_changed'] else read(f/'parent.json')==inventory['ptr']),'parent mismatch')
    return f,p,v

def retained_boundary(src,inventory,row,dest):
    f,p,v=checkpoint(row,inventory)
    check(sha(src)==inventory['ptr']['current']['database']['sha256'],'official base')
    if v['business_changed']:
        check(v['candidate']==sha(src),'different generation')
        return src
    with zipfile.ZipFile(f/'readback.zip') as archive:
        meta=json.loads(archive.read('boundary.json'))
        check(meta['parent']==sha(src) and meta['after']==v['candidate'],'proof boundary')
    result=restore_delta(src,f/'readback.zip',dest)
    check(result.stat().st_size==meta['length'],'length')
    with closing(readonly(result)) as db,closing(readonly(src)) as ref:
        check(fingerprints(db)['business']==fingerprints(ref)['business'],'business drift')
    return result

class Recorded(Client):
    def __init__(self,ctx,records,archive):
        super().__init__(ctx.run,budget=1800,allowed_hosts=set(HOSTS)|{'www.fotmob.com'},storage_root=ctx.root,sleeper=lambda _:None)
        self.archive=archive
        self.index={r['url']:r for r in records}
        check(len(self.index)==len(records),'ambiguous response sequence')
        self.misses=[]
    def _write(self,*args):pass
    def raw(self,url,purpose,conditional=True):
        r=self.index.get(url)
        if not r:
            self.misses.append([url,purpose])
            return dict(url=url,status='SOURCE_UNAVAILABLE',http_status=None,error='archive_miss'),b''
        body=self.archive.read('objects/'+r['sha256'])
        check(digest(body)==r['sha256'] and len(body)==r['size'],'response')
        self.calls+=1;self.records.append(r)
        return dict(r),body

class RecordedEvidence(Evidence):
    def __init__(self,db,scope,client,hits):
        super().__init__(db,scope,client,TAG)
        self.cached=hits
        self.used={}
        self.index={short(u):(u,h,at,asset) for u,h,at,asset in db.execute('SELECT url,digest,acquired,asset FROM wl_response ORDER BY acquired')
                    if at and scope.until-datetime.fromisoformat(at)<timedelta(hours=24)}
    def request(self,url,kind):
        if url in self.seen:return
        if url in self.cached:
            u,h,at,asset=self.index[short(url)]
            check(self.cached[url]==h,'hit identity')
            b=self.client.archive.read('objects/'+h)
            check(digest(b)==h,'hit digest')
            self.seen.add(url);self.done.add(url);self.used[url]=h
            self.health['reused:'+kind]+=1
            return dict(url=u,sha256=h,acquired_at=at,asset=asset),b
        return super().request(url,kind)

def replay_inputs(db,ctx,p,scope):
    check(ctx.origin=='mac-copy' and ctx.authority is None,'offline only')
    folder=W/'state'/p['window']
    with zipfile.ZipFile(folder/'readback.zip') as archive:
        records=json.loads(archive.read('records.json'));hits=json.loads(archive.read('hits.json'))
        client=Recorded(ctx,records,archive)
        live=RecordedEvidence(db,scope,client,hits)
        phase=execute_phase(db,scope,live,iter(live),ctx.clock,1,atomic=True)
        phase.update(reuse_count=len(live.used),response_bytes=sum(x['size'] for x in client.records),budget_exhausted=client.calls>=client.budget)
        write(F/'inputs.json',dict(misses=client.misses,hits=live.used,unused=sorted(set(client.index)-{x['url'] for x in client.records})))
        return dict(phase=phase,captures=client.records)

def fingerprint(path):
    with closing(readonly(path)) as db:return fingerprints(db)

def replay(row,inventory,src,seed,label):
    global F,UP
    f,p,v=checkpoint(row,inventory)
    F=R/label;UP=F/'update';F.mkdir(exist_ok=True)
    orig=read(f/'result.json')['club_recovery']['phases'][-1]
    check(p['parent']==sha(src) and fingerprint(src)['business']==fingerprint(seed)['business'],'replay base')
    check(planned_window(datetime.fromisoformat(p['cutoff']),p['clubs'])==p['window'],'clock')
    ctx=RunContext('mac-copy',None,A,T,p['controller'],p['pointer_commit'],p['version'],p['parent'],p['plan'],p['window'],p['run'],1,F,lambda:datetime.fromisoformat(orig['finished']),Client,Cache(F,[]))
    with patch.object(socket.socket,'connect',side_effect=PermissionError('historical network disabled')):
        stage(ctx,p,seed)
    t=UP/'candidate.sqlite'
    ph=read(F/'result.json')['club_recovery']['phases'][-1]
    result=dict(day=p['day'],window=p['window'],run=p['run'],label=label,seed=sha(seed),cutoff=p['cutoff'],inputs=read(F/'inputs.json'),actual=fingerprint(t),
                original=fingerprint(retained_boundary(src,inventory,row,R/(p['day']+'.sqlite'))),
                coverage=key(ph['coverage']),expected_coverage=key(orig['coverage']),network=ph['network'],original_network=orig['network'],
                quarantine=read(F/'identity-review.json')['quarantined'],original_quarantine=read(f/'identity-review.json')['quarantined'],
                retry={k:len(x) for k,x in ph['gaps'].items()},audit=read(F/'audit.json')['clubs'])
    with closing(readonly(t)) as db,closing(readonly(src)) as parent:
        result['delta']=difference(facts(parent),facts(db))
        result['retry_rows']=db.execute('select count(*) from wl_retry').fetchone()[0]
    write(F/'comparison.json',result)
    print(label,result['actual']==result['original'],result['coverage']==result['expected_coverage'],len(result['inputs']['misses']),len(result['inputs']['unused']),len(result['delta']['added']),flush=True)
    return t
def collect(db,ctx,p,scope):
    if ctx.origin=='mac-copy':return replay_inputs(db,ctx,p,scope)
    check(ctx.authority is not None and writer_time(),'expired writer')
    factory=Archived if SPECIAL else Resumable
    client=factory(ctx.run,budget=1800,allowed_hosts=set(HOSTS)|{'www.fotmob.com'},storage_root=F)
    live=Indexed(db,scope,client,TAG)

    def source():
        yield from live
        if isinstance(client,Archived):yield from client.remaining()
    result=execute_phase(db,scope,live,source(),now,1,atomic=True)
    if isinstance(client,Archived):
        seq={r['seq'] for r in result['intake'] if r['seq'] is not None}
        check(seq==client.used and len(seq)==670,'incomplete replay')
        check(not any(r['result'].endswith('time') or r['result']=='future' for r in result['intake']),'clock loss')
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
        snapshot(seed,F/'copy.sqlite')
        with closing(sqlite3.connect(F/'copy.sqlite')) as db:
            write(F/'parent-chain.json',old_chain(db))
            db.execute('delete from wl_batch')
            db.commit();db.executescript(DDL);gaps.migrate(db);db.commit()
        (F/'copy.sqlite').replace(path)
    from squad_pipeline.workload.production import periods
    clock=(lambda:datetime.fromisoformat(p['evidence_cutoff'])) if p.get('evidence_cutoff') else ctx.clock
    scope=RunScope('incremental' if p.get('daily') else 'daily',p['start'],datetime.fromisoformat(p['cutoff']),ctx.parent,ctx.run,tuple(p['clubs']),clock)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        check(periods(db,scope.until)==scope.start and sorted(r[0] for r in db.execute('SELECT club_id FROM clubs'))==p['clubs'],'season or clubs')
        db.commit()
        def gather():
            scans=db.execute('select * from wl_scan').fetchall() if SPECIAL else []
            profiles=db.execute("select * from wl_progress where id like 'profile:%'").fetchall() if SPECIAL else []
            result=collect(db,ctx,p,scope)
            if SPECIAL:
                db.execute("delete from wl_progress where id like 'profile:%'")
                db.executemany("insert into wl_progress values(?,?,?)",profiles)
                db.execute('delete from wl_scan')
                if scans:db.executemany('insert into wl_scan values('+','.join('?'*len(scans[0]))+')',scans)
            return result
        i=batch(db,ctx,scope.mode,[p['plan']],gather)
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
                              (scope.until+timedelta(days=1)).date().isoformat(),ctx,offline=SPECIAL)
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
             coverage_complete=all(x['complete'] for x in phase['coverage']),chain=key(decision),origin=ctx.origin)
    result=dict(club_recovery=rec,audits=audit,club_exit=0 if rec['coverage_complete'] else 2)
    if not (F/'daily-outcome.json').exists():save(path,F,result,ctx)
    write(F/'result.json',result)
    UP.mkdir(exist_ok=True)
    target=UP/'candidate.sqlite'
    if not target.exists():snapshot(path,target)
    with closing(readonly(target)) as db:
        check(verify_chain(db,ctx)[0]==2 and db.execute('pragma integrity_check').fetchone()[0]=='ok','freeze')
    report=dict(recovery_or_retry_actions={},snapshot_publication={'published':False},business_changed=changed)
    supplement(report,src,target,result,origin=ctx.origin)
    report['preservation']=validate_monotonic(src,target)
    report['candidate']=sha(target)
    write(F/'verified.json',report)
    print('audited',changed,report['match_counts']['TOTAL'],flush=True)


def resolve_delivery_source(s,ptr):
    src=cache_parent(s,ptr)
    inspect(src,ptr['current']['database'])
    return src

def window_totals(body):
    out={}
    for club in body['workload']:
        day=date.fromisoformat(club['through'])
        c=club['club_id']
        for pid,player in club['players'].items():
            rows=[r for r in body['records'].get(pid,[]) if r.get('date') and not r.get('pending') and
                  r.get('workload_scope',{}).get(c)=='managed' and (r['match_type']=='NATIONAL' or str(r['club_id'])==c)]
            values=[]
            for n in (0,7,14,28):
                t=player['windows'][str(n)] if n else player['known']
                picked=[r for r in rows if club['start']<=r['date']<=club['through'] and (not n or (day-date.fromisoformat(r['date'])).days<n)]
                check(len({(x['match_id'],x['match_type']) for x in picked})==len(picked)==t['records'],'row count')
                for kind in ('club','national'):
                    check(t[kind]==sum(x['minutes'] or 0 for x in picked if x['match_type']==kind.upper()),'minutes')
                check(t['total']==t['club']+t['national'] and sum(x['minutes'] is None for x in picked)==t['unknown'],'total')
                values.append(t['total'])
            out[c+'/'+pid]=values
    check(len(body['clubs'])==6 and len(out)==sum(len(c['players']) for c in body['clubs']),'positions')
    return out

def project(src,inventory,day,target):
    ptr=dict(inventory['ptr'],dataset_ref='main');data=inventory['data']
    check(data==inventory.get('data_commit',inventory['days'][0]['commit']),'data_commit')
    dest=target/'update/candidate.sqlite'
    dest.parent.mkdir(parents=True,exist_ok=True)
    if not dest.exists():
        tmp=dest.with_suffix('.copy');shutil.copyfile(src,tmp);tmp.replace(dest)
    check(sha(dest)==sha(src),'copy')
    inspect(dest,ptr['current']['database'])
    out=dest.parent/'site'
    if not (out/'data/manifest.json').exists():export_all_matches(dest,out,data,ptr,day,False)
    m=validate_export(dest,out,ptr,data)
    check(m['as_of']==day,'date')
    ui=pair(E,A,out/'data',ptr,data,target)
    check(ui['accepted'],'pair')
    body=read(out/'data/browser.json')
    totals=window_totals(body)
    result=dict(day=day,manifest=m,ui=ui,totals=totals,sums=list(map(sum,zip(*totals.values()))),
                records=sum(map(len,body['records'].values())),source=sha(dest))
    write(target/'projection.json',result)
    print('projection',day,result['sums'],len(totals),flush=True)
    return result

def simulate_transport(src,inventory,row,target):
    # Same transport code, isolated Git object sink. No repository credentials.
    from ops.cloud import production_entry as entry
    h=row['commit']
    class Sink:
        ref='main';base='/offline'
        def head(self):return h,inventory['ptr']
        def api(self,method,path):
            check(method=='GET' and '/commits?path=current.json' in path,'offline request')
            return [dict(sha=inventory['data'])]
    def capture(s,b,files,msg):
        check(b=='site' and json.loads(files['publication.json'])['data_commit']==inventory['data'],'sink')
        return key(sorted((k,digest(v)) for k,v in files.items()))
    with patch.object(entry.application,'ensure_ref',return_value=None),patch.object(entry.application,'commit_tree',capture):
        return transport(Sink(),target/uuid.uuid4().hex,A,h)

def run_replays(inventory,src):
    previous=None
    for i,row in enumerate(inventory['days']):
        f,p,v=checkpoint(row,inventory)
        target=R/('delivery-'+p['day'])
        if i:
            t=replay(row,inventory,src,src,'original-'+p['day'])
            if previous:
                replay(row,inventory,src,previous,'inherited-'+p['day'])
            previous=retained_boundary(src,inventory,row,R/(p['day']+'.sqlite'))
        proj=project(src,inventory,p['day'],target)
        check(proj['totals']==window_totals(read(f/'update/site/data/browser.json')),'old projection')
        if i:write(target/'simulation.json',simulate_transport(src,inventory,row,target))

def oid(body):return hashlib.sha1(b'blob '+str(len(body)).encode()+b'\0'+body).hexdigest()

def treeof(s,ref):
    t=s.get('git/trees/'+ref+'?recursive=1')
    check(not t.get('truncated'),'tree truncated')
    return {x['path']:x['sha'] for x in t['tree'] if x['type']=='blob'}

def latest_ok(day,previous):
    return not previous or day>previous['control']['day']

def reconcile_ref(get_head,update,parent,child):
    check(get_head()==parent,'parent changed')
    try:update()
    except Exception:
        if get_head()!=child:raise
    check(get_head()==child,'receipt ref')

REPORTS='production-reports'
ROOTPATH='reports/production/'
def commit_reports(s,files,latest_day=None):
    head=s.branch(REPORTS)
    known=treeof(s,head)
    paths={}
    for k,body in files.items():
        if known.get(k)==oid(body):continue
        if k==ROOTPATH+'latest.json':
            check(latest_day is not None,'latest requires day')
            previous=json.loads(base64.b64decode(s.get('git/blobs/'+known[k])['content'])) if k in known else None
            if not latest_ok(latest_day,previous):
                check(previous['control']['day']>latest_day,'current day conflict')
                continue
        else:check(k not in known,'conflicting receipt '+k)
        paths[k]=body
    if not paths:return head,0
    def blob(body):
        b=s.api('POST',s.base+'/git/blobs',dict(content=base64.b64encode(body).decode(),encoding='base64'))
        check(b['sha']==oid(body),'blob')
        return b['sha']
    blobs=parallel(blob,list(set(paths.values())),3)
    entries=[dict(path=k,mode='100644',type='blob',sha=oid(v)) for k,v in paths.items()]
    base=s.get('git/commits/'+head)['tree']['sha']
    t=s.api('POST',s.base+'/git/trees',dict(base_tree=base,tree=entries))
    sha1=s.api('POST',s.base+'/git/commits',dict(message=ID+' reconcile receipts [skip ci]',parents=[head],tree=t['sha']))['sha']
    authorize(s)
    check(s.branch('main')==BASE,'data drift')
    reconcile_ref(lambda:s.branch(REPORTS),lambda:s.api('PATCH',s.base+'/git/refs/heads/'+REPORTS,dict(sha=sha1,force=False)),head,sha1)
    after=treeof(s,sha1)
    check(after==dict(known,**{k:oid(v) for k,v in paths.items()}),'report paths')
    return sha1,len(paths)

def raw_file(ref,path,expected):
    import urllib.request
    env=dict(os.environ,GODEBUG='http2client=0')
    for attempt in range(3):
        try:
            b=subprocess.check_output(['gh','api','-H','Accept: application/vnd.github.raw+json','repos/'+D+'/contents/'+path+'?ref='+ref],env=env,timeout=240)
            check(oid(b)==expected,'remote blob')
            return b
        except (OSError,subprocess.SubprocessError):
            if attempt==2:raise
            time.sleep(3*(attempt+1))

def settlement(row,inventory):
    f,p,v=checkpoint(row,inventory)
    return dict(day=p['day'],window=p['window'],run_id=p['run'],run_attempt=p['attempt'],finished_at=row['time'],
                original=p['instruction'],recovery=AUTH,claim=row['binding'],control_head=row['commit'],evidence=row['evidence'],
                proof=proof(v,row['evidence']),version=inventory['ptr']['current']['version'],collection=v['collection'],
                promoted=v['business_changed'],state='SETTLED',delivery='REQUIRES_SEPARATE_RECEIPT',original_exit=1,
                failure='publication_readback_tls' if v['business_changed'] else 'candidate_used_as_official_source',
                log_digest=row['log'])

def encode(value):return (dump(value)+'\n').encode()
def settlement_files(inv):
    return {ROOTPATH+'settlements/'+r['run']+'.json':encode(settlement(r,inv)) for r in inv['days']}

def site_check(s,ref,inv,folder):
    m=json.loads(s.file('data/manifest.json',ref))
    pub=json.loads(s.file('publication.json',ref))
    check(pub['code_commit']==A and pub['data_commit']==inv['data'] and pub['version']==m['version'],'publication')
    t=treeof(s,ref)
    cached=folder/'readback/data/browser.json'
    if cached.is_file() and oid(cached.read_bytes())==t['data/browser.json']:
        b=cached.read_bytes()
    else:b=raw_file(ref,'data/browser.json',t['data/browser.json'])
    check(digest(b)==m['browser_sha256'],'browser digest')
    orig=read(folder/'update/site/data/browser.json')
    remote=json.loads(b)
    orig['generated_at']=m['exported_at']
    check(remote==orig and window_totals(remote)==read(folder/'projection.json')['totals'],'remote projection')
    check(m['as_of']==read(folder/'projection.json')['day'],'manifest day')
    # Validate exactly what was read back, including its actual export timestamp.
    d=folder/'readback';(d/'data').mkdir(exist_ok=True,parents=True)
    (d/'data/browser.json').write_bytes(b)
    (d/'data/manifest.json').write_bytes(encode(m))
    ptr=dict(inv['ptr'],dataset_ref='main')
    validate_export(folder/'update/candidate.sqlite',d,ptr,inv['data'])
    ui=pair(E,A,d/'data',ptr,inv['data'],folder)
    check(ui['accepted'],'readback render')
    return dict(commit=ref,manifest=m,publication=pub,ui=ui,records=sum(map(len,remote['records'].values())))

def delivery_mode(actual,day,version):
    check(actual['version']==version and actual['as_of']<=day,'site drift')
    return 'verify' if actual['as_of']==day else 'send'

def deliver(s,inv,row):
    global SITE
    ref=s.branch('site')
    folder=R/('delivery-'+row['day'])
    meta=read(folder/'projection.json')['manifest']
    check(sha(folder/'update/candidate.sqlite')==inv['ptr']['current']['database']['sha256'],'delivery bytes')
    current=json.loads(s.file('data/manifest.json',ref))
    if ORDINARY and current['version']!=meta['version']:
        check(ref==inv['site'] and current['as_of']<=row['day'] and current['version']['sqlite_sha256']==row['parent'],'unexpected site predecessor')
        mode='send'
    else:mode=delivery_mode(current,row['day'],meta['version'])
    if mode=='send':
        check(ref==inv['site'] and row==inv['days'][-1],'site parent')
        SITE=ref
        authorize(s)
        check(s.head()==(inv['head'],inv['ptr']),'live pointer')
        try:ref=transport(s,folder/uuid.uuid4().hex,A,inv['head'])['commit']
        except Exception:
            ref=s.branch('site')
            if ref==SITE:raise
    if ref!=inv['site']:
        check(s.get('git/commits/'+ref)['parents'][0]['sha']==inv['site'],'site ancestry')
    data=site_check(s,ref,inv,folder)
    check(s.branch('site')==ref,'site moved')
    write(folder/'confirmed.json',data)
    return data,mode

def reports(inv,first,last):
    files={}
    for i,row in enumerate(inv['days']):
        f,p,v=checkpoint(row,inv)
        current=inv['ptr']['current']
        info=[first,None,last][i]
        entry=dict(v,operation='daily',executor=read(f/'executor.json'),run_id=p['run'],run_attempt=p['attempt'],
                 started_at=p['cutoff'],finished_at=row['time'],execution_origin='mac-formal',formal_ingestion=True,
                 application_code_commit=A,control=p,window=p['window'],before=read(f/'parent.json')['current'],after=current,
                 status='PUBLISHED_PARTIAL_COVERAGE' if v['business_changed'] else 'WINDOW_COMPLETE_NO_CHANGE',
                 snapshot_publication=dict(published=v['business_changed'],head=inv['data'],generation=inv['ptr']['generation']),
                 transport=info if info else 'NOT_PUBLISHED_SUPERSEDED',evidence=row['evidence'],publishable=True,
                 deployment=['VERIFIED_AT_READBACK','NOT_PUBLISHED','PENDING_INDEPENDENT_PAGES'][i],
                 delivery_target=dict(data_commit=inv['data'],version=current['version'],sha256=info['manifest']['browser_sha256'] if info else None),
                 next_action=['NONE','SUPERSEDED_BY_NEWER_DAY','VERIFY'][i],
                 reconciliation=dict(task=ID,authorization=AUTH,original_exit=1,settlement='settlements/'+p['run']+'.json',
                    history_only=i==1,replay_scope='NONE' if not i else 'mac-copy',original_error=settlement(row,inv)['failure']))
        raw=encode(entry)
        for k in ['runs/'+p['run'],'attempts/'+p['run']+'-'+str(p['attempt'])]:
            files[ROOTPATH+k+'.json']=raw
    files[ROOTPATH+'latest.json']=raw
    return files

def validate_comparisons(inv):
    last=inv['days'][-1]
    for row in inv['days'][1:]:
        p=read(R/('original-'+row['day'])/'comparison.json')
        check(p['window']==row['window'] and p['actual']==p['original'] and p['coverage']==p['expected_coverage']
              and p['network']==p['original_network'] and p['quarantine']==p['original_quarantine']
              and not p['inputs']['misses'] and not p['inputs']['unused'],'unreproduced historical window')
        check(not any(p['delta'].values()),'review net new facts')
    cross=read(R/('inherited-'+last['day'])/'comparison.json')
    check(cross['window']==last['window'] and cross['actual']['business']==cross['original']['business']
          and not any(cross['delta'].values()),'evaluate real delta before delivery')
    return cross

def artifact(inv):
    day=inv['days'][-1]['day'];prior=inv['days'][-2]['day']
    cross=validate_comparisons(inv)
    source=R/(day+'.sqlite')
    new=R/('inherited-'+day)/'update/candidate.sqlite'
    check(fingerprint(new)==cross['actual'],'replay binding')
    dst=R/'replay-archive.zip'
    if not dst.exists():
        tmp=dst.with_suffix('.part')
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for row in inv['days']:
                path=R/('delivery-'+row['day'])
                z.write(path/'projection.json',row['day']+'/projection.json')
                if row['day']==prior:
                    for k in ['browser.json','manifest.json']:z.write(path/'update/site/data'/k,'history25/data/'+k)
            for k in ['dependencies.json','inventory.json','http24.json']:z.write(R/k,k)
            for label in ['original-'+prior,'original-'+day,'inherited-'+day]:
                for k in ['inputs','comparison','identity-review','audit','result']:
                    z.write(R/label/(k+'.json'),label+'/'+k+'.json')
            with source.open('rb') as a,new.open('rb') as b,z.open('pages','w') as d:
                changed=[];i=0
                while chunk:=b.read(4096):
                    check(len(chunk)==4096,'partial page')
                    if chunk!=a.read(4096):
                        changed.append(i);d.write(chunk)
                    i+=1
            z.writestr('boundary.json',dump(dict(parent=sha(source),after=sha(new),length=new.stat().st_size,pages=changed,
                       task=ID,original=inv['days'][-1]['window'],seed=cross['seed'],official=inv['ptr']['current']['database']['sha256'],fingerprints=cross['actual'])))
        tmp.replace(dst)
    return dst

def verify_archive(inv,path):
    day=inv['days'][-1]['day']
    with zipfile.ZipFile(path) as z:
        meta=json.loads(z.read('boundary.json'))
        check(z.testzip() is None and meta['original']==inv['days'][-1]['window'] and meta['official']==inv['ptr']['current']['database']['sha256'],'boundary provenance')
        check(digest(z.read('history25/data/browser.json'))==json.loads(z.read('history25/data/manifest.json'))['browser_sha256'],'historical projection')
    # First reconstruct the exact historical image against its own official base.
    # The additional patch is bound to that image, never to the 25th.
    seed=retained_boundary(W/'cache'/(str(inv['ptr']['generation'])+'.sqlite'),inv,inv['days'][-1],R/(day+'.sqlite'))
    dest=restore_delta(seed,path,R/'continuation.sqlite')
    check(fingerprint(dest)==meta['fingerprints'] and dest.stat().st_size==meta['length'],'recovery')
    return dest

def archive_remote(s,inv):
    tag='cur-recovery-'+ID[4:]
    path=artifact(inv)
    def release():return s.get('releases/tags/'+tag,opt=True)
    rel=release()
    if not rel:
        authorize(s)
        try:rel=s.api('POST',s.base+'/releases',dict(tag_name=tag,name=ID+' recovery',target_commitish=BASE,prerelease=True,make_latest='false'))
        except Exception:
            rel=release()
            if not rel:raise
    def lookup(h):
        v=next((a for a in release()['assets'] if a['name']==path.name),None)
        if v:check(v['digest']=='sha256:'+h,'archive conflict')
        return v
    dest=R/'remote.zip'
    a=ensure_object(path,lookup,lambda p,h:s.upload(rel['id'],p),lambda a:download(s,a,dest))
    verify_archive(inv,dest)
    record={k:a[k] for k in ('id','name','size','digest')}
    record.update(tag=tag,head=BASE,recovery=sha(R/'continuation.sqlite'),control=code(C))
    write(R/'archive.json',record)
    print('recovery',record,flush=True)
    return record

def resume_input(s,inv,official,remote):
    check(remote['head']==inv['head'],'stale continuation')
    latest=max((r for r in inv['days'] if inv['state']['completed'][r['window']]['version']==inv['ptr']['current']['version']),key=lambda r:r['day'])
    check(latest==inv['days'][-1],'version ordering')
    for row in inv['days']:
        f,p=origin(row)
        if not (f/'readback.zip').exists():download(s,row['evidence'],f/'readback.zip')
    arc=R/'remote.zip'
    download(s,remote,arc)
    result=verify_archive(inv,arc)
    check(sha(result)==remote['recovery'] and fingerprint(result)['business']==fingerprint(official)['business'],'wrong continuation')
    return result

def admit_next(state,window,clock):
    check(not state.get('owner'),'busy')
    if window in state['completed']:return 'SETTLED'
    if (W/'state/cloud-verified.json').exists() or not in_term(clock):return 'DENIED'
    raise PermissionError('new production requires a new instruction')

def bind(s,inv):
    global BASE
    BASE=inv['head']
    live,ptr,state=GitAuthority(s).read()
    check((live,ptr,state)==(BASE,inv['ptr'],inv['state']) and not state['owner'],'live ledger changed')
    check(s.get('commits?path=current.json&sha='+BASE+'&per_page=1')[0]['sha']==inv['data'],'version changed')
    branches=guard(s)
    rel=s.get('releases/tags/'+TAG)
    assets={a['id']:a for a in rel['assets']}
    for r in inv['days']+[dict(evidence=read(R/'dependencies.json')['asset'])]:
        rec=r['evidence']
        check(all(assets[rec['id']][k]==v for k,v in rec.items()),'release drift')
    check(not rel['draft'] and ptr['current']['code_commit']==A,'release pin')
    return branches

def preflight(s,inv,official,remote):
    resumed=resume_input(s,inv,official,remote)
    last=inv['days'][-1];_,p=origin(last)
    check(planned_window(datetime.fromisoformat(p['cutoff']),p['clubs'])==last['window'],'window')
    probe=datetime.fromisoformat(p['cutoff'])+timedelta(days=1)
    win=planned_window(probe,p['clubs'])
    status=admit_next(inv['state'],win,probe)
    check(status=='DENIED','new window authorized')
    scope=RunScope('daily',p['start'],probe,sha(official),'preflight',tuple(p['clubs']))
    with closing(readonly(resumed)) as db:
        db.row_factory=sqlite3.Row
        due=list(gaps.due(db,scope))
    return dict(source=sha(resumed),origin=last['window'],prospective_key=win,automatic=status,
                due_readonly=len(due),authorized=AUTH,app=A,control=code(C),head=BASE,read_only=True)

def legacy(s,cmd,window=None):
    inv=read(R/'inventory.json')
    check(len(inv['days'])==3 and [x['day'] for x in inv['days']]==['2026-12-24','2026-12-25','2026-12-26'],'scope')
    # Historical recovery precedes any wall-clock routing or acquisition.
    if window:check(window in {r['window'] for r in inv['days']},'unknown window')


    heads=bind(s,inv)
    src=resolve_delivery_source(s,inv['ptr'])
    if cmd=='preflight':
        print(preflight(s,inv,src,read(R/'archive.json')));return
    if cmd=='replay':
        check(window==inv['days'][-1]['window'],'end of ordered replay range required')
        run_replays(inv,src);validate_comparisons(inv)
        return
    if cmd=='settle':
        check(heads[6]==inv['site'] or all(treeof(s,heads[5]).get(k)==oid(v) for k,v in settlement_files(inv).items()),'unexpected site')
        print('settlements',commit_reports(s,settlement_files(inv)),flush=True)
        return
    check(cmd in ('recover','verify') and window==inv['days'][-1]['window'],'explicit recovery window required')
    known=treeof(s,heads[5])
    check(all(known.get(k)==oid(v) for k,v in settlement_files(inv).items()),'missing settlement')
    last=inv['days'][-1]
    status=status_of(inv['state']['completed'].get(window),inv['state'].get('owner'),last['run'],
                     ROOTPATH+'runs/'+last['run']+'.json' in known,heads[6]!=inv['site'])
    check(status in ('settled','pending_readback','complete'),'not settled')
    if cmd=='verify':check(status=='complete','incomplete')
    print('resume',status,flush=True)
    if status=='complete':
        remote=read(R/'archive.json')
        check(s.get('releases/assets/'+str(remote['id']))['digest']==remote['digest'],'archive')
        first=read(R/('delivery-'+inv['days'][0]['day'])/'confirmed.json')
    else:
        validate_comparisons(inv)
        first=site_check(s,inv['site'],inv,R/('delivery-'+inv['days'][0]['day']))
        check(read(R/'http24.json')['verified'] and read(R/'http24.json')['site']==inv['site'],'24 public proof')
        write(R/('delivery-'+inv['days'][0]['day'])/'confirmed.json',first)
        remote=archive_remote(s,inv)
    check(s.head()==(BASE,inv['ptr']),'head drift')
    check(read(R/('delivery-'+last['day'])/'projection.json')['source']==sha(src),'formal input')
    final,action=deliver(s,inv,last)
    files=reports(inv,first,final)
    if status=='complete':
        check(all(known.get(k)==oid(v) for k,v in files.items()),'report drift')
        ref,count=heads[5],0
    else:ref,count=commit_reports(s,files,last['day'])
    pre=preflight(s,inv,src,remote)
    check(s.branch(REPORTS)==ref and s.branch('site')==final['commit'] and s.branch('main')==BASE,'concurrent ref')
    result=dict(action=action,report_writes=count,reports=ref,site=final['commit'],head=BASE,preflight=pre,
                state=status,run=last['run'],control=code(C),net_new=0,at=now().isoformat())
    write(R/(cmd+'.json'),result)
    print(result,flush=True)

def seal(s,p,src):
    out=F/(p['run']+'.zip')
    if not out.exists():
        tmp=out.with_suffix('.part')
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for f in list(F.glob('*.json'))+list(F.glob('audits-*/*.json')):
                z.write(f,f.relative_to(F))
            for h in set(read(F/'hits.json').values()):
                if not (F/'objects'/h).exists():
                    check(sha(W/'cache/objects'/h)==h,'cache object')
                    z.write(W/'cache/objects'/h,'objects/'+h)
            if SPECIAL:
                check(sha(W/'inputs/archive.zip')==INPUT,'original archive drift')
                z.writestr('source-reference.json',dump(dict(window=DAILY29,asset=961951897,digest=INPUT,
                           locations='records.json:archive_seq',source='objects/<sha256>')))
            for path in (() if SPECIAL else (F/'objects').iterdir()):
                check(sha(path)==path.name,'object')
                z.write(path,'objects/'+path.name)
            if (UP/'candidate.sqlite').is_file():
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
    def lookup(h):
        return next((x for x in s.get('releases/tags/'+TAG)['assets'] if x['name']==out.name),None)
    dest=F/'readback.zip'
    a=ensure_object(out,lookup,lambda f,h:s.upload(rel['id'],f),lambda v:download(s,v,dest))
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


TERM=read(C/'ops/cloud/mac_term.json')
FIRST=datetime.fromisoformat(TERM['first'])
END=datetime.fromisoformat(TERM['end'])
ORDINARY=False
SPECIAL=False

def activate():
    global ID,AUTH,TAG,ORDINARY
    ID=TERM['task'];AUTH=TERM['authority'];TAG='cur-recovery-'+ID[4:];ORDINARY=True

def original_seed(s,ptr,state,src):
    # Only the database owning this signed-off transition may use its delta.
    d=W/'inputs'
    check(sha(d/'archive.json')==TERM['seed'],'seed index')
    a=read(d/'archive.json')
    arc=d/'remote.zip'
    download(s,a,arc)
    with zipfile.ZipFile(arc) as z:
        inv=json.loads(z.read('inventory.json'));meta=json.loads(z.read('boundary.json'))
    if inv['ptr']['current']!=ptr['current']:
        check(ptr['generation']>inv['ptr']['generation'],'unknown predecessor')
        return src
    row=inv['days'][-1]
    check(state['completed'][row['window']]==inv['state']['completed'][row['window']] and sha(src)==meta['official'],'original settlement')
    origin=d/(row['window']+'.zip')
    download(s,row['evidence'],origin)
    with zipfile.ZipFile(origin) as z:
        v=json.loads(z.read('verified.json'))
        check(proof(v,row['evidence'])==state['completed'][row['window']]['proof'] and v['candidate']==meta['parent'],'original proof')
    first=restore_delta(src,origin,W/'cache'/meta['parent'])
    seed=restore_delta(first,arc,W/'cache'/a['recovery'])
    check(fingerprint(seed)==meta['fingerprints'] and fingerprint(src)['business']==meta['fingerprints']['business'],'seed fingerprint')
    first.unlink()
    return seed

def archive_for(s,owner):
    rel=s.get('releases/tags/'+TAG,opt=True)
    name=owner['run']+'.zip'
    a=next((a for a in (rel or {}).get('assets',[]) if a['name']==name),None)
    if not a:return None
    ev={k:a[k] for k in ('id','name','size','digest')}
    dest=W/'state'/owner['window']
    dest.mkdir(exist_ok=True)
    download(s,ev,dest/'readback.zip')
    with zipfile.ZipFile(dest/'readback.zip') as z:
        for k in ('verified','plan','claim','executor','parent','delivery-parent','seed'):
            v=json.loads(z.read(k+'.json'))
            path=dest/(k+'.json')
            if path.exists():check(read(path)==v,'conflicting '+k)
            else:write(path,v)
    write(dest/'evidence.json',ev)
    p=read(dest/'plan.json')
    check(binding(p)==owner and p['plan']==key({k:v for k,v in p.items() if k!='plan'}) and p['instruction']==AUTH,'archive binding')
    return p

def binding(p):
    return {k:p[k] for k in ('origin','controller','parent','version','app','tree','window','plan','run','attempt')}

DAILY29='c524241eb2bf7f82f0de2b48c2973ae666872d7e34ac4cf108192dc986beb6e2'
DAILY27='4c56b32b58aabbb1dc40e622696278a156aadfe870324fa2e6fea26654274056'
BRIDGE27='e6f52c519fdfb9612d385bb06538a97eee5d6e56afc4d5c88afe436540889efe'
def last_daily(state,clubs,at):
    tick=datetime.fromisoformat('2026-12-27T08:17:00+08:00')
    latest=None
    while tick<=at and tick<END:
        win=planned_window(tick,clubs)
        done=state['completed'].get(win)
        if done:
            owner=done['owner']
            check(owner['window']==win and owner['origin'] in ('mac-formal','hosted'),'unknown predecessor')
            latest=done
        tick+=timedelta(days=1)
    return latest

def settled(s,done,clubs,extra=False):
    """Read an immutable settlement and its recovery artifact, without changing the active tag."""
    owner=done['owner']
    key_id=owner['window']
    historic=key_id in (DAILY27,DAILY29,BRIDGE27)
    check(extra==(key_id in (BRIDGE27,supplement_key(clubs))),'window purpose')
    task=('CUR-20261227-004' if extra else 'CUR-20261226-002') if historic else EXTRA
    name=owner['run']
    prefix=('supplement-'+task[4:].replace('-','')+'-') if extra else 'mac-'+task.split('-')[1]+'-'
    check(re.fullmatch(re.escape(prefix)+r'\d+-[a-f0-9]{32}',name) and owner['origin']=='mac-formal','run identity')
    pair=[owner['app'],owner['tree']]
    old=[PREVIOUS,'4107241793b92ed616e3fc56e735834f794fd5dd']
    check(pair==(old if key_id==DAILY27 else BASE_APP if historic else [A,T]),'untrusted application')
    ref=s.branch(REPORTS)
    row=json.loads(s.file(ROOTPATH+'settlements/'+name+'.json',ref))
    check(row['run_id']==name and row['state']=='SETTLED' and row['window']==owner['window']
          and row['version']==done['version'] and row['proof']==done['proof'],'bad settlement')
    anchor=row['control_head']
    ledger=json.loads(s.file('workload/windows.json',anchor))
    check(not ledger['owner'] and ledger['completed'][owner['window']]==done and
          ledger['generation']==row['claim'][1],'settlement history')
    check(s.get('git/commits/'+anchor)['parents'][0]['sha']==row['claim'][0] and
          s.get('git/commits/'+row['claim'][0])['parents'][0]['sha']==owner['controller'],'settlement ancestry')
    after=json.loads(s.file('current.json',anchor))
    rel=s.get('releases/tags/cur-recovery-'+task[4:])
    asset,=[a for a in rel['assets'] if a['name']==name+'.zip']
    ev={k:asset[k] for k in ['id','name','size','digest']}
    check(ev==row['evidence'] and re.fullmatch('sha256:[0-9a-f]{64}',ev['digest']),'artifact receipt')
    archive=W/'cache'/(ev['digest'][7:]+'.progress.zip')
    download(s,ev,archive)
    with zipfile.ZipFile(archive) as z:
        plan,claim,parent,report,seed,boundary=[json.loads(z.read(k+'.json')) for k in
            ('plan','claim','parent','verified','seed','boundary')]
    expected=('7b6bc46edac0e40e32d2683c25b2ed536361a26d' if extra else 'b133207deadb019d3fdd257eaba67b503f280c6b') if historic else TERM['authority']
    check(plan['task']==task and plan['instruction']==expected and plan['clubs']==clubs and
          plan['plan']==key({k:v for k,v in plan.items() if k!='plan'}) and binding(plan)==owner and
          claim==row['claim'] and claim[2]==owner,'prior binding')
    control=['893bb3b7863c3b15cbe105edd226965ecf65bf4b','9e0d6ca6ed8907e9e1ae2be991fb0ad3366c3a96'] if pair==old else BASE_OPERATOR if historic else code(C)
    check(plan['control_code']==control,'prior control')
    check(json.loads(s.file('current.json',owner['controller']))==parent and
          parent['current']['database']['sha256']==owner['parent']==boundary['parent'] and
          parent['current']['version']==owner['version'] and report['candidate']==boundary['after'] and
          report['business_changed']==row['promoted'] and proof(report,ev)==done['proof'],'prior proof')
    if key_id==BRIDGE27:
        check(plan['intake']=='ca3a32dc0c5519fc9f86a61c003d5861433e4aa458800991fcdc7faeb1a94538' and
              plan['reviewed']=='aa2ae46da9dabd86fb8babbb7fd794fcad009ae47be754601d748eebe37daa89' and
              row['promoted'] and done['proof']==PARENT,'old bridge')
    elif extra:
        check(owner['window']==supplement_key(clubs) and plan['intake']==INPUT and plan['reviewed']==REVIEWED and
              eligible_supplement(parent) and row['promoted'],'unverified supplement')
    else:
        check(planned_window(datetime.fromisoformat(plan['cutoff']),clubs)==owner['window'],'predecessor clock')
    cur=after['current']
    check(cur['version']==done['version'],'settled version')
    if row['promoted']:
        check(after['generation']==parent['generation']+1 and after['previous']==parent['current'] and
              cur['parent_head']==claim[0] and cur['code_commit']==owner['app'] and
              cur['database']['sha256']==done['proof'],'broken parent chain')
    else:check(parent==after,'unchanged parent')
    return SimpleNamespace(parent=parent,after=after,report=report,seed=seed,plan=plan,claim=claim,archive=archive,
                           link=dict(window=owner['window'],proof=done['proof'],settlement=anchor,plan=owner['plan'],archive=ev['digest']))

def continuation(s,ptr,state,src,prior,clubs):
    # Resolve the cursor before claiming. A saved no-change database is distinct from the published snapshot.
    now_db=ptr['current']
    check(sha(src)==now_db['database']['sha256'],'parent bytes')
    link=dict(parent=sha(src),version=now_db['version'])
    special=state['completed'].get(supplement_key(clubs))
    crossed=prior is not None and prior['version']!=now_db['version']
    if crossed or (not prior and now_db['code_commit']==A and now_db['code_commit']!=PREVIOUS):
        check(special is not None,'missing intervening settlement')
        bridge=settled(s,special,clubs,True)
        check(bridge.after==ptr and now_db['database']['sha256']==special['proof'],'wrong child')
        link['bridge']=bridge.link
        base=bridge.parent
        root=cache_parent(s,base)
    else:
        bridge=None
        base=ptr
        root=src
    check(prior is not None,'missing daily anchor')
    if prior:
        check(prior['version']==base['current']['version'],'prior version')
        step=settled(s,prior,clubs)
        check(step.after==base,'previous pointer')
        link['daily']=step.link
        if step.report['business_changed']:
            check(prior['proof']==sha(root),'daily child')
            seed=root
        else:
            seed=restore_delta(root,step.archive,W/'cache'/step.report['candidate'])
            check(sha(seed)==step.report['candidate'] and fingerprint(seed)['business']==fingerprint(root)['business'],'progress drift')
        with closing(readonly(seed)) as db:
            chain=old_chain(db)
            check(chain and json.loads(chain[-1][-1])['binding']['plan']==step.plan['plan'],'prior execution')
    if step.plan['window']==DAILY29:
        check(step.archive.name==INPUT+'.progress.zip' and step.plan['cutoff']==BUSINESS and
              not step.report['business_changed'] and step.parent==base,'daily intake')
        first=settled(s,state['completed'][DAILY27],clubs)
        prev=settled(s,state['completed'][BRIDGE27],clubs,True)
        check(first.after==prev.parent and prev.after==base and first.claim[1]<prev.claim[1]<step.claim[1],'previous sequence')
        gen40=cache_parent(s,prev.parent)
        check(first.report['business_changed'] and sha(gen40)==first.link['proof'],'first parent')
        for dbfile,child,prior_step in [(gen40,prev,first),(root,step,prev)]:
            with closing(readonly(dbfile)) as db,zipfile.ZipFile(child.archive) as z:
                chain=old_chain(db)
                check(chain and chain==json.loads(z.read('parent-chain.json')) and
                      json.loads(chain[-1][-1])['binding']['plan']==prior_step.plan['plan'],'inherited batch')
            check(child.seed==dict(sha256=sha(dbfile),**fingerprint(dbfile)),'inherited seed')
        check(prev.plan['continuation']['daily']==first.link and step.plan['continuation']['daily']==first.link and
              step.plan['continuation']['bridge']==prev.link,'bridge links')
        link['validated_progress']=sha(seed)
        seed=root  # never carry the failed scan or backoff into the corrective replay
    fp=fingerprint(seed)
    inherited=dict(parent=sha(root),version=base['current']['version'],seed=sha(seed),recovery=fp['recovery'])
    if prior:inherited['daily']=step.link
    if 'validated_progress' in link:inherited['validated_progress']=link['validated_progress']
    if bridge:
        check(bridge.plan.get('continuation')==inherited and bridge.seed==dict(sha256=sha(seed),**fp),'unproven inheritance')
        check(not prior or step.claim[1]<bridge.claim[1],'settlement order')
        with closing(readonly(seed)) as db,zipfile.ZipFile(bridge.archive) as z:
            check(json.loads(z.read('parent-chain.json'))==old_chain(db),'previous batch')
        with closing(readonly(src)) as db:
            chain=old_chain(db)
            check(chain and json.loads(chain[-1][-1])['binding']['plan']==bridge.plan['plan'],'child execution')
        seed=src
        fp=fingerprint(seed)
    link.update(seed=sha(seed),recovery=fp['recovery'])
    return seed,link

def make_plan(s,head,ptr,clubs,win,run,link):
    at=datetime.fromtimestamp(int(run.split('-')[2])/1000000,timezone.utc)
    data=s.get('commits?path=current.json&sha='+head+'&per_page=1')[0]['sha']
    day=roster_day(at);local=at.astimezone(TZ)
    p=dict(task=ID,instruction=AUTH,origin='mac-formal',app=A,tree=T,control_code=code(C),controller=head,
           pointer_commit=data,clubs=clubs,window=win,version=ptr['current']['version'],parent=ptr['current']['database']['sha256'],
           run=run,attempt=1,cutoff=at.isoformat(),day=day,start=str(local.year-int(local.month<7))+'-07-01',expires=END.isoformat())
    if SPECIAL:
        check(win==supplement_key(clubs) and win!=planned_window(at,clubs),'supplement key')
        p.update(intake=INPUT,reviewed=REVIEWED,execution=p['cutoff'],cutoff=BUSINESS,evidence_cutoff=SEALED,
                 day=roster_day(datetime.fromisoformat(BUSINESS)))
    else:check(planned_window(at,clubs)==win,'claim clock')
    p['continuation']=link
    p['plan']=key(p)
    return p

def acquire(s,authority,head,ptr,state,clubs,win,prior):
    global BASE
    owner=state.get('owner')
    if owner:
        check(owner['window']==win and owner['run'].startswith(PREFIX),'foreign writer')
        BASE=owner['controller']
        check(s.get('git/commits/'+head)['parents'][0]['sha']==BASE,'claim parent')
    else:BASE=head
    run=owner['run'] if owner else PREFIX+str(int(now().timestamp()*1000000))+'-'+uuid.uuid4().hex
    at=datetime.fromtimestamp(int(run.split('-')[2])/1000000,timezone.utc)
    check(prior==last_daily(state,clubs,at),'predecessor drift')
    src=cache_parent(s,ptr)
    seed,link=continuation(s,ptr,state,src,prior,clubs)
    p=make_plan(s,BASE,ptr,clubs,win,run,link)
    b=binding(p)
    def approve(x):return x==b and writer_time() and code(C)==p['control_code'] and eligible_parent(ptr)
    ledger=Ledger(authority,approve)
    if owner:
        check(owner==b,'unverified owner')
        token=(head,state['generation'],b)
    else:
        check((supplement_key(clubs) if SPECIAL else planned_window(now(),clubs))==win,'window changed')
        authorize(s)
        check(authority.read()==(head,ptr,state) and eligible_parent(ptr) and writer_time()
              and code(E)==[A,T] and code(C)==p['control_code'] and sha(seed)==link['seed'],'preclaim drift')
        check((supplement_key(clubs) if SPECIAL else planned_window(now(),clubs))==win,'changed clock')
        if SPECIAL:
            check(planned_window(now(),clubs)==planned_window(at,clubs) and
                  last_daily(state,clubs,now())==prior,'new daily predecessor')
        queues(s,True);queues(s,False)
        check(writer_time() and sha(seed)==link['seed'],'elapsed')
        try:token=ledger.claim(head,ptr,b)
        except Exception:
            actual,parent,latest=authority.read()
            if latest.get('owner')!=b:
                if latest.get('owner') or win in latest.get('completed',{}):raise BlockingIOError('window race')
                raise
            check(parent==ptr and latest['generation']==state['generation']+1 and
                  s.get('git/commits/'+actual)['parents'][0]['sha']==head,'unconfirmed claim')
            token=(actual,latest['generation'],b)
        check(token is not None,'completed window')
    def held():
        h,par,st=authority.read()
        check((h,st['generation'],st['owner'])==token and par==ptr and approve(b),'lost fence')
    held()
    saved=archive_for(s,b)
    target=UP/'candidate.sqlite'
    if not saved:
        for k,v in [('plan',p),('parent',ptr),('claim',list(token))]:
            path=F/(k+'.json')
            if path.exists():check(read(path)==v,'stale checkpoint')
            else:write(path,v)
        if not (F/'delivery-parent.json').exists():write(F/'delivery-parent.json',s.branch('site'))
        check(sha(seed)==link['seed'] and sha(src)==link['parent'],'changed seed')
        write(F/'seed.json',dict(sha256=sha(seed),**fingerprint(seed)))
        write(F/'executor.json',dict(initial=code(C),current=code(C),time=now().isoformat()))
        ctx=RunContext('mac-formal',ledger,A,T,BASE,p['pointer_commit'],p['version'],p['parent'],p['plan'],win,run,1,F,now,Client,Cache(F,[]))
        if not (F/'verified.json').exists():
            try:stage(ctx,p,seed)
            except RuntimeError as exc:
                if not str(exc).startswith('recoverable_input_loss'):raise
                log=F/'audit/live_deployment/http_requests.jsonl'
                captures=[json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
                check(captures or SPECIAL,'missing interrupted inputs')
                ctx.objects.capture(captures,F)
                write(F/'records.json',captures)
                write(F/'interrupted.json',dict(error=str(exc),intake=p.get('intake')))
                held();seal(s,p,src)
                ledger.interrupt(token,ptr,read(F/'evidence.json'))
                raise
        if SPECIAL:check(reviewed_facts(target)==REVIEWED,'supplement differs from review')
        held();authorize(s)
        seal(s,p,src)
    rep=read(F/'verified.json')
    check(guard(s)[6]==read(F/'delivery-parent.json'),'site drift')
    held()
    write(F/'publishing.json',dict(expected=token[0],at=now().isoformat()))
    if rep['business_changed']:
        UP.mkdir(exist_ok=True)
        restore_delta(src,F/'readback.zip',target)
        check(sha(target)==rep['candidate'],'candidate digest')
        if SPECIAL:check(reviewed_facts(target)==REVIEWED,'supplement readback')
        compressed=UP/'database.sqlite.gz'
        if not compressed.exists():
            temporary=UP/(uuid.uuid4().hex+'.part')
            pack(target,temporary)
            temporary.replace(compressed)
        publish_with_export_preflight(s,target,compressed,token[0],A,UP,p['day'],acceptance=False,fence=(ledger,token))
    else:ledger.complete(token,ptr,proof=proof(rep,read(F/'evidence.json')))
    return authority.read()

def clean_stage(folder):
    # Delete only disposable paths inside the settled, verified run.
    for name in ['work.sqlite','copy.sqlite','raw','objects','update','readback.zip','delivery']:
        path=folder/name
        check(path.resolve()==path and path.is_relative_to(W/'state'),'unsafe cleanup')
        if path.is_dir():shutil.rmtree(path)
        elif path.is_file():path.unlink()
    if (folder/'plan.json').exists():
        run=read(folder/'plan.json')['run']
        if re.fullmatch('mac-[0-9]+-[0-9]+-[a-f0-9]+',run):(folder/(run+'.zip')).unlink(missing_ok=True)

def finish_window(s,head,ptr,done):
    extra=SPECIAL
    global BASE,R
    BASE=head
    b=done['owner'];run=b['run']
    p=archive_for(s,b)
    check(p and done['version']==ptr['current']['version'],'missing or superseded receipt input')
    rep=read(F/'verified.json');ev=read(F/'evidence.json');before=read(F/'parent.json')
    check(proof(rep,ev)==done['proof'] and read(F/'claim.json')[2]==b,'proof')
    if rep['business_changed']:
        check(ptr['previous']==before['current'] and ptr['current']['database']['sha256']==rep['candidate'],'child')
    else:check(ptr==before,'no change parent')
    finished=s.get('git/commits/'+head)['committer']['date']
    record=dict(finished_at=finished,day=p['day'],window=p['window'],run_id=run,run_attempt=p['attempt'],state='SETTLED',
                proof=done['proof'],claim=read(F/'claim.json'),control_head=head,evidence=ev,version=done['version'],
                collection=rep['collection'],promoted=rep['business_changed'],delivery='REQUIRES_SEPARATE_RECEIPT')
    commit_reports(s,{ROOTPATH+'settlements/'+run+'.json':encode(record)})
    src=resolve_delivery_source(s,ptr)
    data=s.get('commits?path=current.json&sha='+head+'&per_page=1')[0]['sha']
    row=dict(day=p['day'],parent=p['parent'],commit=data)
    inv=dict(head=head,ptr=ptr,data=data,site=read(F/'delivery-parent.json'),days=[row])
    R=F/'delivery';folder=R/('delivery-'+p['day'])
    project(src,inv,p['day'],folder)
    final,mode=deliver(s,inv,row)
    receipt=dict(rep,operation='supplement' if extra else 'daily',executor=read(F/'executor.json'),run_id=run,run_attempt=1,control=p,
        window=p['window'],started_at=p.get('execution',p['cutoff']),finished_at=finished,execution_origin=p['origin'],formal_ingestion=True,
        application_code_commit=A,before=before['current'],after=ptr['current'],transport=final,evidence=ev,
        status='PUBLISHED_PARTIAL_COVERAGE' if rep['business_changed'] else 'WINDOW_COMPLETE_NO_CHANGE',
        snapshot_publication=dict(published=rep['business_changed'],head=data,generation=ptr['generation']),
        delivery_target=dict(data_commit=data,version=done['version'],sha256=final['manifest']['browser_sha256']),
        publishable=True,deployment='PENDING_INDEPENDENT_PAGES',next_action='VERIFY')
    body=encode(receipt)
    paths=('runs/'+run,'attempts/'+run+'-1')+(() if extra else ('latest',))
    ref,count=commit_reports(s,{ROOTPATH+k+'.json':body for k in paths},p['day'])
    check(s.branch('site')==final['commit'] and s.head()==(head,ptr),'delivery drift')
    write(F/'receipt.json',dict(reports=ref,site=final['commit'],window=p['window'],writes=count,action=mode))
    if extra:return receipt
    clean_stage(F)
    print('DELIVERED',p['day'],mode,ref,flush=True)

def select_window(win):
    global F,UP
    check(re.fullmatch('[0-9a-f]{64}',win),'window key')
    F=W/'state'/win;UP=F/'update'
    F.mkdir(exist_ok=True)
    guardpath(F)

def verified_hosted(s,done,ptr,head,refs):
    owner=done['owner']
    run=owner['run']
    check(owner['app']==A and owner['tree']==T and run.isdigit() and done['version']==ptr['current']['version'],'hosted binding')
    job=s.get('actions/runs/'+run)
    check(job['event']=='schedule' and job['path']=='.github/workflows/data-platform.yml' and
          job['head_sha']==owner['controller'] and job['status']=='completed' and job['conclusion']=='success' and
          str(job['run_attempt'])==str(owner['attempt']),'cloud run')
    jobs=s.get('actions/runs/'+run+'/jobs?per_page=100')['jobs']
    check(any(j['conclusion']=='success' and any(x['name']=='Execute explicit cloud operation' and
          x['conclusion']=='success' for x in j['steps']) for j in jobs),'cloud operate')
    receipt=json.loads(s.file(ROOTPATH+'runs/'+run+'.json',refs[5]))
    check(receipt['application_code_commit']==A and receipt['collection_completed'] and receipt['formal_ingestion']
          and receipt['after']==ptr['current'] and receipt['window']==owner['window'] and
          receipt['claim']['owner']==owner and receipt['settlement']==head and receipt['finalized_by_independent_job']
          and receipt['workflow_conclusion']=='success','cloud delivery')
    ev=receipt['evidence']
    asset=s.get('releases/assets/'+str(ev['asset']))
    check(asset['state']=='uploaded' and asset['digest']=='sha256:'+ev['sha256'],'cloud archive')
    if receipt['status']=='WINDOW_COMPLETE_NO_CHANGE':
        check(receipt['before']==receipt['after'] and done['proof']==key(owner,ev)==receipt['proof'],'unchanged')
    else:
        check(receipt['site_publication']['commit']==refs[6] and receipt['snapshot_publication']['published']
              and done['proof']==ptr['current']['database']['sha256'],'promoted')
    manifest=json.loads(s.file('data/manifest.json',refs[6]))
    body=raw_file(refs[6],'data/browser.json',treeof(s,refs[6])['data/browser.json'])
    data=s.get('commits?path=current.json&sha='+head+'&per_page=1')[0]['sha']
    verify_frontend(manifest,dict(ptr,dataset_ref='main'),data,PREVIOUS,body)
    check(s.head()==(head,ptr) and s.branch('site')==refs[6],'delivery drift')
    write(W/'state/cloud-verified.json',dict(run=run,head=head,site=refs[6],window=owner['window'],at=now().isoformat()))


def run(s):
    global BASE,PREFIX
    clock=now()
    if (W/'state/cloud-verified.json').exists() or not in_term(clock):
        print('OUTSIDE_AUTHORITY',clock.isoformat(),code(C),flush=True)
        return
    authority=GitAuthority(s)
    BASE=s.branch('main')
    v=guard(s)
    head,ptr,state=authority.read()
    check(head==BASE and ptr['current']['code_commit']==A,'parent drift')
    clubs=sorted(r['club_id'] for r in read(E/'ops/cloud/clubs.json') if r['enabled'])
    check(len(clubs)==6,'clubs')
    PREFIX='mac-'+ID.split('-')[1]+'-'
    win=planned_window(clock,clubs)
    prior=last_daily(state,clubs,clock)
    known=treeof(s,v[5])
    at=FIRST;eligible=set()
    while at<=clock:
        w=planned_window(at,clubs);eligible.add(w);at+=timedelta(days=1)
        done=state.get('completed',{}).get(w)
        if not done:continue
        run=done['owner']['run']
        if done['owner']['origin']=='hosted':
            check(not state['owner'],'cloud owner')
            verified_hosted(s,done,ptr,head,v)
            return
        check(run.startswith(PREFIX),'unknown predecessor')
        prior=done
        k=ROOTPATH+'runs/'+run+'.json'
        if k not in known:
            check(not state.get('owner'),'busy')
            select_window(w)
            finish_window(s,head,ptr,done)
        else:
            check(known[k]==known.get(ROOTPATH+'attempts/'+run+'-1.json') and ROOTPATH+'settlements/'+run+'.json' in known,'incomplete receipt')
            select_window(w);clean_stage(F)
    if win in state['completed']:
        print('WINDOW_COMPLETE_NO_WRITE',win);return
    if state.get('owner'):
        owner=state['owner']
        if not owner['run'].startswith(PREFIX) or owner['window']!=win:raise BlockingIOError('foreign writer')
        win=owner['window']
    select_window(win)
    head,ptr,state=acquire(s,authority,head,ptr,state,clubs,win,prior)
    check(not state['owner'] and win in state['completed'],'unconfirmed settlement')
    finish_window(s,head,ptr,state['completed'][win])
    return

def run_due(s):
    run(s)


# Reviewed, one-parent supplement. Never invoked by launchd, never a daily window.
PREVIOUS='2c4a30c1c5d26ac7c1ae3d15af2fffc6ed829c0d'
EXTRA='CUR-20261229-001'
BUSINESS='2026-12-29T00:17:13.615977+00:00'
SEALED='2026-12-29T01:14:33.224245+00:00'
PARENT='8c11d1308213af065655a702fe608f6091bda6239db7db794249c43849306a58'
INPUT='52f3cff6b95c846e9cc89e104baf0b1f3441776b944e855eb0e06e91f57c0836'
REVIEWED='c0f2ade64dc72e3c29855abb70f854229834912b41b7c8ab9d7fefbb4d257dd1'

def writer_time():
    if not SPECIAL:return in_term(now()) and not (W/'state/cloud-verified.json').exists()
    clock=now()
    at=datetime.fromisoformat('2026-12-29T08:17:00+08:00')
    while at<END:
        if abs((clock-at).total_seconds())<=3600:return False
        at+=timedelta(days=1)
    return datetime.fromisoformat(SEALED)<=clock<END

def eligible_parent(ptr):
    cur=ptr['current']
    if not SPECIAL:return cur['code_commit']==A
    return eligible_supplement(ptr)

def eligible_supplement(ptr):
    cur=ptr['current']
    return cur['code_commit']==BASE_APP[0] and cur['database']['sha256']==PARENT

def supplement_key(clubs):
    return key(EXTRA,sorted(clubs),'2026-07-01',BUSINESS,PARENT,INPUT)

class Archived(Resumable):
    """Receipts are immutable. Discovery can only address proven response chains."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        from urllib.parse import urljoin
        self.path=W/'inputs/archive.zip'
        check(sha(self.path)==INPUT,'archive')
        self.by_url={};self.used=set();self.links={}
        with zipfile.ZipFile(self.path) as z:
            check(len(z.namelist())==len(set(z.namelist())),'duplicate members')
            plan=json.loads(z.read('plan.json'))
            phase=json.loads(z.read('result.json'))['club_recovery']['phases'][0]
            check(plan['parent']==PARENT and plan['cutoff']==BUSINESS and phase['finished']==SEALED,'clock proof')
            self.records=[]
            for i,r in enumerate(json.loads(z.read('records.json'))):
                check(plan['run']==r['run_id'] and BUSINESS<=r['request_timestamp']<=r['response_timestamp']<=SEALED,'source binding')
                h=r['sha256']
                body=z.read('objects/'+h)
                check(digest(body)==h and len(body)==r['size'],'archive object')
                dest=self.root/'objects'/h
                if not dest.exists():dest.write_bytes(body)
                check(sha(dest)==h,'retained digest')
                row=dict(r,archive_seq=i,source_run=r['run_id'],run_id=self.run_id,path='objects/'+h)
                self.records.append(row)
                self.by_url.setdefault(row['url'],[]).append(row)
                if r['http_status']==308:
                    target=urljoin(r['url'],{k.lower():v for k,v in r['headers'].items()}['location'])
                    check(urlsplit(target).scheme=='https' and urlsplit(target).netloc==urlsplit(r['url']).netloc,'redirect')
                    self.links[i]=target
            check(len(self.records)==940 and len(self.by_url)==935 and sum(map(self.business,self.records))==670,'intake count')
        write(self.root/'redirects.json',{str(i):[v,[r['archive_seq'] for r in self.by_url.get(v,[])]] for i,v in self.links.items()})
    @staticmethod
    def business(row):
        return row['http_status']==200 and row['purpose']!='robots' and row['status']=='SUCCESS'
    def pair(self,row):
        self.used.add(row['archive_seq'])
        return dict(row,asset=TAG),(self.root/row['path']).read_bytes()
    def lookup(self,url,kind):
        for row in self.by_url.get(url,[]):
            i=row['archive_seq']
            choices=self.by_url.get(self.links[i],[]) if i in self.links else [row]
            for item in choices:
                if self.business(item) and item['archive_seq'] not in self.used and item['purpose']==kind:
                    return self.pair(item)
    def remaining(self):
        for row in self.records:
            if self.business(row) and row['archive_seq'] not in self.used:
                yield self.pair(row)
    def raw(self,*args,**kwargs):
        raise PermissionError('offline only')

def reviewed_facts(path):
    # Bind semantic values across runs, independent of run ids, audit clocks and SQLite page order.
    queries=[
        'select club_id,player_id,status,effective_from,end_exclusive,date_precision,verification_status from club_management_events',
        'select match_id,club_id,player_id,participation_status,minutes from player_match_minutes',
        'select match_id,player_id,participation_status,minutes from international_appearances',
        "select match_id,club_id,player_id,before_json from validation_fact_revisions where reason='SUPERSEDED_DUPLICATE'",
        'select pid,team,start,stop from wl_external_service',
        """select club_id,match_id,player_id,json_extract(after_json,'$.evidence.survivor'),
        json_extract(after_json,'$.evidence.status'),json_extract(after_json,'$.evidence.minutes')
        from validation_fact_revisions where reason='CONFIRMED_QUARANTINED_PEER'"""]
    with closing(readonly(path)) as db:
        if db.execute("select 1 from sqlite_master where name='wl_observed'").fetchone() and db.execute(
                "select 1 from wl_observed where parser='prior_club/1'").fetchone():
            queries.append("""select a.dependency,a.digest,json_extract(c.payload,'$.previous.teamId')
                from wl_observed a join wl_claim c on c.id=a.detail where a.parser='prior_club/1'
                and not exists(select 1 from wl_superseded where old=c.id)""")
        return key([sorted(dump(list(row)) for row in db.execute(q)) for q in queries])

def run_supplement(s):
    global SPECIAL,BASE,PREFIX
    activate()
    SPECIAL=True
    PREFIX='supplement-20261229001-'
    BASE=s.branch('main')
    check(now()<END,'expired supplement')
    check(s.api('GET',s.base)['private'] is True,'private data only')
    guards=guard(s)
    authority=GitAuthority(s)
    head,ptr,state=authority.read()
    check(BASE==head,'control drift')
    clubs=sorted(r['club_id'] for r in read(E/'ops/cloud/clubs.json') if r['enabled'])
    check(len(clubs)==6,'clubs')
    win=supplement_key(clubs)
    existing=[w for w,d in state['completed'].items() if d['owner']['run'].startswith(PREFIX)]
    check(not existing or existing==[win],'supplement already settled on another parent')
    select_window(win)
    done=state['completed'].get(win)
    if done:
        check(not state['owner'] and done['owner']['app']==A and done['owner']['parent']==PARENT,'settlement')
        if (F/'receipt.json').exists():
            check(read(F/'receipt.json')['site']==s.branch('site') and done['version']==ptr['current']['version'],'superseded')
            print('ALREADY_DELIVERED')
            return
    else:
        check(eligible_parent(ptr) and writer_time(),'rebase or window conflict')
        archive=W/'inputs/archive.zip'
        check(sha(archive)==INPUT,'intake digest')
        with zipfile.ZipFile(archive) as z:
            rows=json.loads(z.read('records.json'))
            check(max(datetime.fromisoformat(r['response_timestamp']) for r in rows)<=now(),'future evidence')
        check(json.loads(s.file('data/manifest.json',guards[6]))['version']['sqlite_sha256']==PARENT,'transport drift')
        prior=last_daily(state,clubs,now())
        check(prior==state['completed'][DAILY29],'newer daily')
        head,ptr,state=acquire(s,authority,head,ptr,state,clubs,win,prior)
        done=state['completed'][win]
        check(not state['owner'] and done['owner']['parent']==PARENT,'settlement')
    return finish_window(s,head,ptr,done)

def main():
    import argparse
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument('operation',choices=['run-due','supplement'])
    parser.add_argument('--window')
    arg=parser.parse_args()
    started=time.monotonic()
    with (W/'state/exclusive').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            if arg.operation=='supplement':
                check(not arg.window,'fixed supplement only')
                return run_supplement(Store())
            if arg.operation=='run-due':
                check(not arg.window,'ordinary clock only')
                activate()
                if not in_term(now()):run_due(None)
                else:run_due(Store())
            else:raise PermissionError('retired operation')
        except (OSError,json.JSONDecodeError,subprocess.SubprocessError,IncompleteRead) as e:
            print(dump(dict(stage=arg.operation,host='github',error=type(e).__name__,
                reason=type(getattr(e,'reason',e)).__name__,elapsed=round(time.monotonic()-started,2))),file=sys.stderr)
            raise SystemExit(75)
if __name__=='__main__':main()
