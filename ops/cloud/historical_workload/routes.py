"""Per-question attempts. The manifest digest protects restore, never dispatch."""
from collections import defaultdict, Counter
from .identity import team
from .view import physical_keys, occurrence_context
from .adapters import revision
from . import facts
from squad_pipeline.international_store import digest
from ops.cloud.historical_squad_material import SKY


def native_url(native):
    return 'https://www.fotmob.com/match/'+str(native)


def enumerate_routes(db,inp,queue,careers,prior,removed):
    from .history import verified_games
    from .adjudicate import reconcile
    context,_=occurrence_context(db,inp['snapshots'])
    aliases=physical_keys(context)
    urls={**inp.get('bodies',{}),**inp.get('captures',{})}
    lookup=defaultdict(set);by_game=defaultdict(set);by_team=defaultdict(dict)
    labels={k:team(t) for k,t in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level='SENIOR'")}
    for (kind,mid),r in context.items():
        if kind=='N' and r['day']:
            lookup[(r['day'],*r['sides'])].add(aliases.get(mid,mid))
    for d in inp['directories']:
        for x in d.get('match_links',[]):
            sides=list(map(team,x['teams']))
            for side in sides:by_team[side][x['url']]=x['day']
            for mid in lookup[x['day'],*sides]:by_game[mid].add(x['url'])
    for m,provider,native,url in db.execute("""SELECT b.match_id,b.provider,b.provider_match_id,p.source_url
            FROM international_match_provider_ids b LEFT JOIN persistent_source_evidence p USING(evidence_id)"""):
        key=aliases.get(m,m)
        if provider=='FotMob' and str(native).isdigit():by_game[key].add(native_url(native))
        elif url and SKY.fullmatch(url):by_game[key].add(url)
    for m,url in db.execute("select match_id,url from international_acquisition_queue where provider='Sky'"):
        if m and url and SKY.fullmatch(url):by_game[aliases.get(m,m)].add(url)
    for x in inp.get('anchors',[]):
        if x.get('match') and x.get('url') and x['url'] in urls:
            by_game[aliases.get(x['match'],x['match'])].add(x['url'])
    ids=defaultdict(set);proofs=defaultdict(list)
    for p,n in db.execute("select player_id,provider_player_id from verified_identity_links where provider='FotMob'"):
        ids[str(p)].add(str(n))
    for x in inp.get('anchors',[])+inp.get('verified_ids',[]):
        if x.get('player') and x.get('sha256') not in removed:proofs[str(x['player'])].append(digest(x))
    for obj in inp['snapshots'].values():
        for r in obj.get('profiles',[]):
            if r.get('provider')=='FotMob':ids[str(r['player_id'])].add(str(r['provider_player_id']))
    from . import history,identity
    version=dict(sheet=revision(facts.appearances),sky=[revision(facts.sky_rows),revision(facts.sky_occurrence),revision(facts.unpack_sky)],panel=revision(facts.personal_sheet),
        identity=revision(identity.candidates),clock=revision(reconcile),history=revision(verified_games),profile=revision(history.walk))
    reports=report_leads(inp,urls,labels,queue,context) if inp.get('offline') and '_fields' in inp else {}
    by_owner=defaultdict(list)
    for token,r in reports.items():
        for n in r['live']:by_owner[n].append([r['url'],token,r['day']])
    by_task={};edges={}; reverse=defaultdict(set)
    def material(url):
        token=urls.get(url) or inp.get('index',{}).get('urls',{}).get(url)
        return [token,'WITHDRAWN' if token and token in removed else 'AVAILABLE' if url in urls else
                'CORRUPT' if token in inp.get('corrupt',[]) else 'INDEX_ONLY' if token else 'UNAVAILABLE']
    person={p:digest([sorted(ids[p]),sorted(proofs[p]),careers.get(p),inp.get('external',{}).get(p)]) for p in set(ids)|set(proofs)|set(careers)}
    for _,_,(kind,k),targets in queue:
        name=kind+':'+str(k)
        game=aliases.get(k,k); side=team(k[7:]) if kind=='calendar' and k.startswith('career:') else labels.get(k)
        options=defaultdict(set)
        for u,p,_,_,days,stamp,*claim in targets:
            q=digest([kind,k,u,p,days,claim,sorted(ids[p]),sorted(proofs[p]),
                      [(r['team_id'],r['source'],r['lo'],r['hi']) for r in careers.get(p,[])
                       if any(r['lo']<b and r['hi']>=a for a,b in days)]])
            if kind in ('minutes','lineup'):
                for url in by_game.get(game,()):options[url].add(q)
                if k.startswith(('fotmob:','catalogue:')):options[native_url(k.split(':')[1])].add(q)
            if kind=='calendar' and side:
                for url,day in by_team[side].items():
                    if any(a<=day<b for a,b in days):
                        options[url].add(digest([p,u,day,sorted(ids[p]),sorted(proofs[p])]))
            if p:
                for n in ids.get(p,()):
                    url='https://www.fotmob.com/players/'+n
                    if kind in ('management','history') or url in urls:options[url].add(q)
            if kind in ('management','history') and p:
                for g in careers.get(p,[]):
                    for z in g.get('games',[]):
                        from .identity import madrid
                        try:day=madrid(z['kickoff'])
                        except (ValueError,KeyError,TypeError):continue
                        if any(a<=day<b for a,b in days) and native_url(z.get('provider_match_id')) in urls:
                            options[native_url(z['provider_match_id'])].add(q)
            if p and careers.get(p):options['career/'+p].add(q)
        for url,rows in inp.get('calendar_index',{}).get('leads',{}).items() if k.startswith('catalogue:') else ():
            if str(rows[0]['fixture']['provider_match_id'])==k.split(':')[1]:
                options[url].add(digest(rows))
        for url,t,day in by_owner[name]:
            for u,p,_,_,days,*_ in targets:
                if any(a<=day<b for a,b in days):options[url].add(digest([u,p,day,t,sorted(proofs[p])]))
        edge={}
        for url,questions in options.items():
            token,state=material(url) if not url.startswith('career/') else (person.get(url[7:]),'INDEX')
            adapter=('profile' if '/players/' in url else 'history' if url.startswith('career/') else
                     'sky' if SKY.fullmatch(url) else 'panel' if 'fotmob.com/' in url else 'sheet')
            page=inp.get('inventory',{}).get('profiles',{}).get(url)
            chain=[(x['cursor'],urls[x['cursor']]) for x in prior.get('pages',{}).get(k,{}).get('pages',[]) if x.get('cursor') in urls] if page else []
            variants=inp.get('inventory',{}).get('alternates',{}).get(url,[])
            stamp=digest([sorted(questions),token,state,page,chain,[(t,t in removed) for t in variants],version[adapter],version['identity'],version['clock'],inp.get('permit')])
            edge[url]=[stamp,state,token]
            if token:reverse[token].add(name)
            for t in variants:reverse[t].add(name)
        by_task[name]=digest([edge,[(x[1],person.get(x[1])) for x in targets],kind in ('history','management') and version['profile']])
        edges[name]=edge
    return dict(reports=reports,by_task=by_task,edges=edges,reverse={k:sorted(v) for k,v in reverse.items()})


def describe(history,queue,steps):
    tasks=history['tasks'];counts=Counter(steps.values())
    result={}
    for _,_,(kind,k),targets in queue:
        name=kind+':'+str(k)
        t=tasks.get(name,{})
        state=t.get('state','NEW')
        reason=('RETRY_WINDOW' if state in ('RETRY','DEFERRED') else 'MANUAL_PROOF' if state in ('CONFLICT','REDIRECT_REVIEW')
                else 'COVERAGE_GAP' if kind in ('management','history') else
                'DISCOVERY_REQUIRED' if state in ('NO_SOURCE','NO_BODY') else 'ATTEMPTED')
        result[name]=dict(action=steps[name],state=state,reason=reason)
    pending=sum(v for k,v in counts.items() if k!='REUSE')
    return dict(tasks=result,counts=dict(counts),reasons=dict(Counter(r['reason']for r in result.values())),
                low_frequency=len(history.get('low_frequency',[])),executable=pending,pause=not pending,authorized=False)


def report_leads(inp,urls,labels,queue,context):
    """Reverse-join unbound Sky locators. A slug authorizes inspection only."""
    calendars=defaultdict(list)
    games=defaultdict(set)
    for _,_,(kind,k),targets in queue:
        name=kind+':'+str(k)
        if kind=='calendar':
            side=team(k[7:]) if k.startswith('career:') else labels.get(k)
            if side:calendars[side].extend((a,b,name) for x in targets for a,b in x[4])
        if kind in ('lineup','minutes') and ('N',k) in context:
            games[tuple(context['N',k]['sides'])].add(name)
    from .facts import unpack_sky
    from .identity import madrid
    fields=inp['_fields'];leads={}
    for url in sorted(urls):
        if not SKY.fullmatch(url):continue
        pair=tuple(map(team,url.split('/')[4].split('-vs-')))
        owners=set(games[pair])
        for side in pair:owners.update(x[2] for x in calendars[side])
        if not owners:continue
        for token in dict.fromkeys([urls[url],*inp.get('inventory',{}).get('alternates',{}).get(url,[])]):
            if token not in fields.paths:continue
            row=leads[token]=dict(url=url,questions=sorted(owners),live=[])
            try:
                data=fields.read('Sky:sheet',token,unpack_sky)
                day=madrid(data['start'])
                actual=tuple(map(team,data['teams']))
                row.update(day=day,teams=list(actual),players=len(data['people']))
                for side in actual:
                    row['live'].extend(n for a,b,n in calendars[side] if a<=day<b)
                for n in games[actual]:
                    if context['N',n.split(':',1)[1]]['day']==day:row['live'].append(n)
                row['live']=sorted(set(row['live']))
                row['state']='CANDIDATE' if row['live'] else 'OUTSIDE_OPEN_DATES'
            except (KeyError,ValueError,IndexError,TypeError,AttributeError) as exc:
                row.update(state='REJECTED',reason=str(exc)[:90])
    return leads
