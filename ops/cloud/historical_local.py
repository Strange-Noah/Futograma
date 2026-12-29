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
from . import historical_dependencies as dep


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
        if method=='POST' and path==self.base+'/git/commits':
            data=dict(data,message=data['message']+' [skip actions]')
        # Retry immutable reads only. Never replay a publish or a ref update.
        from http.client import IncompleteRead
        import time
        for attempt in range(4):
            try:
                return super().api(method,path,data,allow404)
            except (TimeoutError,URLError,ConnectionError,IncompleteRead,RuntimeError) as exc:
                if method!='GET' or attempt==3 or (isinstance(exc,RuntimeError)
                        and not re.match(r'GITHUB_HTTP_(429|5[0-9]{2}) ',str(exc))):
                    raise
                time.sleep(2**attempt)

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
                'historical-[A-Za-z0-9_-]+[.]json|HISTORICAL_UNIT_MATRIX[.]json|HANDOFF_READY)',path), 'INPUT_PATH')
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
        require(scope['tree']==tree and args.restore==scope['restore'],'BAD_INPUT')
        return delivery.stage(store,dict(code_commit=args.restore,database_sha256=args.database),
                              base/'restore-code',base,automatic=True,dependencies=scope)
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
        name='historical-workload-'+key+'.json'
        if name not in files:
            require(key=='spells' and h['latest_delivery']['files'][key]==expected,'MISSING_DELIVERY')
        else:require(digest(files[name])==expected,'REPORT_CORRUPTION')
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
        entry['resume_command']+=' --archive '+report['archive_path']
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


def disaster_restore(args,store,root):
    """Explicit complete archive verification, never accepted by the window CLI."""
    tree=checked_checkout(ROOT,args.code)
    restoring=safe(root,root/'restoring.json')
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
    return read(setup)


def run_batch(journal,folder,inputs,token,pipe,*,delivery=False):
    """All ordinary and scoped transactions share this one call to the business engine."""
    def transaction(prior):
        return engine.apply(folder/'candidate.sqlite',folder,inputs,prior['database'],
                            fetch=pipe,delivery_run=token if delivery else None)
    return journal.batch(token,transaction,matrix=inputs['matrix'] if delivery else None)


def execute(args,store,root,lease=None,*,scope=None,trace=None):
    require(scope and args.action in ('restore','batch') and not lease.closed,'LOCAL_DESTINATION')
    folder=prepare(store,root,args,scope['tree'],scope=scope)
    db=folder/'candidate.sqlite'
    binding=dict(scope=digest(scope),parent=args.parent,database=scope['files']['base.sqlite'])
    lock=root/'writer.lock'
    def parent():
        require(not lease.closed and os.path.samestat(os.fstat(lease.fileno()),lock.stat())
                and sha(root/'authority.json')==scope['authority'],'LEASE_DRIFT')
        return read(root/'authority.json')['parent']
    journal=Journal(folder,db,binding,parent)
    state=journal.recover()
    if args.action=='batch':
        if any(i['id']==args.batch for i in state['batches']):
            print('COMMITTED',args.batch)
            return
        from .historical_gateway import Channel
        require(args.batch==scope['access']['run_id'],'RUN_DRIFT')
        pipe=Channel(scope['access'],folder)
        access=dep.restricted(folder)
        try:
            state=run_batch(journal,folder,read(folder/'input.json'),args.batch,pipe)
        finally:
            sys.setprofile(None)
            pipe.close()
        save(folder/(args.batch+'-trace.json'),dict(trace=trace,access=sorted(access),denied=5))
    print(args.action,state['position'],state['database'])


def parser():
    ap=argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument('action',choices=['restore','batch','publish'])
    for k in ('repository','branch','parent','database','restore','code','workspace'):
        ap.add_argument('--'+k,required=True)
    ap.add_argument('--scope',type=Path)
    ap.add_argument('--validation-only',action='store_true')
    ap.add_argument('--batch')
    ap.add_argument('--count',type=int,default=1)
    ap.add_argument('--archive')
    ap.add_argument('--continuation')
    ap.add_argument('--acquire',type=int,default=0)
    ap.add_argument('--worker-fd',type=int,help=argparse.SUPPRESS)
    return ap


def registration_inputs(store,root,meta,binding,base):
    info=read(meta)
    old=info['binding']
    if old==binding:return
    require(all(old[k]==binding[k] for k in ('task','database','restore')) and
            old['code']!=binding['code'] and old['parent']!=binding['parent'],'SESSION_DRIFT')
    change=store.api('GET',store.base+'/compare/'+old['parent']+'...'+binding['parent'])
    require(change['ahead_by']==1 and not change['behind_by'] and
            change['commits'][0]['sha']==binding['parent'],'REGISTRATION_CHAIN')
    prior=safe(root,root/('inputs-'+old['parent']))
    policy='historical-software.json'
    previous=read(prior/policy)['versions'][old['code']]['proof']
    entry=read(store.inputs(base,binding['parent'],policy))['versions'][binding['code']]
    changes=[(x['filename'],x['status']) for x in change['files']]
    require(sorted(changes)==sorted([(policy,'modified'),(entry['proof'],'added')]),'REGISTRATION_ONLY')
    for path in prior.rglob('*'):
        if not path.is_file():continue
        rel=str(safe(prior,path).relative_to(prior))
        if rel.removeprefix('.verified/') in (policy,previous):continue
        target=safe(base,base/rel)
        target.parent.mkdir(exist_ok=True,parents=True)
        if not target.exists():shutil.copyfile(path,target)
        require(sha(target)==sha(path),'BASE_INPUT_CHANGED')
    return prior,changes


def upgrade_session(args,meta,binding,folder,base,old_inputs,lease,parent):
    info=read(meta)
    prior,changes=old_inputs
    require(info['archive']==args.archive and info['input']==sha(folder/'input.json'),'REBIND_INPUT')
    def checked(b,storage):
        return dict(b,inputs=digest({str(p.relative_to(storage)):sha(safe(storage,p))
                                    for p in storage.rglob('*') if p.is_file()}))
    proof=compatible(checked(info['binding'],prior),checked(binding,base),prior,base,changes)
    old=dict(info['binding'],input=info['input'],full=True)
    new=dict(binding,input=info['input'],full=True)
    db=folder/'candidate.sqlite'
    progress=read(folder/'progress.json')
    if progress['binding']==old:
        # This step only verifies or rolls back the old local image. The current
        # remote parent was checked above and is checked again by rebind.
        Journal(folder,db,old,lambda:proof['parents'][0]).recover()
    stage=folder/('upgrade-'+old['parent']+'.json')
    if not stage.exists():save(stage,dict(binding=old,frozen=info['input']))
    if read(stage)['binding']!=new:
        def current():
            parent()
            return binding['parent']
        Journal(folder,db,new,current).rebind(stage,old,folder/'input.json',proof,lease)
    require(read(folder/'progress.json')['binding']==new,'REBIND_STATE')
    save(meta,dict(info,binding=binding,upgrades=read(stage)['upgrades']))


def continuation_task(path):
    match = re.fullmatch(r'reports/historical/([0-9]{8})/(HIST-\1-[0-9]{3})/index[.]json',
                         path if isinstance(path, str) else '')
    require(match, 'CONTINUATION_SCOPE')
    return match[2]


def continuation_chain(store, root, binding, args):
    """Check each recovered layer before copying anything to the active journal.

    Stage the tip in prior/, its parent in old/ and any older restored databases
    and progress files in ancestors/<task>/. All indexes come from one snapshot.
    A historical base_parent, when supplied, must point to the same index there.
    """
    def ancestor(ref, head):
        require(isinstance(ref, str) and re.fullmatch('[a-f0-9]{40}', ref), 'ANCESTOR_REF')
        if ref != head:
            comparison = store.api('GET', store.base+'/compare/'+ref+'...'+head)
            require(comparison['merge_base_commit']['sha'] == ref, 'ANCESTOR_REF')

    key = args.continuation
    cache = safe(root, root/('inputs-'+args.parent))
    from . import historical_checkpoint as snapshots
    policy = read(store.inputs(cache, args.parent, 'historical-software.json'))
    versions = policy['versions']
    seen = set()
    child = historical = None
    head = args.parent
    while True:
        task = continuation_task(key)
        require(key not in seen, 'ANCESTOR_CYCLE')
        seen.add(key)
        path = store.inputs(cache, args.parent, key)
        layer = read(path)
        if historical is not None:
            ancestor(historical, head)
            original = store.api('GET', store.base+'/contents/'+key+'?ref='+historical)
            raw = path.read_bytes()
            require(original['sha'] == hashlib.sha1(b'blob %d\0' % len(raw)+raw).hexdigest(),
                    'ANCESTOR_INDEX')
        location = ('prior' if len(seen) == 1 else 'old' if len(seen) == 2
                    else 'ancestors/'+task)
        directory = safe(root, root/location)
        point = snapshots.registered_point(store, cache, args.parent, key, policy, path, ancestor)
        if point:
            snapshots.hydrate(store, root, directory, point, layer, len(seen) == 1)
        checkpoint = safe(directory, directory/'progress.json')
        require(sha(checkpoint) == layer['files']['progress.json'], 'ANCESTOR_JOURNAL')
        state = read(checkpoint)
        actual = state['binding']
        steps = state['batches']
        end = state['position']
        # Legacy direct-to-base indexes omit task, binding and position. Their
        # authenticated journal supplies all three, including the executing tree.
        require(actual['task'] == task == layer.get('task', task)
                and actual == layer.get('binding', actual)
                and actual['full'] is True
                and all(actual[k] == binding[k] for k in ('input','restore','database'))
                and end == layer.get('position', end) == len(steps) and end > 0
                and steps[-1]['execution_binding'] == actual, 'ANCESTOR_BINDING')
        version = versions[actual['code']]
        require(version['sha'] == actual['code'] and version['tree'] == actual['tree']
                and version['state'] == 'approved' and version['conclusion'] == 'success',
                'ANCESTOR_VERSION')
        ancestor(actual['parent'], head)
        head = actual['parent']
        require(sha(safe(directory, directory/'candidate.sqlite')) == layer['result']
                == state['database'] == steps[-1]['after'], 'ANCESTOR_DATABASE')
        if child is None:
            tip = layer, state
            before = binding['database']
            for i, step in enumerate(steps, 1):
                require(step['position'] == i and step['before'] == before, 'ANCESTOR_PROGRESS')
                before = step['after']
        else:
            require(child['origin'] == layer['result'] and child['inherited'] == actual
                    and end < child['position'] and child['batches'][:end] == steps,
                    'ANCESTOR_LINK')
        if point:
            require(layer['files']['progress.json'] == point['layers'][-1]['journal'], 'POINT_JOURNAL')
            snapshots.verify_lineage(point, state, versions, binding)
            if len(seen) == 1:
                for token in point['responses']:
                    require(re.fullmatch('[a-f0-9]{64}',token) and
                            sha(safe(directory,directory/(token+'.response'))) == token,'POINT_RESPONSE')
            return tip
        if layer['base'] == binding['database']:
            require(not layer.get('base_path') and not layer.get('base_parent')
                    and state.get('origin', binding['database']) == binding['database']
                    and 'inherited' not in state, 'ANCESTOR_TERMINUS')
            return tip
        require(state.get('origin') == layer['base'], 'ANCESTOR_BASE')
        key = layer.get('base_path')
        historical = layer.get('base_parent')
        require('base_parent' not in layer or historical is not None, 'ANCESTOR_REF')
        child = state


def resume_prior(store,root,folder,binding,args,parent):
    """Adopt a verified, isolated journal without modifying the production pointer."""
    require(args.action == 'restore' and args.restore == binding['restore'], 'CONTINUATION_SCOPE')
    index, progress = continuation_chain(store, root, binding, args)
    src = safe(root, root/'prior')
    for name,t in index.get('previous_network',{}).items():
        require(name.startswith('network/') and sha(safe(src,src/name))==t,'PRIOR_NETWORK')
    for name,t in index['files'].items():
        if name!='pages':require(sha(safe(src,src/name))==t,'PRIOR_ASSET')
    now=folder/'progress.json'
    if now.exists() and read(now)['batches']:
        require(read(now).get('origin')==index['result'],'NONEMPTY_JOURNAL')
        return
    latest=progress['batches'][-1]
    require(latest['after']==index['result'] and sha(safe(src,src/latest['result']))==latest['digest'],'PRIOR_RESULT')
    for path in [src/latest['result'],*src.glob('*.response'),*src.glob('network/**/*')]:
        if not path.is_file():continue
        target=safe(folder,folder/path.relative_to(src))
        target.parent.mkdir(exist_ok=True,parents=True)
        if not target.exists():os.link(path,target)
        require(sha(path)==sha(target),'PRIOR_COPY')
    db=folder/'candidate.sqlite'
    require(sha(db) in (binding['database'],index['result']),'CONTINUATION_DRIFT')
    import sqlite3
    from .historical_workload import online
    seed=folder/'earlier.json'
    if sha(db)==binding['database']:
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as prior_db:
            prior_db.row_factory=sqlite3.Row
            original=engine.resume(prior_db,'views')
            save(seed,sorted([p,t,m] for group in original.values() for p,x in group.items()
                             for _,t,m,n,_ in x['included'] if n is not None))
    require(seed.is_file(),'MISSING_PRIOR_KEYS')
    from .historical_calendar_review import capture
    for name in {**index.get('previous_network',{}),**index['files']}:
        if re.fullmatch('network/review-HIST-[0-9]{8}-[0-9]{3}/review[.]json',name):
            capture(folder,read(safe(folder,folder/name)))
    temp=folder/'inherited.sqlite'
    shutil.copyfile(src/'candidate.sqlite',temp)
    require(sha(temp)==index['result'],'INHERIT_HASH')
    parent()
    os.replace(temp,db)
    save(now,dict(progress,binding=binding,origin=index['result'],earlier=sha(seed),inherited=progress['binding']))


def formal_window(args,root,binding,lease):
    """Controller only. No validation scope, SQL projection or provider client."""
    from .verify_historical_handoff import restore_candidate
    from .historical_stock import recover
    from .historical_batch import refresh_matrix
    checked_checkout(ROOT if args.restore==args.code else root/'restore-code',args.restore)
    token=subprocess.check_output(['gh','auth','token','--hostname','github.com'],text=True).strip()
    store=Transport(token,root)
    def parent():
        require(not lease.closed and os.path.samestat(os.fstat(lease.fileno()),(root/'writer.lock').stat()),'LEASE')
        locks=store.api('GET',store.base+'/git/matching-refs/heads/codex/historical')
        require(not any('lock' in x['ref'] for x in locks),'REMOTE_LOCK')
        head,pointer=store.head()
        assert_parent(args.parent,head)
        require(pointer['current']['database']['sha256']==args.database and
                pointer['current']['code_commit']==args.restore,'POINTER')
        return pointer
    pointer=parent()
    base=safe(root,root/('inputs-'+args.parent))
    base.mkdir(exist_ok=True)
    folder=safe(root,root/'production')
    old_inputs=None
    if (folder/'session.json').exists():
        old_inputs=registration_inputs(store,root,folder/'session.json',binding,base)
    h,_=prepare(store,base,args,binding['tree'])
    folder.mkdir(exist_ok=True)
    db=safe(folder,folder/'candidate.sqlite')
    meta=folder/'session.json'
    temp=folder/'publication'
    temp.mkdir(exist_ok=True)
    manifest=temp/'verified-parent.json'
    if not manifest.exists():store.download(h['manifest_asset']['id'],manifest)
    require(sha(manifest)==h['manifest_asset']['sha256'],'MANIFEST_DIGEST')
    spec=read(manifest)
    require(spec['candidate_sha256']==args.database and
            spec['evidence_archive']['parts']==h['evidence_assets'],'PARENT_ARCHIVE')
    if not meta.exists():
        require(args.action=='restore' and not (folder/'progress.json').exists(),'RESTORE_FIRST')
        if not db.exists():
            staged=folder/'full.sqlite'
            if not staged.exists():
                head,_,_=restore_candidate(store,staged,folder,spec,False)
                assert_parent(args.parent,head)
            require(sha(staged)==args.database,'FULL_DATABASE')
            os.replace(staged,db)
        require(sha(db)==args.database,'RESTORE_DIGEST')
        inspect(db,pointer['current']['database'])
        matrix_file=store.inputs(base,args.parent,'HISTORICAL_UNIT_MATRIX.json')
        require(sha(matrix_file)==h['matrix_file']['sha256'],'PARENT_MATRIX')
        matrix=read(matrix_file)
        inp=recover(store,root,args.parent,h,spec,folder,db,args.archive,matrix)
        snapshots=inp['snapshots']
        checks=h['latest_delivery']['snapshot_check']
        require(set(checks)==set(snapshots)==set(h['accepted_snapshots']),'FREEZE_SET')
        for k,obj in snapshots.items():
            require(engine.verify_snapshot(obj,k,h['accepted_snapshots'][k]['sha256'])==checks[k]['freeze'],'FREEZE')
        summary=baseline_check(db,matrix,h,(checks,snapshots))
        parent()
        save(meta,dict(binding=binding,archive=args.archive,baseline=summary,input=sha(folder/'input.json')))
    if old_inputs:
        require(args.action in ('restore','batch'),'REVERIFY_BEFORE_PUBLISH')
        upgrade_session(args,meta,binding,folder,base,old_inputs,lease,parent)
    info=read(meta)
    require(info['binding']==binding and info['archive']==args.archive and
            info['input']==sha(folder/'input.json'),'SESSION_DRIFT')
    binding=dict(binding,input=info['input'],full=True)
    if getattr(args,'continuation',None):
        resume_prior(store,root,folder,binding,args,parent)
    pack=read(base/'historical-software.json')['versions'][args.code].get('reviewed_calendar')
    if pack and pack['task']==binding['task']:
        src=store.inputs(base,args.parent,pack['path'])
        dst=safe(folder,folder/'network'/('review-'+binding['task'])/'review.json')
        require(sha(src)==pack['sha256'],'REVIEW_DIGEST')
        dst.parent.mkdir(parents=True,exist_ok=True)
        if not dst.exists():
            with dst.open('xb') as stream:
                stream.write(src.read_bytes())
        require(sha(dst)==pack['sha256']==info.get('reviewed_calendar',pack['sha256']),'REVIEW_DRIFT')
        if 'reviewed_calendar' not in info:
            save(meta,dict(info,reviewed_calendar=pack['sha256']))
    else:
        require('reviewed_calendar' not in info,'REVIEW_UNBOUND')
    state=Journal(folder,db,binding,lambda:args.parent).recover()
    if args.action=='restore':
        print('FULL',state['database'],info['baseline'])
        return
    if args.action=='batch':
        # A clean process inherits neither the controller token nor the network.
        command=[sys.executable,'-B','-m','ops.cloud.historical_local',*sys.argv[1:],'--worker-fd',str(lease.fileno())]
        subprocess.run(command,check=True,pass_fds=(lease.fileno(),),
            env=dict(PATH=os.environ['PATH'],TMPDIR=str(folder),LC_ALL='C'))
        parent()
        return
    require(state['batches'],'EMPTY_BATCH')
    payload=read(folder/state['batches'][-1]['result'])
    report=payload['report']
    require(report['production'] and report['acquired']==0 and report['resume']=='PASS'
            and report['replay']=='PASS' and state['batches'][0]['before']==args.database,'NOT_FULL_STOCK')
    if not any((b.get('delta') or {}).get('business') for b in state['batches']):
        print('UNCHANGED')
        return
    engine.replay_checkpoint(folder/'reopen.json')
    inspect(db)
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as conn:
        require(conn.execute('pragma integrity_check').fetchone()==('ok',)
                and not conn.execute('pragma foreign_key_check').fetchone(),'INTEGRITY')
    target=safe(ROOT,ROOT/relative_path(spec['candidate']))
    require(target.is_relative_to(ROOT/'.cloud'),'CANDIDATE_PATH')
    target.parent.mkdir(parents=True,exist_ok=True)
    if not target.exists():shutil.copyfile(db,target)
    require(sha(target)==state['database'],'PUBLICATION_DRIFT')
    matrix=refresh_matrix(read(folder/'input.json')['matrix'],target)
    for row in matrix['units']:
        key=str(row['club_id'])+':'+row['unit']
        row['working']=report['totals'][key]
    path=safe(ROOT,ROOT/relative_path(h['matrix']))
    require(path.is_relative_to(ROOT/'.cloud'),'MATRIX_PATH')
    path.parent.mkdir(parents=True,exist_ok=True)
    write(path,matrix)
    save(temp/'streamed.json',{})
    parent()
    publish(store,args.parent,args.code,pointer,target,h,matrix,temp,state)
    head,updated=store.head()
    require(head!=args.parent and updated['current']['database']['sha256']==state['database'],'PUBLICATION_READBACK')
    print('PUBLISHED',head,updated['current']['version'],state['database'])


def offline_worker(args,root,binding):
    from .historical_gateway import Channel,check_config,LIMITS,POLICY
    folder=safe(root,root/'production')
    session=read(folder/'session.json')
    require(session['binding']==binding and sha(folder/'input.json')==session['input'],'WORKER_BINDING')
    inp=read(folder/'input.json')
    require(inp.get('offline') and not inp.get('stop_first') and not inp.get('permit'),'OFFLINE_ONLY')
    if session.get('reviewed_calendar'):
        review=safe(folder,folder/'network'/('review-'+binding['task'])/'review.json')
        require(sha(review)==session['reviewed_calendar'],'WORKER_REVIEW')
        inp['_reviewed_calendar']=read(review)
    cap=check_config(dict(access=dict(policy=POLICY,limits=LIMITS,run_id=args.batch,
        mode='OFFLINE',index=digest(inp['index']),windows=inp['windows'])),inp,{})
    with os.fdopen(args.worker_fd,'r+') as lease:
        require(os.path.samestat(os.fstat(lease.fileno()),(root/'writer.lock').stat()),'WORKER_LOCK')
        db=folder/'candidate.sqlite'
        journal=Journal(folder,db,dict(binding,input=session['input'],full=True),lambda:args.parent)
        state=journal.recover()
        if any(x['id']==args.batch for x in state['batches']):
            print('COMMITTED',args.batch)
            return
        if args.acquire:
            from .historical_feed import Feed
            require(args.batch.startswith(binding['task']+'-') and state['batches'],'COMMITTED_BASE_REQUIRED')
            from .historical_workload import online
            with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as snapshot:
                plan=engine.resume(snapshot,'material-plan')
                ledger=engine.resume(snapshot,'online')
                require(plan and plan['ledger']==digest(ledger) and
                        plan['queue']==digest(engine.resume(snapshot,'queue')),'PLAN_BINDING')
                if not online.planned(plan,ledger,args.acquire):
                    print('COLLECTION_STOP',online.control(plan['items'],ledger)['action'],state['position'])
                    return
            pipe=Feed(folder,session,args.batch,args.acquire)
        else:
            pipe=Channel(cap,folder)
        dep.restricted(folder)
        try:
            state=run_batch(journal,folder,inp,args.batch,pipe,delivery=True)
        finally:pipe.close()
        print('FULL_BATCH',state['position'],state['database'],state['batches'][-1]['delta'])


def authorize(args):
    from .historical_gateway import LIMITS
    if getattr(args,'acquire',0):
        require(not args.validation_only and args.action=='batch' and
                0<args.acquire<=LIMITS['details'],'ACQUISITION_SCOPE')
    require(args.repository==DATA and args.branch==BRANCH and args.count==1 and
            bool(args.batch)==(args.action=='batch'),'INVALID_ACTION')
    if args.validation_only:
        require(args.scope and args.action in ('restore','batch') and not getattr(args,'archive',None)
                and getattr(args,'worker_fd',None) is None,'ISOLATION_REQUIRED')
        return
    require(not args.scope and args.action in ('restore','batch','publish') and
            re.fullmatch(r'reports/historical/[0-9]{8}/HIST-[0-9]{8}-[0-9]{3}/locator[.]json[.]gz',
                         getattr(args,'archive',None) or '') and
            (args.worker_fd is None or args.action=='batch'),'FORMAL_BINDING')


def main():
    args=parser().parse_args()
    authorize(args)
    root=Path(args.workspace)
    b=dict(dep.bind(root,args),restore=args.restore)
    if not args.validation_only and args.worker_fd is not None:
        return offline_worker(args,root,b)
    with exclusive(root) as lease:
        if not args.validation_only:return formal_window(args,root,b,lease)
        scope=dep.verify_scope(root,b,args.scope)
        trace={}
        def profile(frame,event,arg):
            if event!='call':
                return
            code=frame.f_code
            module=frame.f_globals.get('__name__','')
            if module=='__main__':
                module='ops.cloud.historical_local'
            if module.startswith(('ops.cloud.historical','ops.cloud.verify_historical','squad_pipeline.quality_pipeline','squad_pipeline.source_interface','squad_pipeline.live_sources')) and not code.co_name.startswith('<'):
                name=module+'.'+code.co_qualname
                if name not in trace and Path(code.co_filename).is_file():
                    trace[name]=dict(line=code.co_firstlineno,sha=sha(Path(code.co_filename)),calls=0)
                if name in trace:
                    trace[name]['calls']+=1
        sys.setprofile(profile)
        try:
            execute(args,None,root,lease,scope=scope,trace=trace)
        finally:
            sys.setprofile(None)


if __name__=='__main__':
    main()
