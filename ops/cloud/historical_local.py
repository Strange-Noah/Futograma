"""Foreground, single-machine historical batches. No workflow dispatch or request writes."""
import argparse
import base64
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from urllib.error import URLError

from ops.cloud import historical_delivery as delivery
from ops.cloud.historical_batch import local_path, write
from ops.cloud.historical_local_state import Journal, assert_parent, exclusive, read, safe, save
from ops.cloud.historical_workload import engine
from ops.cloud.verify_historical_handoff import relative_path
from squad_pipeline.cloud.quality import inspect, pack, sha
from squad_pipeline.cloud.export import export
from squad_pipeline.cloud.storage import UploadFailed
from squad_pipeline.core import ROOT
from squad_pipeline.international_store import digest

DATA = 'Strange-Noah/Futograma-data'
BRANCH = 'codex/historical-cloud-handoff-20261125'
DEV = 'codex/historical-continuation-20261216'
from .historical_dependencies import TASK as OWNER


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def git(root, *args):
    return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()


def checked_checkout(root, commit):
    require(git(root,'rev-parse','HEAD')==commit and
            not git(root,'status','--porcelain','--untracked-files=no'), 'CHECKOUT_DRIFT')
    return git(root,'rev-parse','HEAD^{tree}')


def registered(record, code, tree, proof):
    require(record['sha']==code and record['tree']==tree and record['state']=='approved'
            and record['conclusion']=='success', 'SOFTWARE_BINDING')
    if record.get('method')=='local':
        require(record['proof_sha256']==hashlib.sha256(proof).hexdigest(),'SOFTWARE_PROOF')
        report=json.loads(proof)
        require(report['code']==code and report['tree']==tree and
                report['python']==sys.version.split()[0] and
                report['tests']>=934 and report['exit']==0 and
                report['coverage']==['unittest','tracked','browser','frontend','expressions']
                and report['requirements']==sha(ROOT/'requirements-cloud.txt')
                and re.fullmatch('[a-f0-9]{64}',report['log_sha256']), 'LOCAL_COVERAGE')
    else:
        require(record['workflow']=='.github/workflows/ci.yml' and
                type(record['run']) is int and record['run']>0,'LEGACY_CI_BINDING')


class Transport(delivery.HistoricalStore):
    def __init__(self, token, directory):
        super().__init__(DATA,token,BRANCH)
        self.directory=directory
        self.stats=Counter()
        self.phase='restore'
        self.downloaded={}
        self.peak=0

    def bind_assets(self, parent, items):
        from ops.cloud.historical_local_state import assert_parent
        assert_parent(parent,getattr(self,'asset_parent',parent))
        self.asset_parent=parent
        self.assets_by_id={x['id']:x for x in items}

    def measure(self):
        size=sum(p.stat().st_blocks*512 for p in self.directory.rglob('*')
                 if p.is_file() and not p.is_symlink())
        self.peak=max(size,self.peak)

    def download(self, asset_id, dest):
        if dest is not None:
            dest=safe(self.directory,Path(dest))
        if dest is not None and asset_id in getattr(self,'assets_by_id',{}):
            from ops.cloud.historical_transfer import fetch
            source=fetch(self,self.assets_by_id[asset_id],self.asset_parent)
            if not dest.exists():
                os.link(source,dest)
            require(sha(dest)==self.assets_by_id[asset_id]['sha256'],'CACHED_DESTINATION_DRIFT')
            return dest
        last=self.downloaded.get(asset_id)
        if dest is not None and last and last[0].is_file() and sha(last[0])==last[1]:
            if dest!=last[0]:
                require(not dest.exists(),'DOWNLOAD_EXISTS')
                shutil.copyfile(last[0],dest)
            self.stats[self.phase+'_cache_hits']+=1
            return
        result=super().download(asset_id,dest)
        size=result[0] if dest is None else dest.stat().st_size
        self.stats[self.phase+'_downloads']+=1
        self.stats[self.phase+'_download_bytes']+=size
        if dest is not None and self.phase=='batch':
            self.downloaded[asset_id]=(dest,sha(dest))
        return result

    def api(self, method, path, data=None, allow404=False):
        if method=='PATCH' and '/git/refs/' in path:
            require(path==self.base+'/git/refs/heads/'+BRANCH and data.get('force') is False,
                    'HISTORICAL_CAS_ONLY')
        return super().api(method,path,data,allow404)

    def upload(self, release_id, path):
        # A timeout is ambiguous. Inspect the remote draft before any subsequent attempt.
        for attempt in range(2):
            draft=self.api('GET',f'{self.base}/releases/{release_id}')
            require(draft['draft'],'NOT_DRAFT')
            same=[x for x in draft['assets'] if x['name']==path.name]
            if same:
                item,=same
                require(item['state']=='uploaded' and item['size']==path.stat().st_size and
                        item.get('digest')=='sha256:'+sha(path),'ASSET_CONFLICT')
                self.stats['reused_uploads']+=1
                return item
            try:
                item=super().upload(release_id,path)
            except (TimeoutError,URLError):
                if attempt:
                    raise
                continue
            self.stats['uploads']+=1
            self.stats['upload_bytes']+=path.stat().st_size
            return item

    def inputs(self, base, parent, path):
        # A Git input is a repository file, unlike a .cloud archive member.
        require(isinstance(path,str) and re.fullmatch(
            r'(?:reports/historical/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+[.]json|'
            r'historical-[A-Za-z0-9_-]+[.]json|HANDOFF_READY)',path), 'INPUT_PATH')
        target=safe(base,base/path)
        # Bind each cached file to its original Git blob. Interrupted writes or
        # invalid cache entries are re-fetched individually under the same parent.
        proof=safe(base,base/'.verified'/path)
        if target.is_file() and proof.is_file():
            data=target.read_bytes()
            if hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==proof.read_text():
                return target
        item=self.api('GET',self.base+'/contents/'+path+'?ref='+parent)
        raw=self.read_content(item)
        require(hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
                ==item['sha'],'INPUT_BLOB')
        target.parent.mkdir(exist_ok=True,parents=True)
        temp=safe(base,target.with_name(target.name+'.partial'))
        temp.write_bytes(raw)
        temp.replace(target)
        proof.parent.mkdir(exist_ok=True,parents=True)
        proof.write_text(item['sha'])
        self.stats['input_files']+=1
        self.stats['input_bytes']+=len(raw)
        return target


def prepare(store, base, args, tree, *, scope=None):
    if scope is not None:
        from .historical_dependencies import local_restore
        return local_restore(store,base,scope)
    def fetch(path):
        return store.inputs(base,args.parent,path)
    h=read(fetch('historical-handoff.json'))
    ready=read(fetch('HANDOFF_READY'))
    require(h['data_ref']==BRANCH and h['code_commit']==args.restore and
            h['database_sha256']==ready['database_sha256']==args.database and
            ready['status']==h['status']=='HANDOFF_READY' and
            ready['database_version']==h['database_version'],'HANDOFF_BINDING')
    if hasattr(store,'bind_assets') and 'database_asset' in h:
        store.bind_assets(args.parent,[h['manifest_asset'],h['database_asset'],*h['evidence_assets']])
    policy=read(fetch('historical-software.json'))['versions'][args.code]
    proof=fetch(policy['proof']).read_bytes() if policy.get('method')=='local' else None
    registered(policy,args.code,tree,proof)
    track=h['workstream_checkpoint']
    audit=track['audit']
    for path in (audit.get('recovered_frozen_inputs'),track.get('foundation_freezes'),audit.get('calendar_input')):
        if path:
            fetch(path)
    # Verify small inputs before report packs, restore extracts or Release transfers.
    delivery.retained_inputs(h,base/'historical-handoff.json',{})
    for path in ('historical-source-inputs.json','historical-reviewed-reports.json',
                 'historical-workload-origin.json',audit['registration_source']):
        fetch(path)
    spec=read(fetch('historical-replay-inputs.json'))
    from .historical_material_index import references
    full=getattr(args,'disaster_recovery',False)
    chosen=None if full else set(getattr(args,'packs',()))
    for item in references(base,track,spec,args.database,required=chosen):
        fetch(item['path'])
    h['historical_execution'].update(code_commit=args.code,ref=DEV)
    return h,engine.previous_delivery(base,h,required=None if full else set(getattr(args,'reports',())),fetch=fetch)


def baseline_check(candidate,matrix,h,frozen):
    with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as db:
        saved=engine.resume(db,'views')
        checks=engine.compare_frozen(frozen[1],saved)
        totals=h['latest_delivery']['totals']
        require(len(checks)==h['accepted'] and len(saved)==len(matrix['units'])==24 and
                set(saved)==set(totals),'BASE_SCOPE')
        for unit,players in saved.items():
            require(digest(players)==h['latest_delivery']['files'][unit.replace(':','-').replace('/','_')]
                    and len(players)==totals[unit]['roster'],'VIEW_DRIFT')
        return dict(units=len(saved),roster=sum(map(len,saved.values())),
                    minutes=sum(x['Total'] for x in totals.values()), frozen=len(checks))


def publish(store,parent,code,pointer,candidate,h,matrix,temp,state):
    """One release, one independent download/restore and one non-force parent CAS."""
    assert_parent(parent,store.head()[0])
    require(state['database']==sha(candidate),'STALE_LOCAL_OUTPUT')
    if state['database']==h['database_sha256']:
        return None
    last=state['batches'][-1]
    payload=read(temp.parent/last['result'])
    report,files=payload['report'],payload['files']
    require(report['output_sha256']==state['database'],'REPORT_DATABASE')
    for key,expected in report['files'].items():
        require(digest(files['historical-workload-'+key+'.json'])==expected,'REPORT_CORRUPTION')
    require(report['accepted']==h['accepted'] and report['source_ready']==h['source_ready']
            and set(report['snapshot_check'])==set(h['accepted_snapshots']),'ACCEPTANCE_DRIFT')
    store.phase='publish_readback'
    out=temp/'verified-output-export'
    export(candidate,out,parent,dict(pointer,current=dict(pointer['current'],database=inspect(candidate))),ROOT/'web')
    report.update(ordinary_export='PASS',local_batches=state['batches'])
    compressed=temp/'candidate.sqlite.gz'
    pack(candidate,compressed)

    def evidence(retain):
        delivery.build_bundle(candidate,report,matrix,temp,retain,h,inherit=True)

    def companion(new,assets):
        manifest=temp/'historical-manifest.json'
        archive=read(manifest)['evidence_archive']
        current=new['current']
        db=current['database']['sha256']
        require(db==state['database'],'REMOTE_DATABASE')
        entry=dict(h,code_commit=code,database_version=current['version'],database_sha256=db,
                   release=current['tag'],database_asset=assets[compressed.name],
                   manifest_asset=assets[manifest.name],evidence_assets=archive['parts'],
                   evidence_asset=dict(name='historical-evidence.tar.gz',size=archive['size'],sha256=archive['sha256']),
                   latest_delivery=report,cloud_acceptance=dict(status='ASSETS_AND_DATABASE_READBACK_PASS',
                   path='historical-cloud-acceptance.json',action=report['run'],expected_parent=parent))
        entry['historical_execution'].update(restore_commit=code)
        entry['workstream_checkpoint']['local_session']=dict(parent=parent,code=code,position=state['position'])
        entry['resume_command']=(f'python3.14 -B -m ops.cloud.historical_local restore --repository {DATA} '
            f'--branch {BRANCH} --parent "$VERIFIED_HEAD" --database {db} --restore {code} '
            f'--code {code} --workspace "$SESSION_ROOT"')
        entry['next_action']=dict(h['next_action'],fresh_request_required=False,
            prior_verified_head=parent,entry='ops.cloud.historical_local',
            obligation='Verify current parent and local proof. Resume without sending a workflow request.')
        matrix_bytes=(json.dumps(matrix,ensure_ascii=False,indent=2)+'\n').encode()
        entry['matrix_file']=dict(path='HISTORICAL_UNIT_MATRIX.json',sha256=hashlib.sha256(matrix_bytes).hexdigest())
        marker=dict(status='HANDOFF_READY',entry='historical-handoff.json',database_version=current['version'],
                    database_sha256=db,code_commit=code,expected_parent=parent,local_run=report['run'],
                    accepted=h['accepted'],source_ready=h['source_ready'],total=len(matrix['units']))
        assert_parent(parent,store.head()[0])
        return {**files,'historical-handoff.json':entry,'historical-cloud-acceptance.json':report,
                'HISTORICAL_UNIT_MATRIX.json':matrix,'HANDOFF_READY':marker}

    try:
        return store.publish(candidate,compressed,parent,code,evidence=evidence,companion=companion)
    except (TimeoutError,URLError,UploadFailed):
        # Never blindly retry a possibly successful ref change.
        head,actual=store.head()
        if head!=parent and actual['current']['database']['sha256']==state['database']:
            raise RuntimeError('POSSIBLE_PUBLICATION_REVERIFY_COMPANIONS') from None
        raise
    finally:
        compressed.unlink(missing_ok=True)
        if out.exists():
            shutil.rmtree(out)


def compatible(old,new,prior,current,changes):
    versions=read(current/'historical-software.json')
    entry=versions['versions'].get(new['code'])
    require(entry and entry.get('method')=='local' and new['code']!=old['code'],'REBIND_VERSION')
    registered(entry,new['code'],new['tree'],safe(current,current/entry['proof']).read_bytes())
    previous=read(prior/'historical-software.json')
    require(new['code'] not in previous['versions'] and
            versions==dict(previous,versions={**previous['versions'],new['code']:entry}) and
            sorted(changes)==sorted([('historical-software.json','modified'),(entry['proof'],'added')]),
            'REBIND_NON_REGISTRATION')
    def inputs(folder,binding):
        files={str(p.relative_to(folder)):sha(safe(folder,p)) for p in folder.rglob('*') if p.is_file()}
        require(digest(files)==binding['inputs'],'SESSION_DRIFT')
        proofs={entry['proof'],previous['versions'][old['code']].get('proof')}
        return {k:v for k,v in files.items() if k.removeprefix('.verified/')!='historical-software.json'
                and k.removeprefix('.verified/').replace('/.verified/','/') not in proofs}
    a,b=inputs(prior,old),inputs(current,new)
    require(a==b and old['database']==new['database'] and old['restore']==new['restore'],'BUSINESS_INPUT_DRIFT')
    return dict(parents=[old['parent'],new['parent']],compatibility=digest(a),proof=entry['proof_sha256'])


def execute(args, store, root, lease=None, *, scope=None):
    if scope is not None:
        require(args.action=='restore','RESTORE_ONLY')
        return prepare(store,root,args,scope['tree'],scope=scope)
    tree=checked_checkout(ROOT,args.code)
    # Only clean an aborted first restore if this exact session marked ownership
    # before staging and never reached the engine.
    restoring=safe(root,root/'restoring.json')
    if restoring.exists():
        require(read(restoring)==dict(code=args.code,parent=args.parent) and
                not (root/'progress.json').exists(),'INTERRUPTED_OWNER_MISMATCH')
        if not (root/'session/setup.json').exists():
            for path in (root/'session',ROOT/'.cloud'):
                if safe(root,path).exists():
                    shutil.rmtree(path)
        restoring.unlink()
    require(git(ROOT,'branch','--show-current')==DEV,'DEVELOPMENT_BRANCH')
    source=safe(root,root/'restore-code')
    if args.restore==args.code:
        source=ROOT
    checked_checkout(source,args.restore)
    head,pointer=store.head()
    assert_parent(args.parent,head)
    require(pointer['current']['database']['sha256']==args.database,'POINTER_BINDING')
    base=safe(root,root/('inputs-'+head))
    base.mkdir(exist_ok=True)
    h,checked=prepare(store,base,args,tree)
    binding=dict(parent=head,code=args.code,tree=tree,restore=args.restore,database=args.database,
                 inputs=digest({str(p.relative_to(base)):sha(p) for p in base.rglob('*') if p.is_file()}))
    temp=safe(root,root/'session')
    temp.mkdir(exist_ok=True)
    setup=temp/'setup.json'
    cloud=safe(root,ROOT/'.cloud')
    checkpoint=safe(cloud,ROOT/relative_path(h['checkpoint']))
    matrix_path=safe(cloud,ROOT/relative_path(h['matrix']))
    if not setup.exists():
        require(not cloud.exists() and not (root/'progress.json').exists(),'UNOWNED_OR_INTERRUPTED_RESTORE')
        save(restoring,dict(code=args.code,parent=head))
        verified,adopted=delivery.stage(store,h,source,temp,True,engine.stream_observers(h,temp))
        assert_parent(head,verified['data_commit'])
        require(not adopted,'REVIEW_LEGACY_DELTA')
        delivery.install_retained_inputs(h,base/'historical-handoff.json',{},delivery.read(ROOT/relative_path(h['runner_config'])))
        frozen=engine.snapshot(store,h,temp,temp)
        require(all(v.get('original') in ('EQUIVALENT','STREAM_EQUIVALENT')
                    for v in frozen[0].values()),'SNAPSHOT_EQUIVALENCE')
        candidate=local_path(read(checkpoint)['candidate'])
        require(sha(candidate)==args.database,'CANDIDATE_CHANGED')
        baseline=baseline_check(candidate,read(matrix_path),h,frozen)
        save(temp/'frozen.json',frozen)
        save(setup,dict(binding=binding,baseline=baseline,frozen=sha(temp/'frozen.json'),
                        matrix=read(matrix_path),stats=dict(store.stats)))
        restoring.unlink()
        for p in [*temp.glob('readonly-*.json'),*temp.glob('*.json.gz')]:
            p.unlink()
    meta=read(setup)
    if meta['binding']!=binding and getattr(args,'rebind_from',None):
        old=meta['binding']
        require(old['parent']==args.rebind_from and args.action=='restore','SESSION_DRIFT')
        diff=store.api('GET',store.base+'/compare/'+old['parent']+'...'+head)
        require(diff['ahead_by']==1 and diff['behind_by']==0 and diff['commits'][0]['sha']==head,
                'REGISTRATION_ANCESTRY')
        proof=compatible(old,binding,safe(root,root/('inputs-'+old['parent'])),base,
                         [(r['filename'],r['status']) for r in diff['files']])
        journal=Journal(root,local_path(read(checkpoint)['candidate']),binding,lambda:store.head()[0])
        meta=journal.rebind(setup,old,temp/'frozen.json',proof,lease)
    require(meta['binding']==binding and sha(temp/'frozen.json')==meta['frozen'],'SESSION_DRIFT')
    frozen=read(temp/'frozen.json')
    print(json.dumps(dict(baseline=meta['baseline'],restore=meta['stats'])),flush=True)
    candidate=local_path(read(checkpoint)['candidate'])
    journal=Journal(root,candidate,binding,lambda:store.head()[0])
    state=journal.recover()
    matrix=meta['matrix']
    if state['batches']:
        matrix=read(root/state['batches'][-1]['result'])['matrix']
    modules={p.name:sha(p) for p in Path(engine.__file__).parent.glob('*.py')}
    # Rebuild the per-session archive cache from completed batches after a restart.
    for item in state['batches']:
        for row in item.get('archives',[]):
            file=safe(ROOT,ROOT/row['path'])
            if file.is_file() and sha(file)==row['sha256']:
                store.downloaded[row['asset']]=(file,row['sha256'])
    store.phase='batch'
    store.measure()
    if args.action=='batch':
        for offset in range(args.count):
            token=args.batch+'-'+str(offset+1)
            if any(b['id']==token for b in state['batches']):
                continue
            work=safe(cloud,checkpoint.parent/('local-'+token))
            start_stats=store.stats.copy()
            def run(previous):
                require(not work.exists(),'INTERRUPTED_BATCH_USE_FRESH_ID')
                work.mkdir()
                ctx=dict(checked=checked,input=previous['database'],temp=temp,frozen=frozen,
                         url='local:'+args.code+'/'+token)
                report,db,files=engine.apply(store,h,work,base,checkpoint,matrix,
                    lambda stage,**stats:print(stage,flush=True),head,modules,local=ctx)
                require(db==candidate,'DATABASE_REPLACED')
                report['added']=[dict(path=str(p.relative_to(ROOT)),sha256=sha(p),size=p.stat().st_size)
                                 for p in work.rglob('*') if p.is_file() and p.suffix!='.gz']
                report['archives']=[dict(asset=k,path=str(p.relative_to(ROOT)),sha256=token)
                                    for k,(p,token) in store.downloaded.items() if p.is_relative_to(work)]
                report['transfer']=dict(batch=dict(store.stats-start_stats),cumulative=dict(store.stats),
                                        restore=meta['stats'])
                report['local_delta']=files['historical-workload-delta.json']
                (temp/'restart-input.json').unlink(missing_ok=True)
                store.measure()
                return report,files
            state=journal.batch(token,run,matrix)
            item=state['batches'][-1]
            print(json.dumps({k:item[k] for k in ('id','counts','dispatch','net')}),flush=True)
            if item['dispatch']['actions']['pause'] and not any(item['counts'][k] for k in
                                                            ('matches','appearances','filled')):
                break
    if args.action=='publish':
        require(state['position']>0,'NO_BATCH')
        checked_checkout(ROOT,args.code)
        write(matrix_path,matrix)
        result=publish(store,head,args.code,pointer,candidate,h,matrix,temp,state)
        if result:
            save(root/'published.json',dict(head=result[0],database=state['database'],binding=binding))
            # The store has independently restored the new DB, read each new asset
            # and checked every Git companion. Remove only this run's owned paths.
            for path in (base,cloud,temp):
                shutil.rmtree(safe(root,path))
            for b in state['batches']:
                safe(root,root/b['result']).unlink(missing_ok=True)
    store.measure()
    return dict(position=state['position'],database=state['database'],stats=store.stats,
                sampled_peak=store.peak,published=(root/'published.json').exists())


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action',choices=['restore','batch','publish'])
    for name in ('repository','branch','parent','database','restore','code','workspace'):
        ap.add_argument('--'+name,required=True)
    ap.add_argument('--validation-only',action='store_true')
    ap.add_argument('--scope',type=Path)
    ap.add_argument('--disaster-recovery',action='store_true')
    ap.add_argument('--batch')
    ap.add_argument('--rebind-from')
    ap.add_argument('--count',type=int,default=1)
    args=ap.parse_args()
    require(args.repository==DATA and args.branch==BRANCH and not os.getenv('GITHUB_ACTIONS'),
            'LOCAL_HISTORICAL_ONLY')
    require(all(re.fullmatch('[0-9a-f]{40}',k) for k in [args.parent,args.restore,args.code])
            and re.fullmatch('[0-9a-f]{64}',args.database),'VERSION_REQUIRED')
    require(args.count>=1 and (args.action!='batch' or re.fullmatch('[a-zA-Z0-9_-]{1,64}',args.batch or '')),
            'BATCH_REQUIRED')
    root=Path(args.workspace).absolute()
    require(root==ROOT.parent==root.resolve() and ROOT.name=='code' and
            root.parent==Path('/Users/strangenoah/Desktop/Futbol') and root.name.startswith('.hist-local-')
            and safe(root,root/'.owner').read_text().strip()==OWNER,'WORKSPACE_BOUNDARY')
    os.umask(0o077)
    temp=safe(root,root/'tmp')
    temp.mkdir(exist_ok=True)
    tempfile.tempdir=os.environ['TMPDIR']=str(temp)
    with exclusive(root) as lease:
        if args.validation_only or args.scope or not args.disaster_recovery:
            from . import historical_dependencies as dep
            from .historical_validate import remote,boundary
            require(args.action=='restore' and args.validation_only and args.scope and not args.disaster_recovery
                    and not args.rebind_from and not args.batch and args.count==1 and args.restore==dep.RESTORE,
                    'ISOLATED_RESTORE_ONLY')
            with dep.meter(root,'restore'),boundary('restore'):
                scope=dep.verify_scope(root,dep.binding(root,args.parent,args.code,args.database),args.scope)
                summary=execute(args,remote(root),root,lease,scope=scope)
                print('RESTORE',summary['mode'],digest(summary))
            return
        require(OWNER!='HIST-20261223-002','NO_PRODUCTION_AUTHORITY')
        require(not (root/'published.json').exists(),'SESSION_DELIVERED')
        token=subprocess.check_output(['gh','auth','token','--hostname','github.com'],text=True).strip()
        store=Transport(token,root)
        try:
            summary=execute(args,store,root,lease)
            print(json.dumps(summary))
        finally:
            if (root/'restoring.json').is_file() and not (root/'progress.json').exists():
                if (read(root/'restoring.json')==dict(code=args.code,parent=args.parent)
                        and not (root/'session/setup.json').exists()):
                    for path in (root/'session',ROOT/'.cloud'):
                        if safe(root,path).exists():
                            shutil.rmtree(path)
                    (root/'restoring.json').unlink()
            save(root/'usage.json',dict(stats=store.stats,sampled_peak=store.peak))


if __name__=='__main__':
    main()
