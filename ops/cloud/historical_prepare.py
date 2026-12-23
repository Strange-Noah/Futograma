"""Read-only planning, versioned migration and scope preparation."""
from collections import defaultdict
from datetime import date,timedelta
from pathlib import Path
from .historical_dependencies import digest,read,save,sha,upgrade,import_project,build_inputs
from .historical_gateway import LIMITS,POLICY
from .historical_national import routes
from .historical_workload.collect import directory_label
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
    if index.get('inventory'):
        wins=archive_plan(views,careers,directories,index)
        return wins,[(w,[]) for w in wins]
    # Only aggregate demand and dated coverage are used, never target matches.
    known={d['url'] for d in directories}|set(index['urls'])
    scores=defaultdict(dict)
    top={u:set(sorted(g,key=lambda p:(-g[p]['priority'],p))[:11]) for u,g in views.items()}
    for _,_,(kind,key),requests in schedule(views,careers):
        if kind!='calendar' or not key.startswith('career:'):
            continue
        team=directory_label(key[7:])
        for u,p,n,weight,ranges,*_ in requests:
            x=views[u][p]
            endyear=int(u.split(':')[1][:4])+1
            for d in routes(team,endyear):
                if d in known:
                    continue
                for month in (3,6,9,10,11,1,12):
                    lo=date(endyear-int(month>=7),month,1)
                    hi=(lo+timedelta(days=32)).replace(day=1)
                    a,b=lo.isoformat(),hi.isoformat()
                    if not any(l<b and h>a for l,h in ranges) or not any(
                        l<b and h>a and status=='FIRST_TEAM' for l,h,status,*_ in x['periods']):
                        continue
                    known_days={day for day,k,*_ in x['included'] if k=='N' and a<=day<b}
                    # Regular international breaks, or a documented unfilled player-history date.
                    missing={r['kickoff'][:10] for s in careers[p] if directory_label(s['team'])==team
                             for r in s['games'] if a<=r['kickoff'][:10]<b and r.get('played') and not any(
                             abs((date.fromisoformat(r['kickoff'][:10])-date.fromisoformat(z)).days)<=1 for z in known_days)}
                    if not missing and (known_days or month in (1,12)):
                        continue
                    scores[d,a,b][p]=(int(p in top[u]),int(bool(missing)),int(x['priority']))
    ranking=sorted(((list(w),[sum(z[i] for z in people.values()) for i in range(3)]) for w,people in scores.items()),
        key=lambda x:(-x[1][1],-x[1][0],-x[1][2],x[0][1],x[0][0]))
    result=[]
    for w,score in ranking:
        if not any(s[0]==w[0] for s in result):
            result.append(w)
        if len(result)==3:
            break
    return result,ranking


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
