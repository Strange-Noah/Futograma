"""Run only in a private disposable local fixture. No credentials or live network."""
import os,sys,platform,socket,importlib.util,tempfile,json,shutil,zipfile,base64,sqlite3,hashlib,contextlib
from pathlib import Path
from unittest.mock import patch
from datetime import datetime,timedelta
C=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('daily',C/'ops/cloud/mac_daily.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
root=m.W
trace=[]
class Crash(BaseException):pass
def event(k):
    global fail
    trace.append(k)
    if fail==k:
        fail=''
        raise Crash(k)
class Repo(m.Store):
    def __init__(self,ptr,manifest):
        m.GitHubStore.__init__(self,m.D,'isolated')
        self.files={};self.refs={};self.parents={};self.stamps={};self.blobs={};self.tags={};self.assets={}
        self.data='f'*40
        for ref,files in [('main',{'current.json':ptr,'workload/windows.json':{'generation':0,'owner':None,'completed':{}}}),('site',{'data/manifest.json':manifest}),(m.REPORTS,{})]:
            h=m.key(ref)[:40];self.refs[ref]=h;self.files[h]={k:self.blob(m.encode(x)) for k,x in files.items()}
    def blob(self,b):
        h=m.oid(b);self.blobs[h]=b;return h
    def upload(self,i,path):
        f=lab/('asset-'+str(len(self.assets)))
        shutil.copyfile(path,f)
        a=dict(id=len(self.assets)+1,name=path.name,size=f.stat().st_size,digest='sha256:'+m.sha(f))
        self.assets[a['id']]=f
        next(v for v in self.tags.values() if v['id']==i)['assets'].append(a)
        return a
    def download(self,i,path):shutil.copyfile(self.assets[i],path)
    def api(self,method,path,data=None,allow404=False):
        assert path.startswith(self.base+'/')
        k=path[len(self.base)+1:]
        if k.startswith('git/ref/heads/'):return {'object':{'sha':self.refs[k[14:]]}}
        if k.startswith('contents/'):
            name,h=k[9:].split('?ref=')
            return {'content':base64.b64encode(self.blobs[self.files[h][name]]).decode()}
        if k.startswith('commits?path='):return [{'sha':self.data}]
        if k.startswith('git/commits/'):
            h=k.split('/')[-1];return {'committer':{'date':self.stamps.get(h)},'tree':{'sha':h},'parents':[{'sha':self.parents.get(h)}]}
        if k.startswith('git/trees/'):
            t=self.files[k.split('/')[-1].split('?')[0]]
            return {'sha':k.split('/')[-1].split('?')[0],'tree':[dict(path=k,sha=v,type='blob') for k,v in t.items()]}
        if k=='git/blobs':return {'sha':self.blob(base64.b64decode(data['content']))}
        if k.startswith('git/blobs/'):return {'content':base64.b64encode(self.blobs[k.split('/')[-1]])}
        if k=='git/trees':
            t=self.files[data['base_tree']].copy()
            for v in data['tree']:t[v['path']]=v.get('sha') or self.blob(v['content'].encode())
            h=m.key(t)[:40];self.files[h]=t;return {'sha':h}
        if k=='git/commits':
            h=m.key(data)[:40];self.files[h]=self.files[data['tree']];self.parents[h]=data['parents'][0];self.stamps[h]=clock.isoformat()
            if data['message'].startswith('site:'):assert self.parents[h]==m.SITE
            return {'sha':h}
        if k.startswith('git/refs/heads/'):
            ref=k[15:];h=data['sha'];old=self.refs[ref]
            assert not data['force'] and self.parents[h]==old
            self.refs[ref]=h
            if ref=='main':
                if self.files[h]['current.json']!=self.files[old]['current.json']:self.data=h
                event('claim' if m.GitAuthority(self).read()[2]['owner'] else 'settle')
            elif ref=='site':event('site')
            else:
                event('receipt' if self.files[h].get(m.ROOTPATH+'latest.json')!=self.files[old].get(m.ROOTPATH+'latest.json') else 'settlement')
            return {}
        if k=='releases':
            tag=data['tag_name'];assert tag not in self.tags
            self.tags[tag]=dict(id=len(self.tags)+1,assets=[]);return self.tags[tag]
        if k.startswith('releases/tags/'):return self.tags.get(k.split('/')[-1])
        if k.startswith('releases/') and method=='PATCH':return {}
        raise AssertionError(k)

def response(self,url,purpose,conditional=True):
    if url not in sources:return dict(url=url,status='SOURCE_UNAVAILABLE',error='fixture_miss',http_status=None),b''
    z,r=sources[url];b=z.read('objects/'+r['sha256'])
    path=Path('raw',r['sha256'])
    (self.root/'raw').mkdir(exist_ok=True)
    (self.root/path).write_bytes(b)
    v=dict(r,run_id=self.run_id,path=str(path))
    self.calls+=1;self.records.append(v)
    return v,b

def guard(s):
    return [None,None,None,{},'isolated',s.branch(m.REPORTS),s.branch('site')]

def snap():
    h,ptr,state=m.GitAuthority(repo).read()
    return dict(head=h,refs=repo.refs.copy(),owner=bool(state.get('owner')),windows=len(state['completed']),generation=ptr['generation'],sha=ptr['current']['database']['sha256'])

def attempt(name,fault='',error=None):
    global fail
    fail=fault;trace.clear()
    before=snap()
    code=0
    try:m.main()
    except Crash:code=99
    except SystemExit as e:raise e.__context__
    except (ValueError,PermissionError) as ex:
        if error is None or error not in str(ex):raise
        code=1
    assert not fail and code==(99 if fault else 1 if error else 0),(name,trace)
    row=dict(name=name,clock=clock.isoformat(),before=before,after=snap(),events=list(trace),exit=code)
    print(name,code,trace,flush=True)
    result['cases'].append(row)
    m.write(root/'checks/trace.json',result)
    return row

def wipe():
    shutil.rmtree(lab/'state');(lab/'state').mkdir()
    (lab/'state/unused').mkdir();(lab/'state/unused/publishing.json').write_text('{}')

def verified():
    h,p,st=m.GitAuthority(repo).read()
    assert st['owner'] is None
    rec=json.loads(repo.file(m.ROOTPATH+'latest.json',repo.branch(m.REPORTS)))
    assert rec['after']==p['current'] and rec['transport']['commit']==repo.branch('site')
    assert rec['transport']['manifest']['as_of']==m.roster_day(clock)
    assert rec['transport']['ui']['accepted']
    trace_data=rec['recovery_or_retry_actions']['club_recovery']
    a=repo.assets[rec['evidence']['id']]
    with zipfile.ZipFile(a) as z:
        seed=json.loads(z.read('seed.json'));meta=json.loads(z.read('boundary.json'))
    db=lab/'check.sqlite';db.unlink(missing_ok=True)
    m.restore_delta(lab/'parents'/meta['parent'],a,db)
    fp=m.fingerprint(db)
    if rec['business_changed']:shutil.copyfile(db,lab/'parents'/meta['after'])
    body=json.loads(repo.file('data/browser.json',repo.branch('site')))
    totals=m.window_totals(body)
    info=dict(day=rec['control']['day'],seed=seed,fp=fp,candidate=rec['candidate'],formal=p['current']['database']['sha256'],
        delta=trace_data['delta'],sums=list(map(sum,zip(*totals.values()))),manifest=rec['transport']['manifest'],positions=len(totals),windows=m.key(totals))
    print(str(info)[:620],info['sums'],flush=True)
    result['days'].append(info)
    return info

if __name__=='__main__':
    os.umask(0o077)
    assert not any(os.environ.get(x) for x in ('GITHUB_TOKEN','GH_TOKEN'))
    sys.argv=['mac_daily.py','run-due']
    with tempfile.TemporaryDirectory(dir=root/'tmp') as td,contextlib.ExitStack() as stack:
        lab=Path(td);m.W=lab
        (lab/'inputs').mkdir()
        for k in ['archive.json','remote.zip']:(lab/'inputs'/k).hardlink_to(root/'inputs'/k)
        for d in ['state','cache','parents']:(lab/d).mkdir()
        inv=m.read(root/'inputs/inventory.json')
        sources={}
        for r in reversed(inv['days']):
            z=stack.enter_context(zipfile.ZipFile(root/'inputs'/(r['window']+'.zip')))
            for rec in json.loads(z.read('records.json')):sources[rec['url']]=z,rec
        base=json.loads(z.read('parent.json'))
        # Mount the exact pre-image as an independent dataset after the migration.
        base['generation']=inv['ptr']['generation']+1
        c=base['current'];src=root/'inputs/previous.sqlite'
        m.inspect(src,c['database'])
        shutil.copyfile(src,lab/'parents'/m.sha(src));shutil.copyfile(src,lab/'cache'/(str(base['generation'])+'.sqlite'))
        with m.closing(m.readonly(src)) as db:
            before=m.facts(db)
            for url,h in json.loads(z.read('hits.json')).items():
                dep=stack.enter_context(zipfile.ZipFile(root/'inputs/dependencies.zip')) if 'dep' not in globals() else dep
                archive=dep if 'objects/'+h in dep.namelist() else z
                sources[url]=archive,dict(status='SUCCESS',url=url,sha256=h,http_status=200,acquired_at=inv['days'][0]['time'],headers={},size=archive.getinfo('objects/'+h).file_size)
        with m.closing(m.readonly(root/'cache/37.sqlite')) as db:expect=m.difference(before,m.facts(db))
        assert expect['added'] and not expect['revised'] and not expect['disappeared']
        m.FIRST=datetime.fromisoformat(inv['days'][-1]['day']+'T08:17:00+08:00')+timedelta(days=2)
        m.END=m.FIRST+timedelta(days=4)
        clock=m.FIRST
        repo=Repo(base,dict(as_of=(clock.date()-timedelta(days=1)).isoformat(),version=dict(sqlite_sha256=m.sha(src))))
        m.Store=lambda:repo;m.guard=guard;m.authorize=lambda s:True
        m.now=lambda:clock
        m.raw_file=lambda ref,path,oid:repo.blobs[oid]
        m.Resumable.raw=response
        stack.enter_context(patch.object(socket.socket,'connect',side_effect=PermissionError('offline')))
        result=dict(code=m.code(C),app=m.code(m.E),baseline=m.fingerprint(src),expected=expect,cases=[],days=[])
        monitor=sys.monitoring
        monitor.use_tool_id(4,'ordinary verification')
        monitor.register_callback(4,monitor.events.PY_START,lambda code,offset:trace.append('call:'+code.co_name))
        for fn in (m.run_due,m.acquire,m.Ledger.claim,m.stage,m.collect,m.execute_phase,m.claim_due,m.update_run,m.run_audits,m.seal,m.publish_with_export_preflight,m.GitHubStore.publish,m.Ledger.complete,m.finish_window,m.commit_reports,m.continuation,m.project,m.export_all_matches,m.validate_export,m.pair,m.transport,m.site_check):
            monitor.set_local_events(4,fn.__code__,monitor.events.PY_START)
        original=repo.refs['main']
        old=repo.files[original]['workload/windows.json']
        repo.files[original]['workload/windows.json']=repo.blob(m.encode(dict(owner=dict(run='another'),completed={},generation=1)))
        busy=attempt('other writer',error='foreign writer')
        assert busy['before']==busy['after']
        repo.files[original]['workload/windows.json']=old
        with patch.object(m,'guard',lambda s: (setattr(m,'BASE','drift'),guard(s))[1]):
            drift=attempt('parent drift',error='parent drift')
            assert drift['before']==drift['after']
        attempt('claim loss','claim');wipe()
        attempt('promotion loss','settle');wipe()
        asset=repo.assets[1]
        repo.assets[1]=root/'inputs/archive.json'
        bad=attempt('corrupt asset',error='asset_download')
        assert bad['before']==bad['after']
        repo.assets[1]=asset;wipe()
        attempt('site loss','site');wipe()
        attempt('receipt loss','receipt');wipe()
        repeat=attempt('repeat')
        assert repeat['before']==repeat['after']
        one=verified()
        assert one['delta']==expect and one['candidate']==one['formal']
        clock+=timedelta(days=1)
        attempt('no change loss','settle');wipe()
        attempt('no change resume')
        two=verified()
        assert two['formal']==one['formal']!=two['candidate'] and two['windows']!=one['windows'] and two['sums']!=one['sums']
        clock+=timedelta(days=1)
        attempt('next site loss','site')
        assert m.read(m.F/'seed.json')['sha256']==two['candidate']
        wipe();clock+=timedelta(days=1)
        attempt('cross day')
        four=verified()
        assert sum(x['events'].count('call:publish') for x in result['cases'])==1
        assert all(sum(x['events'].count(event) for x in result['cases'])==4 for event in ['claim','settle','receipt','settlement'])
        assert snap()['generation']==base['generation']+1 and snap()['windows']==4
        assert sum(x['events'].count('call:collect') for x in result['cases'])==4
        assert sum(x['events'].count('site') for x in result['cases'])==4
        clock=m.END
        expired=attempt('expired');assert expired['before']==expired['after']
        monitor.free_tool_id(4)
        m.write(root/'checks/lab.json',result)
