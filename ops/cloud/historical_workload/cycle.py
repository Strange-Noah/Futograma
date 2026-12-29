"""One demand -> material -> observation cycle, inside the ordinary SQL transaction."""
from pathlib import Path

from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest
from . import identity, facts, adjudicate, plan
from .adapters import Fields
from .collect import collect, profile_links, venue_map
from .history import season_index, verified_games
from .view import occurrence_context, physical_keys


def versions(inputs, removed):
    root=Path(__file__).parent
    code=[*root.glob('*.py'),root.parent/'historical_national.py',root.parent/'historical_discovery.py']
    return dict(code=digest({p.name:sha(p) for p in code}),
        sources=digest([inputs['windows'],inputs['directories'],inputs['bodies'],inputs.get('captures',{})]),
        identity=digest([inputs['anchors'],inputs['profiles'],inputs.get('verified_ids',[]),sorted(removed)]),
        scope=digest([inputs['management'],inputs['careers'],inputs.get('permit')]))


def sheet_rows(material,removed,keys):
    for token,entry in sorted(material.items()):
        if token not in removed:
            for key in keys:
                for row in entry['output'].get(key,[]):
                    if (row['career'].get('source') if isinstance(row.get('career'),dict) else None) not in removed:yield row


def prepare(db,folder,inputs):
    from .engine import persist,resume
    from . import demand,history
    if not db.in_transaction:db.execute('BEGIN IMMEDIATE')
    inputs=dict(inputs)
    current={**inputs['bodies'],**inputs.get('captures',{})}
    previous=resume(db,'bound-urls')
    replaced={t for u,t in previous.items() if u in current and current[u]!=t}
    expired=(set(resume(db,'superseded'))|replaced)-set(current.values())
    persist(db,'superseded',sorted(expired))
    persist(db,'bound-urls',current)
    removed=set(inputs.get('withdrawn',[]))|expired
    inputs['withdrawn']=sorted(removed)
    last=set(resume(db,'withdrawn-proofs'))
    persist(db,'withdrawn-proofs',inputs['withdrawn'])
    if last!=removed:
        material=resume(db,'sheet-records')
        if removed:persist(db,'original-sheets',{**material,**resume(db,'original-sheets')})
        for t,entry in resume(db,'original-sheets').items():
            if t in last-removed or any(identity.invalidated(x.get('anchors'),last) for x in entry['output']['observations']):
                material[t]=entry
        identity.withdraw_observations(material,removed)
        rows=list(sheet_rows(material,removed,['observations']))
        rows.extend(r for r in resume(db,'history-observations') if r.get('sha256') not in removed)
        persist(db,'sheet-index',adjudicate.index(rows,resume(db,'physical-aliases')))
        persist(db,'sheet-records',material)
    for key in ('profiles','anchors','verified_ids'):
        inputs[key]=[x for x in inputs.get(key,[]) if x.get('sha256') not in removed and not identity.withdrawn(x,removed)]
    inputs['spells']=[x for x in inputs.get('spells',[]) if x[4] not in removed]
    inputs['external']={p:[x for x in v if x[4] not in removed] for p,v in inputs.get('external',{}).items()}
    inputs['directories']=[x for x in inputs['directories'] if x.get('sha256') not in removed]
    inputs['careers']={p:[dict(x,games=[g for g in x.get('games',[]) if g.get('page_sha256') not in removed])
        for x in v if x['source'] not in removed] for p,v in inputs['careers'].items()}
    pages=resume(db,'http').get('pages',{})
    valid={p:r for p,r in pages.items() if r.get('captures') and all(
        a['content_sha256'] not in removed and current.get(u,a['content_sha256'])==a['content_sha256']
        for u,a in r['captures'].items())}
    inputs['_pages']=valid
    history.merge(inputs['careers'],valid)
    for p,r in valid.items():
        for t,spans in r.get('alternates',{}).items():
            if t not in removed and any(t in a for a in inputs.get('inventory',{}).get('alternates',{}).values()):
                history.merge(inputs['careers'],{p:dict(careers=spans)})
    tokens=set(current.values())|{p['sha256'] for p in inputs['profiles']}
    tokens.update(t for group in inputs.get('inventory',{}).get('alternates',{}).values() for t in group)
    paths={t:folder/(t+'.response') for t in tokens-removed if t and (folder/(t+'.response')).is_file()}
    fields=inputs['_fields']=Fields(paths,resume(db,'parse-v4'))
    from ..historical_calendar_review import reconcile
    from ..historical_appearance_review import apply_review
    from ..historical_event_review import apply_events
    apply_events(db,folder,inputs,removed)
    apply_review(db,folder,inputs,removed)
    reconcile(db,folder,inputs,removed)
    inputs['calendar_index']=demand.calendars(db,inputs,fields,removed)
    from .discovery import club_identity_routes
    inputs['_club_identity']=club_identity_routes(db,inputs,fields)
    # Rebuild dated evidence from the current, non-withdrawn inventory before
    # the first view. A later pass handles fixtures added during this batch.
    from .collect import refresh_days
    from .matchday import official_days
    inputs['_retained_spells']=refresh_days(db,inputs,fields)
    inputs['_retained_spells']+=official_days(db,inputs,fields,folder,removed)
    return inputs


def reuse_index(db,inp):
    """Project changed typed records before any further lookup, even off roster."""
    from .engine import persist,resume
    from .adapters import revision
    careers=inp['careers']
    links=profile_links(inp,inp['_fields'].paths,inp['_fields'])
    registry,_=identity.build(db,inp['snapshots'],careers,inp['management'],links)
    aliases=physical_keys(occurrence_context(db,inp['snapshots'])[0])
    inp['_calendar_facts']=facts.calendar_facts(db,inp['calendar_index'])
    old=resume(db,'typed-bindings')
    # Older versions kept a positively identified starter as PARTIAL
    # whenever no clock was reported. Re-evaluate that assertion directly.
    sheets=resume(db,'sheet-records')
    # Invalidate only affected fixture decisions, not every cached sheet.
    reviews=inp['_binding_reviews']=set()
    venue_reviews=inp['_venue_reviews']={}
    clocks=inp['_clock_reviews']=set()
    from .collect import detail_zones
    for token,item in sheets.items():
        if token in inp['withdrawn']:continue
        for obs in item['output'].get('observations',()):
            if (obs.get('outcome')!='CONFLICT' or not obs.get('player') or
                    not obs.get('match') or obs.get('minutes') is None):continue
            retained=db.execute('SELECT represented_team_key,participation_status,minutes FROM '
                           'international_appearances WHERE match_id=? AND player_id=?',
                           (obs['match'],obs['player'])).fetchone()
            if (retained and retained[1]!=obs.get('role') and retained[2] is not None and
                    facts.clock_role(retained,obs.get('team'),obs.get('role'))):clocks.add(token)
        for row in item['output'].get('fixtures',()):
            status=row.get('status') or ''
            if status.startswith('VENUE_ZONE:'):
                zone=detail_zones(row.get('detail') or {},{}).get(status.partition(':')[2])
                if zone:venue_reviews[token]=zone
            diff=row.get('differences') or row.get('competition_alias') or {}
            if diff.get('fields')==['competition_key'] and facts.label_pair(
                    diff.get('existing_competition'),diff.get('incoming_competition')):
                reviews.add(token)
            if diff.get('fields')==['kickoff_utc']:
                prior=db.execute('SELECT kickoff_utc FROM international_matches WHERE match_id=?',
                                 (diff.get('match'),)).fetchone()
                if prior and facts.clock_relation(row.get('kickoff'),prior[0])=='COMPATIBLE':
                    reviews.add(token)
    partial=[]
    for token,item in sheets.items():
        if token in inp['withdrawn']:continue
        for row in item['output']['observations']:
            if row.get('outcome')!='PARTIAL' or row.get('role') not in ('STARTER','SUBSTITUTE_USED'):continue
            if not row.get('player') or not row.get('match') or row.get('minutes') is not None:continue
            if inp.get('permit') is not None and row['player'] not in inp['permit']:continue
            if identity.invalidated(row.get('anchors'),set(inp['withdrawn'])):continue
            if (row['career'].get('source') if isinstance(row.get('career'),dict) else None) in inp['withdrawn']:continue
            mid,p=row['match'],int(row['player'])
            if db.execute('SELECT 1 FROM international_appearances WHERE match_id=? AND player_id=?',(mid,p)).fetchone():continue
            witness=next((x for x in item['output']['fixtures']+item['output']['panels']
                if x.get('match')==mid and x.get('status') in ('BOUND','PARSED') and
                x.get('scope')!='EXISTING_PLAYER_ONLY' and x.get('url')),None)
            if not witness or not row.get('location') or not row.get('native'):continue
            proof=dict(provider=row['source'],url=witness['url'],sha256=token,location=row['location'],
                label=row['name'],identity_proof=row.get('anchors'),career=row.get('career'),
                events=row.get('events'),player_key=row['source']+':'+row['native'].split('-')[-1],
                closed_side=row.get('closed_side'),provider_match_id=row.get('source_match'))
            try:
                outcome=facts.atomic(db,lambda:facts.promote(db,mid,p,row['team'],row['day'],row['role'],None,proof))
            except (KeyError,ValueError,TypeError) as exc:outcome='REVIEW:'+str(exc)[:80]
            partial.append([token,mid,p,outcome])
    inp['_partial']=partial
    games={str(k):[m,t] for k,m,t in db.execute(
        "SELECT provider_match_id,match_id,provider FROM international_match_provider_ids WHERE provider='FotMob'")}
    stamps={p:digest([revision(verified_games),inp.get('permit'),spans,
        [sorted(registry['verified'].get(('FotMob',x['native']),())) for x in spans],
        [games.get(g.get('provider_match_id')) for x in spans for g in x.get('games',[])]])
        for p,spans in careers.items() if spans}
    changed={p for p in stamps if stamps[p]!=old.get(p)}
    records=verified_games(db,[],{p:careers[p] for p in changed},registry,aliases,
        inp.get('permit'),set(inp['withdrawn']),retained=True,
        panels={url.split('/')[-1] for url,t in inp.get('captures',{}).items()
                if '/match/' in url and t in inp['_fields'].paths})
    persist(db,'typed-bindings',stamps)
    inp['_typed']=records
    inp['_linked']=links
    inp['_typed_players']=sorted(changed)


def run(db,folder,inputs,current,queue,previous,careers,fetch,catalogue):
    from .engine import begin_batch,persist,resume
    removed=set(inputs['withdrawn'])
    previous=dict(previous,pages=inputs['_pages'])
    previous['refs']={u:r for u,r in previous.get('refs',{}).items() if r.get('sha256') not in removed}
    deps=versions(inputs,removed)
    last=resume(db,'material-dependencies')
    changed=sorted(k for k in deps if deps[k]!=last.get(k))
    fields=inputs['_fields']
    cache,paths=fields.cache,fields.paths
    material=resume(db,'sheet-records')
    old_links=resume(db,'identity-links') or []
    # Rebuild lineup exclusions from the complete current roster inventory.
    # New contradictions can invalidate a mapping even without a withdrawal.
    links=inputs['_linked']+[a for a in old_links if a.get('method')=='DUAL_REPORT'
                             and not a.get('lineup_residual')]
    links=identity.relink([a for a in links if not identity.withdrawn(a,removed)])
    registry,identities=begin_batch(db,inputs['snapshots'],careers,inputs['management'],links)
    reopened=identity.withdraw_observations(material,removed)
    persist(db,'withdrawn-proofs',sorted(removed))
    if reopened:
        persist(db,'withdrawal-journal',list(resume(db,'withdrawal-journal'))+reopened)
    aliases=physical_keys(occurrence_context(db,inputs['snapshots'])[0])
    refs={}
    base=dict(directories=inputs['directories'],personal={},club=[],missing=[])
    stamps={}
    from . import routes
    rules=routes.enumerate_routes(db,inputs,queue,careers,previous,removed)
    live,reuse,dispatch=plan.dispatch(queue,previous,stamps,rules,inputs.get('offline'))
    selected={}
    zones=venue_map()
    permit=inputs.get('permit')

    def evaluate(group,source):
        out=facts.replay(db,group,source,fields,zones,careers,links=links,permit=permit,registry=registry)
        for kind,rows in out.items():
            for row in rows:
                token=row['sha256']
                if not token:continue
                target=selected.setdefault(token,dict(fixtures=[],panels=[],clubs=[],observations=[]))
                target[kind].append(row)
        return out

    def consume(directory,item,record):
        token=record['sha256']
        if token in removed or token in selected:return False
        group=dict(directories=[dict(directory,match_links=[item])],personal={},club=[])
        out=evaluate(group,{item['url']:record,directory['url']:dict(sha256=directory.get('sha256'))})
        if not inputs.get('stop_first') or record.get('prior_body'):return False
        from .view import views
        check=views(db,inputs['matrix'],inputs.get('spells',[]),current,inputs['snapshots'],
                    careers,retained_management=inputs['management'])[0]
        inc={(p,z[2]) for g in check.values() for p,x in g.items() for z in x['included'] if z[1]=='N' and z[3]}
        return any((r['player'],r['match']) in inc and r['outcome'] in ('ADD','FILL') for r in out['observations'])

    evidence=sheet_rows(material,removed,('fixtures','panels','clubs'))
    history=collect(db,base,previous,refs,paths,folder,inputs,live,careers,current,catalogue=catalogue,
                    fetch=fetch,consume=consume if inputs.get('stop_first') else None,
                    evidence=evidence,aliases=aliases,registry=registry,routing=rules)
    # A retained reference is not permission to consume it. Only scheduled responses enter.
    records={r['url']:r for r in history['requests'] if r.get('demands') and r.get('status')!='INDEX' and r.get('sha256') in paths
             and r['sha256'] not in removed and r['sha256'] not in selected}
    seen=set()
    chosen={}
    for url,r in records.items():
        if r['sha256'] not in seen:
            chosen[url]=r
            seen.add(r['sha256'])
    dirs=[]
    for d in base['directories']:
        items=[x for x in d.get('match_links',[]) if x['url'] in chosen]
        if items:dirs.append(dict(d,match_links=items))
    group=dict(directories=dirs,personal={u:r for u,r in base['personal'].items() if u in chosen},
               club=[x for x in base['club'] if x['url'] in chosen])
    if chosen:
        sources={d['url']:dict(sha256=d.get('sha256')) for d in dirs if not d.get('retained_extract')}
        evaluate(group,{**sources,**chosen})
    history['report_leads']=rules['reports']
    for token,r in rules['reports'].items():
        if token in selected or r['url'] not in chosen or not r['live']:continue
        evaluate(dict(directories=[],personal={},club=[]),{r['url']:dict(sha256=token)})
    for name,task in history['tasks'].items():
        if name in stamps:task['processed']=stamps[name]
    history['tasks'].update(reuse)
    history['dispatch']=dispatch
    for token,out in selected.items():
        material[token]=dict(output=out)
    pending=facts.review_clocks(db,material,fields,registry,links,careers,permit,removed)
    output={key:list(sheet_rows(material,removed,[key])) for key in ('fixtures','panels','clubs','observations')}
    observations,fixtures=output['observations'],output['fixtures']
    aliases=physical_keys(occurrence_context(db,inputs['snapshots'])[0])
    # Reuse independently proved numbers across disjoint batches, before deriving decisions.
    panels=fields.panels
    active_matches={r.get('match') for r in fixtures}
    for a in inputs['anchors']:
        t=a.get('sha256')
        if (a.get('source')=='FotMob' and t in paths and t not in panels and t not in removed
                and a.get('source_match') and a.get('match') in active_matches):
            try:fields.panel(t,str(a['source_match']))
            except ValueError:pass
    fresh=identity.discover(db,observations,inputs['anchors'],paths,panels,aliases)
    fresh.extend(facts.corroborations(db,observations,aliases))
    links=identity.relink(links+[a for a in fresh if not identity.withdrawn(a,removed)])
    changed_rows=facts.reconsider(db,observations,fixtures,links,aliases,permit)
    changed_rows.extend(facts.paired_clocks(db,observations,output['panels'],fields,permit))
    if changed_rows:
        facts.require(not facts.reconsider(db,observations,fixtures,links,aliases,permit),'NOT_STABLE')
    profiles={digest([r['match'],r['player'],r['sha256'],r['location']]):r
              for r in resume(db,'history-observations') or [] if r['sha256'] not in removed}
    # A retained typed page has no further transport cost. Keep the other
    # games on that page even where ownership excludes an active request.
    games=dict(inputs['_typed'])
    deferred={r['player'] for r in games.values() if r['outcome']=='AWAITING_SHEET'}
    if deferred:
        games.update(verified_games(db,[],{p:careers[p] for p in deferred},registry,aliases,permit,removed,retained=True))
    if live:
        linked=set(history.get('pages',{}))|{r[1] for x in live for r in x[3]}
        augmented={p:careers[p] for p in careers if p in linked}
        touched={r['url'] for r in history['requests'] if r.get('action')!='REUSE'}
        full={p:x for p,x in augmented.items() if touched.intersection(
            history.get('pages',{}).get(p,{}).get('captures',{}))}
        if full:
            games.update(verified_games(db,[],full,registry,aliases,permit,removed,retained=True,
                journal=history.setdefault('result_leads',[])))
        games.update(verified_games(db,live,augmented,registry,aliases,permit,removed))
    history['result_leads']=list({digest(x):x for x in previous.get('result_leads',[])+history.get('result_leads',[])
        if x[1] not in removed}.values())
    history['typed_players']=inputs['_typed_players']
    history['prior_assertions']=inputs['_partial']
    history['calendar_facts']=inputs['_calendar_facts']
    for key,row in games.items():
        profiles[digest(key)]=row
    for row in games.values():
        for kind in ('history','management','minutes','lineup'):
            name=kind+':'+str(row['player'] if kind in ('history','management') else row['match'])
            task=history['tasks'].get(name)
            if task and any(x[1]==row['player'] and any(lo<=row['day']<hi for lo,hi in x[4])
                            for x in task['targets']):
                route=[row['url'],'INDEX',row['outcome'],row['sha256']]
                if route not in task['routes']:task['routes'].append(route)
    output['history_read']=len(games)
    persist(db,'history-observations',list(profiles.values()))
    facts.check_substitutions(fields,observations)
    observations.extend(profiles.values())
    unresolved={r['sha256']:True for r in observations if r['outcome']=='DATED_EVIDENCE_REQUIRED'}
    from .collect import refresh_days
    history['refreshed_spells']=inputs.get('_retained_spells',[])+refresh_days(db,inputs,fields)
    history['return_restatements']=inputs.get('_return_restatements',[])
    identities['anchors']=links
    output.update(clock_reviews=pending,reopened=reopened,resolved=changed_rows,rounds=1+bool(changed_rows),withdrawn=sorted(removed),
        bridge_count=len(fresh),report_reads=sorted(u for u in chosen if '/match/' in u or 'skysports.com/' in u),
        parsed=sorted(fields.decoded),hits=sorted(fields.hits-fields.decoded),assessed=sorted(selected),
        physical_ids=aliases,personal=season_index(db,observations,fixtures,paths,fields=fields))
    history['reads']=fields.trace
    history['unavailable']={k:{url:edge[1] for url,edge in group.items() if edge[1] not in ('AVAILABLE','INDEX')}
        for k,group in rules['edges'].items() if any(x[1] not in ('AVAILABLE','INDEX') for x in group.values())}
    persist(db,'reverse-dependencies',rules['reverse'])
    for key,value in [('party-index',identities),('unresolved-sheets',unresolved),('parse-v4',cache),
                      ('partial',output),('material-dependencies',deps),('identity-links',links),
                      ('physical-aliases',aliases),('sheet-records',material),
                      ('sheet-index',adjudicate.index(observations,aliases))]:
        persist(db,key,value)
    return history,output,changed,identities,digest(cache),base
