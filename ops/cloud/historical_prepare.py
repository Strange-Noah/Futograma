"""Read-only planning, versioned migration and scope preparation."""
from collections import defaultdict
from pathlib import Path
from .historical_dependencies import digest,read,save,sha,upgrade,import_project,build_inputs
from .historical_gateway import LIMITS,POLICY
from .historical_workload.engine import schedule


from .historical_holdout import prepare as prepare_holdout


def archive_plan(views,careers,directories,index):
    """Discover both sides, across the full dated range of retained material."""
    from .historical_workload.identity import team
    from .historical_workload.view import plus
    wanted=defaultdict(list)
    for weight,n,(kind,k),rows in schedule(views,careers):
        if kind=='calendar' and k.startswith('career:'):
            wanted[team(k[7:])].extend((a,b,weight) for row in rows for a,b in row[4])
    windows={}
    for d in directories:
        for r in d.get('match_links',[]):
            day=r['day']
            if not '2024-07-01'<=day<'2026-07-01':continue
            score=max([w for s in r['teams'] for a,b,w in wanted[team(s)] if a<=day<b] or [0])
            if r['url'] in index['urls'] or score:
                windows[d['url'],day,plus(day,1)]=score
    return sorted(windows,key=lambda w:(-windows[w],w))


def rank_windows(views,careers,directories,index):
    wins=archive_plan(views,careers,directories,index)
    return wins,[(w,[]) for w in wins]


def bind_request(root,name,run_id,mode='OFFLINE'):
    d=root/'jobs'/name
    inp=read(d/'input.json')
    files={p.name:sha(p) for p in [d/'base.sqlite',d/'input.json',*sorted(d.glob('*.response'))]}
    access=dict(run_id=run_id,policy=POLICY,mode=mode,limits=LIMITS,windows=inp['windows'],index=digest(inp['index']))
    auth=read(root/'authority.json')
    request=dict(auth,name=name,permission='LOCAL_COPY_ONLY',access=access,files=files,input=files['input.json'])
    save(root/'request.json',request)
    save(d/'request.json',request)
    return digest([name,files,access])


def prepare_projection(folder,projection,context,spells,parent,windows,reader,permit=None):
    upgraded,changes=upgrade(context,spells,parent)
    import_project(folder/'base.sqlite',projection)
    if not windows and 'views' not in upgraded:
        from .historical_workload.engine import views
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(folder/'base.sqlite')) as db:
            db.row_factory=sqlite3.Row
            upgraded['views']=views(db,upgraded['matrix'],upgraded['spells'],{},upgraded['snapshots'],
                                    upgraded['careers'],retained_management=upgraded['management'])[0]
    build_inputs(folder,upgraded,windows,reader,permit=permit)
    return changes


if __name__=='__main__':
    import argparse
    ap=argparse.ArgumentParser()
    ap.add_argument('name')
    ap.add_argument('run_id')
    ap.add_argument('--mode',choices=('OFFLINE','GET'),default='OFFLINE')
    a=ap.parse_args()
    print(bind_request(Path.cwd().parent,a.name,a.run_id,a.mode))
