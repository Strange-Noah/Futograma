"""One material plan for the current committed questions; no scoring by unit readiness."""
import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime,timezone
from urllib.parse import urlsplit,parse_qsl

from ..historical_squad_material import SKY
from ..historical_local_state import save,read,safe
from squad_pipeline.international_store import digest
from .identity import madrid,team

FM='https://www.fotmob.com/'
DETAIL=re.compile(r'https://www\.11v11\.com/matches/[a-z0-9-]+-v-[a-z0-9-]+-\d\d-[a-z]+-20(?:24|25|26)-[1-9]\d*/')
PROFILE=re.compile(r'https://www\.fotmob\.com/players/([1-9]\d*)')
MATCH=re.compile(r'https://www\.fotmob\.com/match/([1-9]\d*)')


def resource(url):
    for name,pattern in [('report',MATCH),('profile',PROFILE),('sky',SKY),('eleven',DETAIL)]:
        if pattern.fullmatch(url):return name
    if not re.fullmatch(r'https://pub\.fotmob\.com/prod/db/api/player/[1-9]\d*/matches\?[a-zA-Z0-9=&]+',url):return
    pairs=parse_qsl(urlsplit(url).query,keep_blank_values=True)
    q=dict(pairs)
    if (len(pairs)==3 and q.get('leagueId')==q.get('teamId')=='' and
            re.fullmatch('[1-9][0-9]{9}',q.get('before','')) and int(q['before'])>=1719792000):
        return 'cursor'


def key(url):
    kind=resource(url)
    if kind=='cursor':
        return 'cursor:'+urlsplit(url).path.split('/')[-2]+':'+dict(parse_qsl(urlsplit(url).query))['before']
    if kind=='eleven':return kind+':'+url.rstrip('/').rsplit('-',1)[-1]
    if kind:return kind+':'+url.split('/')[-1]


def offers(db,inp,views,queue,http,careers,ledger):
    """Only committed, date-trimmed targets may open a transport edge."""
    done=ledger.get('attempts',{})
    blocked=set(ledger.get('blocked',[]))
    # One denied API family cannot be reopened under another player ID.
    if any(r.get('route')=='cursor' and r.get('status')=='ROBOTS_DISALLOWED' for r in done.values()):
        blocked.add('pub.fotmob.com')
    catalog={**inp['bodies'],**inp['captures']}
    seen={key(u) for u in catalog}
    pool={};holds=Counter()
    def propose(url,route,q,subject,estimate,first,reason,**proof):
        k=key(url)
        if not k or k in seen:return
        if k in done or urlsplit(url).netloc in blocked:
            holds['attempted_or_restricted']+=1
            return
        item=pool.setdefault(k,dict(url=url,route=route,questions=set(),subjects={},first=set(),why=reason,**proof))
        item['questions'].add(q)
        item['subjects'][subject]=max(estimate,item['subjects'].get(subject,0))
        if first:item['first'].add(subject)
    dates={m:d for m,d in db.execute('select match_id,madrid_date from international_matches')}
    solved={(str(p),m) for m,p,mins in db.execute('select match_id,player_id,minutes from international_appearances') if mins is not None}
    for group in views.values():
        for p,x in group.items():
            solved.update((p,m)for _,k,m,n,_ in x['included']if k=='N' and n is not None)
    active=defaultdict(list)
    pages=http.get('pages',{})
    for _,_,(kind,k),rows in queue:
        name=kind+':'+k
        task=http.get('tasks',{}).get(name,{})
        if kind=='lineup' and k.startswith('catalogue:'):
            native=k.split(':')[1]
            for u,_,_,_,intervals,*_ in rows:
                club=u.split(':')[0]
                for day,_ in intervals:
                    if db.execute('''select 1 from matches m join player_match_minutes p using(match_id)
                                     where m.local_date=? and p.club_id=?''',(day,int(club))).fetchone():continue
                    propose(FM+'match/'+native,'club',name,club+'/'+day,900,True,'missing team sheet')
        for u,p,rank,weight,spans,*_ in rows:
            if not p or p not in views.get(u,{}):continue
            x=views[u][p]
            def managed(d):return any(a<=d<b and c=='FIRST_TEAM'for a,b,c,*_ in x['periods'])
            if kind in ('history','management','calendar','lineup','minutes'):
                active[p].append((name,spans,u,rank))
            if kind not in ('minutes','lineup') or (p,k) in solved:continue
            if k.startswith('fotmob:'):
                links=[FM+'match/'+k.split(':')[1]]
            else:links=[t[0]for t in task.get('routes',[])]
            day=dates.get(k) or spans[0][0]
            if not any(a<=day<b for a,b in spans) or not managed(day):continue
            for url in links:
                route=resource(url)
                if route in ('sky','report','eleven'):
                    propose(url,route,name,p+'/'+day,65 if kind=='minutes' else 38,rank<11,'dated person game')
    ids=defaultdict(set)
    for p,n in db.execute("select player_id,provider_player_id from verified_identity_links where provider='FotMob'"):
        ids[str(p)].add(str(n))
    for p,requests in active.items():
        page=pages.get(p,{})
        target=page.get('target',{})
        chain=page.get('pages',[])
        for name,spans,u,rank in requests:
            if not name.startswith(('history:','management:')):continue
            if chain:
                last=chain[-1];url=last.get('cursor')
                if not url or resource(url)!='cursor' or not last.get('earliest'):continue
                if urlsplit(url).path.split('/')[-2]!=str(target.get('native')):continue
                if not any(a<last['earliest'] for a,b in spans):continue
                if not any(a<last['earliest'] and c=='FIRST_TEAM' for a,b,c,*_ in views[u][p]['periods']):continue
                propose(url,'cursor',name,p,120 if careers.get(p) else 24,rank<11,
                        'disclosed prior page',parent=last['sha256'],previous=last['url'],player=p)
            elif len(ids[p])==1:
                native=next(iter(ids[p]))
                propose(FM+'players/'+native,'profile',name,p,75,rank<11,'linked player history',player=p)
    # Use dated independent calendar links even when the match has no database key.
    by_team=defaultdict(list)
    for p,requests in active.items():
        for name,spans,u,rank in requests:
            if not name.startswith('calendar:'):continue
            for span in careers.get(p,[]):
                if name.startswith('calendar:career:') and team(name[16:])!=team(span['team']):continue
                by_team[team(span['team'])].append((p,name,spans,u,rank,span))
    for directory in inp['directories']:
        for link in directory.get('match_links',[]):
            url=link['url'];day=link['day']
            if resource(url)!='eleven' or key(url) in seen:continue
            for label in link['teams']:
                for p,name,spans,u,rank,span in by_team[team(label)]:
                    if not span['lo']<=day<=span['hi'] or not any(a<=day<b for a,b in spans):continue
                    x=views[u][p]
                    if not any(a<=day<b and c=='FIRST_TEAM' for a,b,c,*_ in x['periods']):continue
                    if any(d==day and k=='N' and n is not None for d,k,m,n,_ in x['included']):continue
                    propose(url,'eleven',name,p+'/'+day,30,rank<11,'open calendar date')
    scores=ledger.get('yields',{})
    ranked=[]
    for k,z in pool.items():
        prior=scores.get(z['route'],{})
        if prior.get('dry',0)>=2 or prior.get('errors',0)>=2:
            holds['low_return:'+z['route']]+=1
            continue
        z.update(questions=sorted(z['questions']),first=sorted(z['first']))
        potential=sum(z['subjects'].values())
        cost=max(1,prior.get('calls',0))
        value=(potential*3+prior.get('minutes',0))/(3+cost)
        z.update(estimate=round(value,2))
        ranked.append(z)
    return sorted(ranked,key=lambda x:(-x['estimate'],-len(x['first']),x['url'])),dict(holds)


def choose(items,limit):
    # Keep each batch attributable to one route. One small probe before expansion.
    if not items:return []
    route=items[0]['route']
    return [x for x in items if x['route']==route][:limit]


def overlay(folder,inp,state):
    from squad_pipeline.cloud.quality import sha
    if not state:return inp
    bodies=dict(inp['bodies']);captures=dict(inp['captures'])
    profiles=dict(inp['inventory']['profiles'])
    for r in state.get('attempts',{}).values():
        if r['status']!='CAPTURED':continue
        url,t=r['url'],r['sha256']
        path=safe(folder,folder/(t+'.response'))
        if not path.exists():
            origin=safe(folder,folder/'network'/r['run']/'wire'/t)
            raw=origin.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=t:raise ValueError('WIRE_DIGEST')
            tmp=path.with_suffix('.new')
            tmp.write_bytes(raw);tmp.replace(path)
        if sha(path)!=t:raise ValueError('RESPONSE_CHANGED')
        dst=bodies if resource(url)=='eleven' else captures
        if dst.get(url,t)!=t:raise ValueError('SOURCE_OVERWRITE')
        dst[url]=t
        if resource(url) in ('profile','cursor'):
            profiles[url]=[r['at'],{},r['player'],t]
    return dict(inp,bodies=bodies,captures=captures,inventory=dict(inp['inventory'],profiles=profiles))


def receive(folder,ledger,receipt):
    if receipt['run'] in ledger.get('runs',{}):raise ValueError('DUPLICATE_RECEIPT')
    seen=ledger.setdefault('attempts',{})
    wire={x['url']:x for x in receipt['wire']}
    for item in receipt['records']:
        ident=key(item['url'])
        if not ident or ident in seen or not item['questions']:raise ValueError('STALE_REQUEST')
        obs=wire.get(item.get('actual'))
        if item['status']=='CAPTURED':
            if not obs or obs['status']!=200 or obs['sha256']!=item['sha256']:raise ValueError('NO_WIRE')
        seen[ident]=dict(item,run=receipt['run'],at=datetime.fromtimestamp(
            (obs or {}).get('end',0),timezone.utc).isoformat())
    ledger['blocked']=receipt['blocked']


def union(db,inp,views):
    from .view import occurrence_context
    info,_=occurrence_context(db,inp['snapshots'])
    result={}
    for u,group in views.items():
        for p,x in group.items():
            for day,domain,m,minutes,role in x['included']:
                g=info.get((domain,m),{})
                instant=str(g.get('time') or '')
                sides=g.get('sides')
                match=[domain,instant,sides,g.get('score')] if instant and sides and all(sides) else [domain,m]
                ident=digest([p,match])
                if ident in result:raise ValueError('DUPLICATE_PLAYER_GAME')
                result[ident]=[u,p,day,domain,m,minutes,role]
    return result


def account(ledger,before,after,receipt,views=None):
    corrected={(p,d['match']) for g in (views or {}).values() for p,x in g.items()
               for d in x['clock_review'] if d.get('reason')=='SKY_DERIVATION_REPLACED'}
    denied=set(ledger.setdefault('paid_before',sorted(k for k,v in before.items()if v[5] is not None)))
    denied.update(k for k,v in after.items() if (v[1],v[4]) in corrected)
    ledger['paid_before']=sorted(denied)
    prior=ledger.get('credited',{})
    current={k:v for k,v in after.items()if k not in denied and v[5] and v[5]>0}
    fresh={k:v for k,v in current.items()if k not in prior}
    removed={k:v for k,v in prior.items()if k not in current}
    ledger['credited']=current
    new=sum(v[5] for v in fresh.values())
    net=sum(v[5]or 0 for v in after.values())-sum(v[5]or 0 for v in before.values())
    direct=sum(v[5]for v in fresh.values() if v[4] in set(receipt.get('matches',[]))) if 'matches' in receipt else new
    group=receipt['plan'][0]['route'] if receipt['plan'] else None
    wire=receipt['wire'];seconds=sum(r.get('end',r['time'])-r['time'] for r in wire)
    if group and receipt['records']:
        stats=ledger.setdefault('yields',{}).setdefault(group,dict(calls=0,minutes=0,dry=0,errors=0,seconds=0))
        stats['calls']+=len(wire);stats['minutes']+=direct
        stats['seconds']+=round(seconds,2)
        stats['dry']=0 if direct else stats['dry']+1
        stats['errors']=0 if any(x['status']=='CAPTURED' for x in receipt['records']) else stats['errors']+1
    result=dict(route=group,requests=len(wire),seconds=round(seconds,2),eligible=receipt['eligible'],
        statuses=dict(Counter(r['status']for r in receipt['records'])),added=list(fresh.values()),
        lost=list(removed.values()),first=new,direct=direct,total=sum(x[5]for x in current.values()),net=net,
        holds=receipt['holds'],receipt=digest(receipt))
    ledger.setdefault('runs',{})[receipt['run']]=result
    return result
