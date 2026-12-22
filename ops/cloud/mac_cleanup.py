"""One-shot external inventory and digest-bound cleanup for CUR-20261223-001 only."""
import os,sys,json,stat,hashlib,subprocess,gzip,fcntl,base64
from pathlib import Path
ROOT=Path.home()/'Desktop'/'Futbol'
OLD=ROOT/'.cloud/cur-20261222-002'
NEW=ROOT/'.cloud/cur-20261223-001'
META=NEW/'cleanup.json.gz'
DATA='Strange-Noah/Futograma-data'
PUBLIC='Strange-Noah/Futograma'
def guard(ok,reason):
    if not ok:raise ValueError(reason)
def safe(path):
    guard(any(base==path or base in path.parents for base in (OLD,NEW)) and path.resolve()==path and '..' not in path.parts,'outside')
    st=path.lstat()
    guard(st.st_uid==os.getuid() and st.st_dev==ROOT.stat().st_dev and not path.is_mount() and
          (stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink==1)),'unsafe_entry')
def digest(f):
    with f.open('rb') as src:return hashlib.file_digest(src,'sha256').hexdigest()
def read(path):return json.loads(path.read_bytes())
def api(path,repo=DATA):
    return json.loads(subprocess.check_output(['gh','api','repos/'+repo+'/'+path]))
def head(name,repo=DATA):return api('git/ref/heads/'+name,repo)['object']['sha']
def content(path,ref,repo=DATA):
    return json.loads(base64.b64decode(api('contents/'+path+'?ref='+ref,repo)['content']))
def check_remote():
    task='CUR-20261223-001'
    s=content('current-season/STATUS.json',head('communication',PUBLIC),PUBLIC)
    guard(s['next_task']==task and s['tasks'][task]['instruction_commit']=='fa46e017fa2eca4f0b63fdebc2363c5f474753e5' and s['tasks'][task]['status'] in ('RUNNING','CHECKPOINT'),'authority')
    for repo in [PUBLIC,DATA]:
        runs=api('actions/runs?per_page=12',repo)['workflow_runs']
        guard(all(r['status']=='completed' for r in runs),'active')
    f=NEW/'formal'
    p=read(NEW/'plan.json')
    site=read(f/'site.json')
    published=read(f/'published.json')
    receipt=read(f/'receipt.json')
    h=head('main')
    ledger=content('workload/windows.json',h)
    guard(not ledger['owner'] and ledger['completed'][p['window']]['owner']['plan']==p['id'],'lock')
    cur=content('current.json',h)
    guard(h==published['head'] and cur['current']==published['pointer']['current'] and
          cur['current']['database']['sha256']==digest(f/'update/candidate.sqlite'),'published')
    guard(head('site')==site['commit'] and content('data/manifest.json',site['commit'])==site['manifest'] and
          content('publication.json',site['commit'])==site['publication'] and head('production-reports')==receipt['commit'],'site')
    assets={a['id']:a for a in api('releases/tags/cur-recovery-20261223-001')['assets']}
    for r in read(NEW/'assets.json')['parts']+[read(f/'evidence.json')]:
        guard(assets[r['id']]['digest']==r['digest'] and digest(NEW/'isolated'/r['name'])==r['digest'][7:],'asset')
    for repo in ('app','standby','review','old-ui'):
        path=OLD/repo
        def git(*args):
            return subprocess.check_output(['git','--no-optional-locks','-C',str(path),*args],text=True).strip()
        guard(not git('status','--porcelain') and 'unreachable commit' not in git('fsck','--no-reflogs','--unreachable'),'unique_work')
        sha,tree=git('rev-parse','HEAD','HEAD^{tree}').splitlines()
        if sha=='c9c8e564f55f688d5a80edc5b1803bb1d5cda49e':
            bundle=NEW/'isolated/cleanup-control.bundle'
            meta=assets[923278675]
            guard('sha256:'+digest(bundle)==meta['digest'] and meta['name']==bundle.name,'bundle')
            guard(subprocess.check_output(['git','bundle','list-heads',str(bundle)],text=True).split()[0]==sha,'pack_head')
            sha='5910aef28e6e672f8ee42fff1b124dd63bb349b8'
        guard(api('git/commits/'+sha,PUBLIC)['tree']['sha']==tree,'unverified_checkout')
    dev=head('codex/current-workload-20261221',PUBLIC)
    change=api('commits/'+dev,PUBLIC)
    guard([x['sha'] for x in change['parents']]==['5910aef28e6e672f8ee42fff1b124dd63bb349b8'] and
          [x['filename'] for x in change['files']]==['ops/cloud/mac_cleanup.py'],'dev')
    proof_code=base64.b64decode(api('contents/ops/cloud/mac_cleanup.py?ref='+dev,PUBLIC)['content'])
    guard(hashlib.sha256(proof_code).hexdigest()==os.environ['MAC_CLEANUP_SHA256'],'controller')
    return dict(version=cur['current']['version'],site=site['commit'],reports=receipt['commit'],data=h,
        recovery=read(NEW/'assets.json')['release'],controller=p['control_code'],restore=digest(NEW/'restore.json'))
def git_at(path):return subprocess.check_output(['git','-C',str(path),'rev-parse','HEAD'],text=True).strip()
def scan():
    inv={};folders=[]
    for root in (OLD,NEW):
        safe(root)
        proc=subprocess.run(['lsof','+D',str(root)],capture_output=True)
        guard(proc.returncode==1 and not proc.stdout and not proc.stderr,'open_files')
        for cur,dirs,files in os.walk(root):
            base=Path(cur);safe(base);folders.append(base)
            for d in dirs:safe(base/d)
            for name in files:
                path=base/name
                safe(path)
                if path==META:continue
                st=path.stat()
                inv[str(path.relative_to(ROOT))]=[st.st_size,st.st_blocks*512,digest(path),st.st_ino]
    return inv,folders
def run(expected=None):
    guard(Path.cwd()==ROOT and ROOT.resolve()==ROOT,'run_externally')
    safe(OLD);safe(NEW)
    proof=check_remote()
    guard(not any(x.name.endswith(('-journal','-wal')) for x in NEW.rglob('*')),'active_snapshot')
    inv,folders=scan()
    print('inventory',len(inv),sum(v[1] for v in inv.values()),flush=True)
    if not expected:
        guard(not META.exists(),'existing manifest')
        with gzip.open(META,'xt') as f:json.dump(dict(proof=proof,files=inv),f,sort_keys=True)
        print('dry-run',digest(META))
        return
    safe(META)
    guard(digest(META)==expected,'manifest')
    with gzip.open(META) as f:prior=json.load(f)
    guard(prior==dict(proof=proof,files=inv),'inventory_changed')
    remote=api('releases/tags/cur-recovery-20261223-001')
    guard(any(x['digest']=='sha256:'+expected for x in remote['assets']),'remote_manifest')
    for name,record in inv.items():
        path=ROOT/name
        safe(path)
        guard(path.stat().st_ino==record[3] and digest(path)==record[2],'changed_file')
        path.unlink()
    guard(digest(META)==expected,'changed_manifest')
    META.unlink()
    for path in sorted(folders,key=lambda x:len(x.parts),reverse=True):
        safe(path);path.rmdir()
    guard(not OLD.exists() and not NEW.exists(),'residual')
    print('remaining files 0 bytes 0')
if __name__=='__main__':run(sys.argv[2] if len(sys.argv)==3 and sys.argv[1]=='--apply' else None)
