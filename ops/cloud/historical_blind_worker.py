"""Isolated Python entry. No inherited handles, user site, credentials, network or baseline inputs."""
from pathlib import Path
from contextlib import closing
import os,sys,json,sqlite3,socket
from zoneinfo import available_timezones,ZoneInfo

HERE=Path.cwd()
CODE=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(CODE))
from ops.cloud.historical_workload import engine,collect
from ops.cloud.historical_dependencies import check,digest
from ops.cloud import historical_discovery,historical_target_audit
import unicodedata,html.entities
from ops.cloud.historical_workload.collect import venue_map
from ops.cloud.historical_local_state import save

# Prepare only public timezone and module data before consuming any experimental input.
zones=venue_map()
tz={z:ZoneInfo(z) for z in set(zones.values())}
historical_discovery.venue_map=lambda:zones
datetime=historical_discovery.datetime
datetime.strptime('1.30pm','%I.%M%p')
historical_discovery.f.nt.flatten(b'fixture')
historical_discovery.f.canon('home')
historical_discovery.f.nt.madrid('2025-03-12T11:00:00+00:00')
allowed={'input.sqlite','prediction.sqlite','prediction.sqlite-journal'}
access={('sqlite3.connect','input.sqlite')}


def guard(event,args):
    if event in ('open','sqlite3.connect','os.listdir','os.scandir'):
        if not args or not isinstance(args[0],(str,bytes,os.PathLike)):
            raise PermissionError(event)
        p=Path(os.fsdecode(args[0]).removeprefix('file:').split('?')[0]).resolve()
        if (p.parent!=HERE or p.name not in allowed or
                p.name=='input.sqlite' and event=='open' and args[1]!='r'):
            raise PermissionError(event)
        access.add((event,p.name))
    if event.startswith(('socket.','subprocess.','ctypes.','os.exec','os.spawn','os.system','os.fork',
                         'os.chdir','os.link','os.symlink','os.rename','sqlite3.load_extension')):
        raise PermissionError(event)


def execute():
    check(HERE in (CODE.parent/'blind', CODE.parent/'tmp'/'synthetic') and not (HERE/'prediction.sqlite').exists(),'NEW_WORKER')
    # Use a read-only SQLite connection for the sealed projection.
    src=sqlite3.connect('file:input.sqlite?mode=ro&immutable=1',uri=True)
    src.execute('pragma query_only=on')
    sys.addaudithook(guard)
    probes={}
    for name,fn in [('answer',lambda:open('../answers.json')),('baseline',lambda:sqlite3.connect('../baseline.sqlite')),
                    ('cache',lambda:os.listdir('../asset-cache')),('socket',socket.socket),
                    ('reports',lambda:os.listdir('../inputs')),('prior',lambda:open('../context.json'))]:
        try:
            fn()
        except PermissionError:
            probes[name]='DENIED'
        else:
            raise ValueError('LEAK')
    with closing(src):
        x=json.loads(src.execute('select json from scope').fetchone()[0])
        x['objects']=dict(src.execute('select sha,raw from body'))
    plan=engine.schedule(discovery=({'window':x},))
    args=(HERE/'prediction.sqlite',plan,lambda _:x)
    out=engine.apply(discovery=args)
    repeat=engine.apply(discovery=args)
    check(out['digest']==repeat['digest'] and not repeat['writes'],'NON_IDEMPOTENT')
    print(json.dumps(dict(digest=out['digest'],access=sorted(access),probes=probes,repeat=repeat['writes'],
                          audit=out['audit'],isolation='Python audit allowlist, isolated interpreter; not OS sandbox')))


if __name__=='__main__':
    execute()
