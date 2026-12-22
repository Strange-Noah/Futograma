"""Historical validation, with a read-only remote and an explicit offline boundary."""
import argparse
import base64
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.request import OpenerDirector
from urllib.parse import urlsplit

from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha, inspect, unpack
from squad_pipeline.international_store import digest
from ops.cloud.historical_local import Transport, BRANCH, DEV, git, checked_checkout, require
from ops.cloud.historical_local_state import safe, read, save, exclusive

from . import historical_dependencies as dep
OWNER = dep.TASK
STEPS = ('preflight','restore-check','history-sample','replay','acceptance-check','summary')


def deny(*args, **kwargs):
    raise PermissionError('VALIDATION_READ_ONLY')


@contextmanager
def boundary(mode):
    if mode not in dep.MODES+('restore','history-sample','replay'):
        deny()
    hosts = {'preflight':{'api.github.com'},'restore':{
        'api.github.com','release-assets.githubusercontent.com','objects.githubusercontent.com','github.com'},
        'real-sample':{'www.fotmob.com','pub.fotmob.com','www.11v11.com','www.skysports.com'},
        'cold-check':{'api.github.com'}}.get(mode,set())
    original = OpenerDirector.open
    def restricted(opener, req, *args, **kw):
        parsed = urlsplit(req if isinstance(req,str) else req.full_url)
        if (parsed.scheme!='https' or parsed.netloc not in hosts or
                getattr(req,'get_method',lambda:'GET')()!='GET' or kw.get('data') is not None
                or (args and args[0] is not None)):
            deny()
        return original(opener,req,*args,**kw)
    with patch.object(OpenerDirector,'open',restricted):
        if hosts:
            yield
        else:
            with patch.object(socket.socket,'connect',deny),patch('socket.create_connection',deny):
                yield


class ReadOnly(Transport):
    upload = publish = prune = publish_foundation_receipt = deny

    def api(self, method, path, data=None, allow404=False):
        if method!='GET' or data is not None or not path.startswith(self.base+'/'):
            deny()
        for i in range(3):
            self.stats['api_reads'] += 1
            try:
                return super().api(method,path,None,allow404)
            except (OSError,RuntimeError,json.JSONDecodeError):
                if i==2:
                    raise
                time.sleep(2**i)

    def pinned(self,parent,name):
        path = safe(self.directory,self.directory/'inputs'/parent/name)
        proof = safe(self.directory,path.parent/'.verified'/path.name)
        if path.is_file() and proof.is_file() and sha(path)==proof.read_text():
            self.stats['git_hits'] += 1
            return read(path)
        item = self.api('GET',self.base+'/contents/'+name+'?ref='+parent)
        raw = self.read_content(item)
        require(hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()==item['sha'],'INPUT_BLOB')
        path.parent.mkdir(parents=True,exist_ok=True)
        proof.parent.mkdir(exist_ok=True)
        tmp = safe(self.directory,path.with_suffix('.partial'))
        tmp.write_bytes(raw)
        tmp.replace(path)
        proof.write_text(sha(path))
        self.stats['git_bytes']+=len(raw)
        return json.loads(raw)


def owner(root):
    require(root.parent==Path('/Users/strangenoah/Desktop/Futbol') and root.name.startswith('.hist-local-')
            and root.resolve()==root and safe(root,root/'.owner').read_text().strip()==OWNER
            and ROOT==safe(root,root/'code') and not os.getenv('GITHUB_ACTIONS'),'VALIDATION_SCOPE')
    return root


def remote(root):
    token=subprocess.check_output(['gh','auth','token','--hostname','github.com'],text=True).strip()
    return ReadOnly(token,root)


def preflight(root, binding, store):
    parent=binding['parent']
    require(parent=='83246644f0f47e8a73951a56f6ba256abc34ecc5' and
            binding['database']=='6bda6c8a5d3d8d68f85c2271238ec9a4dbbb30971985cdbfca3b0a312c6a41c4','B14_ONLY')
    h=store.pinned(parent,'historical-handoff.json')
    marker=store.pinned(parent,'HANDOFF_READY')
    pointer=store.pinned(parent,'current.json')
    m=store.pinned(parent,h['matrix_file']['path'])
    store.pinned(parent,'historical-batch-request.json')
    require(h['data_ref']==BRANCH and h['database_sha256']==binding['database']==marker['database_sha256']
            ==pointer['current']['database']['sha256'] and h['database_version']==marker['database_version']
            ==pointer['current']['version'] and marker['status']=='HANDOFF_READY','INPUT_DRIFT')
    require(sha(root/'inputs'/parent/h['matrix_file']['path'])==h['matrix_file']['sha256']
            and len(m['units'])==24 and sum(bool(r['data_accepted']) for r in m['units'])==7
            and sum(bool(r['source_ready']) for r in m['units'])==16,'MATRIX_DRIFT')
    for key in ('spells','origin_flow','acquisition','queue'):
        require(digest(store.pinned(parent,'historical-workload-'+key+'.json'))==h['latest_delivery']['files'][key],
                'REPORT_DIGEST')
    return dict(version=h['database_version'],units=len(m['units']),accepted=h['accepted'],
                source_ready=h['source_ready'],matrix=h['matrix_file']['sha256'])


def recovery_inputs(root, parent, store):
    import gzip
    from ops.cloud.historical_delivery import stage
    from ops.cloud.historical_transfer import fetch
    from ops.cloud.historical_workload.engine import verify_snapshot
    h=store.pinned(parent,'historical-handoff.json')
    manifest=read(fetch(store,h['manifest_asset'],parent))
    archive=manifest['evidence_archive']
    smallest,probe=sorted(archive['layers'],key=lambda x:x['size'])[:2]
    item=probe['parts'][0]
    if not (root/'asset-cache'/str(item['id'])).exists():
        fetch(store,item,parent,checkpoint_bytes=4096)
    # The same prefix is re-opened with a new HTTP client.
    parts=[h['database_asset'],h['manifest_asset'],*h['evidence_assets']]
    store.bind_assets(parent,parts)
    one=min(h['accepted_snapshots'],key=lambda k:next(
        archive['layers'][x['layer']]['size'] for x in manifest['files']
        if x['path']==h['accepted_snapshots'][k]['database']))
    meta=h['accepted_snapshots'][one]
    parent_path=meta['database'].split('/independent/')[0]
    wanted={x['path'] for x in manifest['files'] if
            (x['path'].startswith(parent_path+'/') and
             x['path'].removeprefix(parent_path+'/') in ('plan.json','review.json','stable.json',
                                                        'audit-private.json','verdict.py'))
            or archive['layers'][x['layer']] in (smallest,probe)}
    wanted.update([meta['database'],meta['receipt']])
    packed=fetch(store,h['database_asset'],parent)
    baseline=root/'baseline.sqlite'
    if not baseline.exists():
        unpack(packed,baseline)
    require(sha(baseline)==h['database_sha256'],'BASE_DIGEST')
    from .historical_workload.engine import resume
    with closing(sqlite3.connect(baseline.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        db.row_factory=sqlite3.Row
        players={t['player'] for t in read(root/'registration.json')['players']}
        observations=resume(db,'partial')['observations']
        tokens={x['sha256'] for x in observations if x.get('player') in players and
                x.get('source')=='11v11' and '2024-07-01'<=x.get('day','')<'2026-07-01'}
        queue=resume(db,'queue')
    trace=store.pinned(parent,'historical-workload-acquisition.json')['lineup_trace']
    review={k for _,_,(kind,k),req in queue if kind=='lineup' and any(t[2]<11 for t in req)
            and trace[k]['state']=='IDENTITY_REVIEW'}
    candidates={r['evidence'] for k in review for r in trace[k]['unresolved']}
    # Avoid expanding the monolithic foundation for rows already available in the database.
    wanted.update(x['path'] for x in manifest['files'] if x['sha256'] in tokens or
                  (x['sha256'] in candidates and archive['layers'][x['layer']]['size']<32000000))
    result=stage(store,h,root/'restore-code',root,dependencies=wanted)
    repeat=stage(store,h,root/'restore-code',root,dependencies=wanted)
    require(repeat['retrieved']==0,'RESTORE_REUSE')
    from .historical_layers import bundle
    files,inherited=bundle(root/'restore',root/'baseline.sqlite',manifest,h['evidence_assets'],None,
                           selection=result)
    require({x['path']:x['sha256'] for x in files}=={x['path']:x['sha256'] for x in manifest['files']}
            and inherited['layers']==archive['layers'],'INHERITANCE_DRIFT')
    result.update(inherited_files=len(files),inherited_layers=len(inherited['layers']))
    for key in (h['workstream_checkpoint']['audit']['calendar_input'],
                h['workstream_checkpoint']['audit']['recovered_frozen_inputs'],
                h['workstream_checkpoint']['foundation_freezes']):
        store.pinned(parent,key)
    releases={}
    for key,x in h['latest_delivery']['snapshot_check'].items():
        tag=x['tag']
        if tag not in releases:
            releases[tag]=store.api('GET',store.base+'/releases/tags/'+tag)['assets']
        asset,=[a for a in releases[tag] if a['name']==x['asset']]
        require(asset['digest']=='sha256:'+x['sha256'],'FROZEN_REMOTE_DRIFT')
        rec=dict(id=asset['id'],size=asset['size'],sha256=x['sha256'])
        path=fetch(store,rec,parent)
        payload=json.loads(gzip.decompress(path.read_bytes()))
        require(verify_snapshot(payload,key,x['database'])==x['freeze'],'FROZEN_DRIFT')
        dest=safe(root,root/'static'/x['asset'])
        dest.parent.mkdir(exist_ok=True)
        if not dest.exists():
            os.link(path,dest)
        require(sha(dest)==x['sha256'],'STATIC_CACHE_CHANGED')
    inspect(baseline,store.pinned(parent,'current.json')['current']['database'])
    result.update(selected_layers_bytes=result['bytes'],total_compressed_bytes=sum(
        p.stat().st_size for p in (root/'asset-cache').iterdir() if p.name.isdigit()),
        candidate_bytes=h['database_asset']['size'],manifest_bytes=h['manifest_asset']['size'],
        probe_asset=item['id'],probe_size=item['size'])
    result.update(positive=one,candidate=h['database_sha256'],frozen=7,
                  total_archive_bytes=archive['size'],repeat_downloads=0)
    return result

def sample_registry(db, views, dated):
    """Select high-priority players with dated six-club and independent comparator keys."""
    pool={}
    for unit,people in sorted(views.items()):
        if not unit.endswith('2024/25-H1'):
            continue
        cid=int(unit.split(':')[0])
        for rank,x in enumerate(sorted(people.values(),key=lambda r:(-r['priority'],r['player']))[:11]):
            pid=x['player']
            others=[views.get(str(cid)+':'+half,{}).get(pid,{}) for half in
                    ('2024/25-H2','2025/26-H1','2025/26-H2')]
            if not x['National'] or not all(o.get('National') for o in others):
                continue
            ids={str(n) for n, in db.execute("SELECT provider_player_id FROM verified_identity_links "
                 "WHERE player_id=? AND provider='FotMob'",(pid,))}
            careers=dated['careers'].get(pid,[])
            if len(ids)!=1 or ids!={r['native'] for r in careers} or not any(r['games'] for r in careers):
                continue
            native,=ids
            if not native.isdigit() or not any(c==cid and str(p)==pid and a<'2025-01-01' and b>'2024-07-01'
                                             for c,p,a,b,*_ in dated['spells']):
                continue
            pool.setdefault(cid,dict(player=pid,native=native,club=cid,rank=rank+1,
                         start='2024-07-01',end_exclusive='2026-07-01',seed=careers[0]['source']))
    return sorted(pool.values(),key=lambda x:(x['rank'],x['club']))[:3]

REGISTRATION='8190fd143ec744736d4cb276cf927d9e64d98e2b'
REGISTRY='reports/historical/20261223/HIST-20261223-001/sample-registry.json'


def history_sample(root,db,inputs,registry):
    from .historical_workload.history import walk
    from .historical_workload.engine import resume
    from .historical_workload.collect import HistoricalService,EvidenceStore
    targets=sample_registry(db,resume(db,'views'),inputs('spells'))
    require(0<len(targets)<=6 and targets==registry['players'],'UNREGISTERED')
    folder=safe(root,root/'sample')
    folder.mkdir(exist_ok=True)
    service=HistoricalService(EvidenceStore(folder/'captures'),'historical-senior',
                              {'www.fotmob.com','pub.fotmob.com'},max_calls=48,max_bytes=32000000)
    holds=folder/'holds.json'
    state={'origin_holds':read(holds) if holds.exists() else resume(db,'http').get('holds',{})}
    service.configure(state,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+300)
    out={}
    for target in targets:
        try:
            out[target['player']]=walk(service,target,folder/'index')
        finally:
            save(holds,service.checkpoint(state,int(time.time())))
    return dict(players=out,calls=service.client.calls,bytes=service.bytes,holds=read(holds))


def upgrade_trial(store,root,parent):
    """Use the genuine B12/B13 registry-only transition and a disposable SQLite journal."""
    from .historical_local import compatible
    from .historical_local_state import Journal
    import tempfile
    h=store.pinned(parent,'historical-handoff.json')
    before=h['latest_delivery']['local_batches'][2]['execution_binding']
    after=h['latest_delivery']['parent']
    prior=before['parent']
    comparison=store.api('GET',store.base+'/compare/'+prior+'...'+after)
    require(comparison['ahead_by']==1 and not comparison['behind_by'] and
            comparison['commits'][0]['sha']==after,'REGISTRATION_ANCESTRY')
    changes=[(x['filename'],x['status']) for x in comparison['files']]
    for head in (prior,after):
        registry=store.pinned(head,'historical-software.json')
        store.pinned(head,'historical-handoff.json')
    newcode=h['code_commit']
    entry=registry['versions'][newcode]
    store.pinned(after,entry['proof'])
    with tempfile.TemporaryDirectory(dir=root/'tmp') as folder:
        r=Path(folder).resolve()
        candidate=r/'test.sqlite'
        with closing(sqlite3.connect(candidate)) as conn:
            conn.execute('CREATE TABLE journal_fixture(id)')
        def spec(head,code,tree):
            base=root/'inputs'/head
            return dict(parent=head,code=code,tree=tree,restore=before['restore'],database=sha(candidate),
                inputs=digest({str(p.relative_to(base)):sha(p) for p in base.rglob('*') if p.is_file()}))
        old=spec(prior,before['code'],before['tree'])
        new=spec(after,newcode,entry['tree'])
        proof=compatible(old,new,root/'inputs'/prior,root/'inputs'/after,changes)
        with exclusive(r) as lease:
            frozen=r/'freeze.json'
            setup=r/'setup.json'
            save(frozen,h['accepted_snapshots'])
            save(setup,dict(binding=old,frozen=sha(frozen)))
            Journal(r,candidate,old,lambda:prior).recover()
            j=Journal(r,candidate,new,lambda:after)
            j.rebind(setup,old,frozen,proof,lease)
            require(j.recover()['binding']==new,'UPGRADE_FAILED')
    return dict(changes=changes,proof=proof,old=before['code'],new=newcode,
                scope='REAL_REGISTRY_DIFF_SYNTHETIC_CANDIDATE')


def execute(root,mode,binding):
    from collections import Counter
    parent=binding['parent']
    dest=safe(root,root/'checks'/binding['code'])
    dest.mkdir(parents=True,exist_ok=True)
    def inputs(name):
        return read(root/'inputs'/parent/('historical-workload-'+name+'.json'))
    def previous(step):
        row=read(safe(dest,dest/(step+'.json')))
        require(row['binding']==binding and digest(row['result'])==row['digest'],'STAGE_DRIFT')
        return row['result']
    for step in STEPS[:STEPS.index(mode)]:
        previous(step)
    if mode!='preflight':
        require(sha(root/'inputs'/parent/'historical-handoff.json')==previous('preflight')['handoff'],'HANDOFF_DRIFT')
        h=read(root/'inputs'/parent/'historical-handoff.json')
        require(sha(root/'inputs'/parent/h['matrix_file']['path'])==previous('preflight')['matrix']
                and all(digest(inputs(k))==h['latest_delivery']['files'][k] for k in
                       ('spells','acquisition','origin_flow','queue')),'INPUT_CHANGED')
    stats=Counter()
    registry=root/'registration.json'
    if mode in STEPS[:2]:
        store=remote(root)
        stats=store.stats
        if mode=='preflight':
            result=preflight(root,binding,store)
            item=store.pinned(REGISTRATION,REGISTRY)
            require(item['task']==OWNER and item['parent']==parent and
                    item['database']==binding['database'],'REGISTRATION_DRIFT')
            save(registry,item)
            result['registration']=digest(item)
            result['handoff']=sha(root/'inputs'/parent/'historical-handoff.json')
            result['upgrade']=upgrade_trial(store,root,parent)
        else:
            result=recovery_inputs(root,parent,store)
    else:
        dbfile=safe(root,root/'baseline.sqlite')
        require(sha(dbfile)==binding['database'] and
                previous('preflight')['registration']==digest(read(registry)),'BASE_DRIFT')
        with closing(sqlite3.connect(dbfile.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            db.row_factory=sqlite3.Row
            if mode=='history-sample':
                result=history_sample(root,db,inputs,read(registry))
            elif mode=='replay':
                from .historical_validation_replay import offline
                result=offline(root,db,inputs,previous('history-sample'),parent)
            elif mode=='acceptance-check':
                from .historical_promotion import acceptance
                result=acceptance(root,db,inputs,binding,previous('restore-check'),dest)
            else:
                result=dict(steps={s:digest(previous(s)) for s in STEPS[:-1]},
                            production=False,publication=False,actions=False)
    report=dict(binding=binding,stage=mode,result=result,digest=digest(result),transfer=dict(stats),
                disk_kib=int(subprocess.check_output(['du','-sk',str(root)]).split()[0]))
    save(dest/(mode+'.json'),report)
    print(mode,report['digest'],report['disk_kib'],dict(stats),flush=True)


def main():
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('mode',choices=dep.MODES)
    for key in ('workspace','database','code','parent'):
        parser.add_argument('--'+key,required=True)
    args=parser.parse_args()
    import re
    root=owner(Path(args.workspace))
    require(all(re.fullmatch('[a-f0-9]{40}',x) for x in (args.parent,args.code))
            and re.fullmatch('[a-f0-9]{64}',args.database) and not git(ROOT,'status','--porcelain'),
            'CLEAN_PIN_REQUIRED')
    binding=dict(code=args.code,tree=checked_checkout(ROOT,args.code),
                 database=args.database,parent=args.parent)
    os.umask(0o077)
    with exclusive(root),dep.meter(root,args.mode),boundary(args.mode):
        b=dep.binding(root,args.parent,args.code,args.database)
        if args.mode=='preflight':
            scope=dep.preflight(remote(root),root,b)
            print('PREFLIGHT',scope['mode'],digest(scope))
            return
        scope=dep.verify_scope(root,b,root/'scope.json')
        from .historical_validation_replay import run_stage
        run_stage(root,args.mode,scope)


if __name__=='__main__':
    main()
