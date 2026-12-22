"""Historical content graph. No credentials or remote mutations in business code."""
import base64, gzip, hashlib, http.client, json, os, re, sqlite3, subprocess, time
from contextlib import closing,contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha,unpack,inspect
from squad_pipeline.international_store import digest
from .historical_local_state import safe,save,read,assert_parent

TASK='HIST-20261223-002'
BASE='2338cdfdeef9657d245804b6dcd8b9c492a42cca'
DATABASE='6bda6c8a5d3d8d68f85c2271238ec9a4dbbb30971985cdbfca3b0a312c6a41c4'
RESTORE='863e5a5ad4c935aa274ecf3960129884498ea61a'
CONTROL={"HANDOFF_READY":"a14a3de01081cbac301eaa02adb0ca25257d896d","HISTORICAL_UNIT_MATRIX.json":"29313b2a724fa6bf1270d192a7be09c3229d51b4","current.json":"1752d3130f1bb33b31c3b0306e21e7fa727a9c55","historical-batch-request.json":"a1a138ee0c03d39c3980992539152e190c5f0daf","historical-handoff.json":"ee2535cca61319cd9ebaa1b0a62be237beb06486"}
REPORT='reports/historical/20261223/HIST-20261223-002/'
PREVIOUS='reports/historical/20261223/HIST-20261223-001/'
MODES=('preflight','baseline-check','blind-prepare','blind-run','blind-score','real-sample','real-delta',
       'repeat-check','cold-check','summary')


def check(test,reason):
    if not test:
        raise ValueError(reason)


def log(root,entry):
    with safe(root,root/'traffic.jsonl').open('a') as f:
        f.write(json.dumps(entry,separators=(',',':'))+'\n')
        f.flush()


@contextmanager
def meter(root,mode):
    """Count response body bytes including redirects and retries, never signed URLs."""
    conn=http.client.HTTPConnection
    response=http.client.HTTPResponse
    call,start,receive=conn.request,conn.getresponse,response.read
    entries=[]
    def request(self,method,url,*args,**kw):
        check(method=='GET','READ_ONLY')
        path=urlsplit(url).path
        origin=getattr(self,'_tunnel_host',None) or self.host
        row=dict(stage=mode,origin=origin,resource=path if origin=='api.github.com' else
                 'CDN' if 'github' in origin or path.startswith('/github-production') else path,bytes=0,status=None)
        entries.append(row)
        self._historical=row
        return call(self,method,url,*args,**kw)
    def reply(self,*a,**kw):
        r=start(self,*a,**kw)
        r._historical=self._historical
        r._historical['status']=r.status
        return r
    def consume(self,*a,**kw):
        data=receive(self,*a,**kw)
        if hasattr(self,'_historical'):
            self._historical['bytes']+=len(data)
        return data
    try:
        with patch.object(conn,'request',request),patch.object(conn,'getresponse',reply),patch.object(response,'read',consume):
            yield entries
    finally:
        for x in entries:
            log(root,x)
        log(root,dict(stage=mode,requests=len(entries),response_bytes=sum(x['bytes'] for x in entries),
            kib=int(subprocess.check_output(['du','-sk',str(root)]).split()[0])))


def binding(root,parent,code,database):
    from .historical_local import checked_checkout,git
    check((root/'.owner').read_text().strip()==TASK and root==ROOT.parent and
          root.name.startswith('.hist-local-20261223-002-') and database==DATABASE and
          all(re.fullmatch('[0-9a-f]{40}',x) for x in (parent,code)) and
          not git(ROOT,'status','--porcelain'),'SCOPE_OR_CODE')
    return dict(task=TASK,parent=parent,code=code,tree=checked_checkout(ROOT,code),
                database=database,restore=RESTORE,controls=CONTROL)


def read_tree(store,head):
    row=store.api('GET',store.base+'/git/trees/'+head)
    check(not row['truncated'],'TREE_INCOMPLETE')
    return {x['path']:x['sha'] for x in row['tree']}


def ensure_parent(store,parent):
    from .historical_local import BRANCH
    ref=store.api('GET',store.base+'/git/ref/heads/'+BRANCH)
    assert_parent(parent,ref['object']['sha'])
    tree=read_tree(store,parent)
    check(all(tree[k]==v for k,v in CONTROL.items()),'BUSINESS_POINTER_DRIFT')
    current=parent
    changes=[]
    while current!=BASE:
        commit=store.api('GET',store.base+'/git/commits/'+current)
        check(len(commit['parents'])==1 and len(changes)<24,'PARENT_ANCESTRY')
        current=commit['parents'][0]['sha']
        earlier=read_tree(store,current)
        diff=sorted(k for k in tree.keys()|earlier.keys() if tree.get(k)!=earlier.get(k))
        check(set(diff)<={'reports','historical-software.json'},'BUSINESS_TREE_DRIFT')
        changes.append([current,diff])
        tree=earlier
    return changes


def blob(store,token,expected=None):
    row=store.api('GET',store.base+'/git/blobs/'+token)
    data=base64.b64decode(row['content'])
    check(row['sha']==token and hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==token
          and (not expected or hashlib.sha256(data).hexdigest()==expected),'BLOB_DIGEST')
    return data


def preflight(store,root,b):
    changes=ensure_parent(store,b['parent'])
    mode='bootstrap' if b['parent']==BASE else 'indexed'
    if (root/'first/scope.json').is_file() and (root/'baseline.sqlite').is_file():
        original=read(root/'first/scope.json')
        check(original['scope']['parent']==BASE and original['signature']==digest(original['scope'])
              and sha(root/'baseline.sqlite')==DATABASE,'BOOTSTRAP_DRIFT')
        mode='bootstrap'
    if mode=='indexed':
        # A registered index is mandatory for all subsequent tasks.
        graph=store.pinned(b['parent'],REPORT+'dependencies.json')
        check(graph['database']==DATABASE and graph['controls']==CONTROL and
              graph['schema']==1 and graph['objects'] and graph['restore']==RESTORE,'INDEX_INCOMPATIBLE')
        save(root/'graph.json',graph)
    scope=dict(b,mode=mode,changes=changes,graph=sha(root/'graph.json') if mode=='indexed' else None,
               windows=['2024-07-01','2026-07-01'],purpose='HISTORICAL_ISOLATED')
    save(root/'scope.json',dict(scope=scope,signature=digest(scope)))
    return scope


def verify_scope(root,b,path):
    check(path==safe(root,root/'scope.json'),'SCOPE_PATH')
    row=read(path)
    s=row['scope']
    check(row['signature']==digest(s) and all(s[k]==v for k,v in b.items()) and
          s['mode']==('bootstrap' if b['parent']==BASE or (root/'first/scope.json').is_file() else 'indexed') and
          s['windows']==['2024-07-01','2026-07-01'] and s['purpose']=='HISTORICAL_ISOLATED','SCOPE_DRIFT')
    if s['mode']=='indexed':
        check(sha(root/'graph.json')==s['graph'],'INDEX_CHANGED')
    return s


def bootstrap(store,root,scope):
    from .historical_transfer import fetch
    from .historical_local import BRANCH
    h=store.pinned(BASE,'historical-handoff.json')
    check(h['database_sha256']==scope['database'] and h['data_ref']==BRANCH and h['code_commit']==RESTORE,'BASE')
    store.bind_assets(BASE,[h['manifest_asset'],h['database_asset'],*h['evidence_assets']])
    for key in ('current.json','HANDOFF_READY',h['matrix_file']['path']):
        store.pinned(BASE,key)
    check(sha(root/'inputs'/BASE/h['matrix_file']['path'])==h['matrix_file']['sha256'],'MATRIX')
    manifest=read(fetch(store,h['manifest_asset'],BASE))
    check(manifest['candidate_sha256']==DATABASE,'CANDIDATE_MANIFEST')
    packed=fetch(store,h['database_asset'],BASE)
    dest=safe(root,root/'baseline.sqlite')
    if not dest.exists():
        unpack(packed,dest)
    check(sha(dest)==DATABASE,'CANDIDATE_CHANGED')
    inspect(dest,read(root/'inputs'/BASE/'current.json')['current']['database'])
    return h,manifest


def local_restore(store,root,scope):
    from .historical_delivery import stage
    from .historical_local import checked_checkout
    checked_checkout(root/'restore-code',scope['restore'])
    if scope['mode']=='bootstrap':
        h,manifest=bootstrap(store,root,scope)
        context=stage(store,h,root/'restore-code',root,automatic=True,dependencies=scope)
    else:
        context=stage(store,dict(code_commit=RESTORE,database_sha256=scope['database']),root/'restore-code',
                      root,automatic=True,dependencies=scope)
    save(root/'context.json',dict(scope=digest(scope),context=context))
    return context


def materialize(store,root,scope):
    if scope['mode']=='indexed':
        graph=read(root/'graph.json')
        return dict(mode='INDEXED',database=DATABASE,frozen=graph['frozen'],references=graph['references'],
                    state='NOT_LOADED_NOT_VERIFIED',requested=[])
    return build_inputs(store,root,scope)


def build_inputs(store,root,scope):
    from .historical_workload import engine
    from .historical_layers import restore_selected
    from .historical_transfer import fetch
    h=read(root/'inputs'/BASE/'historical-handoff.json')
    manifest=read(root/'asset-cache'/str(h['manifest_asset']['id']))
    inputs={}
    for file in ('calendar-history','identity-review','action-plan'):
        inputs[file]=store.pinned(BASE,PREVIOUS+file+'.json')
    d=store.pinned(BASE,'historical-workload-spells.json')
    check(digest(d)==h['latest_delivery']['files']['spells'],'SPELLS')
    targets={r['sha256'] for x in inputs['identity-review'].values() for r in x['identity']
             if r['provider']=='11v11' and r.get('side')=='Brazil' and r.get('minutes')}
    pool={z['sha256'] for x in inputs['calendar-history']['players'].values() for r in x['rows']
          for z in r['witnesses']}
    with closing(sqlite3.connect((root/'baseline.sqlite').as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        db.row_factory=sqlite3.Row
        partial=engine.resume(db,'partial')
        directory={f['directory'] for f in partial['fixtures'] if f.get('sha256') in pool}
        chosen={f['sha256'] for f in partial['fixtures'] if f.get('sha256') and
            (f.get('directory') in directory or f['sha256'] in targets)}
        # The neighbouring non-Brazil fixtures are included before any scoring.
        check(len(targets)==3 and len(pool)>=35,'REGISTERED_INPUTS')
    wanted={x['path'] for x in manifest['files'] if x['sha256'] in chosen}
    selected=restore_selected(store,root/'restore',manifest,h['evidence_assets'],wanted)
    release={}
    for key,rec in h['latest_delivery']['snapshot_check'].items():
        tag=rec['tag']
        if tag not in release:
            release[tag]=store.api('GET',store.base+'/releases/tags/'+tag)['assets']
        asset,=[a for a in release[tag] if a['name']==rec['asset']]
        check(asset['digest']=='sha256:'+rec['sha256'],'FROZEN_DIGEST')
        packed=fetch(store,dict(id=asset['id'],sha256=rec['sha256'],size=asset['size']),BASE)
        obj=json.loads(gzip.decompress(packed.read_bytes()))
        check(engine.verify_snapshot(obj,key,rec['database'])==rec['freeze'],'FREEZE')
        dest=safe(root,root/'static'/rec['asset'])
        dest.parent.mkdir(exist_ok=True)
        if not dest.exists():
            os.link(packed,dest)
        check(sha(dest)==rec['sha256'],'STATIC')
    return dict(mode='BOOTSTRAP',database=DATABASE,selection=selected,static=len(h['accepted_snapshots']),
                archived=len(pool),target_sheets=len(targets),transport=dict(store.stats))


def windowed(fn):
    """Window jobs use a verified projection. Full transactions keep the complete DB ABI."""
    from functools import wraps
    @wraps(fn)
    def dispatch(*args,discovery=None,**kw):
        if discovery is None:
            return fn(*args,**kw)
        check(not args and not kw,'MIXED_WORKLOAD')
        from . import historical_discovery
        return getattr(historical_discovery,fn.__name__)(*discovery)
    return dispatch

def hydrate(store,root,graph,key):
    from .historical_material_index import materialize_window
    folder=safe(root,root/'objects')
    folder.mkdir(exist_ok=True)
    def obtain(token):
        check(re.fullmatch('[0-9a-f]{64}',token) and token in graph['objects'],'UNINDEXED')
        spec=graph['objects'][token]
        dest=safe(root,folder/(token+'.gz'))
        if not dest.is_file():
            data=blob(store,spec['git'],spec['sha256'])
            tmp=safe(root,dest.with_suffix('.part'))
            tmp.write_bytes(data)
            tmp.replace(dest)
        check(sha(dest)==spec['sha256'] and dest.stat().st_size==spec['size'],'CORRUPT_SHARD')
        raw=gzip.decompress(dest.read_bytes())
        check(hashlib.sha256(raw).hexdigest()==token,'RAW_DIGEST')
        return raw
    return materialize_window(graph,key,obtain,folder)
