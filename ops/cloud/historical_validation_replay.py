"""Read-only B14 comparator and isolated workload diagnostics."""
from collections import Counter,defaultdict
from copy import deepcopy
import gzip,json
from squad_pipeline.international_store import digest
from squad_pipeline.cloud.quality import sha
from .historical_local_state import read
from .historical_workload import engine as e
from .historical_workload.history import merge,season_index,demands
from .historical_workload.view import trace_scope
from .historical_workload.collect import personal_targets
from .historical_target_audit import audit
from .historical_local import require


def snapshots(root,h):
    out={}
    for key,meta in h['latest_delivery']['snapshot_check'].items():
        path=root/'static'/meta['asset']
        require(sha(path)==meta['sha256'],'STATIC_HASH')
        out[key]=json.loads(gzip.decompress(path.read_bytes()))
        require(e.verify_snapshot(out[key],key,meta['database'])==meta['freeze'],'FREEZE')
    return out


def cold_projection(db,v,f,matrix,careers):
    # The checksummed B14 management input for each player includes historical
    # snapshot events whose complete SQLite source is in the disaster layer.
    events={}
    for group in v.values():
        for pid,x in group.items():
            require(events.setdefault(pid,x['management'])==x['management'],'MANAGEMENT_DRIFT')
    for obj in f.values():
        obj['events']=[]
    cold=e.views(db,matrix,[],{},f,careers,retained_management=events)[0]
    warm,_,changed=e.views(db,matrix,[],cold,f,careers,retained_management=events)
    require(not changed and digest(cold)==digest(warm)==digest(v),'PROJECTED_KEY_DRIFT')
    return cold


def summary(views):
    totals={}
    keys=set()
    for unit,g in views.items():
        rows=sorted(g.values(),key=lambda x:(-x['priority'],x['player']))
        included=[(x['player'],r) for x in rows for r in x['included']]
        for p,(day,kind,mid,v,role) in included:
            require((p,kind,mid) not in keys,'DUPLICATE_LOAD')
            keys.add((p,kind,mid))
        minutes=sum(row[3] for p,row in included if row[3] is not None)
        require(minutes==sum(x['Total'] for x in rows),'MINUTES')
        totals[unit]=[len(rows),len(included),minutes,sum(x['Total'] for x in rows[:11]),
                      sum(len(x['rolling']) for x in rows)]
    require(list(map(sum,zip(*totals.values())))==[889,16128,807985,552525,2667],'BASELINE')
    return totals


def histories(db,views,spells,partial,paths,sample):
    def half(day):
        year=int(day[:4])
        start=year if day[5:7]>='07' else year-1
        return str(start)+'/'+str(start+1)[2:]+('-H1' if start==year else '-H2')
    old=spells['careers']
    baseline={(p,s['team_id'],g['provider_match_id']):half(g['kickoff'])
              for p,rows in old.items() for s in rows for g in s['games']}
    require(len(baseline)==960 and not any(x.startswith('2024/') for x in baseline.values()),'SEED')
    archived=season_index(db,partial['observations'],partial['fixtures'],paths,set(sample['players']))
    projected=merge(deepcopy(old),sample['players'])
    targets=personal_targets(views,projected)
    players={}
    for p,report in sample['players'].items():
        hits=[r for r in archived['games'] if r['player']==p]
        loads={(x[2],x[0]):x[3] for group in views.values() for x in group.get(p,{}).get('included',[]) if x[1]=='N'}
        for r in hits:
            k=r['match'],r['day']
            r.update(unit_load=k in loads,workload_minutes=loads.get(k))
        rows={}
        for period in ('2024/25-H1','2024/25-H2','2025/26-H1','2025/26-H2'):
            seed={mid for (pid,team,mid),h in baseline.items() if h==period and pid==p}
            extra=[x for x in hits if half(x['day'])==period]
            live={g['provider_match_id'] for s in projected[p] for g in s['games']
                  if half(g['kickoff'])==period and not g.get('conflicts')}
            rows[period]=dict(seed=len(seed),fotmob=len(live),season_keys=len(extra),
                cross_source=sum(bool(x['other_sources']) for x in extra),
                loaded=sum(x['unit_load'] for x in extra),complete=False)
        players[p]=dict(periods=rows,issues=report['errors'],rows=hits,
            requests=[k for k,ts in targets.items() if any(t[1]==p for t in ts)])
    return dict(old=dict(Counter(baseline.values())),players=players,conflicts=archived['conflicts'],
                archived=len(archived['games']),new_formal=0)


def route(db,views,spells,records,queue,batches):
    require(digest(e.schedule(views,spells['careers'],records))==digest(queue),'BASE_QUEUE')
    domains={k:dict(facts=[]) for k in ('club','national')}
    for b in batches:
        for k,d in b['delta']['domains'].items():
            domains[k]['facts'].extend(d['facts'])
    added=e.destinations(db,views,domains,views,retained=True,dated=spells)['records']
    trace_scope(records,spells)
    reviews=[]
    fresh=e.schedule(views,spells['careers'],records,reviews)
    def count(q):
        tasks=[r for _,_,_,rs in q for r in rs if r[0]=='unmapped']
        persons={r[1] for r in tasks}
        eligible={str(p):str(n) for p,n in db.execute(
            "SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'")}
        requests={eligible[k] for k in persons if k not in spells['covered'] and k in eligible}
        return dict(queue=len(q),primary=sum(any(r[2]<11 for r in rs) for _,_,_,rs in q),
                    unmapped=len(tasks),people=len(persons),uncached_profile_ids=len(requests))
    before,after=count(queue),count(fresh)
    unmatched=[r for r in records if r['reason'] in ('NO_DATED_LINK','MISSING_ROSTER')]
    require(before['unmapped']==len(unmatched)==276 and len(reviews)==267 and after['unmapped']==9,'SCOPE')
    external=[r for r in added if r.get('scope_check',{}).get('state')=='EXTERNAL_SENIOR_EVIDENCE']
    other=[r for r in added if r not in external and r['reason']!='INCLUDED']
    require(len(added)==28 and len(external)==19 and sum(x['minutes'] for x in external)==1436 and
            sorted(x['minutes'] for x in other)==[1,5],'ADDITIONS')
    return dict(before=before,after=after,added=added,unmapped=unmatched,review_count=len(reviews)),fresh,reviews


def offline(root,db,inputs,sample,parent):
    h=read(root/'inputs'/parent/'historical-handoff.json')
    v=e.resume(db,'views')
    for key,group in v.items():
        require(digest(group)==h['latest_delivery']['files'][key.replace(':','-').replace('/','_')],'UNIT_DRIFT')
    baseline=summary(v)
    frozen=e.compare_frozen(snapshots(root,h),v)
    q,a,o,d=inputs('queue'),inputs('acquisition'),e.resume(db,'partial'),inputs('spells')
    require(digest(q)==digest(e.resume(db,'queue')),'QUEUE')
    matrix=read(root/'inputs'/parent/h['matrix_file']['path'])
    rebuilt=cold_projection(db,v,snapshots(root,h),matrix,d['careers'])
    paths={p.stem:p for p in (root/'restore').rglob('*.response')}
    histories_report=histories(db,v,d,o,paths,sample)
    batches=h['latest_delivery']['local_batches']
    routing,fresh,low=route(db,v,d,inputs('origin_flow')['records'],q,batches)
    trace=audit(q,a['tasks'],o['observations'],db=db,output=o,views=v)
    from .historical_workload.facts import eleven
    from urllib.parse import unquote
    cache=e.resume(db,'parse-v4')
    for k,t in trace.items():
        require(t['state']==a['lineup_trace'][k]['state'],'OLD_STATE')
        for x in t['identity']:
            token=x['sha256']
            x['raw_verified']=token in paths and sha(paths[token])==token
            if t['primary'] and t['state']=='IDENTITY_REVIEW':
                if x['provider']=='11v11' and x['raw_verified']:
                    panel=eleven(paths[token].read_bytes())['teams']
                    hits=[[side,label,i] for side,sections in panel.items() for label,rows in sections.items()
                        for i,(_,items) in enumerate(rows) for _,slug in items
                        if unquote(slug)==unquote(x['native'])]
                    x['review_input']='RAW_NUMBER_REPLAY'
                else:
                    panel=cache.get('fields-v4:Sky:sheet:'+token,{})
                    hits=[[side,'people',i] for i,(side,name,*_) in enumerate(panel.get('people',[]))
                          if name==x['name']]
                    x['review_input']='CHECKSUMMED_SKY_PARSE'
                x['locators']=hits
                x['same_side']=bool(hits) and all(y[0]==x['side'] for y in hits)
                x['decision']='MISSING_ID_ANCHOR' if x['same_side'] else 'MISSING_OR_CONFLICTING_SIDE'
    old=Counter(x['state'] for x in trace.values())
    no=[x for x in trace.values() if x['old']=='NO_SOURCE']
    main=[x for x in trace.values() if x['primary']]
    require(old==dict(OBSERVED=32,IDENTITY_REVIEW=28,NO_ROWS=38,NO_TARGET_OBSERVATION=261)
            and (len(no),sum(bool(x['rows']) for x in no),sum(x['state']=='OBSERVED' for x in no))==(69,62,7)
            and len(main)==165 and sum(x['state']=='IDENTITY_REVIEW' for x in main)==20,'OLD_TRACE')
    require(sum(bool(x['physical_rows']) for x in no)==62 and sum(bool(x['target_observations']) for x in no)==7,
            'MATERIAL_LINKAGE')
    outcomes=Counter(t['state'] for t in a['tasks'].values())
    require(outcomes==dict(PARTIAL=490,NO_SOURCE=122,PROFILE_READ=163,EXHAUSTED=4),'OLD_DISPATCH')
    prior=e.recommend(a['tasks'],q,trace,{},policy=h['latest_delivery']['modules'])
    natives=defaultdict(set)
    for pid,native in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        if str(native).isdigit():
            natives[str(pid)].add(str(native))
    for p,x in d.get('snapshot_links',{}).items():
        natives[p].add(x['native'])
    actions=e.recommend(a['tasks'],fresh,trace,sample['players'],prior['tasks'],low=low,
                        holds=sample['holds'],natives=natives)
    counterexample=batches[3]
    pairs={(x[1],str(x[2])) for x in counterexample['delta']['facts']}
    saved=[r for r in routing['added'] if (r['match_id'],r['player_id']) in pairs and r['destination']]
    require(not batches[2]['net'] and counterexample['net']==sum(x['minutes'] for x in saved)==206,
            'OFFLINE_DELTA')
    fixture={'history:7':dict(state='PROFILE_READ',profile=['FOUND',digest(saved)])}
    obligation=[[1,1,['history','7'],[['8456:2024/25-H1','7',0,1,[['a','b']],'map']]]]
    prev=e.recommend(fixture,obligation,{}, {},policy={'view':'before'})
    revised=e.recommend(fixture,obligation,{}, {},prev['tasks'],policy={'view':'after'})
    require(prev['pause'] and revised['counts']=={'OFFLINE_REPLAY':1},'OFFLINE_REOPEN')
    return dict(units=baseline,rebuilt=digest(rebuilt),old_views=digest(v),frozen=frozen,histories=histories_report,routing=routing,
                old=dict(outcomes),lineup=trace,cross=dict(old),recommendation=actions,
                regression=dict(source='B12_B13_VERIFIED_DELTA_FIXTURE',keys=saved,net=206,reopened=revised['counts']),
                database_writes=0,consumed=0)

def run_stage(root,mode,scope):
    from . import historical_experiment as ex
    from .historical_dependencies import save,DATABASE
    from .historical_validate import remote
    from contextlib import closing
    import sqlite3
    cold=scope['mode']=='indexed'
    steps=(['cold-check'] if cold else ['baseline-check','blind-prepare','blind-run','blind-score',
                                        'real-sample','real-delta'])+['repeat-check','summary']
    require(mode in steps and read(root/'context.json')['scope']==digest(scope),'RESTORE_REQUIRED')
    folder=root/'reports'
    folder.mkdir(exist_ok=True)
    def prior(step):
        entry=read(folder/(step+'.json'))
        require(entry['scope']==digest(scope) and digest(entry['result'])==entry['digest'],'REPORT_DRIFT')
        return entry['result']
    done={k:prior(k) for k in steps[:steps.index(mode)]}
    dest=folder/(mode+'.json')
    if dest.exists():
        print('REUSE',mode,digest(prior(mode)))
        return
    if mode=='cold-check':
        result=ex.cold(root,remote(root))
    elif mode=='blind-run':
        result=ex.predict(root,done['blind-prepare'])
    elif mode=='blind-score':
        result=ex.score(root,done['blind-prepare'],done['blind-run'])
    elif mode=='repeat-check':
        result=ex.repeat(root)
        require(result['digest']==done[steps[-3]]['digest'],'REPEAT_DRIFT')
    elif mode=='summary':
        result=dict(inputs=scope,stages={k:digest(v) for k,v in done.items()},production=False,
                    formal_increment=0,actions=False)
    else:
        file=root/'baseline.sqlite'
        require(sha(file)==DATABASE,'DB_DRIFT')
        with closing(sqlite3.connect(file.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            db.row_factory=sqlite3.Row
            source=ex.Source(root,db)
            if mode=='baseline-check':
                result=source.baseline()
            elif mode=='blind-prepare':
                result=source.prepare()
            elif mode=='real-sample':
                result=ex.sample(source)
            elif mode=='real-delta':
                result=ex.real(source,done['real-sample']['profiles'])
            else:
                raise ValueError('MODE')
    save(dest,dict(scope=digest(scope),stage=mode,result=result,digest=digest(result)))
    print(mode,digest(result))
