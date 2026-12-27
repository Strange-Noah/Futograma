"""Player intervals and physical games are the units of work."""
from collections import defaultdict
from squad_pipeline.international_store import digest,encoded
from .view import plus


def schedule(views, careers=None, records=(),reviews=None,*,extra=None,trim=None,aliases=None):
    tasks = defaultdict(list)
    for key,rows in (extra or {}).items():tasks[key].extend(rows)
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
            # A collision may remove both rows from the final projection.
            # Preserve the original date even though neither row is included.
            for review in x.get('overlaps',()):
                if review['reason']=='MINUTES_CONFLICT' and not review.get('retained'):
                    day,domain,mid,*_=review['other']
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
            if trim is None and check.get('route')=='LOW_FREQUENCY':
                if reviews is not None:
                    reviews.append(dict(player=r['player_id'],day=r['day'],match=r['match_id'],
                        evidence=r['evidence'],check=check,follow=r['follow']))
                continue
            tasks[tuple(r['follow'])].append(['unmapped',r['player_id'],99,0,
                [[r['day'],plus(r['day'],1)]],r['evidence']])
    from .collect import personal_targets
    for native,reqs in personal_targets(views,careers or {}).items():
        tasks['lineup',native].extend(reqs)
    if trim:trim(tasks)
    grouped=defaultdict(dict)
    for (kind,key),items in tasks.items():
        if kind in ('minutes','lineup'):key=(aliases or {}).get(key,key)
        for unit,p,rank,score,dates,dep,*claim in items:
            ident=(unit,p,digest(claim),dep if unit=='unmapped' else '')
            rec=grouped[kind,key].setdefault(ident,[unit,p,rank,score,[],set(),*claim])
            rec[4].extend(dates)
            if dep:rec[5].add(dep)
    from .demand import windows
    tasks={k:[[u,p,r,w,windows(days),digest(sorted(proof)),*claim] for u,p,r,w,days,proof,*claim in group.values()] for k,group in grouped.items()}
    main, explore = [], []
    for key,req in tasks.items():
        # Multiple personal-history panels can cite a player in the same game.
        # Keep every distinct locator while ranking a unit/player only once.
        if key[0]=='lineup' and str(key[1]).startswith('fotmob:'):
            targets = {(x[0],x[1]):x[3] for x in req}
            item = [sum(targets.values()),len(targets),list(key),sorted(req,key=encoded)]
        else:
            item = [sum(x[3] for x in req),len(req),list(key),sorted(req,key=encoded)]
        (main if any(x[2]<11 for x in req) else explore).append(item)
    main.sort(reverse=True)
    explore.sort(reverse=True)
    for i,item in enumerate(explore):
        main.insert(min(i*5+4,len(main)),item)
    return main


def dispatch(queue, prior, inventory, rules, offline):
    """Only a changed demand, new material or a permitted retry opens work."""
    live, retained, decisions = [], {}, {}
    for item in queue:
        _,_,(kind,key),requests=item
        name=kind+':'+str(key)
        old=prior.get('tasks',{}).get(name,{})
        # Scope the decision to evidence reachable from this question.
        scope=rules.get('by_task',{}).get(name) if 'by_task' in rules else rules
        stamp=digest([scope,kind,key,sorted([[x[0],x[1],*x[4:]] for x in requests],key=encoded),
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


def batch_plan(db,matrix,views,careers,records,reviews=None,*,inputs=None,scope=None):
    from .collect import catalogue_tasks
    from .demand import discover,dated_targets
    from .view import physical_keys,occurrence_context
    args={}
    if inputs is not None:
        extra,units=discover(db,inputs,views,careers)
        if scope is not None:scope.update(units)
        args=dict(extra=extra,aliases=physical_keys(occurrence_context(db,inputs['snapshots'])[0]),
                  trim=dated_targets(views,inputs.get('external',{}),inputs.get('spells',[]),records,reviews))
    queue=schedule(views,careers,records,reviews,**args)
    catalogue=catalogue_tasks(db,matrix,queue,inputs) if inputs else catalogue_tasks(db,matrix,queue)
    for url,(_,items,mid) in sorted(catalogue[0].items()):
        from .identity import madrid
        targets=[]
        for item in items:
            day=madrid(item['fixture']['kickoff'])
            targets.append([item['unit'],None,99,1,[[day,plus(day,1)]],digest([item['source'],item.get('gaps')])])
        existing=next((row for row in queue if list(row[2])==['lineup',mid]),None)
        if existing:existing[3].extend(targets)
        else:queue.append([len(targets),len(targets),['lineup',mid],targets])
    return queue,catalogue


def price_targets(item,factor,group,outcomes):
    """Score independent gaps, sharing the speculative value of one page."""
    targets=item['targets']
    broad={k for k in targets if k.startswith('scope:')} if group in ('opponent','directory','national-team') else set()
    unseen={k for k,t in targets.items() if t.get('unseen')}
    # A team page already priced against exact games gets no season bonus.
    if broad and len(broad)<len(targets):
        for k in broad:del targets[k]
    for k,z in targets.items():
        if k in broad:z['probability']/=len(broad)
        if k in unseen:z['probability']/=len(unseen)
        # Prefer an actual first addition over a recovery of comparable cost.
        if z.get('verification'):z['probability']*=.25
        z['probability']=min(1,z['probability']*factor)
        prior=outcomes.get(digest([group,k,item['dependency']]),{})
        # A targeted season calendar can also uncover other missing games.
        weak=k in unseen and group!='directory'
        if weak or (prior.get('dry',0)>=2 and item['state']=='OPEN'):z['probability']*=.05
        if item['state']=='RETRY':z['probability']*=.7


def material_plan(db,inputs,views,queue,catalogue,edges,careers,ledger,priority,now):
    from . import online,routes
    pool,holds,coverage=routes.opportunities(db,inputs,views,queue,catalogue,edges,careers,ledger,priority)
    items=[]
    focus=set(coverage['unresolved'])
    focus.update(r['key'] for group in coverage['spans'] for r in group if r.get('reason'))
    for gap in coverage.get('peer_calendar',()):
        if any(t['need'] not in (None,'unseen') for t in gap['targets']):
            focus.add('calendar:'+gap['match'])
    cooldown=online.exploration_cooldown(ledger)
    learned=online.calendar_yields(ledger)
    for key,m in sorted(pool.items()):
        m['questions']=sorted(m['questions'])
        m['dependencies']=sorted(m['dependencies'])
        m.update(dependency=digest(m['dependencies']),number=len(ledger.get('history',{}).get(key,[]))+1)
        state=m['state']=online.eligibility(m,ledger,now)
        group=online.channel(m)
        if m.get('explore'):
            m['target_versions']={k:digest(sorted(ds)) for k,ds in m.pop('target_proofs',{}).items()}
            if state=='OPEN':
                # The same question may still have a distinct, unvisited source.
                # Postpone it behind fresh questions without losing the URL.
                m['deferred']=sorted(k for k,stamp in m['target_versions'].items()
                                     if (m['route'],k,stamp) in cooldown or k in m.get('older',()))
        else:m.pop('target_proofs',None)
        stats=learned.get(group,ledger.get('yields',{}).get(group,{}))
        seconds=stats.get('seconds',0)/max(1,stats.get('calls',0))
        steps=2 if m['route'] in ('team','profile','club','competition','report') else 1
        m['cost']=[steps,round(steps*(max(2,seconds)+2),2)]
        probe=m.get('explore',False)
        factor=1.0 if probe else online.discovered_yield(stats)
        m['basis']=dict(downstream=stats.get('downstream',0),factor=round(factor,4),route=group,calls=stats.get('calls',0),seconds_per_call=round(seconds,2),
                        minutes=stats.get('minutes',0),policy='coverage rotation' if probe else 'conditional direct or downstream minutes')
        if state not in online.DISPATCHABLE:holds[state]=holds.get(state,0)+1
        if probe:
            m['focus']=sorted(focus.intersection(m['targets']))
        else:
            if m['route']=='report':
                m['focus']=sorted(focus.intersection(m['targets']))
            price_targets(m,factor,group,ledger.get('outcomes',{}))
        if m.get('older'):
            m['older']=sorted(set(m['older']).intersection(m['targets']))
        items.append(m)
    # Record why a concrete gap did not lead to transport. An open edge
    # and an executable request are different things.
    candidates=defaultdict(list)
    for m in items:
        for k in m['targets']:candidates[k].append(m)
    def disposition(k):
        options=candidates[k]
        if not options:return 'NEED_NEW_EVIDENCE'
        if online.choose(options,1):return 'ELIGIBLE'
        if any(m['state'] in online.DISPATCHABLE for m in options):
            return 'NO_FEASIBLE_BUDGET'
        return 'HELD'
    coverage['resolution']={k:disposition(k) for k in coverage.pop('unresolved',())}
    for gap in coverage.get('peer_calendar',()):
        gap['transport']=disposition('calendar:'+gap['match'])
    from .coverage import minute_disposition
    for case in coverage.get('minute_reviews',()):
        case['disposition']=minute_disposition(case,coverage['resolution'].get(case['key']))
    for group in coverage.get('spans',()):
        for row in group:
            if row.get('reason'):row['transport']=disposition(row['key'])
    return dict(items=items,holds=holds,coverage=coverage,queue=digest(queue),ledger=digest(ledger),
                sources=digest([inputs.get('captures',{}),inputs.get('bodies',{}),inputs.get('withdrawn',[])]))
