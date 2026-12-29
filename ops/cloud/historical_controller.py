"""Single-writer scheduling over a restored historical candidate."""
import base64, gzip, hashlib, json, os, signal, sqlite3
from pathlib import Path
from contextlib import closing
from collections import Counter
from dataclasses import asdict

from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha,inspect
from squad_pipeline.international_store import digest
from squad_pipeline.source_interface import SourceService,EvidenceStore
from squad_pipeline.live_parse import ParseError
from ops.cloud.historical_queue import task,Queue,Result,resume,rehydrate_children,hint_units
from ops.cloud.historical_match_report import Hold, tasks, apply_side, unpack_reports
from ops.cloud.historical_routes import alternatives,index_bodies,match_side
from ops.cloud.historical_membership import profile_tasks,fetch_profile,apply_periods
from ops.cloud.historical_autonomy import load,check,dependents,unit_key,verified_registrations,resolve
from ops.cloud.historical_batch import unit_window,refresh_matrix,write
from ops.cloud.foundation_hops import plan,bind_retained_hints

def checkpoint_only(store,root,handoff,parent,matrix,records):
    marker=load(root/'HANDOFF_READY')
    marker.update(expected_parent=parent,actions_url=action(),source_ready=handoff['source_ready'],accepted=handoff['accepted'])
    body=(json.dumps(matrix,ensure_ascii=False,indent=2)+'\n').encode()
    handoff['matrix_file']['sha256']=hashlib.sha256(body).hexdigest()
    return store.publish_foundation_receipt(parent,body,dict(records,**{
        'historical-handoff.json':handoff,'HANDOFF_READY':marker}))


def action():
    return 'https://github.com/'+os.environ['GITHUB_REPOSITORY']+'/actions/runs/'+os.environ['GITHUB_RUN_ID']


def workload_delta(previous,current):
    """Compare the same open units only. Never count a retired unit as resolved rows."""
    common=sorted(previous.keys() & current.keys())
    result=dict(compared=common,entered=sorted(current.keys()-previous.keys()),
                left=sorted(previous.keys()-current.keys()))
    for field in ('missing','conflicts'):
        def inventory(scope):
            return Counter((key,item[0],digest(item)) for key in common for item in scope[key][field])
        before,after=inventory(previous),inventory(current)
        def groups(diff):
            counts=Counter()
            for (_,kind,_),n in diff.items():counts[kind]+=n
            return dict(sorted(counts.items()))
        result[field]=dict(before=sum(before.values()),after=sum(after.values()),
                           removed=groups(before-after),added=groups(after-before))
    return result


def catalogue_work(requests, indexed, parser):
    for request,units in requests:
        key=request.expected_ids['competition'],request.context['season']
        if key not in indexed:
            yield task('DISCOVER_SOURCE',request.url,[asdict(request),units,parser],
                       priority=5,refs=[request.url]),request


def allocation_work(previous, catalogues):
    # Preview only. The actual queue is built again after admission, with fresh pairs.
    work=dict(previous)
    for item,_ in catalogues:
        work[item['task_id']]=resume(item,previous)
    return work.values()


def attach_targets(item, material, request, targets, parser):
    """Keep fixture consumers when the same URL also proves season coverage."""
    key=item['task_id']
    current,existing=material[key]
    if (current.url!=request.url or current.provider!=request.provider
            or current.category!=request.category or current.expected_ids!=request.expected_ids):
        raise ValueError('DISCOVERY_IDENTITY_MISMATCH')
    if current.category=='team_history' and current.context.get('level')!=request.context.get('level'):
        raise ValueError('DISCOVERY_TEAM_LEVEL_MISMATCH')
    if current.category=='competition_history' and current.context.get('season')!=request.context.get('season'):
        raise ValueError('DISCOVERY_SEASON_MISMATCH')
    combined={(t['unit'],t['match'],t['date']):t for t in [*existing,*targets]}
    values=[combined[k] for k in sorted(combined)]
    material[key]=(current,values)
    item['dependency_fingerprint']=digest([item['dependency_fingerprint'],values,parser])


def retained_task(mid, club, source, parser, unit, cache):
    token=source['sha256']
    path=cache.get(token)
    # A restored body changes the dependency even when the player claim is unchanged.
    if path is not None and sha(path)!=token:
        raise ValueError('RETAINED_FIXTURE_DIGEST')
    return task('RESTORE_MINUTES',[mid,club,token],[source,parser,path is not None],unit,2,[token])


def match_targets(scope):
    # These are lookup keys, not verified provider bindings or lineup evidence.
    by_match={}
    for unit,detail in scope.items():
        for item in detail['missing']:
            if item[0]!='CALLUP_OR_COMPLETE_SHEET':continue
            pid,team,mid,day=item[1]
            by_match.setdefault(mid,set()).add((day,team,str(pid),unit))
    return [dict(match=mid,requests=sorted(items)) for mid,items in
            sorted(by_match.items(),key=lambda pair:(-len(pair[1]),pair[0]))]


def previous_scope(handoff,prior,root,initial):
    if prior.get('control_folder'):
        path=(root/'historical-autonomous-receipt.json')
        if not path.is_file():return {}
        receipt=load(path)
    else:receipt=handoff.get('latest_delivery') or {}
    if (receipt.get('output_sha256')!=initial or not prior.get('epoch')
            or str(receipt.get('run','')).split('/')[-1]!=str(prior['epoch'])):return {}
    return receipt.get('graded_scope') or {}


def profile_window(targeted,remaining,pending_reports,resting,holds):
    """A missing Sky body may be on cooldown forever. Share capacity with real due work."""
    if 'profiles' in resting or 'www.fotmob.com' in holds:return {}
    if targeted or pending_reports:return targeted
    return remaining


def partition_profiles(history,rows,snapshots):
    """Archived inputs remain in evidence but cannot create undated holds in other units."""
    retired=Counter()
    active=[]
    for profile in history:
        k=profile.get('unit')
        if (k and rows.get(k,{}).get('data_accepted') and snapshots.get(k,{}).get('sha256')):
            retired[k]+=1
        else:active.append(profile)
    return active,dict(retired)


def directory_cache(root,prior):
    if prior.get('control_folder') and prior.get('sidecars',{}).get('directory.json'):
        base=root.resolve()
        path=(base/prior['control_folder']/'directory.json').resolve()
        token=prior['sidecars']['directory.json']
    elif prior.get('dfb_directory'):
        base=(ROOT/'.cloud').resolve()
        ref=prior['dfb_directory']
        path=(ROOT/ref['path']).resolve()
        token=ref['sha256']
    else:
        return {}
    check(path.is_relative_to(base) and path.name=='directory.json' and sha(path)==token,
          'DFB_DIRECTORY_CHANGED')
    return load(path)


def acquire(db,groups,source,work,root,prior):
    import time
    cache={}
    for ref in [source.get('profiles'),prior.get('profiles')]:
        if not ref:continue
        path=(root/ref['path']).resolve()
        check(path.is_relative_to(root.resolve()) and sha(path)==ref['sha256'],'PROFILE_ARCHIVE_CORRUPT')
        cache.update(load(path))
    cache.update(directory_cache(root,prior))
    service=SourceService(EvidenceStore(work/'profiles'),'federation-directory',{'datencenter.dfb.de'},max_calls=6,max_bytes=4000000)
    for entry in profile_tasks(db,groups):
        old=cache.get(entry['native'])
        if old:
            check(old['task']['player']==entry['player'] and old['task']['native']==entry['native'],
                  'DFB_DIRECTORY_IDENTITY')
            if old['status']!='RETRY':continue
            if old.get('attempts',0)>=3 or old.get('retry_after',0)>time.time():continue
        if service.client.calls>=5 or prior.get('fault_run')==os.environ['GITHUB_RUN_ID']:break
        before=len(service.client.records)
        item=fetch_profile(service,entry)
        from ops.cloud.historical_queue import transport_count
        sent=transport_count(service.client.records[before:])
        item['attempts']=(old or {}).get('attempts',0)+int(bool(sent))
        if item['status']=='RETRY':
            if item['attempts']>=3:item['status']='EXHAUSTED'
            elif sent:item['retry_after']=int(time.time())+3600
        cache[entry['native']]=item
        if item.get('reason') in ('ROBOTS_DISALLOWED','403','429','BYTE_BUDGET'):break
    return cache,service.client.calls


def interrupt(store,handoff,root,parent,matrix,profiles,calls):
    run=os.environ['GITHUB_RUN_ID']
    check(store.ref==handoff['data_ref'] and store.ref.startswith('codex/historical-') and
          os.environ['GITHUB_EVENT_NAME']=='push' and os.environ['GITHUB_RUN_ATTEMPT']=='1','TEST_OUTSIDE_ISOLATION')
    path='reports/historical/'+run+'/acquired.json'
    proof=hashlib.sha256((json.dumps(profiles,ensure_ascii=False,indent=2)+'\n').encode()).hexdigest()
    state=handoff['workstream_checkpoint'].setdefault('autonomous',{})
    q=Queue(state)
    q.offer(task('DISCOVER_GAPS','matrix',[handoff['database_sha256'],proof]))
    state.update(q.snapshot(),fault_run=run,epoch=run,phase='ACQUIRED',calls=calls,
                 profiles=dict(path=path,sha256=proof),source_sha256=handoff['database_sha256'])
    published=checkpoint_only(store,root,handoff,parent,matrix,{path:profiles})
    with open(os.environ['GITHUB_OUTPUT'],'a') as output:
        print('verified_head='+published+'\nfault_persisted=1',file=output)
    print('FAULT_AFTER_VERIFIED_CAS',published,proof,flush=True)
    os.kill(os.getpid(),signal.SIGKILL)


def dimensions(db):
    return tuple(db.execute('SELECT count(*),count(minutes),sum(minutes) FROM player_match_minutes').fetchone())


def admit_fresh_details(candidate,additions,consume_details,fresh_details,available):
    """Keep club row counters local to the transaction, separate from graded scope."""
    prior_n=len(additions)
    with closing(sqlite3.connect(candidate)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN')
        pre_admission_counts=dimensions(db)
        size=db.execute('SELECT COUNT(*) FROM matches').fetchone()[0]
        consume_details(db,{k:v for k,v in fresh_details.items() if k not in available})
        new=additions[prior_n:]
        delta=[sum(v['new_player_match_rows'] for v in new),
               sum(v['numeric_rows']+v['unused_verified'] for v in new),sum(v['minutes'] for v in new)]
        last=dimensions(db)
        check(db.execute('SELECT COUNT(*) FROM matches').fetchone()[0]==size+len(new)
              and [last[i]-pre_admission_counts[i] for i in range(3)]==delta,'IMMEDIATE_ADMISSION_DIFFERENCE')
        check(not db.execute('PRAGMA foreign_key_check').fetchone(),'ADMISSION_FOREIGN_KEY')
    return new,delta,last


def has_pending(state):
    """Report and profile adapters reconstruct work from their own retained inputs."""
    sources=state.get('pending_sources',{})
    return bool(state['pending'] or sources.get('reports') or sources.get('profiles'))


def finish_batch(queue,index,max_jobs,progress,deferred,children,reviewed,profiles,paused,now):
    from ops.cloud.historical_reviewed_sources import request_due
    more=bool(progress and index+1<max_jobs)
    queue.finish_window(index,more)
    state=queue.snapshot()
    urls=set(deferred)
    urls.update(item['url'] for item in children)
    state['pending_sources']=dict(
        reports=[] if paused else sorted(u for u in urls if request_due(reviewed.get(u),now)),
        profiles=[] if paused else sorted(set(profiles)))
    if has_pending(state):
        state['phase']='RESOURCE_CHECKPOINT' if more else 'BUDGET_DEFERRED'
    elif state['phase'] in ('CONTINUE','RESOURCE_CHECKPOINT'):
        state['phase']='WAITING_FOR_EVIDENCE'
    return state


def refresh_exclusions(snapshots,static,prior,rows,store,work,report):
    from ops.cloud.historical_layers import review_partition
    from ops.cloud.historical_inspection import review_accepted
    retained,pending=review_partition(snapshots,static.get('units',[]),prior)
    if pending:
        try:
            fresh=review_accepted(pending,rows,store,work,static['releases'])
            if set(fresh)!=set(pending):raise ValueError('INCOMPLETE_SNAPSHOT_REVIEW')
            retained.update(fresh)
        except (KeyError,ValueError,OSError,sqlite3.OperationalError) as exc:
            report['review_hold']=str(exc)[:160]
            report['pending_snapshot_review']=sorted(pending)
    report['snapshot_review_counts']=dict(reused=len(snapshots)-len(pending),
                                          reviewed=len(retained.keys() & pending.keys()))
    return retained


def apply(store,handoff,work,root,checkpoint,config,matrix,receipt,parent,fault=False,max_jobs=4):
    import time
    started=time.monotonic()
    from pypdf.errors import PdfReadError
    from ops.cloud.historical_acceptance import assess,refresh_accepted_audit,sync_audit
    from ops.cloud.historical_delivery import retained_store
    if type(max_jobs)!=int or not 1<=max_jobs<=4:raise ValueError('INVALID_JOB_BOUND')
    run=os.environ['GITHUB_RUN_ID']
    candidate=Path(load(checkpoint)['candidate']).resolve()
    initial=sha(candidate)
    check(initial==handoff['database_sha256'],'CANDIDATE_CHANGED')
    track=handoff['workstream_checkpoint']
    prior=track.get('autonomous',{})
    audit=track['audit']
    source=load(root/'historical-source-inputs.json')
    software=handoff['historical_execution']['code_commit']
    proof=load(root/audit['registration_source'])
    freezes={}
    for fn in (track['foundation_freezes'],audit['recovered_frozen_inputs']):
        for key,freeze in load(root/fn)['units'].items():
            check(freezes.setdefault(key,freeze)==freeze,'AMBIGUOUS_FREEZE')
    from .historical_frozen_scope import bound_population
    freezes.update({k: bound_population(v) for k, v in track.get('promoted_freezes', {}).items()})
    registered=proof['unit']
    config=dict(config,scope_work=str(work),dated_registrations={registered:
        dict(cohort=load(ROOT/proof['cohorts']),proof=proof['source'])})
    rows={unit_key(r):r for r in matrix['units']}
    refresh_accepted_audit(rows,handoff)
    def all_dependencies(conn):
        from ops.cloud.historical_coverage import proof_rows
        summary,targets=dependents(conn,matrix['units'],freezes,{registered:roles})
        seen={(pid,x['unit'],x['date']) for pid,group in targets.items() for x in group['dates']}
        for unit in sorted(summary):
            reg=config['dated_registrations'].get(unit)
            sheet=proof_rows(conn,freezes[unit],registration=reg)
            for issue in sheet['missing']:
                if issue[0]!='MANAGEMENT_INTERVAL':continue
                pid,team,mid,day=issue[1]
                key=str(pid),unit,day
                if key in seen:continue
                seen.add(key)
                group=targets.setdefault(str(pid),dict(dates=[]))
                group['dates'].append(dict(player=pid,unit=unit,date=day,team=team,match=mid,
                                           obligation='MANAGEMENT_INTERVAL'))
                group['dependency']=digest(group['dates'])
        return summary,targets
    with closing(sqlite3.connect(candidate)) as db:
        db.row_factory=sqlite3.Row
        roles=verified_registrations(db,freezes[registered],load(ROOT/proof['cohorts']),proof['source'])
        before,people=all_dependencies(db)
        groups={pid:item['dates']for pid,item in people.items()}
        profiles,calls=acquire(db,groups,source,work,root,prior)
        # Never reserve a second budget for a transfer adapter.
        transfer_service=SourceService(EvidenceStore(work/'transfer'),'verified-transfers',set(source['official_domains']),
                                        max_calls=max(0,6-calls),max_bytes=4000000)
    if fault:interrupt(store,handoff,root,parent,matrix,profiles,calls)
    write(work/'directory.json',profiles)
    check(not prior.get('fault_run')==run or not calls,'REPEATED_ACQUISITION')
    pending=[]
    q=Queue(prior,limit=320,seconds=920)
    if prior.get('epoch')==run and prior.get('workflow'):
        check(prior['workflow']==sha(root/'.github/workflows/data-platform.yml') and prior['code']==software,
              'CONTINUATION_INPUT_CHANGED')
    material={}
    changes=[]
    events=[]
    checks={k:v for k,v in prior.get('checks',{}).items() if k in rows and not rows[k]['source_ready']}
    plans={}
    stage={}
    stage.update(parser=[sha(Path(__file__).with_name('historical_'+s+'.py'))for s in ('bitmap','match_report','routes','official_minutes','material_index')],
                 membership=sha(Path(__file__).with_name('historical_membership.py')))
    from ops.cloud import historical_collection as collection
    previous_yield=prior.get('route_yield',{}) if prior.get('code')==software else {}
    resting=set()
    archive=source.get('retained_match_reports')
    cache={}
    routes={}
    hopstore=EvidenceStore(work/'hops')
    from ops.cloud.historical_reviewed_sources import HOSTS,collect,retry_record,request_due
    service=collection.HistoricalService(hopstore,'foundation-hops',{'www.fotmob.com','www.skysports.com'}|HOSTS,
                                         max_calls=0,max_bytes=32000000)
    service.configure(prior,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+(q.until-time.monotonic())/2)
    service.resting=resting
    from ops.cloud import historical_catalogue as catalogues, historical_inputs
    prior_sets=prior.get('source_sets',[])
    recovered_sources=historical_inputs.recover(store,[source.get('competition_archive'),*prior_sets],work/'previous-captures')
    catalogues_by_key=catalogues.index([ROOT/'.cloud'])
    team_refs=catalogues.team_index([ROOT/'.cloud'])
    comparisons={}
    ledger=[]
    from ops.cloud.historical_membership import profile_batches,linked_profiles
    batches=[]
    prior_profiles={}
    for path in sorted((ROOT/'.cloud').glob('**/senior-directory.json')):
        prior_profiles.update(load(path))
    if prior.get('control_folder'):
        path=(root/prior['control_folder']/'senior-directory.json').resolve()
        if not path.is_relative_to(root.resolve()) or sha(path)!=prior['sidecars']['senior-directory.json']:
            raise ValueError('PRIOR_DIRECTORY_DIGEST')
        prior_profiles.update(load(path))
    import time
    from ops.cloud import historical_allocation as pool
    leads_file=root/'historical-reviewed-reports.json'
    sources=load(leads_file) if leads_file.is_file() else {}
    from ops.cloud import historical_national as nt
    baseline=previous_scope(handoff,prior,root,initial)
    profile_work={pid:list(items) for pid,items in groups.items()}
    with closing(sqlite3.connect(candidate)) as scan:
        for key,freeze in freezes.items():
            if key not in rows or rows[key]['data_accepted']:continue
            w=freeze['unit']
            ids=list(map(int,freeze['player_ids']))
            required={int(m[1]) for m in baseline.get(key,{}).get('missing',[])
                      if len(m)==2 and m[0]=='PLAYER_HISTORY_REQUIRED'}
            for pid in ids:
                if pid in required or not scan.execute("""SELECT 1 FROM international_appearances a JOIN international_matches m USING(match_id)
                    JOIN football_teams t ON t.team_key=a.represented_team_key WHERE player_id=? AND t.level='SENIOR'
                    AND madrid_date>=? AND madrid_date<?""",(pid,w['start'],w['end_exclusive'])).fetchone():
                    demands=profile_work.setdefault(str(pid),[])
                    if not any(d['unit']==key for d in demands):
                        demands.append(dict(unit=key,date=w['start']))
            for label,level in scan.execute("""SELECT DISTINCT t.display_name,t.level FROM football_teams t
                    JOIN international_appearances a ON t.team_key=a.represented_team_key JOIN international_matches m USING(match_id)
                    WHERE m.madrid_date>=? AND m.madrid_date<? AND a.player_id IN ("""+','.join('?' for _ in ids)+')',
                    [w['start'],w['end_exclusive'],*ids]):
                sources.setdefault('national',{}).setdefault('seasons',[]).extend(nt.calendar_work(label,level,w['start'],w['end_exclusive']))
        addressable=linked_profiles(scan,profile_work)
        budget_preview=allocation_work(q.tasks,catalogue_work(catalogues.requests(scan,matrix['units']),catalogues_by_key,stage['parser']))
    from ops.cloud import historical_sky_replay as sky, historical_material_index as packs
    from ops.cloud import historical_squad_material as squads
    spec=load(root/'historical-replay-inputs.json') if (root/'historical-replay-inputs.json').exists() else {}
    archive_index=squads.index(ROOT/'.cloud')
    bundle_refs=packs.references(root,track,spec,initial)
    hints=packs.unpack(root,bundle_refs,work,archive_index)
    with closing(sqlite3.connect(candidate)) as scan:
        scan.row_factory=sqlite3.Row
        sky_jobs=sky.routes(scan,match_targets(baseline),archive_index,hints)
        for mid,_,why in (handoff.get('latest_delivery') or {}).get('national_replay',{}).get('sky',{}).get('review',[]):
            if mid in sky_jobs and 'NO_EXACT_SOURCE_TEAM_LABEL_CERTIFICATE' in why:
                sky_jobs[mid]['repair_labels']=True
    event_refs=[dict(url=r['url'],sha256=r['sha256'],event=r['native']) for items in hints.values()
                for r in items if r['url'].startswith('https://www.bundesliga.com/')]
    if sources and sky_jobs:
        preferred=sources.get('diagnostic_units') or []
        def sky_order(mid):
            requests=sky_jobs[mid]['requests']
            return (-len(requests),
                    min((i for i,key in enumerate(preferred) if any(x[3]==key for x in requests)),default=len(preferred)),mid)
        sky_jobs={mid:sky_jobs[mid] for mid in sorted(sky_jobs,key=sky_order)}
        sources['sky_jobs']=sky_jobs
    remaining_profiles=nt.due_profiles(addressable,prior_profiles,time.time())
    national_requests=nt.discover(sources.get('national',{}),sources)
    report_only=[u for u in national_requests if not u.startswith('extract:')]
    report_urls=set(report_only)|{x['url'] for x in sources.get('sheets',[])}|set(sources.get('single_finals',[]))
    report_urls.update(sources.get('club_profiles',[]))
    report_urls.update(x[role] for x in sources.get('fixtures',[]) for role in ('result','clock'))
    waiting=prior.get('report_windows',0)
    previous_reports={url:retry_record(r) for url,r in prior.get('reviewed_sources',{}).items()}
    report_urls.update(d['url'] for d in prior.get('calendar_children',[]))
    pending_reports={url for url in report_urls if request_due(previous_reports.get(url),time.time())}
    targeted=collection.profile_demand(remaining_profiles,baseline)
    budget_preview=list(budget_preview)
    resting.update(collection.active_routes(previous_yield,pending_reports,targeted,sky_jobs,budget_preview,
                   set(spec.get('leads',[]))-set(prior.get('squad_leads',{}))))
    live_profiles=profile_window(targeted,remaining_profiles,pending_reports,resting,service.holds)
    live_urls={url for url in pending_reports if collection.family(url) not in resting}
    slots=collection.allocation(service.deadline,live_profiles,live_urls,{} if 'sky' in resting else sky_jobs,
                                budget_preview,waiting,time.time())
    service.client.budget=slots['transport_capacity']
    slots.update(targeted_profiles=len(targeted),survey_profiles=len(remaining_profiles)-len(targeted))
    if live_profiles and slots['profile']:
        with closing(sqlite3.connect(candidate))as conn:
            # Rank shared dated obligations first. Distance only resolves ties.
            from ops.cloud import historical_allocation as pool
            distances={k:sum(v['national']['missing'].values()) for k,v in prior.get('plans',{}).items()}
            ordered_profiles=pool.profile_order(live_profiles,distances,baseline)
            service.profile_limit=slots['profile']
            limited={pid:live_profiles[pid] for pid in ordered_profiles}
            end=service.deadline
            moment=time.monotonic()
            service.deadline=moment+slots['profile_share']*max(0,end-moment)
            service.profile_bytes=slots['profile_share']*service.max_bytes
            try:
                recovered,batches=profile_batches(conn,limited,source.get('directory_archives',{}),
                             store,work,service,handoff,receipt.release_id)
            finally:service.deadline=end
        for pid in list(recovered):
            if recovered[pid].get('reason')=='BUDGET_EXHAUSTED':del recovered[pid]
        for pid,v in recovered.items():
            v['attempts']=prior_profiles.get(pid,{}).get('attempts',0)+int(bool(v.get('target_requests')))
            if v['attempts']>=3 and v['status']=='RETRY':v['status']='EXHAUSTED'
        prior_profiles.update(recovered)
    write(work/'senior-directory.json',prior_profiles)
    config['profile_directory']=str(work/'senior-directory.json')
    profiles.update({'fm:'+pid:r for pid,r in prior_profiles.items() if pid in groups})
    def offer(t,data=None):
        pending.append(t)
        material[t['task_id']]=data
    def discover():
        while pending:yield reopen(pending.pop())
    def persist(queue):
        write(work/'queue.json',queue.snapshot())
    panel_review=[]
    def find(t):
        retained=[]
        for unit,mid,club,p in tasks(db,matrix):
            if archive:
                token=p['report_sha256']
                offer(task('RESTORE_MINUTES',[mid,club,token],[p,archive,stage['parser']],unit,1,[token]),(mid,club,p))
        for unit,r in rows.items():
            if r['data_accepted'] or r['source_ready']:continue
            w=unit_window(r)
            for mid, in db.execute("""SELECT DISTINCT match_id FROM player_match_minutes JOIN matches USING(match_id)
                    WHERE club_id=? AND local_date>=? AND local_date<? AND minutes IS NULL""",
                    (w['club_id'],w['start'],w['end_exclusive'])):
                options={s['sha256']:s for s in alternatives(db,mid,w['club_id'])}
                for src in packs.roster_sources(db,mid,w['club_id'],hints,panel_review):
                    if src['provider']=='PSG':options[src['sha256']]=src
                    else:options.setdefault(src['sha256'],src)
                for token,src in options.items():
                    if token in archive_index[0]:cache[token]=archive_index[0][token]
                    retained.append((unit,mid,w['club_id'],src))
        absent={src['sha256'] for _,_,_,src in retained}-cache.keys()
        if absent:cache.update(index_bodies(ROOT/'.cloud',absent))
        for unit,mid,club,src in retained:
            offer(retained_task(mid,club,src,stage['parser'],unit,cache),(mid,club,src))
        for pid,items in groups.items():
            evidence=[v for v in profiles.values() if str(v['task']['player'])==pid]
            identity=[list(r) for r in db.execute('SELECT * FROM verified_identity_links WHERE player_id=? ORDER BY provider,provider_player_id',(int(pid),))]
            management=sorted(digest(list(r))for r in db.execute('SELECT * FROM club_management_events WHERE player_id=?',(int(pid),)))
            offer(task('RESOLVE_MEMBERSHIP',pid,[identity,management,items,[(v['status'],v.get('sha256')) for v in evidence],stage['membership']],
                       priority=4 if len({x['unit']for x in items})>1 else 5,refs=[v['sha256']for v in evidence if 'sha256'in v]),(items,evidence))
        return Result(details=dict(obligations=sum(map(len,groups.values())),entities=len(groups)))
    def recover(t):
        mid,club,p=material[t['task_id']]
        if not db.execute('SELECT 1 FROM player_match_minutes WHERE match_id=? AND club_id=? AND minutes IS NULL',(mid,club)).fetchone():
            return Result('RETIRED')
        if 'report_sha256' in p:
            if 'pdf' not in stage:stage['pdf']=unpack_reports(store,archive,work)
            path=stage['pdf']/(p['report_sha256']+'.pdf')
            handler=apply_side
        else:
            path=cache.get(p['sha256'])
            handler=match_side
        if not path or not path.exists():return Result('BLOCKED',details={'reason':'MISSING_RETAINED_SOURCE'})
        body=path.read_bytes()
        delta=handler(db,mid,club,p,body)
        n=db.total_changes
        check(not handler(db,mid,club,p,body) and n==db.total_changes,'NON_IDEMPOTENT_MINUTES')
        item=dict(match=mid,club=club,provider=p.get('provider','UEFA'),via=p.get('via','REPORT'),rows=len(delta),
                  minutes=sum(x[1]for x in delta),proof=t['evidence_refs'][0])
        if p.get('unlinked_unused_panel'):
            item['unlinked_unused_panel']=[r['provider_key'] for r in p['unlinked_unused_panel']]
        if p.get('ordered_clubs'):item['ordered_clubs']=p['ordered_clubs']
        if p.get('panel_exception') and delta:
            item['panel_exception']=p['panel_exception']
            track.setdefault('panel_exceptions',{}).setdefault(mid,{})[str(club)]=dict(
                source=p.get('report_sha256') or p['sha256'],issue=p['panel_exception'],state='OPEN')
        if delta:
            item['player_facts']=[[str(pid),minutes,db.execute(
                'SELECT participation_status FROM player_match_minutes WHERE match_id=? AND club_id=? AND player_id=?',
                (mid,club,pid)).fetchone()[0]] for pid,minutes in delta]
        changes.append(item)
        return Result(facts=len(delta),details=item)
    def membership(t):
        items,evidence=material[t['task_id']]
        if not evidence:return Result('BLOCKED',details=dict(reason='NO_VERIFIED_DIRECTORY_LINK'))
        additions=[]
        errors=[]
        held=[]
        for v in evidence:
            if v['status']!='FOUND':continue
            # A held date must not roll back verified facts on unrelated dates.
            for unit,day in sorted({(x['unit'],x['date']) for x in items}):
                db.execute('SAVEPOINT adapter')
                try:additions.extend(apply_periods(db,v,[dict(unit=unit,date=day)]))
                except Hold as e:
                    db.execute('ROLLBACK TO adapter')
                    errors.append(str(e))
                    held.append(dict(unit=unit,date=day,reason=str(e),source=v.get('sha256'),periods=getattr(e,'periods',None),
                                     anchors=getattr(e,'anchor_dates',None)))
                finally:db.execute('RELEASE adapter')
        events.extend(additions)
        severe=next((e for e in errors if 'CONFLICT' in e),None)
        blocker=severe or next((e for e in errors if 'OVERLAPPING' in e),None)
        status=('CONFLICT' if severe else 'BLOCKED' if blocker else 'DONE' if additions else
                'RETRY' if any(v['status']=='RETRY'for v in evidence) else 'EXHAUSTED')
        return Result(status,facts=len(additions),details=dict(events=additions,holds=errors,
            held_dates=held,reason=blocker,records=[v['status']for v in evidence]))
    def transfer(t):
        from ops.cloud.historical_membership import close_exact
        hold=material[t['task_id']]
        r=resolve(db,source,[hold],proof['source'],work,transfer_service)
        for item in r['events']:
            if item['player']==hold['player_id'] and item['club']==hold.get('club_id') and hold.get('obligation_type')=='LOAN_OUT':
                audit['management_holds']=list(close_exact(audit['management_holds'],hold,item['start'],item['end_exclusive']))
        return Result('DONE' if r['events'] else 'BLOCKED',facts=sum(x['added']for x in r['events']),details=r)
    def guarded(fn):
        def execute(t):
            db.execute('SAVEPOINT typed_task')
            try:return fn(t)
            except (Hold,ParseError,PdfReadError) as e:
                db.execute('ROLLBACK TO typed_task')
                return Result('CONFLICT' if 'CONFLICT' in str(e) else 'BLOCKED',details=dict(reason=str(e)[:120]))
            finally:db.execute('RELEASE typed_task')
        return execute
    # Reconstruct handlers from current canonical entities even when the inventory is unchanged.
    dormant=q.tasks
    q.tasks={}
    def reopen(t):
        job=resume(t,dormant)
        if job['task_type'].endswith('_SOURCE'):
            from ops.cloud.historical_allocation import score,detail_priority
            data=material.get(t['task_id'])
            targets=data[1] if data else []
            job['priority']=score(detail_priority(t['priority'],t['task_type'],job.get('windows',0)),max(len(targets),t.get('reuse',1)),
                t.get('distance',6),job.get('windows',0),job['attempts'],time.time()-job.get('waiting_since',time.time()))
        return job
    # Independent official admission is separate from provider acquisition. Resume from
    # the published responses even when the acquisition task has already terminated.
    from ops.cloud import historical_allocation as allocation
    replay_store=EvidenceStore(work/'squad-replay')
    offline=SourceService(replay_store,'squad-replay',set(),max_calls=0)
    prior_leads=prior.get('squad_leads',{})
    leads=dict(prior_leads)
    replay_stats={}
    def squad_lead_refs():
        return [(u,x['sha256']) for u,x in leads.items() if x.get('sha256')]
    with closing(sqlite3.connect(candidate)) as scan:
        scan.row_factory=sqlite3.Row
        for key,row in rows.items():
            if not row['source_ready'] and not row['data_accepted']:
                _,replay_stats[key]=squads.discover(scan,row,archive_index,offline,squad_lead_refs())
    ceiling=slots['review']
    needed=any(not d.get('verified') and d['located']<d['rows'] for s in replay_stats.values() for d in s['details'])
    if needed and 'club' not in resting:
        for url in spec.get('leads',[]):
            if not any(url in d['sources'] and not d.get('verified') and not d['errors'] for s in replay_stats.values() for d in s['details']):continue
            if url in leads or service.client.calls>=ceiling:continue
            req=squads.sky_request(url,True)
            acquired=service.acquire(req)
            if acquired.outcome=='BUDGET_EXHAUSTED':break
            leads[url]=dict(status=acquired.outcome)
            if acquired.outcome=='FOUND':
                a=acquired.artifact
                leads[url]['sha256']=a.content_sha256
                archive_index[0][a.content_sha256]=work/'hops'/a.locator
                archive_index[1][a.content_sha256][url]=asdict(a)
            ledger.append(dict(request=asdict(req),obligations=[],cached=False,reason=acquired.reason,
                outcome=acquired.outcome,artifact=asdict(acquired.artifact) if acquired.artifact else None,observation=None))
            if acquired.outcome in ('ACCESS_RESTRICTED','ROBOTS_DISALLOWED','RATE_LIMITED'):break
    source_clock=time.monotonic()
    with closing(sqlite3.connect(candidate)) as scan:
        ordered_children=nt.prioritize_children(scan,prior.get('calendar_children',[]),baseline,
                                                freezes,sources.get('diagnostic_units'))
    history,directory_diff,fresh_children=[],[],[]
    def expand_calendar(by_url,locate):
        with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as scan:
            profiles_found,reports=nt.inspect_routes(national_requests,by_url,locate,scan)
            history.extend(profiles_found)
            directory_diff.extend(reports)
            bound=scan.execute("""SELECT match_id,provider_match_id FROM international_match_provider_ids
                                  WHERE provider='11v11'""")
            due=nt.calendar_children(reports,{**previous_reports,**by_url},bound)
            old_urls={r['url'] for r in ordered_children}
            new=[d for d in due if d['url'] not in old_urls and request_due(previous_reports.get(d['url']),time.time())]
            fresh_children.extend(nt.prioritize_children(scan,new,baseline,freezes,sources.get('diagnostic_units')))
        if fresh_children:resting.discard('calendar')
        return fresh_children
    reviewed,exceptional=collect(sources,service,ROOT/'.cloud',
                                 dict(prior,calendar_children=ordered_children),ledger,work,ceiling,
                                 bodies=archive_index[0],expand=expand_calendar)
    source_seconds=round(time.monotonic()-source_clock,3)
    scope_evidence=[*exceptional['by_url'].values(),*event_refs]
    # Opening a minutes obligation must not hide the remaining catalogue gaps.
    tracked=set(prior.get('directory_units',[]))|{k for k,v in prior.get('checks',{}).items() if v.get('unknown')==0}
    tracked.update(k for k,r in rows.items() if not r['data_accepted'] and not r['source_ready'])
    fifa=catalogues.retained_fifa(ROOT/'.cloud')
    def consume_details(db,available):
        if not available:return
        for key,row in rows.items():
            if row['data_accepted'] or row['source_ready'] or key not in tracked:continue
            for gap in catalogues.compare(db,row,catalogues_by_key)['missing_from_candidate']:
                f=gap['fixture']
                detail=available.get(f['url'])
                if not detail:continue
                refs=[gap['source']['sha256'],detail[1]['content_sha256']]
                if f['provider_match_id'] in reviewed:gap=dict(gap,reviewed=reviewed[f['provider_match_id']])
                fixture_dependencies=[gap,refs,sha(Path(catalogues.__file__)),stage['parser'],
                        fifa if str(f['competition_key'])=='78' else [],
                        sorted(r[0]for r in db.execute('SELECT evidence_json FROM canonical_fixture_sources s '
                            'JOIN canonical_field_values k USING(match_id) WHERE k.field=? AND json_extract(k.value_json,?)=? '
                            'AND s.domain=?',('kickoff','$',catalogues.instant(f['kickoff']),'CLUB')))]
                offer(task('VERIFY_IDENTITY',f['url'],fixture_dependencies,key,2,refs),(row,gap,detail))
        q.run(discover,dict(VERIFY_IDENTITY=admit_gap),persist)

    def current_sheets(db,r,w):
        return [list(v) for v in db.execute("""SELECT m.competition_id,m.match_id,count(*),sum(s.role='starters'),
                     sum(p.minutes is null),sum(p.match_id is null) FROM matches m LEFT JOIN squad_observations s
                     ON s.match_id=m.match_id AND s.club_id=? LEFT JOIN player_match_minutes p
                     ON p.club_id=s.club_id AND p.match_id=m.match_id AND p.player_id=s.player_id
                     WHERE ? IN (m.home_id,m.away_id) AND local_date>=? AND local_date<? GROUP BY 1,2 ORDER BY 1,2""",
                     (r['club_id'],r['club_id'],w['start'],w['end_exclusive']))]

    promotions=[]
    additions=[]
    reviews=[]
    lookup={}
    def capture(token):
        if len(token)!=64 or any(c not in 'abcdef0123456789'for c in token):
            raise RuntimeError('INVALID_CAPTURE_DIGEST')
        if token in archive_index[0]:return archive_index[0][token]
        if token not in lookup:
            lookup[token]=next((ROOT/'.cloud').rglob(token+'.response'),None)
        if lookup[token] and not lookup[token].resolve().is_relative_to((ROOT/'.cloud').resolve()):
            raise RuntimeError('CAPTURE_PATH_OUT_OF_SCOPE')
        return lookup[token]
    def admit_gap(t):
        row,entry,detail=material[t['task_id']]
        try:
            value=catalogues.replay_gap(db,row,entry,catalogues_by_key,detail,capture,work/t['task_id'],fifa=fifa)
        except (ValueError,ParseError,KeyError,TypeError,IndexError) as exc:
            reason=str(exc)[:200]
            reviews.append(dict(unit=t['unit'],match=t['entity'],reason=reason,
                                directory_check=getattr(exc,'directory_check',None)))
            return Result('CONFLICT' if 'CONFLICT' in reason else 'BLOCKED',details=reviews[-1])
        value['unit']=t['unit']
        additions.append(value)
        return Result(facts=1+value['new_player_match_rows'],details=value)
    with closing(sqlite3.connect(candidate)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN')
        old=dimensions(db)
        from ops.cloud.historical_national_sheet import recover as national_replay
        from ops.cloud.historical_coverage import proof_rows
        nt_start=time.monotonic()
        prior_national=nt.totals(db)
        verified=[]
        # Routes were inspected on this same candidate, before any write.
        requested={}
        minute_check=[]
        dates=set()
        dated_audit=dict(verified=[],held=[])
        for key,row in rows.items():
            if not row['source_ready'] or row['data_accepted']:continue
            pre=proof_rows(db,freezes[key])
            for kind,*values in pre['missing']:
                if kind!='POSITIVE_PARTICIPATION_MINUTES':continue
                pid,team,mid,day=values[0]
                current_fact=db.execute("""SELECT a.participation_status,a.minutes,a.evidence_scope,
                    (SELECT count(*) FROM international_fact_evidence e
                     WHERE e.match_id=a.match_id AND e.player_id=a.player_id AND e.accepted=1)
                    FROM international_appearances a WHERE a.player_id=? AND a.match_id=?""",(pid,mid)).fetchone()
                minute_check.append([key,str(pid),mid,day,list(current_fact or [])])
            dates.update((int(x[1]),x[2],x[3]) for x in pre['missing'] if x[0]=='VERIFY_TEAM_INTERVAL')
            for group,pids in pre['sheet_requests']:
                requested.setdefault(tuple(group),set()).update(pids)
        recovered_national,held_national=national_replay(db,sorted(requested.items()),exceptional['reports'],capture,dates,dated_audit,verified)
        folder=sources.get('national',{}).get('extract_folder')
        if folder:
            base=(root/folder).resolve()
            check(base.is_relative_to((root/'reports/historical').resolve()),'EXTRACT_LOCATION')
            history.extend(nt.extract_profiles(base,work,national_requests))
            config['survey_refs']=nt.survey_archive(sources['national'],base,work)
            from ops.cloud.historical_scope_policy import review_index
            config['scope_reviews']=review_index(sources['national'],base,work)
        scope={key:freeze for key,freeze in freezes.items() if key in rows and not rows[key]['data_accepted']}
        active_history,retired=partition_profiles(history,rows,handoff['accepted_snapshots'])
        observed=nt.produce(db,verified,scope,active_history)
        observed['archived_profile_inputs']=retired
        routed={**prior.get('reviewed_sources',{}),**exceptional['by_url']}
        zones=sources.get('national',{}).get('venue_zones',{})
        careers=[record for record in history if record.get('kind')=='career']
        observed['child_details']=nt.consume_children(db,directory_diff,routed,capture,zones,scope,careers,required=baseline)
        if any(d['status']=='BOUND' for d in observed['child_details']):
            new_matches={d['match'] for d in observed['child_details'] if d['status']=='BOUND'}
            additions_by_team={}
            for key,freeze in scope.items():
                for group,pids in proof_rows(db,freeze)['sheet_requests']:
                    if group[1] in new_matches:additions_by_team.setdefault(tuple(group),set()).update(pids)
            if additions_by_team:
                more,held_more=national_replay(db,sorted(additions_by_team.items()),exceptional['reports'],capture)
                recovered_national.extend(more)
                held_national.extend(held_more)
                for group,people in additions_by_team.items():
                    requested.setdefault(group,set()).update(people)
                extra_jobs=sky.routes(db,[dict(match=m,requests=[]) for m in sorted(new_matches)
                                         if m not in sky_jobs],archive_index,hints)
                sky_jobs.update(extra_jobs)
        def sky_bytes(token):
            path=archive_index[0].get(token) or capture(token)
            if not path or sha(path)!=token:raise ValueError('SKY_MISSING_CAPTURE')
            return path.read_bytes()
        # Use only still-open panel obligations, after all official positive evidence.
        # Reuse exact archived panels without creating discovery requests for completed gaps.
        archived_ids={m for m,items in hints.items() if any('skysports.com/' in x['url'] for x in items)}
        if archived_ids:
            retained_jobs=sky.routes(db,[dict(match=m,requests=[]) for m in sorted(archived_ids-set(sky_jobs))],
                                     archive_index,hints)
            sky_jobs.update({m:t for m,t in retained_jobs.items() if any(x.get('token') for x in t['refs'].values())})
        sky_rows,sky_review=sky.replay(db,sky_jobs,requested,held_national,verified,sky_bytes,scope=scope)
        closed={(mid,pid) for mid,pid,_ in sky_rows}
        held_national=[r for r in held_national if not (isinstance(r,list) and len(r)==3 and (r[0],r[1]) in closed)]
        recovered_national.extend(sky_rows)
        sheet_facts=[list(db.execute("""SELECT participation_status,minutes FROM international_appearances
                        WHERE match_id=? AND player_id=?""",(mid,pid)).fetchone()) for mid,pid,_ in recovered_national]
        config['annual_refs']=nt.annual_refs(db,national_requests,exceptional['by_url'],capture)
        national_matches,national_delta,national_minutes=nt.increment(db,prior_national)
        check(national_delta==len(recovered_national)+len(observed['accepted']),'NATIONAL_ROW_DIFFERENCE')
        replay=nt.produce(db,verified,scope,active_history)
        again=nt.consume_children(db,directory_diff,routed,capture,zones,scope,careers,required=baseline)
        check(not any(x['status']=='BOUND' for x in again) and not replay['accepted'] and nt.increment(db,prior_national)==[national_matches,national_delta,national_minutes],
              'NON_IDEMPOTENT_NATIONAL_REPLAY')
        observed.update(replayed=len(replay['verified']),directories=directory_diff,
                        seconds=round(time.monotonic()-nt_start,3),source_seconds=source_seconds)
        resolved={}
        for mid,pid,role,mins in replay['verified']:
            row=db.execute("""SELECT a.participation_status,a.minutes,e.evidence_id FROM international_appearances a
                JOIN international_fact_evidence e USING(match_id,player_id)
                WHERE a.match_id=? AND a.player_id=? AND e.accepted=1 ORDER BY e.evidence_id LIMIT 1""",(mid,pid)).fetchone()
            if row and row[0]==role and row[1]==mins:resolved[mid,pid]=tuple(row)
        config['national_holds']=nt.issues(db,scope,[*held_national,*observed['held']],resolved)
        observed['issues']=config['national_holds']
        receipt('national-replay',matches=national_matches,rows=national_delta,minutes=national_minutes,
                replayed=observed['replayed'],profiles=len(observed['profiles']),held=len(observed['held']))
        prior_count=db.execute('SELECT COUNT(*) FROM matches').fetchone()[0]
        available=catalogues.retained_details(ROOT/'.cloud')
        consume_details(db,available)
        first=dimensions(db)
        check(db.execute('SELECT COUNT(*) FROM matches').fetchone()[0]-prior_count==len(additions)
              and [first[i]-old[i] for i in range(3)]==[sum(r['new_player_match_rows'] for r in additions),
              sum(r['numeric_rows']+r['unused_verified'] for r in additions),
              sum(r['minutes'] for r in additions)],'CATALOGUE_DIFFERENCE')
        if additions:
            # Do not reuse the previous scope when the new match still has unknown minutes.
            for key in {r['unit']for r in additions}:
                rows[key]['unknown_minutes']+=sum(v['unknown']for v in additions if v['unit']==key)
        inventory=task('DISCOVER_GAPS','matrix',[initial,stage,source.get('profiles'),archive])
        if inventory['task_id'] in dormant and reopen(inventory)['status']=='DONE':
            q.offer(reopen(inventory))
            find(inventory)
        else:q.offer(inventory)
        for hold in audit.get('management_holds',[]):
            if all(hold.get(k) for k in ('player_id','club_id','obligation_type','applicable_interval','evidence_binding')):
                offer(task('VERIFY_IDENTITY',digest(hold),[hold,source['candidates'],stage['membership']],priority=3),hold)
        q.run(discover,dict(DISCOVER_GAPS=find,VERIFY_IDENTITY=lambda t:admit_gap(t) if t['unit'] else guarded(transfer)(t),RESTORE_MINUTES=guarded(recover),RESOLVE_MEMBERSHIP=guarded(membership)),persist)
        after,remaining=all_dependencies(db)
        last=dimensions(db)
        check([last[i]-first[i]for i in range(3)]==[0,sum(x['rows']for x in changes),sum(x['minutes']for x in changes)],'INCREMENT_MISMATCH')
        check(not db.execute('PRAGMA foreign_key_check').fetchone(),'BROKEN_FOREIGN_KEY')
    inspect(candidate)
    refresh_matrix(matrix,candidate)
    current=sha(candidate)
    receipt('historical-increment',rows=last[1]-old[1],matches=len(additions),events=len(events),minutes=last[2]-old[2])
    # A continuation restores the same parent once. Subsequent work reads committed facts.
    audit.setdefault('verified_intervals',[]).extend(events)
    for key in after:
        if before[key]!=after[key] and key in audit['verified_reviews']:
            audit.setdefault('invalidated_reviews',{})[key]=audit['verified_reviews'].pop(key)
    policy=load(root/'historical-software.json')['versions'][software].get('acceptance')
    with closing(sqlite3.connect(candidate)) as db:
        db.row_factory=sqlite3.Row
        for key,r in rows.items():
            if r['data_accepted']:continue
            if r['source_ready']:
                record=assess(db,r,freezes[key],after[key],config,software,policy,current)
                plans[key]=record
                offer(task('VERIFY_NATIONAL_SCOPE',key,record['dependency'],key,6),record)
            else:
                w=unit_window(r)
                counts=current_sheets(db,r,w)
                proof=source.get('fixture_certificates',{}).get(key)
                offer(task('VERIFY_FIXTURE_SCOPE',key,[counts,proof,r['unknown_minutes']],key,6),(counts,proof))
    def fixture(t):
        from ops.cloud.historical_delivery import verify_foundation
        lines,binding=material[t['task_id']]
        key=t['unit']
        row=rows[key]
        missing=[]
        for line in lines:
            gap=track.get('panel_exceptions',{}).get(line[1],{}).get(str(row['club_id']))
            if gap and gap['state']=='OPEN':missing.append(gap['issue']['reason']+':'+line[1])
        if row['unknown_minutes']:missing.append('UNKNOWN_MINUTES')
        if not lines or any(x[3]!=11 or x[5] for x in lines):missing.append('INCOMPLETE_SHEET')
        if not binding and not missing:
            diff=comparisons[key]
            if diff['missing_from_candidate']:missing.append('MISSING_FIXTURES')
            if diff['conflicts']:missing.append('FIXTURE_IDENTITY_OR_SCORE')
            if diff['unverified']:missing.append('OPEN_COMPETITION_SCOPE')
            if diff['unmatched_canonical']:missing.append('UNMATCHED_CANONICAL_FIXTURE')
        checks[key]=dict(fixtures=len(lines),missing=missing,unknown=row['unknown_minutes'])
        if missing:return Result('BLOCKED',details=checks[key])
        target=work/t['task_id']
        target.mkdir()
        if binding:
            report,verdict=verify_foundation(store,dict(binding,unit=key),row,candidate,target)
        else:
            from ops.cloud.historical_delivery import admit_foundation
            try:
                verdict=catalogues.replay_package(candidate,row,comparisons[key],catalogues_by_key,target)
            except (KeyError,ValueError)as exc:
                checks[key]['missing'].append(str(exc)[:140])
                return Result('BLOCKED',details=checks[key])
            bundle=target/'foundation-evidence.tar.gz'
            token=sha(bundle)
            path=target/('foundation-'+token+'.tar.gz')
            bundle.rename(path)
            if store.head()[0]!=parent:raise ValueError('HISTORICAL_WRITER_CHANGED')
            assets=store.api('GET',store.base+'/releases/'+str(receipt.release_id)+'/assets?per_page=100')
            remote=next((a for a in assets if a['name']==path.name),None) or store.upload(receipt.release_id,path)
            ref=dict(id=remote['id'],name=path.name,size=path.stat().st_size,sha256=token)
            replay=target/'remote'
            replay.mkdir()
            report,verdict=verify_foundation(store,dict(unit=key,foundation_evidence=ref,
                    expected_freeze_sha256=verdict['population']['freeze_sha256']),row,candidate,replay)
        promotions.append(report)
        freeze=verdict['population']
        write(target/('freeze-'+freeze['freeze_sha256']+'.json'),freeze)
        track.setdefault('promoted_freezes',{})[key]=freeze
        with closing(sqlite3.connect(candidate))as fresh:
            fresh.row_factory=sqlite3.Row
            units,pending_people=dependents(fresh,[row],{key:freeze},{})
            freezes[key]=freeze
            after.update(units)
            for pid,value in pending_people.items():
                remaining.setdefault(pid,dict(dates=[]))['dates'].extend(value['dates'])
            plans[key]=assess(fresh,row,freeze,after[key],config,software,policy,current)
        offer(task('VERIFY_NATIONAL_SCOPE',key,plans[key]['dependency'],key,6),plans[key])
        return Result(promoted=1,details=checks[key])
    def national(t):
        record=material[t['task_id']]
        if t['unit'] not in planned:
            plan_tasks(t['unit'],record)
        return Result('BLOCKED' if record['missing'] else 'DONE',details=dict(missing=record['missing']))
    def compile_plan(t):
        from ops.cloud.historical_acceptance import compile_acceptance_plan
        record=material[t['task_id']]
        if record['status']!='READY_TO_COMPILE':return Result('BLOCKED',details=dict(reason=record['status']))
        key=t['unit']
        planfile=compile_acceptance_plan(record,candidate,freezes[key],work)
        offer(task('RUN_AUDIT',key,[record['dependency'],current],key,8),planfile)
        return Result(details=dict(plan=sha(planfile)))
    review_log=[]
    followups={}
    def review(t):
        nonlocal current,after,remaining,national_delta,national_minutes
        from ops.cloud.historical_delivery import runtime_report
        from ops.cloud.historical_coverage import adopt,next_review
        from ops.cloud.historical_acceptance import compile_acceptance_plan
        key=t['unit']
        path=material[t['task_id']]
        seen=set()
        for number in range(1,4):
            if plans[key]['source_sha256']!=current or plans[key]['status']!='READY_TO_COMPILE':
                return Result('BLOCKED',details=dict(reason='REBUILD_DEPENDENCY',unit=key))
            seen.add(current)
            item=dict(unit=key,round=number,source=current)
            review_log.append(item)
            clock=time.monotonic()
            try:
                result,out,requests=runtime_report(candidate,matrix,key,handoff,config,path.parent/'review.json',
                      dict(dependency=plans[key]['dependency']),receipt,number,frozen=freezes[key],registrations=roles if key==registered else None)
                item.update(audit=result['audit'],followup=result['audit_followup'],seconds=round(time.monotonic()-clock,3))
                followups[key]=requests
                if out==candidate:
                    if not result['audit'].get('stages'):return Result('BLOCKED',details=item)
                    break
                try:
                    item['adopted']=adopt(candidate,out,current,load(path.parent/'adjudication-private.json'))
                finally:
                    if out.resolve()==(path.parent/'audit-input.sqlite').resolve():out.unlink(missing_ok=True)
            except (ValueError,sqlite3.Error,OSError) as exc:
                item['error']=str(exc)[:160]
                return Result('BLOCKED',details=item)
            previous=current
            current=sha(candidate)
            inspect(candidate)
            refresh_matrix(matrix,candidate)
            with closing(sqlite3.connect(candidate)) as live:
                live.row_factory=sqlite3.Row
                after,remaining=all_dependencies(live)
                _,national_delta,national_minutes=nt.increment(live,prior_national)
                for k,oldplan in list(plans.items()):
                    if rows[k]['data_accepted']:continue
                    fresh=assess(live,rows[k],freezes[k],after[k],config,software,policy,current)
                    if fresh['dependency']!=oldplan['dependency']:item.setdefault('invalidated',[]).append(k)
                    plans[k]=fresh
            item['outcome']=next_review(previous,current,seen,number)
            if item['outcome']!='RECOMPILE' or plans[key]['status']!='READY_TO_COMPILE':
                return Result('BLOCKED',details=item)
            path=compile_acceptance_plan(plans[key],candidate,freezes[key],work)
        else:return Result('BLOCKED',details=dict(reason='BOUNDED_REVIEW'))
        from ops.cloud.historical_coverage import stable_receipt
        try:
            stable=stable_receipt(load(path.parent/'audit-private.json'),plans[key]['dependency'],freezes[key]['freeze_sha256'])
        except ValueError as exc:return Result('BLOCKED',details=dict(reason=str(exc)))
        write(path.parent/'stable.json',stable)
        offer(task('RUN_ACCEPTANCE',key,[sha(path),sha(path.parent/'review.json')],key,9),path)
        return Result()
    def accept(t):
        from ops.cloud.historical_acceptance import independent
        key=t['unit']
        original=material[t['task_id']]
        if load(original)['source_sha256']!=current:return Result('BLOCKED',details=dict(reason='AUDIT_INPUT_CHANGED'))
        ok=independent(original,candidate,rows[key])
        if ok:
            sync_audit(rows[key],load(Path(rows[key]['acceptance_receipt'])),
                       load(original.parent/'review.json')['audit'],action())
        return Result('DONE' if ok else 'BLOCKED',promoted=int(ok))
    def search(t):
        request,targets=material[t['task_id']]
        if 'retained' not in stage:stage['retained']=retained_store(work)
        retained=stage['retained']
        acquired=retained.lookup(request)
        from ops.cloud.historical_queue import transport_count
        start_record=len(service.client.records)
        cached=acquired.outcome=='FOUND'
        if cached:
            artifact=hopstore.import_body(request,retained.read(acquired.artifact),acquired.artifact.metadata,acquired.artifact.authority)
            acquired,obs=service.observe(request,artifact)
        elif 'club' in resting and t['attempts'] and not t.get('audit_links') and t['status']!='RETRY':
            return Result('DEFERRED',details=dict(reason='NO_INCREMENT_TWO_WINDOWS',attempted=False))
        elif service.client.calls>=service.client.budget or service.bytes>=service.max_bytes:
            return Result('DEFERRED',details=dict(reason='REQUEST_BUDGET',attempted=False))
        else:acquired,obs=service.observe(request)
        sent=transport_count(service.client.records[start_record:])
        if acquired.outcome=='BUDGET_EXHAUSTED' and not sent:
            return Result('DEFERRED',details=dict(reason='REQUEST_BUDGET',attempted=False))
        if not cached and not sent:
            return Result('DEFERRED',details=dict(attempted=False,reason=acquired.reason or acquired.outcome))
        item=dict(request=asdict(request),obligations=targets,cached=cached,target_requests=sent,outcome=acquired.outcome,reason=acquired.reason,
                  artifact=asdict(acquired.artifact)if acquired.artifact else None,observation=asdict(obs)if obs else None)
        ledger.append(item)
        outcome='DONE' if obs else 'EXHAUSTED' if acquired.outcome in ('NOT_FOUND','ROBOTS_DISALLOWED','ACCESS_RESTRICTED') else 'RETRY'
        parsed=obs is not None and obs.outcome=='PARSED'
        if acquired.outcome=='FOUND' and not parsed:outcome='BLOCKED'
        if parsed and request.category!='match' and targets:
            links,held=bind_retained_hints(candidate,[item])
            from squad_pipeline.source_interface import SourceRequest
            for hint in links:
                req=SourceRequest('FotMob','match',hint['url'],'Exact historical fixture from retained player history',
                    expected_ids={'match':hint['provider_match_id']},context=hint['context'],policy='LIVE_ALLOWED')
                inputs=[asdict(req),[hint]]
                child=task('ACQUIRE_SOURCE',req.url,[[hint],stage['parser']],priority=9,refs=[request.url])
                child.update(inputs=inputs,inputs_sha256=digest(inputs))
                offer(child,(req,[hint]))
        if t.get('catalogue_gap'):
            detail=dict(outcome=acquired.outcome,cached=cached,target_requests=sent,parser=obs.outcome if obs else None)
            if acquired.artifact:detail['sha256']=acquired.artifact.content_sha256
            if obs and obs.outcome in ('PARSED','INCOMPLETE') and obs.native.get('sheets'):
                outcome,assessment=catalogues.gap_result(request,targets,obs.native)
                detail.update(assessment)
            elif obs:
                detail['reason']=obs.outcome
                detail['issues']=list(getattr(obs,'issues',None) or [])[:4]
            return Result(outcome,evidence=int(parsed and not cached and outcome!='CONFLICT'),details=detail)
        if request.category=='match' and obs and obs.outcome in ('PARSED','INCOMPLETE') and obs.native.get('sheets'):
            for hint in targets:
                for unit in hint_units(hint):
                    if (hint['match'],unit) not in active_pairs:continue
                    club=int(unit.split(':')[0])
                    src=dict(provider=request.provider,url=request.url,sha256=acquired.artifact.content_sha256,
                             via='DIRECTORY',path=acquired.artifact.locator)
                    child=task('PARSE_EVIDENCE',[hint['match'],club,src['sha256']],[src,stage['parser']],unit,9,[src['sha256']])
                    child.update(capture=asdict(acquired.artifact),source=src)
                    offer(child,(hint['match'],club,src,acquired.artifact))
        return Result(outcome,evidence=int(parsed and not cached),details=dict(outcome=acquired.outcome,cached=cached,target_requests=sent,
                       parser=obs.outcome if obs else None))
    def live_side(t):
        mid,cid,src,artifact=material[t['task_id']]
        with closing(sqlite3.connect(candidate))as live,live:
            live.row_factory=sqlite3.Row
            live.execute('PRAGMA foreign_keys=ON')
            if not live.execute('SELECT 1 FROM player_match_minutes WHERE club_id=? AND match_id=? AND minutes IS NULL',(cid,mid)).fetchone():
                if (mid,t['unit']) in active_pairs:
                    from ops.cloud.historical_queue import roster_comparison
                    from ops.cloud.historical_unit import artifact as restored_capture
                    ref=restored_capture(t['capture']) if isinstance(artifact,Path) else artifact
                    body=artifact.read_bytes() if isinstance(artifact,Path) else hopstore.read(artifact)
                    check(hashlib.sha256(body).hexdigest()==ref.content_sha256==src['sha256'],'CHILD_CONTENT_CHANGED')
                    identity=live.execute('SELECT home_id,away_id,kickoff,result FROM matches WHERE match_id=?',(mid,)).fetchone()
                    from squad_pipeline.canonical_fixture import instant
                    context=ref.request.context
                    if (not identity or str(cid) not in (str(identity[0]),str(identity[1])) or
                           [str(identity[i]) for i in (0,1)]!=[str(context.get(k+'_id'))for k in ('home','away')]
                           or not context.get('kickoff') or instant(identity[2])!=instant(context['kickoff'])):
                        return Result('BLOCKED',details=dict(reason='RECHECK_MATCH_IDENTITY'))
                    return roster_comparison(live,mid,cid,ref,body,'home' if str(identity[0])==str(cid) else 'away')
                return Result('RETIRED')
            try:
                with live:
                    delta=match_side(live,mid,cid,src,artifact.read_bytes() if isinstance(artifact,Path) else hopstore.read(artifact))
            except (Hold,ParseError)as e:
                return Result('CONFLICT' if 'CONFLICT' in str(e) else 'BLOCKED',details=dict(reason=str(e)))
        changes.append(dict(match=mid,club=cid,provider=src['provider'],via='DIRECTORY',proof=src['sha256'],
                            rows=len(delta),minutes=sum(v for _,v in delta)))
        if delta and src.get('panel_exception'):
            changes[-1]['panel_exception']=src['panel_exception']
            track.setdefault('panel_exceptions',{}).setdefault(mid,{})[str(cid)]=dict(
                source=src['sha256'],issue=src['panel_exception'],state='OPEN')
        return Result(facts=len(delta),details=changes[-1])
    with closing(sqlite3.connect(candidate))as scan:
        from squad_pipeline.source_interface import SourceRequest
        teams,linked=catalogues.team_routes(scan,matrix['units'],plans)
        for (native,level),units in sorted(teams.items(),key=lambda x:(-len(x[1]),x[0])):
            if native in team_refs:continue
            windows=[unit_window(rows[k])for k in units]
            req=SourceRequest('FotMob','team_history',f'https://www.fotmob.com/teams/{native}/fixtures',
                'Verified team calendar',expected_ids=dict(team=native),context=dict(level=level,
                start=min(w['start']for w in windows),cutoff=max(w['end_exclusive']for w in windows)),policy='LIVE_ALLOWED')
            offer(task('DISCOVER_SOURCE',req.url,[asdict(req),sorted(units)],priority=6 if level=='NATIONAL' else 4,refs=[req.url]),(req,[]))
        for item,req in catalogue_work(catalogues.requests(scan,matrix['units']),catalogues_by_key,stage['parser']):
            offer(item,(req,[]))
    for item in pending:
        data=material.get(item['task_id'])
        if item['task_type']=='DISCOVER_SOURCE' and data:
            req=data[0]
            if req.category=='team_history':
                affected=[k for (native,_),keys in teams.items() if str(native)==str(req.expected_ids['team']) for k in keys]
                if any(k in plans and sum(plans[k]['national']['missing'].values())==
                       min(sum(plan_row['national']['missing'].values()) for plan_row in plans.values())
                       for k in affected):
                    item['priority']-=12
                item.update(reuse=len(affected),distance=min((sum(plans[k]['national']['missing'].values())
                    for k in affected if k in plans),default=4))
    scheduled={item['entity']:item for item in pending if item['task_type']=='DISCOVER_SOURCE'}
    from ops.cloud.historical_queue import child_scope
    active_units=child_scope(matrix['units'])
    active_pairs=set()
    hop_parser=sha(Path(__file__).with_name('foundation_hops.py'))
    for req,targets in plan(candidate,matrix['units']):
        active_pairs.update((t['match'],t['unit']) for t in targets)
        if req.url in scheduled:
            attach_targets(scheduled[req.url],material,req,targets,hop_parser)
            continue
        offer(task('DISCOVER_SOURCE',req.url,[asdict(req),targets,hop_parser],
                   priority=10,refs=[req.url]),(req,targets))
    # Let unmatched details compete in the same window as calendar discovery.
    with closing(sqlite3.connect(candidate)) as gap_scan:
        gap_scan.row_factory=sqlite3.Row
        early={k:catalogues.compare(gap_scan,rows[k],catalogues_by_key) for k in tracked if k in rows
               and not rows[k]['source_ready'] and not rows[k]['data_accepted']}
        for req,targets in catalogues.gap_routes(early):
            job=task('ACQUIRE_SOURCE',req.url,[targets,sha(Path(catalogues.__file__)),stage['parser']],
                priority=4,refs=sorted({v['source']['sha256'] for v in targets}))
            job.update(catalogue_gap=True,distance=1)
            offer(job,(req,targets))
    # Complete new source writes before freezing the business dependency set.
    scope_tasks=pending[:]
    pending.clear()
    for item in scope_tasks:
        if item['task_type']=='DISCOVER_SOURCE' or item.get('catalogue_gap'):pending.append(item)
    for child,data in historical_inputs.previous_parses(dormant,ROOT/'.cloud',stage['parser'],active_units):
        offer(child,data)
    for child,data in rehydrate_children(dormant,stage['parser'],active_units,active_pairs):
        offer(child,data)
    # Replay mapped requests through the ordinary shared budget before review.
    # Audit evidence alone never authorizes a roster or minute write.
    from ops.cloud.historical_queue import audit_sources
    for child,req in audit_sources({},plans,dormant.values()):
        offer(child,(req,[]))
    q.run(discover,dict(DISCOVER_SOURCE=search,ACQUIRE_SOURCE=search,PARSE_EVIDENCE=live_side),persist)
    if any(item['via']=='DIRECTORY' for item in changes):
        inspect(candidate)
        with closing(sqlite3.connect(candidate)) as updated:
            updated.row_factory=sqlite3.Row
            last=dimensions(updated)
            check([last[i]-first[i]for i in range(3)]==[0,sum(x['rows']for x in changes),sum(x['minutes']for x in changes)],'HOP_INCREMENT_MISMATCH')
            refresh_matrix(matrix,candidate)
            current=sha(candidate)
            for item in scope_tasks:
                k=item['unit']
                if item['task_type']=='VERIFY_NATIONAL_SCOPE':
                    plans[k]=assess(updated,rows[k],freezes[k],after[k],config,software,policy,current)
                    material[item['task_id']]=plans[k]
                    item['dependency_fingerprint']=digest(plans[k]['dependency'])
                elif item['task_type']=='VERIFY_FIXTURE_SCOPE':
                    item['dependency_fingerprint']=digest([item['dependency_fingerprint'],rows[k]['unknown_minutes']])
    catalogues_by_key=catalogues.index([ROOT/'.cloud'])
    team_refs=catalogues.team_index([ROOT/'.cloud'])
    config['team_directories']={k:team_refs[token]for k,token in linked.items()if token in team_refs}
    with closing(sqlite3.connect(candidate)) as fresh:
        fresh.row_factory=sqlite3.Row
        for item in scope_tasks:
            if item['task_type']=='VERIFY_NATIONAL_SCOPE' and config['team_directories']:
                k=item['unit']
                plans[k]=assess(fresh,rows[k],freezes[k],after[k],config,software,policy,current)
                material[item['task_id']]=plans[k]
                item['dependency_fingerprint']=digest(plans[k]['dependency'])
            key=item['unit']
            if item['task_type']!='VERIFY_FIXTURE_SCOPE' or (rows[key]['unknown_minutes'] and key not in tracked):continue
            diff=catalogues.compare(fresh,rows[key],catalogues_by_key,capture,scope_evidence)
            diff['club_calendar']=team_refs.get(str(rows[key]['club_id']))
            comparisons[key]=diff
            item['dependency_fingerprint']=digest([item['dependency_fingerprint'],catalogues.dependency_view(diff),sha(Path(catalogues.__file__))])
    # Parent directory tasks can be DONE while a detail is still deferred or missing.
    # Discover again from the restored evidence. Share the same capped source service.
    for req,targets in catalogues.gap_routes(comparisons):
        item=task('ACQUIRE_SOURCE',req.url,[targets,sha(Path(catalogues.__file__)),stage['parser']],
                  priority=4,refs=sorted({v['source']['sha256'] for v in targets}))
        item['catalogue_gap']=True
        if item['task_id'] not in q.tasks:
            archived=prior.get('pending_directory_recovery',{}).get(item['task_id'])
            if archived and item['task_id'] not in dormant:
                from ops.cloud.historical_queue import restore_gap
                item=restore_gap(item,archived)
            offer(item,(req,targets))
    q.run(discover,dict(ACQUIRE_SOURCE=search),persist)
    # Rejoin the same durable identity queue whenever fresh detail bodies arrive.
    # Do not promote a changed row on its pre-insert counts or old audit inputs.
    fresh_details=catalogues.retained_details(work/'hops')
    if fresh_details:
        new,delta,last=admit_fresh_details(candidate,additions,consume_details,fresh_details,available)
        if new:
            first=tuple(first[i]+delta[i] for i in range(3))
            inspect(candidate)
            current=sha(candidate)
            refresh_matrix(matrix,candidate)
            with closing(sqlite3.connect(candidate)) as db:
                db.row_factory=sqlite3.Row
                after,remaining=all_dependencies(db)
                for item in scope_tasks:
                    key=item['unit']
                    if item['task_type']=='VERIFY_NATIONAL_SCOPE':
                        rec=assess(db,rows[key],freezes[key],after[key],config,software,policy,current)
                        plans[key]=material[item['task_id']]=rec
                        item['dependency_fingerprint']=digest(rec['dependency'])
                    elif item['task_type']=='VERIFY_FIXTURE_SCOPE':
                        r=rows[key]
                        lines=current_sheets(db,r,unit_window(r))
                        proof=material[item['task_id']][1]
                        material[item['task_id']]=(lines,proof)
                        comparisons.pop(key,None)
                        if key in tracked or not r['unknown_minutes']:
                            diff=catalogues.compare(db,r,catalogues_by_key,capture,scope_evidence)
                            diff['club_calendar']=team_refs.get(str(r['club_id']))
                            comparisons[key]=diff
                        item['dependency_fingerprint']=digest([lines,proof,r['unknown_minutes'],current])
            receipt('immediate-admission',matches=len(new),rows=delta[0],minutes=delta[2])
    with closing(sqlite3.connect(candidate)) as scan:
        scan.row_factory=sqlite3.Row
        for key,diff in comparisons.items():
            material_found,stats=squads.discover(scan,rows[key],archive_index,offline,squad_lead_refs(),diff)
            stats['before']=replay_stats.get(key,{}).get('located')
            replay_stats[key]=stats
            diff.update(squad_material=material_found,squad_root=str(work/'squad-replay'))
            for t in scope_tasks:
                if t['task_type']=='VERIFY_FIXTURE_SCOPE' and t['unit']==key:
                    t['dependency_fingerprint']=digest([t['dependency_fingerprint'],stats,sha(Path(squads.__file__))])
    write(work/'catalogues.json',comparisons)

    # Rebuild transient compiler inputs even if the national check already finished.
    planned=set()
    def plan_tasks(k,record):
        planned.add(k)
        item=task('BUILD_ACCEPTANCE_PLAN',k,[record['dependency'],record['status'],record['missing']],k,7)
        if record['status']=='READY_TO_COMPILE':
            # A plan and its private audit live in this disposable job. Rebuild unfinished children.
            for kind in ('BUILD_ACCEPTANCE_PLAN','RUN_AUDIT','RUN_ACCEPTANCE'):
                dormant.pop(task(kind,k,None,k)['task_id'],None)
        offer(item,record)
    for k,record in plans.items():plan_tasks(k,record)
    pending.extend(t for t in scope_tasks if t['task_type']!='DISCOVER_SOURCE' and not t.get('catalogue_gap'))
    q.run(discover,dict(VERIFY_FIXTURE_SCOPE=fixture,VERIFY_NATIONAL_SCOPE=national,BUILD_ACCEPTANCE_PLAN=compile_plan,
                       RUN_AUDIT=review,RUN_ACCEPTANCE=accept),persist)
    # Diagnostic only. Never copy, promote or adopt a blocked plan's audit output.
    # Rotate optional probes across isolated jobs. Formal reviews always take precedence.
    visits={k:prior.get('diagnostic_visits',{}).get(k,0) for k in plans} if prior.get('code')==software else {}
    if not review_log and plans and int(os.environ.get('HIST_BATCH','0'))==0:
        import tempfile
        from ops.cloud.historical_delivery import runtime_report
        key=pool.diagnostic_unit(plans,sources.get('diagnostic_units'),visits)
        visits[key]=visits.get(key,0)+1
        clock=time.monotonic()
        item=dict(unit=key,round=1,source=current,mode='DIAGNOSTIC_ONLY')
        review_log.append(item)
        try:
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                result,out,requests=runtime_report(candidate,matrix,key,handoff,config,Path(tmp)/'review.json',
                     dict(dependency=plans[key]['dependency']),receipt,1,frozen=freezes[key],registrations=roles if key==registered else None)
                item.update(audit=result['audit'],followup=result['audit_followup'],changed=out!=candidate)
                followups[key]=requests
        except (ValueError,sqlite3.Error,KeyError,TypeError,OSError) as exc:
            item['error']=str(exc)[:180]
        item['seconds']=round(time.monotonic()-clock,3)
    # Reconcile fresh mappings with saved claims. Fresh empty results retire
    # that unit's prior obligations. A newly scheduled task is not a fact.
    audit_tasks={}
    prior_sources={**dormant,**q.tasks}
    for child,req in audit_sources(followups,plans,q.tasks.values()):
        tid=child['task_id']
        active_job=q.tasks.get(tid)
        if active_job and active_job['dependency_fingerprint']==child['dependency_fingerprint']:
            audit_tasks[tid]=active_job
        else:
            audit_tasks[tid]=resume(child,prior_sources)
    for tid in list(q.tasks):
        if q.tasks[tid].get('audit_links') and tid not in audit_tasks:
            q.tasks[tid]['status']='RETIRED'
            q.tasks[tid].pop('audit_links')
    q.tasks.update(audit_tasks)
    new_audit_work=any(t['status']=='READY' and prior_sources.get(tid,{}).get('dependency_fingerprint')!=t['dependency_fingerprint']
                       for tid,t in audit_tasks.items())
    write(work/'foundation-hop-receipt.json',dict(rows=ledger))
    write(work/'coverage-obligations.json',{key:load(work/('scope-'+rec['national']['fingerprint']+'.json'))
                                        for key,rec in plans.items()})
    write(work/'scope-ledger.json',dict(groups=remaining,units=after,plans=plans,checks=checks))
    original=sum(map(len,groups.values()))
    left=sum(len(x['dates'])for x in remaining.values())
    graded_scope={}
    for k,v in plans.items():
        detail=load(work/('scope-'+v['national']['fingerprint']+'.json'))
        graded_scope[k]=dict(missing=detail['missing'],conflicts=detail['conflicts'],counts=v['national']['counts'],
           summary=v['national']['missing'],status=v['status'],obligations=v['missing'],coverage=detail['coverage'])
    delta=workload_delta(baseline,graded_scope) if baseline else None
    # Do not treat response hashes, diagnostic runs or duplicate fetches as business gains.
    attempts=Counter(collection.family(x['request']['url']) for x in ledger if not x.get('cached'))
    attempts['profiles']=sum(b['requests'] for b in batches)
    bound=sum(x['status']=='BOUND' for x in observed['child_details'])
    gained=dict(sky=len(sky_rows),calendar=bound,profiles=len(events),
                reports=len(dated_audit['verified'])+national_delta-len(sky_rows),
                club=len(additions)+len(changes)+len(promotions))
    route_yield=collection.yield_state(prior,software,delta,attempts,gained)
    changed=bool(national_matches or national_delta or events or additions or changes or promotions
                 or dated_audit['verified'] or q.progress['data_progress'] or q.progress['delivery_progress']
                 or (delta and any(delta[k]['before']>delta[k]['after'] for k in ('missing','conflicts'))))
    discovery=any(x['attempts'] and x['empty']==1 for x in route_yield.values())
    index=int(os.environ.get('HIST_BATCH','0'))
    reviewed_index={**previous_reports,**exceptional['by_url']}
    children=nt.calendar_children(directory_diff,reviewed_index,observed['fixtures'])
    now=time.time()
    due_profiles=nt.due_profiles(addressable,prior_profiles,now)
    state=finish_batch(q,index,max_jobs,changed or new_audit_work or discovery,exceptional.get('deferred',[]),
                       children,reviewed_index,due_profiles,False,now)
    state['route_yield']=route_yield
    state['response_bundles']=bundle_refs
    state['diagnostic_visits']=visits
    state['directory_units']=sorted(comparisons)
    # Never erase an unconsumed reservation if the unit drops out of scope.
    retained={**prior.get('pending_directory_recovery',{}),**{key:t for key,t in dormant.items()
              if t.get('catalogue_gap') and t['status']=='RETRY'}}
    state['pending_directory_recovery']={k:v for k,v in retained.items() if k not in q.tasks}
    state.update(epoch=run,source_sha256=current,code=software,group_count=len(remaining),scope_rows=left,
                 original_rows=original,units=after,plans=plans,checks=checks,profiles=prior.get('profiles'),
                 recovery=dict(epoch=prior.get('epoch'),parent=parent,from_fault=prior.get('fault_run')==run,
                               cache=len(profiles),refetches=calls),workflow=sha(root/'.github/workflows/data-platform.yml'))
    state['origin_holds']=service.checkpoint(prior,now)
    # Partial summaries are not independent acceptance evidence.
    state['static_queue']=prior.get('static_queue',{})
    for key in list(audit.get('verified_reviews',{})):
        if key in plans and prior.get('plans',{}).get(key,{}).get('dependency')!=plans[key]['dependency']:
            audit.setdefault('invalidated_reviews',{})[key]=audit['verified_reviews'].pop(key)
    audit['ready_units']=sorted(k for k,r in rows.items() if r['source_ready'] and not r['data_accepted'])
    for batch in batches:
        batch['events']=sum(str(e['proof']['player_id'])in batch['players'] and e['proof']['source'].startswith('https://www.fotmob.com/')for e in events)
    state['batches']=batches
    state['senior_history']=dict(archive=sum(type(x.get('origin'))==str and x['origin']!='PUBLIC_PROFILE'for x in prior_profiles.values()),
                                 online=sum(x.get('origin')=='PUBLIC_PROFILE' for x in prior_profiles.values()),
                                 pending=len(set(groups)-set(prior_profiles)))
    track['autonomous']=state
    counts=dict(new_matches=len(additions),new_player_match_rows=first[0]-old[0],new_national_matches=national_matches,new_national_minutes=national_minutes,new_national_player_rows=national_delta,
                minutes_recovered=last[1]-first[1],new_minutes=last[2]-old[2],management_events=len(events),
                scope_rows_closed=original-left)
    report=dict(mode='AUTONOMOUS',status='VERIFIED_INCREMENT' if current!=initial else 'CONTROL_ONLY',
        source_ready=sum(bool(r['source_ready'])for r in rows.values()),accepted=sum(bool(r['data_accepted'])for r in rows.values()),
        source_requests=calls+transfer_service.client.calls+service.client.calls+(prior.get('calls',0)if prior.get('fault_run')==run else 0),
        batches=batches,source_results=dict(Counter(v['outcome']for v in ledger)),profiles=dict(Counter(v['status']for v in profiles.values())),
        counts=counts,changes=changes,events=events,phase=state['phase'],progress=state['progress'],recovery=state['recovery'],
        executed=dict(Counter(v['type']for v in q.results)),ordinary_export='NOT_RUN',audit_followup=dict(rounds=len(review_log),reviews=review_log,requests=followups,task_ids=sorted(audit_tasks)),
        run=action(),input_sha256=initial,output_sha256=current)
    from ops.cloud.historical_inspection import inspect_scope,reconcile_queue,minute_routes
    with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as check_db:
        report['scope_review']=inspect_scope(check_db,comparisons)
        report['minute_routes']=minute_routes(check_db,rows,state['tasks'],active_pairs)
        report['minute_keys']={key:{m['match']:[[str(pid),status] for pid,status in check_db.execute(
            'SELECT player_id,participation_status FROM player_match_minutes WHERE club_id=? AND match_id=? AND minutes IS NULL ORDER BY player_id',
            (int(key.split(':')[0]),m['match']))] for m in group['matches']} for key,group in report['minute_routes'].items()}
    state['reviewed_sources']=reviewed_index
    report['retry_history_required']=sorted(url for url,r in state['reviewed_sources'].items()
                                            if r.get('retry_state')=='HISTORY_REQUIRED')
    state['calendar_children']=children
    report['pending_sources']={kind:len(items) for kind,items in state['pending_sources'].items()}
    report['profiles_without_unique_link']=len(profile_work)-len(addressable)
    report['dated_selections']=dated_audit
    track['foundations']['status']=f"SOURCE_READY_{report['source_ready']}_OF_{len(rows)}"
    report['allocation']=slots
    report['same_window_calendar']=dict(discovered=len(fresh_children),
        found=sum(bool(exceptional['by_url'].get(x['url'],{}).get('sha256')) for x in fresh_children),
        deferred=sum(x['url'] in exceptional.get('deferred',[]) for x in fresh_children))
    report['membership_review']={t['entity']:t.get('result') for t in state['tasks']
        if t['task_type']=='RESOLVE_MEMBERSHIP' and str(t['entity']) in groups and t['status']!='DONE'}
    report['national_production']=observed
    report['graded_scope']=graded_scope
    report['route_yield']=state['route_yield']
    report['business_progress']=bool(changed)
    report['resting_routes']=sorted(resting)
    report['origin_holds']=state['origin_holds']
    report['graded_delta']=delta
    report['sheet_targets']=match_targets(report['graded_scope'])
    report['national_replay']=dict(recovered=recovered_national,held=held_national,minute_review=minute_check,
        sky=dict(matches=len(sky_jobs),admitted=sky_rows,review=sky_review,
                 navigation={k:dict(pages=sorted(set(j.get('observed_directories',[]))),
                        ready=sum(bool(r.get('token')) for r in j['refs'].values()),refs=len(j['refs']))
                        for k,j in sky_jobs.items()},
                 missing_routes=sorted(k for k,j in sky_jobs.items() if not j['refs'])))
    report['squad_replay']=replay_stats
    report['panel_routes']=panel_review
    report['sheet_player_facts']=[[m,str(p),role,minutes] for (m,p,_),(role,minutes)
                                  in zip(recovered_national,sheet_facts,strict=True)]
    from collections import defaultdict
    review_sets={}
    for unit,record in plans.items():
        detail=load(work/('scope-'+record['national']['fingerprint']+'.json'))
        dates=defaultdict(set)
        for obligation in detail['missing']:
            if obligation[0]=='MANAGEMENT_INTERVAL':
                pid,team,mid,day=obligation[1]
                dates[str(pid)].add(day)
        review_sets[unit]={pid:sorted(days) for pid,days in sorted(dates.items())}
    report['management_dates']=review_sets
    # Include partial successes. A player-level DONE never closes a different day.
    still_due={pid for dates in review_sets.values() for pid in dates}
    for t in state['tasks']:
        if t['task_type']=='RESOLVE_MEMBERSHIP' and str(t['entity']) in still_due:
            report['membership_review'][str(t['entity'])]=t.get('result')
    report['directory_inventory']={}
    from squad_pipeline.international_discovery import team_payload
    for team,native in linked.items():
        ref=team_refs.get(native)
        info=dict(native=native,source=ref and ref['sha256'])
        report['directory_inventory'][team]=info
        if not ref:continue
        try:
            page=team_payload(Path(ref['path']).read_text(),native)[0]['fixtures']['allFixtures']
            stamps=sorted(row['status']['utcTime'] for row in page['fixtures'])
            info.update(keys=sorted(page),count=len(stamps),first=stamps[:1],last=stamps[-1:],
                        terminal=page.get('hasMore') is False,cursor=bool(page.get('nextCursor')))
        except (KeyError,TypeError,ValueError,AttributeError,ParseError) as exc:
            info['hold']=type(exc).__name__
    if plans:
        nearest=min(plans,key=lambda k:(sum(plans[k]['national']['missing'].values()),k))
        detail=load(work/('scope-'+plans[nearest]['national']['fingerprint']+'.json'))
        with closing(sqlite3.connect(candidate)) as directory_db:
            persons={str(pid):dict(name=name,provider_id=native) for pid,name,native in directory_db.execute(
                """SELECT p.player_id,p.display_name,i.provider_player_id FROM players p
                LEFT JOIN verified_identity_links i ON i.player_id=p.player_id AND i.provider='FotMob'""")}
        report['nearest_scope']=dict(unit=nearest,missing=detail['missing'],
            roster={str(pid):persons.get(str(pid)) for pid in freezes[nearest]['player_ids']})
    state['squad_leads']=report['squad_leads']=leads
    state['report_windows']=waiting+1 if exceptional.get('deferred') else 0
    if spec.get('cohort'):
        state['reservations']=report['reservations']=allocation.reconcile(spec['cohort'],state['tasks'],
            prior.get('reservations',{}).get('states',{}))
    report['reviewed_sources']=exceptional
    report['recovery_space']=__import__('shutil').disk_usage(work).free
    report['prior_queue']=reconcile_queue(prior.get('tasks',[]),state['tasks'],ledger)
    old_review=refresh_exclusions(handoff['accepted_snapshots'],track['static'],
                                  prior.get('exclusion_review',{}),rows,store,work,report)
    from ops.cloud.historical_inspection import audit_exclusion
    for group in old_review.values():
        for case in group['items']:
            case['classification']=audit_exclusion(case)
    state['exclusion_review']=report['exclusion_review']=old_review
    with closing(sqlite3.connect(candidate)) as review_db:
        report['frozen_challenges']=nt.check_frozen(review_db,old_review,verified)
    report['promotions']=promotions
    if promotions:
        report['foundation_acceptance']=promotions[-1]
        report['status']='VERIFIED_INCREMENT'
    report['fixture_admission']=dict(added=additions,review=reviews,new_explicit=first[1]-old[1])
    report['catalogue_followup']=[dict(url=t['entity'],status=t['status'],attempts=t['attempts'],
        result=t.get('result',{}).get('details',{})) for t in state['tasks'] if t.get('catalogue_gap')]
    report['bindings']={k:v['bindings'] for k,v in comparisons.items()}
    report['directory_status']={k:dict(pending=v['unverified'],exceptions=v['exceptions'],
            calendar=(v.get('official_calendar') or {}).get('sha256'),
            bound_ids=[x['fixture']['provider_match_id'] for x in v['bound']],
            missing_ids=[x['fixture']['provider_match_id'] for x in v['missing_from_candidate']])
            for k,v in comparisons.items()}
    report['fixture_conflicts']={k:[dict(native=x['fixture']['provider_match_id'],kickoff=x['fixture']['kickoff'],
            score=x['fixture'].get('score'),candidates=x['candidates'],source=x['source'].get('sha256'))
            for x in v['conflicts'] if isinstance(x,dict) and 'fixture' in x and 'candidates' in x]
            for k,v in comparisons.items()}
    report['directory_diagnostics']={k:v.get('diagnostics',[]) for k,v in comparisons.items()}
    report['catalogues']={k:{name:len(v[name])for name in ('bound','missing_from_candidate','conflicts','unverified','unmatched_canonical')} for k,v in comparisons.items()}
    report['budget']=dict(max_jobs=max_jobs,job=index,network_bytes=service.bytes+transfer_service.bytes,
                          excludes=['registration','github'],agent_decisions=0)
    report['source_material']=dict(restored=sum(recovered_sources.values()),cached=sum(r.get('cached',False) for r in ledger))
    from ops.cloud.historical_queue import transport_count
    active=[t for t in state['tasks'] if t['task_type'] in ('DISCOVER_SOURCE','ACQUIRE_SOURCE')]
    remaining_sources=[t for t in active if t['status'] not in ('DONE','RETIRED')]
    clock=time.time()
    data_facts=sum(counts[n] for n in ('new_matches','new_player_match_rows','minutes_recovered','new_national_matches','new_national_player_rows','management_events'))
    elapsed=time.monotonic()-started
    calls_total=report['source_requests']
    def rate(value,den):return round(value/den,6) if den>0 else None
    bindings={b['fingerprint'] for d in comparisons.values() for b in d.get('bindings',[])}
    previous_bindings=set(prior.get('binding_inventory',[]))
    state['binding_inventory']=sorted(previous_bindings|bindings)
    state['yield_metrics']=report['yield_metrics']=dict(
        controller_seconds=round(elapsed,3),facts=data_facts,
        registration_calls=calls,transfer_calls=transfer_service.client.calls,
        graded_net_removed=(delta['missing']['before']-delta['missing']['after']) if delta else None,
        conflict_net_removed=(delta['conflicts']['before']-delta['conflicts']['after']) if delta else None,
        national_sheet_exclusions=sum(role=='NOT_IN_MATCHDAY_SQUAD' for role,_ in sheet_facts),
        national_sheet_unused=sum(role=='UNUSED_SUBSTITUTE' for role,_ in sheet_facts),
        national_sheet_minutes=sum(minutes or 0 for _,minutes in sheet_facts),
        national_positive_rows=(sum(x[4] is not None and x[4]>0 for x in observed['accepted'])
                                +sum(bool(minutes and minutes>0) for _,minutes in sheet_facts)),
        sheet_matches=len(report['sheet_targets']),
        facts_per_request=rate(data_facts,calls_total),closed_per_request=rate(counts['scope_rows_closed'],calls_total),
        facts_per_minute=rate(60*data_facts,elapsed),new_bindings=len(bindings-previous_bindings) if 'binding_inventory' in prior else None,
        bindings_observed=len(bindings),new_ready=len(promotions),new_accepted=report['accepted']-handoff['accepted'],
        source_states=dict(Counter(t['status'] for t in remaining_sources)),
        never_attempted=sum(not t['attempts'] for t in remaining_sources),
        not_due=sum(t['status']=='RETRY' and t['retry_after']>clock for t in remaining_sources),
        target_requests=transport_count(service.client.records),hop_requests=service.client.calls,
        robots_requests=sum(v.get('purpose')=='robots' for v in service.client.records),
        hop_bytes=sum(v.get('size',0) for v in service.client.records))
    if current!=initial:
        # All bodies now accompany the candidate. Retain earlier independently addressable source sets as well.
        state['source_sets']=prior_sets
        state['dfb_directory']=dict(path=str((work/'directory.json').relative_to(ROOT)),
                                    sha256=sha(work/'directory.json'))
    if current==initial:
        extra=historical_inputs.retain(store,receipt.release_id,work,ledger,hopstore)
        state['source_sets']=prior_sets+([extra] if extra and extra not in prior_sets else [])
        # Persist actual responses even when there is no new SQLite image.
        extras={}
        for name in ('directory.json','senior-directory.json','foundation-hop-receipt.json','scope-ledger.json','catalogues.json','coverage-obligations.json'):
            path=work/name
            if not path.is_file():continue
            extras[name]=sha(path)
        state['sidecars']=extras
    if report['accepted']!=handoff['accepted']:
        write(checkpoint,dict(load(checkpoint),accepted=report['accepted']))
    write(work/'scope.json',report)
    return report,candidate,matrix


def static_queue(handoff,status,snapshots,report,publish):
    """Static tasks can run without a database mutation. Only the verified manifest closes them."""
    from ops.cloud.historical_static import update_static_progress
    tracking=handoff['workstream_checkpoint']
    state=tracking['autonomous']
    delivered=set(status.get('units',[]))
    prior=state.pop('static_queue',{})
    q=Queue(prior,limit=48)
    targets=(set(snapshots)|set(status.get('pending',{})))-delivered
    if targets-set(snapshots):raise ValueError('MISSING_ACCEPTED_SNAPSHOT')
    active=[task('STATIC_DELIVERY',key,[snapshots[key],sha(Path(__file__).with_name('historical_static.py'))],key)
            for key in sorted(targets)]
    q.tasks={k:t for k,t in q.tasks.items()if t['unit'] in targets}
    receipts=[]
    def deliver(t):
        nonlocal status
        key=t['unit']
        result=publish([key])
        receipts.append(result)
        status=update_static_progress(status,result)
        if key not in status.get('units',[]):return Result('RETRY',details=status['pending'][key])
        return Result(delivered=1,details=dict(release=result['release'],asset=result['results'][key]['asset_sha256']))
    q.run(lambda:active,{'STATIC_DELIVERY':deliver},lambda _:None)
    state['static_queue']=q.snapshot()
    tracking['static']=status
    state['progress']['delivery_progress']+=q.progress['delivery_progress']
    if receipts:report['automatic_static']=receipts
    if q.phase()!='COMPLETE' and state['phase']!='RESOURCE_CHECKPOINT':
        state['phase']=report['phase']=q.phase()
        retries=[x for x in (state.get('retry_after'),q.snapshot()['retry_after']) if x]
        if retries:state['retry_after']=min(retries)
    return status
