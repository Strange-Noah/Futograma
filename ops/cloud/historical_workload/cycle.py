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
                yield from entry['output'].get(key,[])


def run(db,folder,inputs,current,queue,previous,careers,fetch,catalogue):
    from .engine import begin_batch,persist,resume
    removed=set(resume(db,'withdrawn-proofs'))|set(inputs.get('withdrawn',[]))
    deps=versions(inputs,removed)
    last=resume(db,'material-dependencies')
    changed=sorted(k for k in deps if deps[k]!=last.get(k))
    paths={t:folder/(t+'.response') for t in set(inputs['bodies'].values())|
           set(inputs.get('captures',{}).values())|{p['sha256'] for p in inputs['profiles']}}
    material=resume(db,'sheet-records')
    old_links=resume(db,'identity-links') or []
    links=profile_links(inputs,paths)+[a for a in old_links if a.get('method')=='DUAL_REPORT']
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
    live,reuse,dispatch=plan.dispatch(queue,previous,stamps,deps,inputs.get('offline'))
    cache=resume(db,'parse-v4')
    fields=Fields(paths,cache)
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
                    evidence=evidence,aliases=aliases,registry=registry)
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
        sources={d['url']:dict(sha256=d.get('sha256')) for d in dirs}
        evaluate(group,{**sources,**chosen})
    for name,task in history['tasks'].items():
        if name in stamps:task['processed']=stamps[name]
    history['tasks'].update(reuse)
    history['dispatch']=dispatch
    for token,out in selected.items():
        material[token]=dict(output=out)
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
    if changed_rows:
        facts.require(not facts.reconsider(db,observations,fixtures,links,aliases,permit),'NOT_STABLE')
    profiles={digest([r['match'],r['player'],r['sha256'],r['location']]):r
              for r in resume(db,'history-observations') or [] if r['sha256'] not in removed}
    games=verified_games(db,live,careers,registry,aliases,permit,removed) if live else {}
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
    observations.extend(profiles.values())
    unresolved={r['sha256']:True for r in observations if r['outcome']=='DATED_EVIDENCE_REQUIRED'}
    identities['anchors']=links
    output.update(reopened=reopened,resolved=changed_rows,rounds=1+bool(changed_rows),withdrawn=sorted(removed),
        bridge_count=len(fresh),report_reads=sorted(u for u in chosen if '/match/' in u or 'skysports.com/' in u),
        parsed=sorted(fields.decoded),hits=sorted(fields.hits-fields.decoded),assessed=sorted(selected),
        physical_ids=aliases,personal=season_index(db,observations,fixtures,paths,fields=fields))
    for key,value in [('party-index',identities),('unresolved-sheets',unresolved),('parse-v4',cache),
                      ('partial',output),('material-dependencies',deps),('identity-links',links),
                      ('physical-aliases',aliases),('sheet-records',material),
                      ('sheet-index',adjudicate.index(observations,aliases))]:
        persist(db,key,value)
    return history,output,changed,identities,digest(cache),base
