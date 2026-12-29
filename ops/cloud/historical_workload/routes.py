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
    from .adjudicate import reconcile,event_clock,goal_clock
    from .physical import friendly_orientation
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
            from .view import plus
            candidates={mid for offset in (-1,0,1) for mid in lookup[plus(x['day'],offset),*sides]
                        if not x.get('score') or context['N',mid]['score']==str(x['score']).replace(' ','').replace(':','-')}
            if len(candidates)==1:by_game[next(iter(candidates))].add(x['url'])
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
    version=dict(sheet=[revision(fn) for fn in (facts.appearances,facts.eleven,facts.sheet_side,facts.exits)],sky=[revision(facts.sky_rows),revision(facts.sky_occurrence),revision(facts.unpack_sky)],panel=[revision(fn) for fn in (
            facts.personal_sheet,facts.personal_fixture,friendly_orientation,facts.match_context,facts.reported_role,identity.national_label)],
        identity=revision(identity.candidates),clock=[revision(fn) for fn in (reconcile,event_clock,goal_clock)],history=revision(verified_games),profile=revision(history.walk))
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
    from .demand import club_routes
    clubs=defaultdict(list)
    if inp.get('calendar_index'):
        for url,(_,entries,mid) in club_routes(db,inp,set())[0].items():
            clubs[mid].append((url,digest(entries)))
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
        for url,proof in clubs[k]:options[url].add(proof)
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
            if adapter=='sheet' and token in inp.get('_binding_reviews',()):
                stamp=digest([stamp,revision(facts.occurrence_label),revision(facts.label_pair),
                              revision(facts.nt.check_fixture_columns)])
            if adapter=='sheet' and token in inp.get('_venue_reviews',{}):
                stamp=digest([stamp,'venue',inp['_venue_reviews'][token]])
            if token in inp.get('_clock_reviews',()):
                stamp=digest([stamp,revision(facts.clock_role),revision(facts.promote)])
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


def claim_matches(context,aliases,fixtures,claim):
    # A frozen snapshot and a live SQL row can identify the same match.
    # Only the established all-pairs physical groups may collapse two hits.
    from ..historical_discovery import clock_relation
    matches=set()
    for _,mid,_ in fixtures:
        fixture=context['N',mid]
        if any(clock_relation(info,claim)=='COMPATIBLE' for info in (fixture,fixture.get('alternate'))):
            root=fixture.get('representative',mid)
            matches.add(aliases.get(mid,aliases.get(root,root)))
    return matches


def possible_duplicate(claim, by_day, aliases, included):
    # A planning hint only. Keep time disagreement for formal adjudication.
    pair=tuple(map(team,claim.get('teams',())))
    score=str(claim.get('score') or '').replace(' ','').replace(':','-')
    if len(pair)!=2 or not score:return False
    matches={aliases.get(mid,mid) for day,mid,s in by_day.get(pair,())
             if day==claim.get('day') and s==score}
    return len(matches)==1 and any(t=='N' and n is not None and aliases.get(m,m) in matches
                                   for _,t,m,n,_ in included)


def report_evidence(db,context,aliases,labels,ledger,packets,removed):
    """Ordering only. Neither a teammate nor an earlier season proves participation."""
    from .identity import competition
    players=defaultdict(set)
    seasons=set()
    prior_sides=defaultdict(set)
    attempted=defaultdict(set)
    for mid,side,p in db.execute("SELECT match_id,represented_team_key,player_id "
                                 "FROM international_appearances WHERE minutes>0"):
        if side not in labels:continue
        side=team(labels[side])
        players[aliases.get(mid,mid),side].add(str(p))
        game=context.get(('N',mid),{})
        d=game.get('day')
        if d:prior_sides[str(p),season(d)].add(side)
        if d and game.get('competition'):
            seasons.add((str(p),side,season(d),competition(game['competition'],d)))
    for item in ledger.get('attempts',{}).values():
        t=item.get('sha256')
        if item.get('route')!='report' or item.get('status')!='CAPTURED' or t in removed:continue
        for row in packets.get(t,{}).get('output',{}).get('panels',()):
            if row.get('status')!='PARSED' or not row.get('match'):continue
            for k in item.get('marginal',()):
                p=item.get('people',{}).get(k)
                if p:attempted[str(p)].add(row['match'])

    def assess(p,view,rep,day,claim,need,personal):
        game=context.get(('N',rep),{})
        pair=game.get('sides') or list(map(team,claim.get('teams',())))
        linked={team(labels[s]) for s,a,b,*_ in view.get('links',())
                if s in labels and a and a<=day and (not b or day<b)}
        sides=linked.intersection(pair)
        # Membership can be point-dated on previous matches only. A known
        # side in this season can guide dispatch, never a player binding.
        if not linked:
            sides=prior_sides[p,season(day)].intersection(pair)
        career=personal and str(claim.get('pid'))==p and claim.get('sha256') not in removed
        proof=dict(direct=need in ('minutes','identity') or career)
        if len(sides)!=1:return proof
        side,=sides
        leagues={competition(c,day) for c in [game.get('competition'),claim.get('competition')] if c}
        proof.update(side=side,teammate=bool(players.get((rep,side),set())-{p}),
                     same_competition=any((p,side,season(day),cup) in seasons for cup in leagues))
        # Only a previously requested and parsed sheet for this player and
        # side counts. Re-evaluate the current verdict on every new plan.
        misses=set()
        for mid in attempted.get(p,()):
            old=context.get(('N',mid),{})
            if (view.get('stages',{}).get(mid) in ('NOT_PLAYED','NOT_SEEN','LISTED') and
                    side in old.get('sides',()) and old.get('day') and season(old['day'])==season(day)):
                misses.add(aliases.get(mid,mid))
        proof['prior_misses']=len(misses-{rep})
        return proof
    return assess


def season(day):
    return int(day[:4])+int(day[5:]>'06-30')


def opportunities(db,inp,views,queue,catalogue,edges,careers,ledger,priority):
    """Bind each unresolved fact to physical targets before considering transport."""
    from . import demand,online
    from .view import club_keys
    from .collect import directory_label
    from ..historical_national import routes as season_urls
    from squad_pipeline.canonical_fixture import instant
    from urllib.parse import urlsplit
    context,squads=occurrence_context(db,inp['snapshots'])
    physical={'C':club_keys(context,squads),'N':physical_keys(context)}
    paid=set(ledger.get('paid_before',[]))|set(ledger.get('credited',{}))
    unresolved=set();mirrors=set()
    active={str(r['club_id'])+':'+r['unit'] for r in inp['matrix']['units'] if not r['data_accepted']}
    keys={};mapped=defaultdict(set)
    for u,g in views.items():
        for p,x in g.items():
            for day,t,m,n,role in x['included']+x['unattributed']:
                key=online.person_key(context,p,t,physical[t].get(m,m))
                keys[p,t,m]=key
                if n is not None:mapped[key].add(n)
                elif u in active and x.get('stages',{}).get(m)=='MINUTES':unresolved.add(key)
            for review in x.get('overlaps',()):
                if review['reason']=='REVERSED_ORDER':
                    _,t,m,*_=review['other']
                    mirrors.add(online.person_key(context,p,t,physical[t].get(m,m)))
                if u in active and review['reason']=='MINUTES_CONFLICT' and not review.get('retained'):
                    _,t,m,*_=review['other']
                    unresolved.add(online.person_key(context,p,t,physical[t].get(m,m)))
    # A prior payment forbids a second credit, not a targeted verification.
    unresolved.difference_update(mapped)
    verify=paid & unresolved
    known=(paid-verify)|mirrors
    ids=defaultdict(set)
    for p,n in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        ids[str(p)].add(str(n))
    for obj in inp.get('snapshots',{}).values():
        for r in obj.get('profiles',[]):
            if r.get('provider')=='FotMob':ids[str(r['player_id'])].add(str(r['provider_player_id']))
    labels={k:t for k,t in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level='SENIOR'")}
    inventory={**inp['bodies'],**inp['captures']}
    held=Counter()
    existing={online.key(u) for u in inventory}
    originals=existing | {online.key(z['url']) for z in inp['directories'] if z.get('sha256')}
    originals.update(online.key(u) for u in inp.get('index',{}).get('urls',{}))
    existing.update(online.key(z['url']) for z in inp['directories'] if z.get('match_links') or z.get('sha256'))
    existing.update(online.key(z['url'])for z in inp['calendar_index']['decisions'].values())
    materials={};reverse=defaultdict(set)
    indexed={(team(x['team']),x['url'].rstrip('/').split('/')[-1]) for x in inp['directories']
             if x.get('team') and '/tab/matches/' in x['url'] and (x.get('match_links') or x.get('sha256'))}
    def add(url,route,question,k,estimate,chance,primary,dependency,**detail):
        key=online.key(url)
        if not key or k in known:return
        reverse[question].add(key)
        # A new question alone never authorizes a re-fetch.
        version=inp.get('source_versions',{}).get(key,key)
        prior=ledger.get('history',{}).get(key,[])
        # Only a witnessed omission outside a retained extraction window
        # may request the absent original. Never fabricate a version change.
        fragment=detail.pop('fragment',False) and route=='directory' and key not in originals
        if route=='directory' and not fragment and (team(detail['subject']),str(detail['year'])) in indexed and version==key:
            held['stock']+=1
            return
        if key in existing and not fragment and (not prior or version==key or prior[-1]['version']==version):
            held['stock']+=1
            return
        if route=='sky' and version==key and any(x.get('code')==404 and x['url']==url for x in ledger.get('history',{}).get(key,[])):return
        if route=='profile':detail['native']=url.split('/')[-1]
        historical=detail.pop('historical',False)
        explore=detail.pop('explore',False)
        person=detail.pop('beneficiary',None)
        item=materials.setdefault(key,dict(key=key,url=url,route=route,version=version,
                         questions=set(),targets={},dependencies=set(),**detail))
        if historical and k not in item.setdefault('older',[]):
            item['older'].append(k)
        item['explore']=item.get('explore',True) and explore
        if detail.get('directory'):item['directory']=detail['directory']
        if person:item.setdefault('people',{})[k]=person
        item['questions'].add(question)
        item['dependencies'].add(digest(dependency))
        if explore:item.setdefault('target_proofs',{}).setdefault(k,set()).add(digest(dependency))
        value=dict(minutes=estimate,probability=chance,primary=bool(primary))
        if k in verify:
            value['verification']=True
        old=item['targets'].get(k)
        if not old or estimate*chance>old['minutes']*old['probability']:item['targets'][k]=value
    spans,low=demand.management_targets(views,inp.get('external',{}),inp.get('spells',[]),known,keys)
    for group in spans:
        for r in group:
            u,p=r['unit'],r['player']
            if u not in active or len(mapped[r['key']])>1:continue
            name='management:'+p+':'+u+':'+','.join(r['interval'])
            # Retain the specific assignment gap even if no profile is reachable.
            r['required']='DATED_REGISTRATION_OR_LOAN'
            if len(ids[p])!=1:
                r['reason']='IDENTITY_REQUIRED'
                link=inp.get('_club_identity',{}).get((p,r['match'])) if not ids[p] and r['domain']=='C' else None
                if link:
                    if not link.get('token'):
                        add(link['url'],'club',name,r['key'],r['minutes'],.12,
                            p in priority[u],[r['dependency'],link],beneficiary=p,explore=True)
                    elif link.get('native'):
                        add(online.FM+'players/'+link['native'],'profile',name,r['key'],r['minutes'],.32,
                            p in priority[u],[r['dependency'],link],player=p)
                continue
            if online.FM+'players/'+next(iter(ids[p])) in inventory:
                r['reason']='DATED_CLUB_EVIDENCE_REQUIRED'
            add(online.FM+'players/'+next(iter(ids[p])),'profile',name,r['key'],r['minutes'],.48,
                p in priority[u],r['dependency'],player=p)
    by_day=defaultdict(list);by_native={}
    for (kind,m),r in context.items():
        if kind=='N' and r['day']:by_day[tuple(r['sides'])].append((r['day'],m,r['score']))
    for m,n in db.execute("SELECT match_id,provider_match_id FROM international_match_provider_ids WHERE provider='FotMob'"):
        by_native[str(n)]=m
    for url,(_,rows,mid) in catalogue[0].items():
        for r in rows:
            u=r['unit'];cid=u.split(':')[0]
            if u not in active:continue
            for field,p in r['gaps']:
                if field=='unlisted' and p is not None:continue
                target=keys.get((str(p),'C',mid)) or digest(['club',cid,mid,p or 'side'])
                amount=800 if field in ('sheet','starters') else 100 if field=='bench' else 55
                add(url,'club','lineup:'+mid+':'+cid+':'+field,target,amount,.8 if amount==800 else .35,
                    str(p) in priority[u],r['source'],subject=cid)
    from .completion import reconcile_official, assignment_evidence
    assignment_evidence(db,spans)
    covered_official, official = reconcile_official(db,inp['calendar_index'].get('official_gaps',[]),views)
    for gap in official:
        u=gap['unit'];cid=u.split(':')[0]
        if u in active:
            add(online.FM+'teams/'+cid+'/fixtures','team','calendar:'+u+':official',
                'scope:'+u+':team',300,.15,False,gap,subject=cid)
    from ..historical_calendar_review import inspect_calendar
    independent=inspect_calendar(db,inp)
    for gap in independent['issues']:
        u=gap['unit']
        if u in active and gap['reason'] in ('MISSING_FIXTURE','CHECK_NEXT_ROUND','NO_INDEPENDENT_DIRECTORY'):
            cid=u.split(':')[0]
            add(online.FM+'teams/'+cid+'/fixtures','team','calendar:'+u+':independent',
                'scope:'+u+':team',300,.15,False,gap,subject=cid)
    for u,url,cid,edition in demand.directories(db,inp):
        kind=online.resource(url)
        if not kind:continue
        scope=inp['calendar_index']
        # Once a competition directory has concrete leads use those, not its upper bound.
        if kind=='competition' and any(z['competition']==cid and z['season']==edition and z.get('in_edition')
                for z in scope['decisions'].values()):continue
        add(url,kind,'calendar:'+u+':'+cid,'scope:'+u+':'+(cid if kind=='competition' else 'team'),
            300,.1 if kind=='competition' else .05,False,[cid,edition,u],subject=cid)
    from .engine import resume
    from .physical import nearby
    from .coverage import side_index, needs_sheet, likely_coverage, management_summary, reverse_hint
    from .discovery import dated_id,senior_ids,team_horizon,peer_offers
    bindings=senior_ids(db)
    packets=resume(db,'sheet-records') if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='historical_workload_state'").fetchone() else {}
    sheets=side_index(packets,physical['N'],set(inp.get('withdrawn',())))
    assess=report_evidence(db,context,physical['N'],labels,ledger,packets,set(inp.get('withdrawn',())))
    team_keys={m:(a,b) for m,a,b in db.execute(
        'SELECT match_id,home_team_key,away_team_key FROM international_matches')
        if a in labels and b in labels}
    # The representative may be a frozen key with no live SQL row.
    # Project only unambiguous ordered team bindings onto that key.
    bindings_by_game=defaultdict(set)
    for mid,pair in team_keys.items():bindings_by_game[physical['N'].get(mid,mid)].add(pair)
    for mid,pairs in bindings_by_game.items():
        if len(pairs)==1:team_keys.setdefault(mid,next(iter(pairs)))
    senior={m:(labels[a],labels[b]) for m,(a,b) in team_keys.items()}
    by_anchor=defaultdict(list)
    for m,names in senior.items():
        fixture=context.get(('N',m),{})
        if not fixture.get('score'):continue
        pair=tuple(map(team,names))
        for i,side in enumerate(pair):
            by_anchor[i,side,fixture['score']].append((fixture.get('day'),m,pair[1-i]))
    from .coverage import player_links
    caps=player_links(sheets,inp.get('_fields'))
    disclosed=defaultdict(list)
    for directory in inp['directories']:
        for link in directory.get('match_links',[]):
            disclosed[tuple(map(team,link['teams']))].append((link,directory['url']))
    calendar=defaultdict(list)
    unlikely=set();supported_targets=set();covered=set();closed=set()
    from .discovery import calendar_ranges,window_status
    national=inp['calendar_index'].get('national',{})
    first_day=team_horizon(national)
    ranges=calendar_ranges(national)
    windows=defaultdict(dict)
    personal_routes=defaultdict(list)
    for (person,side),candidate in caps.items():
        if side in labels:personal_routes[person,team(labels[side])].append(candidate)
    fotmob_games={physical['N'].get(m,m) for m in by_native.values()}
    for _,_,(kind,m),req in queue:
        name=kind+':'+m
        for u,p,rank,_,periods,dep,*claim in req:
            if not p or u not in active or p not in views[u]:continue
            x=views[u][p];primary=p in priority[u]
            def managed(day):
                return any(a<=day<b for a,b in periods) and any(
                    a<=day<b and c=='FIRST_TEAM' for a,b,c,*_ in x['periods'])
            if kind=='calendar':
                label=labels.get(m) or (m[7:] if m.startswith('career:') else '')
                if not label:continue
                from squad_pipeline.international_discovery import level
                if level(label)!='SENIOR':continue
                label=directory_label(label)
                calendar[team(label)].append((u,p,periods,primary,name,dep))
                year=int(u.split(':')[1][:4])+1
                if not any(a<hi and lo<b and c=='FIRST_TEAM' for lo,hi,c,*_ in x['periods'] for a,b in periods):continue
                # A dated report can disclose a player directory across seasons.
                # The directory provides links only, never minutes or non-participation.
                personal_links=personal_routes[p,team(label)]
                if len(personal_links)==1:
                    url,token,subject=personal_links[0]
                    add(url,'caps',name+':'+p,'scope:'+team(label)+':'+str(year)+':'+p,
                        0,0,primary,[u,p,periods,label,token],parent=token,player=p,
                        subject=subject,explore=True)
                for url in season_urls(label,year):
                    add(url,'directory',name,'scope:'+team(label)+':'+str(year)+':'+p,125,.12,primary,
                        [u,p,periods,label],subject=label,year=year)
            if kind in ('history','management') and len(ids[p])==1:
                if kind=='history' and any(c=='FIRST_TEAM' for a,b,c,*_ in x['periods']):
                    add(online.FM+'players/'+next(iter(ids[p])),'profile',name,'history:'+p,100,.15,primary,[p,periods],player=p)
            if kind not in ('lineup','minutes'):continue
            if ('C',m) in context or m.startswith('catalogue:'):continue
            match=by_native.get(m[7:],m) if m.startswith('fotmob:') else m
            if claim and ('N',match) not in context:
                c=claim[0];sides=tuple(map(team,c['teams']))
                exact=claim_matches(context,physical['N'],by_day[sides],c)
                if len(exact)>1:continue
                if exact:match=next(iter(exact))
            day=context.get(('N',match),{}).get('day') or periods[0][0]
            if not managed(day):continue
            k=online.person_key(context,p,'N',physical['N'].get(match,match))
            if k in known or mapped[k]:continue
            rep=physical['N'].get(match,match)
            need=needs_sheet(sheets,rep,team_keys.get(rep,()),p,x,day,kind,physical['N'])
            if not need:continue
            personal=bool(claim and claim[0].get('kind')!='calendar')
            if personal or need in ('minutes','identity','participation'):supported_targets.add(k)
            if need=='unseen':unlikely.add(k)
            if rep in senior:
                fixture=context['N',rep]
                pair=tuple(map(team,senior[rep]))
                links=[(link,src) for link,src in disclosed[pair]
                       if nearby(fixture,link) and
                       str(link.get('score','')).replace(' ','').replace(':','-')==fixture['score']]
                # A personal directory can reveal a report, not new evidence
                # for a report already disclosed by another directory.
                if not links:
                    for side in team_keys[rep]:
                        candidate=caps.get((p,side))
                        if not candidate:continue
                        url,token,label=candidate
                        add(url,'caps',name+':'+p,k,50,.08,primary,[dep,p,side,token],
                            parent=token,player=p,subject=label,explore=True)
                if not claim and rep not in fotmob_games and need in ('minutes','participation'):
                    # A different provider may disclose a timeline unavailable
                    # from the known sheet. Both sides compete for ONE target.
                    for label in pair:
                        native=dated_id(bindings,label,day)
                        if not native:continue
                        url=online.FM+'teams/'+native+'/fixtures'
                        if url in inventory:
                            windows[k][online.key(url)]=dict(day=day,bounds=ranges.get(url),
                                status=window_status(ranges.get(url),day))
                        # Undated rolling pages remain possible, but after dated alternatives.
                        add(url,'team',name+':'+p,k,0,0,primary,
                            [dep,rep,pair,day,need,native,first_day],
                            subject=native,explore=True,beneficiary=p,
                            historical=bool(first_day and day<first_day))
                if not links and not claim:
                    year=season(day)
                    for label in map(directory_label,senior[rep]):
                        for url in season_urls(label,year):
                            add(url,'directory',name+':'+p,k,50,.08,primary,[dep,rep,pair,day],
                                subject=label,year=year)
                elif not claim and len({link['url'] for link,src in links})==1:
                    link,src=links[0]
                    if online.resource(link['url'])=='eleven':
                        add(link['url'],'eleven',name+':'+p,k,50,.2,primary,[dep,rep,day],directory=src,beneficiary=p)
            for url in edges['edges'].get(name,{}):
                route=online.resource(url)
                if route not in ('report','sky','eleven'):continue
                if route=='report' and m.startswith('fotmob:') and url!=native_url(m[7:]):continue
                # A team fixture alone says nothing about a player's participation.
                supported=need=='minutes' or personal
                add(url,route,name+':'+p,k,65,.6 if supported else .18,primary,[dep,day,match],
                    directory=claim[0]['url'] if claim and claim[0].get('kind')=='calendar' else None,beneficiary=p)
                if route=='report':
                    target=materials.get(online.key(url),{}).get('targets',{}).get(k)
                    if target is not None:
                        proof=assess(p,x,rep,day,claim[0] if claim else {},need,personal)
                        old=target.get('evidence',{})
                        for field in ('direct','teammate','same_competition'):
                            if old.get(field):proof[field]=True
                        target['evidence']=proof
                        if claim and not personal and not proof['direct'] and possible_duplicate(
                                claim[0],by_day,physical['N'],x['included']):
                            target['covered_elsewhere']=True
    for directory in inp['directories']:
        for link in directory.get('match_links',[]):
            day=link['day'];url=link['url'];sides=tuple(map(team,link['teams']))
            if online.resource(url)!='eleven':continue
            candidates={physical['N'].get(j,context['N',j].get('representative',j)) for date,j,score in by_day[sides] if nearby({'day':date},link) and score and
                        score==str(link.get('score','')).replace(' ','').replace(':','-')}
            if len(candidates)>1:continue
            m=next(iter(candidates),online.key(url))
            mirror=None if candidates else reverse_hint(link,by_day,physical['N'],context,senior)
            likely=mirror or (None if candidates else likely_coverage(link,by_anchor,physical['N']))
            if candidates:day=context['N',m].get('day') or day
            for side in sides:
                for u,p,periods,primary,name,dep in calendar[side]:
                    if not any(a<=day<b for a,b in periods):continue
                    if not any(a<=day<b and c=='FIRST_TEAM' for a,b,c,*_ in views[u][p]['periods']):continue
                    k=online.person_key(context,p,'N',m)
                    if k in known or mapped[k]:continue
                    if likely:
                        prior=online.person_key(context,p,'N',likely)
                        if side in context['N',likely]['sides'] and (prior in known or mapped[prior]):
                            covered.add((online.key(url),prior))
                            continue
                    cap=directory.get('cap_player')==p and team(directory.get('team',''))==side
                    if cap:supported_targets.add(k)
                    if candidates or mirror:
                        ref=mirror or m
                        need=needs_sheet(sheets,ref,team_keys.get(ref,()),p,views[u][p],
                                         context['N',ref].get('day') or day,'lineup',physical['N'])
                        if not need and not mirror:
                            if online.key(url) not in existing:closed.add((online.key(url),k))
                            continue
                        if need=='unseen' and not (mirror and prior in supported_targets):unlikely.add(k)
                    add(url,'eleven',name+':'+p+':'+m,k,50,.19,primary,[side,m,day,dep],directory=directory['url'],beneficiary=p)
    peer_offers(db,calendar,views,senior,context,add,bindings)
    from .coverage import peer_calendar
    peer_gaps=peer_calendar(db,views,calendar,labels,
        {m:pair for m,pair in team_keys.items() if len(bindings_by_game[m])==1},
        physical['N'],context,inp['snapshots'],sheets,inp['directories'],inp.get('windows'),
        known|{k for k,values in mapped.items() if values})
    for gap in peer_gaps:
        # One calendar question per physical fixture, independent of player
        # count and shared by competing pages. Never credit an appearance.
        target='calendar:'+gap['match']
        for t in gap['targets']:
            add(gap['url'],'directory',t['question'],target,0,0,bool(t['need'] and t['primary']),
                [gap['side'],gap['day'],gap['match'],t],subject=gap['subject'],
                year=gap['year'],fragment=True,explore=True)
    if closed:held['closed_sheet']=len(closed)
    if covered:held['probable_coverage']=len(covered)
    unlikely.difference_update(supported_targets)
    for item in materials.values():
        for k in unlikely.intersection(item['targets']):
            item['targets'][k]['unseen']=True
    low.sort(key=lambda r:(r['unit'],r['player'],r['day'],r['key']))
    summary=management_summary(views,keys,known,active,spans,low)
    from .coverage import minute_reviews
    reviews=minute_reviews(db,views,keys,active,ledger,packets,set(inp.get('withdrawn',())))
    from .report_links import route_backwards
    route_backwards(reviews,context,inp,ledger,materials,add)
    return materials,dict(held),dict(independent_calendar=independent,peer_calendar=peer_gaps,calendar_windows=dict(windows),minute_reviews=reviews,verification=sorted(verify),unresolved=sorted(unresolved),spans=spans,held=low,management=summary,official=official,official_unmatched=official,official_covered=covered_official,reverse={k:sorted(v)for k,v in reverse.items()})
