"""Construct independent, digest-bound windows from verified controls and retained facts."""
from collections import Counter,defaultdict
from contextlib import closing
from pathlib import Path
import gzip,hashlib,json,os,secrets,sqlite3,subprocess,sys
from .historical_dependencies import BASE,DATABASE,CONTROL,RESTORE,PREVIOUS,ROOT,read,save,sha,digest,check
from .historical_workload import engine as e,facts as f,view
from . import historical_discovery as wd
from .historical_validation_replay import snapshots,summary,cold_projection


class Source:
    def __init__(self,root,db):
        self.root=root
        self.db=db
        self.inp=root/'inputs'/BASE
        self.h=read(self.inp/'historical-handoff.json')
        self.v=e.resume(db,'views')
        self.partial=e.resume(db,'partial')
        self.freeze=snapshots(root,self.h)
        self.paths={p.stem:p for p in (root/'restore').rglob('*.response')}
        self.dirs={r['url']:r['match_links'] for r in e.resume(db,'baseline')['directories'] if r.get('match_links')}
        self.items={r['item']['url']:(r['sha256'],r['directory']) for r in self.partial['fixtures']
            if r.get('sha256') in self.paths and r.get('directory') in self.dirs}
        self.calendar={t:dict(item=row,directory=url,sha256=t) for url,rows in self.dirs.items()
            for row in rows if row['url'] in self.items for t,src in [self.items[row['url']]] if src==url}
        self.teams={r['team_key']:r['display_name'] for r in db.execute(
            "select * from football_teams where level='SENIOR'")}
        self.current=set(self.teams)
        self.games={}
        self.humans={}
        for group in [obj['facts'] for obj in self.freeze.values()]+[dict(
                national_fixtures=f.rows(db,'international_matches'),
                national_appearances=f.rows(db,'international_appearances'))]:
            for r in group.get('national_teams',[]):
                self.teams.setdefault(r['team_key'],r['display_name'])
            for r in group['national_fixtures']:
                import re
                youth=re.search(r'\bU[ -]?(\d{2})\b',str(r['competition_key']),re.I)
                self.games[r['match_id']]=dict(domain='N',level=('U'+youth[1] if youth else 'SENIOR'),day=r['madrid_date'],
                    teams=[r['home_team_key'],r['away_team_key']],kickoff=r['kickoff_utc'],
                    competition=r['competition_key'],score=str(r['score'] or '').replace(' ','').replace(':','-'))
            for r in group['national_appearances']:
                p=str(r['player_id'])
                k=r['match_id']+'|'+p
                self.humans[k]=dict(player=p,match=r['match_id'],team=r['represented_team_key'],
                    minutes=r['minutes'],role=r['participation_status'])
        standard={}
        for key in sorted(self.teams,key=lambda k:(k not in self.current,k)):
            standard.setdefault(min(f.nt.team_labels(self.teams[key])),key)
        self.normalize={k:standard[min(f.nt.team_labels(v))] for k,v in self.teams.items()}
        for g in self.games.values():
            g['teams']=[self.normalize.get(t,t) for t in g['teams']]
        for r in self.humans.values():
            r['team']=self.normalize.get(r['team'],r['team'])
        self.top={u:sorted(g,key=lambda p:(-g[p]['priority'],g[p]['player']))[:11] for u,g in self.v.items()}
        self.spells=read(self.inp/'historical-workload-spells.json')

    def old(self,name):
        return read(self.inp/PREVIOUS/(name+'.json'))

    def baseline(self):
        matrix=read(self.inp/self.h['matrix_file']['path'])
        for k,g in self.v.items():
            check(digest(g)==self.h['latest_delivery']['files'][k.replace(':','-').replace('/','_')],'UNIT')
        totals=summary(self.v)
        compare=e.compare_frozen(self.freeze,self.v)
        clone=cold_projection(self.db,self.v,self.freeze,matrix,self.spells['careers'])
        return dict(totals=totals,frozen=compare,top=self.top,checksum=digest(clone),database=DATABASE,
                    queue=self.audit_queue(),management=digest(self.spells),snapshots=self.h['latest_delivery']['snapshot_check'])

    def audit_queue(self):
        pairs=0
        review=[]
        index=defaultdict(list)
        for r in self.partial['observations']:
            for p in r.get('candidates',[]):
                if r.get('minutes') is not None:
                    index[r.get('match'),p].append(r)
        for w,n,(kind,k),asks in e.resume(self.db,'queue'):
            if kind!='lineup':
                continue
            for u,p,*_ in asks:
                x=self.v[u][p]
                for day,mid,t in x['possible']+x['explore']:
                    if k!=mid:
                        continue
                    pairs+=1
                    for row in x['included']:
                        if row[0]!=day or row[1]!='N' or row[2]==mid:
                            continue
                        events=[self.games[m] for m in (mid,row[2])]
                        verdict=view.separate_overlaps(discovery=tuple(events))
                        obs=[dict(sha=r['sha256'],events=r.get('events'),provider=r['source'],value=r['minutes'],
                                  check='AGREE' if row[3]==r['minutes'] else 'DISPUTED_HALF_TIME_NO_CHANGE'
                                  if {row[3],r['minutes']}=={45,46} else 'CONFLICT') for r in index[mid,p]]
                        review.append(dict(unit=u,player=p,day=day,mid=mid,existing=row,events=events,
                            verdict=verdict,observations=obs,action='SUPPRESS_ALIAS' if verdict=='ALIAS' else 'REVIEW'))
        check((pairs,len(review))==(910,47),'QUEUE_CHANGED')
        plans={}
        for k,r in self.old('action-plan')['tasks'].items():
            if r['action']!='OFFLINE_REPLAY':
                continue
            changes=sorted(set(r['changed'])-{'parser'})
            tokens=set(r['dependencies']['raw']) & self.calendar.keys()
            plans[k]=dict(changes=changes,available=sorted(tokens),decision='SKIP_MODULE_ONLY' if not changes else
                'NOT_LOADED_NOT_VERIFIED' if not tokens else 'SCOPE_REVIEW')
        return dict(pairs=pairs,review=review,plan=plans,verdict=dict(Counter(x['verdict'] for x in review)))

    def cross(self,exclude,allowed=None):
        # A source-native number must be anchored independently of the evaluated match.
        by=defaultdict(list)
        for r in self.partial['observations']:
            if r.get('source') in ('Sky','FotMob') and r.get('player') and r.get('outcome')=='EXISTING':
                by[r.get('match'),r.get('team'),f.identity(r['name'])].append(r)
        proofs=[]
        for r in self.partial['observations']:
            if r['source']!='11v11' or not r.get('team') or not r.get('match') or r.get('day') in exclude:
                continue
            candidates=by[r['match'],r['team'],f.identity(r['name'])]
            for peer in candidates:
                p=peer['player']
                if allowed is not None and p not in allowed:
                    continue
                if (peer['source']=='FotMob' and str(peer.get('native'))!=p or
                    peer['source']=='Sky' and len(peer.get('candidates',[]))!=1 or
                    r.get('candidates')!=[p] or peer['role']!=r['role'] or
                    r['match']+'|'+p not in self.humans or r['sha256']==peer['sha256']):
                    continue
                proofs.append(dict(method='CROSS_SOURCE',source='11v11',number=r['native'].split('-')[-1],
                    side=r['side'],player=p,proof=[r['sha256'],peer['source'],peer['sha256'],r['match'],r['day'],peer.get('career')]))
        return proofs

    def group(self,tokens,allowed=None):
        items=[self.calendar[t] for t in sorted(tokens)]
        labels=defaultdict(set)
        for k,name in self.teams.items():
            for label in f.nt.team_labels(name)|{f.canon(name)}:
                labels[label].add(self.normalize[k])
        names={f.canon(t) for row in items for t in row['item']['teams']}
        canon={name:next(iter(labels[name])) for name in names if len(labels[name])==1}
        periods=defaultdict(list)
        for u,g in self.v.items():
            for p,x in g.items():
                if allowed is None or p in allowed:
                    for a,b,status,*_ in x['periods']:
                        if status!='FIRST_TEAM':
                            continue
                        if periods[p] and periods[p][-1][0]==u and periods[p][-1][2]==a:
                            periods[p][-1][2]=b
                        else:
                            periods[p].append([u,a,b,status])
        return dict(calendar=items,labels=canon,periods=periods,prior={},games={},proofs=[],base={},
            domain='N',allow=sorted(allowed) if allowed is not None else None,
            objects={t:self.paths[t].read_bytes() for t in sorted(tokens)},parser='11v11:lineup/clock:2')

    def prepare(self):
        root=self.root
        out=root/'blind'
        # After a code change the original registration is immutable, never re-randomize.
        if (root/'first').exists():
            record=read(root/'first/reports/blind-prepare.json')['result']
            check(record['answer']==digest(read(root/'answers.json')) and
                  record['database']==sha(out/'input.sqlite'),'SEALED_INPUT_CHANGED')
            return dict(record,retest=True)
        out.mkdir(exist_ok=False)
        seed=secrets.token_hex(24)
        pool={z['sha256'] for x in self.old('calendar-history')['players'].values() for r in x['rows']
              for z in r['witnesses']}
        tiers=defaultdict(list)
        for t,x in self.calendar.items():
            if x['directory'].split('/')[4] in ('brazil','northern-ireland'):
                continue
            day=x['item']['day']
            tiers[('H1' if day<'2025-01' else 'H2' if day<'2025-07' else 'LATER',t in pool)].append(t)
        samples={}
        for (tier,old),ts in sorted(tiers.items()):
            for i,t in enumerate(sorted(ts,key=lambda t:digest([seed,t]))):
                if i%5!=4:
                    samples[t]=['WHOLE','PERSON','CLOCK','WHOLE'][i%5],tier,i%5==3
        excluded={view.plus(self.calendar[t]['item']['day'],i) for t in samples for i in range(-1,2)}
        x=self.group(samples)
        x['proofs']=self.cross(excluded)
        answer=[]
        labels={f.canon(name):k for k,name in self.teams.items()}
        labels.update(x['labels'])
        truth={(p,mid):(u,value,role) for u,g in self.v.items() for p,row in g.items()
               for day,d,mid,value,role in row['included'] if d=='N'}
        negatives=[]
        missing=[]
        for t,(mode,tier,hold) in samples.items():
            row=self.calendar[t]['item']
            sides=[labels.get(f.canon(name)) for name in row['teams']]
            matches=[k for k,r in self.games.items() if r['teams']==sides and r['score']==row['score']
                     and r['day'] in [row['day'],view.plus(row['day'],1)]]
            if len(matches)!=1:
                missing.append([t,'AMBIGUOUS_OR_UNKNOWN_FIXTURE',len(matches)])
                continue
            k=matches[0]
            if mode!='WHOLE':
                x['games'][k]=self.games[k]
            for key,r in self.humans.items():
                if r['match']!=k:
                    continue
                p=r['player']
                if mode=='CLOCK':
                    x['prior'][key]=dict(r,minutes=None)
                if r['role']=='UNUSED_SUBSTITUTE':
                    negatives.append([t,p,'UNUSED'])
                if (p,k) in truth:
                    u,value,role=truth[p,k]
                    if value is None or value<=0:
                        missing.append([t,p,'NO_POSITIVE_CLOCK'])
                        continue
                    answer.append(dict(sha=t,match=k,team=r['team'],unit=u,player=p,role=role,minutes=value,
                        mode=mode,tier=tier,hold=hold,top=p in self.top[u],pool=t in pool))
        for r in self.partial['observations']:
            if r.get('sha256') in samples and r['role']=='LISTED' and r.get('player') and not any(
                    a['sha']==r['sha256'] and a['player']==r['player'] for a in answer):
                negatives.append([r['sha256'],r['player'],'LIST_ONLY'])
        check(answer and x['proofs'] and set(samples)<=self.calendar.keys(),'EMPTY_BLIND')
        gold=dict(answer=answer,samples=samples,negative=negatives,missing=missing,seed=seed)
        save(root/'answers.json',gold)
        with closing(sqlite3.connect(out/'input.sqlite')) as db,db:
            db.execute('create table body(sha text primary key,raw blob)')
            db.executemany('insert into body values (?,?)',x.pop('objects').items())
            db.execute('create table scope(json text)')
            db.execute('insert into scope values(?)',(json.dumps(x),))
        return dict(answer=digest(gold),database=sha(out/'input.sqlite'),seed=digest(seed),
            fixtures=len(samples),pool=len(pool),pool_sample=len(pool & samples.keys()),negative=len(negatives),
            unavailable=missing,counts=dict(Counter('|'.join(map(str,[a['mode'],a['tier'],a['top'],a['role'],a['hold']]))
            for a in answer)),denominator=len(answer),proofs=len(x['proofs']),
            rule='All independent directory windows except real and secondary. Within old-pool and period sort by SHA256([secret,source digest]). Every five: whole, person, clock, untouched whole, external anchor. All B14 positive included keys on uniquely matched games. Priority descending then player. LISTED is abstention control. No adaptation.')


def predict(root,prepared):
    folder=root/'blind'
    check(sha(folder/'input.sqlite')==prepared['database'],'INPUT_DRIFT')
    output=subprocess.check_output([sys.executable,'-I','-B','-S',str(ROOT/'ops/cloud/historical_blind_worker.py')],
        cwd=folder,env={'TMPDIR':str(folder),'LC_ALL':'C'},close_fds=True,stdin=subprocess.DEVNULL)
    check(sha(folder/'input.sqlite')==prepared['database'],'INPUT_CHANGED')
    return dict(json.loads(output),sealed=sha(folder/'prediction.sqlite'))


def score(root,prepared,prediction):
    gold=read(root/'answers.json')
    path=root/'blind/prediction.sqlite'
    check(digest(gold)==prepared['answer'] and sha(path)==prediction['sealed'],'UNSEALED')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        loads=wd.load(db,'workload')
        obs=wd.load(db,'observations')
        aliases=wd.load(db,'aliases')
    index={(r['sha256'],r['player']):r for r in loads.values()}
    seen={(r['sha256'],r['player']):r for r in obs.values()}
    details=[]
    metrics=defaultdict(Counter)
    truth=set()
    for a in gold['answer']:
        key=a['sha'],a['player']
        truth.add(key)
        r=index.get(key)
        row=seen.get(key)
        same=r and r['team']==a['team'] and r['role']==a['role']
        unit=same and r['unit']==a['unit']
        exact=unit and r['minutes']==a['minutes']
        reason='EXACT' if exact else ('CLOCK_OR_ATTRIBUTION' if r else row['decision'] if row else
            next((x['issue'] for x in obs.values() if x['sha256']==key[0] and x['issue']),'NO_INDEPENDENT_BINDING'))
        details.append(dict(a,reason=reason,prediction=r))
        for name in ('all',a['tier'],a['mode'],'holdout' if a['hold'] else 'other','top11' if a['top'] else 'other_rank',
                     a['role'],'original_pool' if a['pool'] else 'extended'):
            c=metrics[name]
            c['truth']+=1
            c['recovered']+=bool(r)
            c['correct_side_role']+=bool(same)
            c['attributed']+=bool(unit)
            c['exact']+=bool(exact)
            c['missed']+=not r
            if r and r['minutes'] is not None:
                c['absolute_error']+=abs(r['minutes']-a['minutes'])
                c['incorrect_zero']+=r['minutes']==0
    return dict(metrics=metrics,misses=dict(Counter(r['reason'] for r in details)),details=details,
        matches=len(aliases),sampled=len(gold['samples']),negative=len(gold['negative']),
        false_negative_controls=[z for z in gold['negative'] if tuple(z[:2]) in index],
        outside_truth=[index[k] for k in sorted(index.keys()-truth)],duplicate=len(loads)-len(index),
        decisions=prediction['audit'],seed=gold['seed'])


def candidates(src):
    rows=[r for t in src.old('identity-review').values() for r in t['identity']
        if r['provider']=='11v11' and r.get('side')=='Brazil' and r.get('minutes')]
    allowed={r['player'] for r in rows}
    tokens={r['sha256'] for r in rows}
    check(len(rows)==5 and len(allowed)==2 and len(tokens)==3 and tokens<=src.calendar.keys(),'REAL_RANGE')
    return rows,allowed,tokens


def sample(src):
    import re,time
    from urllib.parse import quote,unquote,urljoin
    from .historical_collection import HistoricalService
    from squad_pipeline.source_interface import EvidenceStore,SourceRequest
    rows,allowed,tokens=candidates(src)
    controller=HistoricalService(EvidenceStore(src.root/'captures'),'historical-senior',
        {'www.fotmob.com','pub.fotmob.com','www.11v11.com'},max_calls=18,max_bytes=12000000)
    controller.configure(dict(origin_holds=e.resume(src.db,'http').get('holds',{})),
        sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+300)
    profiles={}
    for p in sorted(allowed):
        link,=src.db.execute("select * from verified_identity_links where player_id=? and provider='FotMob'",(p,))
        number=link['provider_player_id']
        profiles['https://www.fotmob.com/players/'+number]=dict(provider='FotMob',number=number,player=p,
            link=dict(link))
    for r in rows:
        t=r['sha256']
        raw=src.paths[t].read_bytes()
        check(sha(src.paths[t])==t,'RAW')
        for href in re.findall(rb"""(?i)href=["']([^"']+/players/[^"']+|/players/[^"']+)["']""",raw):
            url=urljoin(src.calendar[t]['item']['url'],unquote(href.decode()))
            if url.rstrip('/')!='https://www.11v11.com/players/'+r['native']:
                continue
            profiles[quote(url,safe=':/')]=dict(provider='11v11',number=r['native'].split('-')[-1],
                name=r['name'],side=r['side'])
    check(len(profiles)<=4,'EXCESS_PROFILES')
    folder=src.root/'profile-data'
    folder.mkdir(exist_ok=True)
    previous=read(src.root/'source-log.json') if (src.root/'source-log.json').exists() else {}
    for url,r in profiles.items():
        if url in previous and previous[url].get('sha256'):
            record=previous[url]
            check(sha(folder/record['sha256'])==record['sha256'],'REUSED_PROFILE')
            r.update(record)
            continue
        source=url
        if previous.get(url,{}).get('outcome')=='REDIRECT_REQUIRES_REVIEW' and r['provider']=='11v11':
            for meta in (src.root/'captures').rglob('*.metadata.json'):
                old=read(meta)
                if old.get('url')==url and old.get('http_status')==301:
                    location=old['headers']['location']
                    try:
                        location=location.encode('latin1').decode('utf8')
                    except UnicodeError:
                        pass
                    target=quote(unquote(location),safe=':/')
                    check(target==url.rstrip('/') and target.startswith('https://www.11v11.com/players/'),
                          'CROSS_ORIGIN_OR_CHANGED_ID')
                    r['redirect_from']=source
                    url=target
                    for path in (src.root/'captures').rglob('*.metadata.json'):
                        second=read(path)
                        if second.get('url')==url and second.get('http_status')==301:
                            final=second['headers']['location']
                            check(unquote(final)==unquote(source) and final!=source and
                                  re.fullmatch(r'https://www\.11v11\.com/players/[a-zA-Z0-9%-]+/',final),
                                  'UNVERIFIED_REDIRECT')
                            r['redirect_chain']=[source,target]
                            url=final
                            break
                    break
        request=SourceRequest(r['provider'],'player_history' if r['provider']=='FotMob' else 'historical_report',
              url,'Historical identity only',expected_ids={'player':r['number']},policy='CACHE_FIRST')
        got=controller.acquire(request)
        r.update(url=url,outcome=got.outcome,reason=got.reason)
        if got.outcome=='FOUND':
            raw=controller.store.read(got.artifact)
            token=got.artifact.content_sha256
            dest=folder/token
            dest.write_bytes(raw)
            check(sha(dest)==token,'PROFILE_HASH')
            r.update(sha256=token,observed=got.artifact.metadata.get('response_timestamp'))
        save(src.root/'source-log.json',profiles)
    return dict(profiles=list(profiles.values()),calls=controller.client.calls,holds=controller.holds)


def project(src,tokens,allowed,profiles):
    x=src.group(tokens,allowed)
    days={view.plus(t['item']['day'],i) for t in x['calendar'] for i in (-1,0,1,2)}
    x['games']={k:v for k,v in src.games.items() if v['day'] in days}
    x['prior']={k:r for k,r in src.humans.items() if r['match'] in x['games']}
    x['aliases']=[dict(r) for r in src.db.execute('select * from international_match_provider_ids')
                  if r['match_id'] in x['games']]
    x['proofs']=src.cross(days,allowed)
    x['profiles']=[r for r in profiles if r.get('sha256')]
    for r in x['profiles']:
        x['objects'][r['sha256']]=(src.root/'profile-data'/r['sha256']).read_bytes()
    dates={view.plus(d,i) for d in days for i in range(-28,29)}
    x['base']={p:[row for g in src.v.values() if p in g for row in g[p]['included'] if row[0] in dates]
               for p in sorted(allowed)}
    x['scope']=dict(source='11v11',teams=sorted(set(t['directory'] for t in x['calendar'])),
                    database=DATABASE,days=sorted(days),adjacent=28)
    return x


def key(x):
    return digest(x['scope'])


def run(folder,x):
    k=key(x)
    plan=e.schedule(discovery=({k:x},))
    return e.apply(discovery=(folder/'candidate.sqlite',plan,lambda _:x))


def real(src,profiles):
    rows,allowed,tokens=candidates(src)
    x=project(src,tokens,allowed,profiles)
    result=run(src.root,x)
    by={(r['sha256'],r['native']):r for r in result['observations'].values()}
    detail=[]
    for r in rows:
        a=by[r['sha256'],r['native']]
        p=r['player']
        check(a['day'] in ('2025-03-21','2025-03-26','2025-06-11'),'UTC_DATE')
        membership=[(u,y) for u,y in src.v.items() if p in y]
        intervals=[z for z in x['periods'][p] if z[1]<=a['day']<z[2]]
        prior=[row for u,g in membership for row in g[p]['included'] if row[1]=='N'
               and abs((wd.datetime.fromisoformat(row[0])-wd.datetime.fromisoformat(a['day'])).days)<=1]
        if a.get('unit'):
            check(a['player']==p and not prior and len(intervals)==1 and a['match'] in x['games'],'LOAD_COLLISION')
        detail.append(dict(expected_person=p,candidate=r['minutes'],observed=a,nearby=prior,
            intervals=intervals,top=p in src.top.get(a.get('unit'),[]),
            evidence=[pr for pr in result['evidence'].values() if pr['player']==p],
            event=x['games'].get(a['match']),rolling=result['windows'].get(p+'|'+a['day'])))
    check(len(result['aliases'])==3 and len({r['observed']['day'] for r in detail})==3,'PHYSICAL_RANGE')
    check(sha(src.root/'baseline.sqlite')==DATABASE and digest(e.resume(src.db,'views'))==digest(src.v),'BASE_DRIFT')
    alternate=sorted(t for t,z in src.calendar.items() if '/northern-ireland/' in z['directory'])
    t=alternate[0]
    extra=project(src,[t],{p for g in src.top.values() for p in g},[])
    graph=export(src,[x,extra])
    save(src.root/'dependencies.json',graph)
    save(src.root/'real-result.json',result)
    return dict(details=detail,audit=result['audit'],digest=result['digest'],writes=result['writes'],
        graph=digest(graph),database=DATABASE,top=sum(z['observed']['minutes'] or 0 for z in detail if z['top']),
        windows=len(result['windows']),unit_facts=list(result['workload']),delivery=simulation(src,result))


def export(src,groups):
    folder=src.root/'objects'
    folder.mkdir(exist_ok=True)
    manifest=read(src.root/'asset-cache'/str(src.h['manifest_asset']['id']))
    locators={r['sha256']:[r['layer'],r['path']] for r in manifest['files']}
    graph=dict(schema=1,database=DATABASE,restore=RESTORE,controls=CONTROL,objects={},groups={},
        frozen=src.h['latest_delivery']['snapshot_check'],references=dict(count=len(manifest['files']),
        manifest=src.h['manifest_asset'],digest=digest(manifest['files']),state='NOT_LOADED_NOT_VERIFIED'))
    def add(raw):
        t=hashlib.sha256(raw).hexdigest()
        path=folder/(t+'.gz')
        packed=gzip.compress(raw,mtime=0)
        if not path.exists():
            path.write_bytes(packed)
        check(gzip.decompress(path.read_bytes())==raw,'SHARD')
        graph['objects'][t]=dict(sha256=sha(path),size=len(packed),source=locators.get(t),
            git=hashlib.sha1(b'blob '+str(len(packed)).encode()+b'\0'+packed).hexdigest())
        return t
    for x in groups:
        dependencies=wd.dependencies(x)
        shards={k:add(json.dumps(v,sort_keys=True,separators=(',',':')).encode())
                for k,v in x.items() if k!='objects'}
        for t,raw in x['objects'].items():
            check(t==add(raw),'OBJECT_ID')
        graph['groups'][key(x)]=dict(scope=x['scope'],inputs=shards,dependencies=dependencies)
    return graph


def simulation(src,result):
    from .historical_layers import bundle,restore_selected
    from .historical_delivery import EvidenceArchiveWriter
    import shutil
    folder=src.root/'local-store' if result.get('digest') else src.root/'tmp'/'mock-store'
    store=folder/'blobs'
    store.mkdir(parents=True,exist_ok=True)
    delta=folder/'.cloud'/'delta.json'
    delta.parent.mkdir(exist_ok=True)
    save(delta,result['workload'])
    manifest=read(src.root/'asset-cache'/str(src.h['manifest_asset']['id']))
    def retain(p):
        shutil.copyfile(p,store/p.name)
        return dict(id=1,name=p.name,size=p.stat().st_size,sha256=sha(p))
    class Local:
        def download(self,i,path):
            check(i==1,'UNPLANNED_DOWNLOAD')
            shutil.copyfile(next(store.iterdir()),path)
    writer=EvidenceArchiveWriter(folder,retain=retain)
    files,archive=bundle(folder,None,manifest,src.h['evidence_assets'],writer,
        selection=dict(omitted_status='NOT_LOADED_NOT_VERIFIED'))
    check(len(files)==len(manifest['files'])+1 and digest(files[1:])==digest(manifest['files']),'INHERIT')
    m=dict(files=files,evidence_archive=archive)
    (folder/'readback').mkdir(exist_ok=True)
    restored=restore_selected(Local(),folder/'readback',m,archive['parts'],{'.cloud/delta.json'})
    check(sha(folder/'readback'/'.cloud/delta.json')==sha(delta),'LOCAL_DELTA')
    return dict(inherited=len(files)-1,delta=sha(delta),verified=restored)


def cold(root,store):
    from .historical_dependencies import hydrate
    graph=read(root/'graph.json')
    groups=graph['groups']
    primary,secondary=sorted(groups,key=lambda k:-len(groups[k]['scope']['days']))
    plan={k:g['dependencies'] for k,g in groups.items()}
    check(all(z['action']=='SKIP' for z in e.recommend(discovery=(plan,plan,False)).values()),'EMPTY')
    empty=dict(store.stats)
    def fetch(k):
        return hydrate(store,root,graph,k)
    single={primary:plan[primary]}
    out=e.apply(discovery=(root/'candidate.sqlite',single,fetch,True))
    save(root/'recomputed.json',out)
    first=dict(store.stats)
    diff=dict(plan)
    diff[primary]=dict(plan[primary],cursor='next')
    select=e.recommend(discovery=(diff,plan,False))
    check([k for k,r in select.items() if r['action']!='SKIP']==[primary],'INVALIDATION')
    def moved(k):
        check(k==primary,'EXCESS_READ')
        return dict(fetch(k),cursor='next')
    # Independent recalculation, using the small unchanged objects already verified locally.
    switched=e.apply(discovery=(root/'moved.sqlite',{primary:diff[primary]},moved))
    check(switched['digest']==out['digest'],'SEMANTIC_DRIFT')
    changed=dict(store.stats)
    other=e.apply(discovery=(root/'other.sqlite',{secondary:plan[secondary]},fetch))
    save(root/'secondary.json',other)
    return dict(empty=empty,first=first,changed=changed,final=dict(store.stats),digest=out['digest'],
        audit=out['audit'],secondary=other['audit'],secondary_keys=list(other['aliases']),
        moves=select,keys=list(out['workload']),windows=len(out['windows']))


def repeat(root):
    with closing(sqlite3.connect(root/'candidate.sqlite')) as db:
        plan=wd.load(db,'receipts')
    def deny(k):
        raise ValueError('REPEAT_FETCH')
    out=e.apply(discovery=(root/'candidate.sqlite',plan,deny))
    check(plan and not out['writes'],'REPEAT')
    return dict(writes=0,digest=out['digest'],plan=out['plan'])
