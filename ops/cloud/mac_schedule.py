"""Temporary GUI launchd adapter. No login installation, network code pulls or secret storage."""
import datetime as dt
import fcntl,json,os,plistlib,subprocess as sp,sys,shutil,time
from pathlib import Path
from zoneinfo import ZoneInfo
C=Path(__file__).resolve().parents[2]
W=C.parent
GUI='gui/'+str(os.getuid())
LABEL='org.futograma.current.20261223'
TZ=ZoneInfo('Asia/Shanghai')
def call(*args,**kw):return sp.run(args,**kw)
def verify():
    if sys.version_info[:2]!=(3,14) or C.resolve()!=C or W.stat().st_mode&0o077 or W.stat().st_uid!=os.getuid():raise ValueError('runtime')
    for root,pair in [(C,json.loads((W/'state/pin-release.json').read_bytes())),(W/'app',['2c4a30c1c5d26ac7c1ae3d15af2fffc6ed829c0d','4107241793b92ed616e3fc56e735834f794fd5dd'])]:
        def g(*args):return sp.check_output(['git','-C',root,*args],text=True).strip()
        if g('status','--porcelain') or g('rev-parse','HEAD','HEAD^{tree}').splitlines()!=pair:raise ValueError('checkout')
def make(name,cmd,calendar):
    paths=list(dict.fromkeys([str(Path(shutil.which(t)).parent) for t in ('gh','node','git','python3.14')]+['/usr/bin','/bin']))
    job=dict(Label=LABEL+name,ProgramArguments=[shutil.which('python3.14'),'-IBu',str(Path(__file__).resolve()),cmd],
             WorkingDirectory=str(W),StartCalendarInterval=calendar,Umask=63,
             EnvironmentVariables={'PATH':':'.join(paths),'TMPDIR':str(W/'tmp'),'HOME':os.environ['HOME']})
    path=W/('current'+name+'.plist')
    path.write_bytes(plistlib.dumps(job))
    call('plutil','-lint',path,check=True)
    return path
def target(name):return GUI+'/'+LABEL+name
def loaded(name):return call('launchctl','print',target(name),capture_output=True).returncode==0
def remove(name):
    if not loaded(name):return
    s=sp.check_output(['launchctl','print',target(name)],text=True)
    if str(W/('current'+name+'.plist')) not in s:raise ValueError('foreign job')
    call('launchctl','bootout',target(name),check=True)
def install():
    verify()
    if any(loaded(x) for x in ('','.expiry')):raise ValueError('already present')
    times=[]
    for i in (24,25,26):
        t=dt.datetime(2026,12,i,8,17,tzinfo=TZ).astimezone()
        times.append(dict(Month=t.month,Day=t.day,Hour=t.hour,Minute=t.minute))
    expiry=dt.datetime(2026,12,27,tzinfo=TZ).astimezone()
    files=[make('','scheduled',times),make('.expiry','expire',dict(Month=expiry.month,Day=expiry.day,Hour=expiry.hour,Minute=expiry.minute))]
    for p in files:call('launchctl','bootstrap',GUI,p,check=True)
    if not all(loaded(x) for x in ('','.expiry')):raise ValueError('unregistered')
def scheduled():
    clock=dt.datetime.now(TZ)
    if clock.date()>=dt.date(2026,12,27):return
    if clock.date()<dt.date(2026,12,23):raise ValueError('too early')
    verify()
    path=W/'logs'/('launch-'+str(clock.date())+'.log')
    if path.exists() and path.stat().st_size>1000000:path.replace(path.with_suffix('.old'))
    with path.open('a') as f:
        print(clock.isoformat(),sys.version_info[:2],flush=True,file=f)
        for args in [['node','--version'],['gh','api','user','--jq','.login']]:
            call(*args,check=True,stdout=f,stderr=f)
        test=W/'state/probe.json'
        test.write_text(json.dumps({'checked':clock.isoformat()}))
        if not json.loads(test.read_bytes())['checked']:raise ValueError('write')
        for delay in (0,90,300):
            if delay:time.sleep(delay)
            r=call(sys.executable,'-IBu',str(C/'ops/cloud/mac_daily.py'),'run-due',stdout=f,stderr=f)
            print('exit',r.returncode,file=f,flush=True)
            if r.returncode==0:break
            if any((W/'state').glob('*/publishing.json')) and any(not p.with_name('receipt.json').exists() for p in (W/'state').glob('*/publishing.json')):break
        if r.returncode:raise SystemExit(r.returncode)
    if clock.day==26 and (clock.hour,clock.minute)>=(8,17):remove('')
if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1]=='install':install()
    elif sys.argv[1]=='scheduled':scheduled()
    elif sys.argv[1]=='expire' and dt.datetime.now(TZ).date()>=dt.date(2026,12,27):
        remove('');remove('.expiry')
    elif sys.argv[1]=='uninstall':remove('');remove('.expiry')
    else:raise ValueError('unsupported')
