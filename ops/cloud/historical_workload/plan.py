"""Player intervals and physical games are the units of work."""
from collections import defaultdict,Counter
from squad_pipeline.international_store import digest,encoded
from .view import plus


def schedule(views, careers=None, records=(),reviews=None):
    tasks = defaultdict(list)
    for key,group in views.items():
        for rank,x in enumerate(sorted(group.values(),key=lambda r:(-r['priority'],r['player']))):
            p = x['player']
            refs = defaultdict(set)
            periods = [(a,b) for a,b,c,*_ in x['periods'] if c not in ('EXCLUDED','YOUTH')]
            if not periods:
                continue
            missing = set((kind,mid) for kind,mid,_ in x['missing_minutes'])
            for day,domain,mid,*_ in x['included']+x['unattributed']:
                if (domain,mid) in missing and x.get('stages',{}).get(mid)!='NOT_PLAYED':
                    refs['minutes',str(mid)].add((day,plus(day,1)))
            for day,mid,t in x['possible']+x.get('explore',[]):
                if not any(a<=day<b for a,b in periods):
                    continue
                stage=x.get('stages',{}).get(mid,'POSSIBLE')
                if stage in ('PLAYED','NOT_PLAYED','MINUTES'):
                    continue
                kind='history' if stage in ('NOT_SEEN','LISTED','APPEARANCE_REVIEW') else 'lineup'
                refs[kind,p if kind=='history' else str(mid)].add((day,plus(day,1)))
            for t,a,b,*_ in x['links']:
                if str(t).startswith('national:'):
                    for lo,hi in periods:
                        if lo<b and hi>a:
                            refs['calendar',t].add((max(lo,a),min(hi,b)))
            for r in (careers or {}).get(p,[]):
                for lo,hi in periods:
                    if lo<=r['hi'] and hi>r['lo']:
                        refs['calendar','career:'+r['team']].add((max(lo,r['lo']),min(hi,plus(r['hi'],1))))
            if x['unattributed'] or x['status']=='PENDING':
                refs['management',p].update(periods)
            if not x['observed'] or not x['links'] or x['unattributed']:
                refs['history',p].update(periods)
            for task,windows in refs.items():
                merged=[]
                for a,b in sorted(windows):
                    if merged and merged[-1][1]>=a:
                        merged[-1][1]=max(b,merged[-1][1])
                    else:merged.append([a,b])
                # A changed match clock does not invalidate a calendar for the same
                # team, player and date range. Source and parser versions are bound
                # independently in dispatch.
                dependency=digest([task,key,p,merged]) if task[0]=='calendar' else x.get('dependency')
                tasks[task].append([key,p,rank,x['priority'],merged,dependency])
    # An independently retained game can establish participation outside a
    # roster interval. Its assignment remains separate, and it never triggers a
    # remote profile request for an unmapped interval.
    from .identity import madrid
    covered=defaultdict(list)
    for requests in tasks.values():
        for _,p,_,_,windows,*_ in requests:
            covered[p].extend(windows)
    for p,spans in (careers or {}).items():
        dates=set()
        for span in spans:
            for game in span.get('games',[]):
                if game.get('played') is not True or game.get('conflicts'):continue
                try: day=madrid(game['kickoff'])
                except (ValueError,TypeError,KeyError):continue
                if ('2024-07-01'<=day<'2026-07-01' and span['lo']<=day<=span['hi']
                        and not any(a<=day<b for a,b in covered[p])):
                    dates.add(day)
        if dates:
            tasks['history',p].append(['unmapped',p,99,0,[[d,plus(d,1)] for d in sorted(dates)],digest(spans)])
    for r in records:
        if r['follow'] and r['day'] and r['reason'] in ('MISSING_ROSTER','NO_DATED_LINK'):
            check=r.get('scope_check',{})
            if check.get('route')=='LOW_FREQUENCY':
                if reviews is not None:
                    reviews.append(dict(player=r['player_id'],day=r['day'],match=r['match_id'],
                        evidence=r['evidence'],check=check,follow=r['follow']))
                continue
            tasks[tuple(r['follow'])].append(['unmapped',r['player_id'],99,0,
                [[r['day'],plus(r['day'],1)]],r['evidence']])
    from .collect import personal_targets
    for native,reqs in personal_targets(views,careers or {}).items():
        tasks['lineup',native].extend(reqs)
    main, explore = [], []
    for key,req in tasks.items():
        # Multiple personal-history panels can cite a player in the same game.
        # Keep every distinct locator while ranking a unit/player only once.
        if key[0]=='lineup' and str(key[1]).startswith('fotmob:'):
            targets = {(x[0],x[1]):x[3] for x in req}
            item = [sum(targets.values()),len(targets),list(key),sorted(req,key=encoded)]
        else:
            item = [sum(x[3] for x in req),len(req),list(key),sorted(req)]
        (main if any(x[2]<11 for x in req) else explore).append(item)
    main.sort(reverse=True)
    explore.sort(reverse=True)
    for i,item in enumerate(explore):
        main.insert(min(i*5+4,len(main)),item)
    return main


def recommend(tasks,queue,trace,pages,prior=None,*,low=(),policy=None,processed=False,holds=None,natives=None):
    """Describe work, never grant authority to perform it. Scope every dependency."""
    from . import history
    versions=policy or dict(facts='match-clock-v2',collect='directory-v2',history='native-v2',view='interval-v1')
    actions={}; counts=Counter()
    for _,_,(kind,key),requests in queue:
        name=kind+':'+str(key)
        t=tasks.get(name,{})
        result=trace.get(str(key),{}) if kind=='lineup' else {}
        players=sorted({r[1] for r in requests if r[1]})
        hashes=sorted(set(result.get('body_refs',[]))|{r[3] for r in t.get('routes',[]) if r[3]})
        windows=[[x[0],x[1],x[4]] for x in requests]
        coverage={p:[pages[p]['state'],[[x['sha256'],x['earliest'],x['latest'],x['cursor']]
                  for x in pages[p]['pages']],pages[p].get('errors',[])] for p in players if p in pages}
        parser={k.removesuffix('.py'):versions[k] for k in versions if k.removesuffix('.py') in
                (('history','view','collect') if kind in ('history','management') else ('facts','collect','view'))}
        deps=dict(raw=hashes,parser=parser,identity=digest([[[x[1],x[5]] for x in requests],
            result.get('identity'),t.get('profile')]),windows=windows,coverage=coverage,
            routes=digest(sorted(r[0] for r in t.get('routes',[]))))
        old=(prior or {}).get(name,{}).get('dependencies')
        changed=sorted(k for k in deps if old and old.get(k)!=deps[k])
        # Legacy implementation checksums are not field versions.
        if not policy and old and all(len(str(v))==64 for v in old.get('parser',{}).values()):
            changed=[k for k in changed if k!='parser']
        state=t.get('state')
        if not t:
            action='NEW_TASK'
        elif changed and not processed and (hashes or coverage or t.get('profile')):
            action='OFFLINE_REPLAY'
        elif state in ('RETRY','DEFERRED'):
            action='RETRY_WINDOW' if holds else 'FETCH_PENDING'
        elif kind in ('history','management') and any(c[0]=='PARTIAL' and c[1] and c[1][-1][3]
                and not c[2] for c in coverage.values()):
            action='NEXT_PAGE'
        elif result.get('state')=='IDENTITY_REVIEW' or state in ('REDIRECT_REVIEW','CONFLICT'):
            action='MANUAL_PROOF'
        elif kind in ('history','management') and not coverage:
            action='COVERAGE_GAP'
        elif any(c[0] in ('PARTIAL','UNAVAILABLE') for c in coverage.values()):
            action='SOURCE_HOLD'
        elif state=='NO_SOURCE' and not hashes:
            action='DISCOVERY_REQUIRED'
        else:
            action='UNCHANGED_EXHAUSTED'
        counts[action]+=1
        actions[name]=dict(action=action,changed=changed,dependencies=deps)
    requests={i:dict(kind=kind,targets=targets) for i,(_,_,(kind,key),targets) in enumerate(queue)}
    pagination=history.demands(requests,pages,natives or {})
    for target in pagination:
        prev=pages.get(target['player'],{})
        host='pub.fotmob.com' if prev.get('pages') else 'www.fotmob.com'
        target['action']='SOURCE_HOLD' if host in (holds or {}) else 'NEXT_PAGE' if prev.get('pages') else 'PROFILE_HISTORY'
    executable=sum(counts[x] for x in ('NEW_TASK','OFFLINE_REPLAY','FETCH_PENDING','NEXT_PAGE'))
    executable+=sum(t['action']!='SOURCE_HOLD' for t in pagination)
    return dict(tasks=actions,pagination=pagination,counts=dict(counts),low_frequency=len(low),executable=executable,
                pause=not executable,authorized=False)


def dispatch(queue, prior, inventory, rules, offline):
    """Only a changed demand, new material or a permitted retry opens work."""
    live, retained, decisions = [], {}, {}
    for item in queue:
        _,_,(kind,key),requests=item
        name=kind+':'+str(key)
        old=prior.get('tasks',{}).get(name,{})
        stamp=digest([rules,kind,key,sorted([[x[0],x[1],*x[4:]] for x in requests],key=encoded),
                      inventory.get(name,[])])
        retry=not offline and old.get('state') in ('DEFERRED','RETRY')
        if old.get('processed')==stamp and not retry:
            decisions[name]='REUSE'
            retained[name]=dict(old,targets=requests)
        else:
            decisions[name]='RETRY' if retry else 'REASSESS' if old else 'NEW'
            live.append(item)
        inventory[name]=stamp
    return live,retained,decisions


def batch_plan(db,matrix,views,careers,records,reviews=None):
    from .collect import catalogue_tasks
    queue=schedule(views,careers,records,reviews)
    catalogue=catalogue_tasks(db,matrix,queue)
    for url,(_,items,mid) in sorted(catalogue[0].items()):
        if not mid.startswith('catalogue:'):continue
        targets=[]
        for item in items:
            day=item['fixture']['kickoff'][:10]
            targets.append([item['unit'],None,99,1,[[day,plus(day,1)]],item['source']['sha256']])
        queue.append([len(targets),len(targets),['lineup',mid],targets])
    return queue,catalogue
