"""Isolated historical workload runner. Called after verified restore, before normal export."""
from collections import Counter, defaultdict
from contextlib import closing
import gzip
import json
import os
import sqlite3
from pathlib import Path
from ops.cloud.historical_batch import local_path, write, unit_window
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest, encoded
from .facts import require
from .view import views, plus, destinations


def read(path):
    return json.loads(path.read_bytes())


def stream_observers(handoff,temp):
    """Read one verified temporary copy at a time during release restoration."""
    from .facts import rows
    callbacks = {}
    for meta in handoff['accepted_snapshots'].values():
        def inspect(path,token):
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
                db.row_factory = sqlite3.Row
                events = list(rows(db,'club_management_events'))
                facts = {'club':[list(r) for r in db.execute(
                    'SELECT player_match_minutes.club_id,match_id,player_id,local_date,participation_status,minutes '
                    'FROM player_match_minutes JOIN matches USING(match_id)')],
                         'national':[list(r) for r in db.execute(
                    'SELECT represented_team_key,match_id,player_id,madrid_date,participation_status,minutes '
                    'FROM international_appearances JOIN international_matches USING(match_id)')]}
                profiles = [r for r in rows(db,'verified_identity_links') if r['provider']=='FotMob']
                write(temp/('readonly-'+token+'.json'),dict(events=events,facts=facts,sha256=token,profiles=profiles))
        callbacks[meta['database']] = inspect
    return callbacks


def compare_stream(obj,checked):
    ids = set(obj['frozen_roster']['player_ids'])
    w = obj['unit']
    require(checked['sha256']==obj['original']['sha256'],'STREAM_BINDING')
    for domain,field,day in [('club','club_id','local_date'),('national','represented_team_key','madrid_date')]:
        dates = {m['match_id']:m[day] for m in obj['facts'][domain+'_fixtures']}
        given = [[a[field],a['match_id'],a['player_id'],dates[a['match_id']],a['participation_status'],a['minutes']]
                 for a in obj['facts'][domain+'_appearances']]
        expected = [r for r in checked['facts'][domain] if r[3] and w['start']<=r[3]<w['end_exclusive']
                    and (r[0]==w['club_id'] if domain=='club' else r[2] in ids)]
        require(sorted(given,key=str)==sorted(expected,key=str),'ORIGINAL_KEY_ROLE_MINUTE_DATE')
    return [r for r in checked['events'] if r['player_id'] in ids and r['club_id']==w['club_id']]


def verify_snapshot(obj,key,expected):
    from .view import frozen_input
    roster = obj['frozen_roster']
    fingerprint = digest({k:v for k,v in roster.items() if k!='freeze_sha256'})
    unit = unit_window(dict(club_id=int(key.split(':')[0]),unit=key.split(':')[1]))
    require(obj['unit_key']==key and obj['original']['sha256']==expected
            and obj['unit']==unit and all(roster['unit'].get(k)==v for k,v in unit.items())
            and fingerprint==roster['freeze_sha256']==obj['original_acceptance']['frozen_union_sha256']
            and digest(obj['facts'])==obj['facts_sha256'], 'SNAPSHOT_CHANGED')
    ids,facts,labels = frozen_input(obj)
    require(ids and len(ids)==len(roster['player_ids']) and ids<=labels.keys(),'FROZEN_KEYS')
    for p,items in facts.items():
        require(len({(x[1],x[2]) for x in items})==len(items) and
                all(unit['start']<=x[0]<unit['end_exclusive'] for x in items),'FROZEN_OCCURRENCES')
    for domain in ('club','national'):
        require(len(obj['facts'][domain+'_appearances'])==obj['counts'][domain+'_rows'],'SNAPSHOT_ROWS')
    return fingerprint


def snapshot(store,handoff,work,stream_dir=None,*,selected=None):
    from ops.cloud.historical_static import project
    from .facts import rows
    result,inputs = {},{}
    targets = {k.replace(':','-').replace('/','_')+'.json.gz':k for k in handoff['accepted_snapshots']}
    if selected is not None:
        require(set(selected)<=set(targets.values()),'UNKNOWN_SNAPSHOT')
        targets={k:v for k,v in targets.items() if v in selected}
    for tag in handoff['workstream_checkpoint']['static']['releases']:
        try:
            release = store.api('GET',store.base+'/releases/tags/'+tag)
        except (OSError,ValueError,KeyError):
            continue
        for item in release['assets']:
            key = targets.get(item['name'])
            if not key or key in inputs:
                continue
            try:
                path = work/item['name']
                store.download(item['id'],path)
                require('sha256:'+sha(path)==item['digest'],'STATIC_DIGEST')
                obj = json.loads(gzip.decompress(path.read_bytes()))
                meta = handoff['accepted_snapshots'][key]
                fp = verify_snapshot(obj,key,meta['sha256'])
                report = dict(tag=tag,asset=item['name'],sha256=sha(path),database=meta['sha256'],
                              facts=obj['facts_sha256'],freeze=fp,players=len(obj['frozen_roster']['player_ids']),
                              rows=obj['counts'],management='DATES_PENDING',status='VERIFIED_STATIC')
                obj['events'] = []
                original = local_path(meta['database'])
                if original.is_file():
                    require(sha(original)==meta['sha256'],'ORIGINAL_DIGEST')
                    baseline = project(original,obj['unit'],obj['frozen_roster']['player_ids'])
                    require(digest(baseline)==obj['facts_sha256'],'ORIGINAL_PROJECT')
                    with closing(sqlite3.connect(original.as_uri()+'?mode=ro',uri=True)) as db:
                        db.row_factory = sqlite3.Row
                        obj['profiles'] = [r for r in rows(db,'verified_identity_links') if r['provider']=='FotMob']
                        obj['events'] = [r for r in rows(db,'club_management_events')
                                         if r['player_id'] in obj['frozen_roster']['player_ids']
                                         and r['club_id']==obj['unit']['club_id']]
                    report.update(original='EQUIVALENT',events=len(obj['events']))
                    if obj['events']:
                        report['management']='DATED_EVENTS'
                elif stream_dir or 'RUNNER_TEMP' in os.environ:
                    file = (stream_dir or Path(os.environ['RUNNER_TEMP'])/'historical-delivery')/('readonly-'+meta['sha256']+'.json')
                    if file.is_file():
                        checked = read(file)
                        obj['events'] = compare_stream(obj,checked)
                        obj['profiles'] = checked.get('profiles',[])
                        report.update(original='STREAM_EQUIVALENT',events=len(obj['events']))
                        if obj['events']:
                            report['management']='DATED_EVENTS'
                ids = set(obj['frozen_roster']['player_ids'])
                obj['profiles'] = [r for r in obj.get('profiles',[]) if r['player_id'] in ids]
                report['profile_links'] = len(obj['profiles'])
                inputs[key],result[key] = obj,report
            except (KeyError,ValueError,OSError,TypeError,EOFError,sqlite3.Error) as exc:
                result[key] = dict(status='UNVERIFIED',reason=str(exc)[:100])
    for key in targets.values():
        result.setdefault(key,dict(status='MISSING'))
    return result,inputs


def compare_frozen(frozen,view):
    from .view import frozen_input
    checks = {}
    for key,obj in frozen.items():
        ids,facts,_ = frozen_input(obj)
        group = view[key]
        require(ids=={int(p) for p,x in group.items() if x['frozen']},'FROZEN_ROSTER_DRIFT')
        for p,values in facts.items():
            x = group[str(p)]
            require(x['baseline']==values,'FROZEN_FACT_DRIFT')
            def projected(item):
                for field in ('included','unattributed','supplementary'):
                    yield from item[field]
                for review in item.get('overlaps',[]):
                    yield review['other']
                for decision in item.get('clock_review',[]):
                    for witness in decision['observations']:
                        if witness.get('retained'):
                            yield [None,'N',witness['match'],witness['minutes'],witness['status']]
                for original,_ in item.get('conflicts',[]):
                    yield original
            actual = list(projected(x))
            for row in values:
                def agrees(v):
                    return (row[1:3]==v[1:3] and (row[0]==v[0] or row[1]=='N')
                            and row[4]==v[4] and row[3] in (None,v[3]))
                match=any(map(agrees,actual))
                if not match and row[1]=='N':
                    match=any(agrees(v) for u,g in view.items() if u.split(':')[0]==key.split(':')[0] and str(p) in g
                              for v in projected(g[str(p)]))
                require(match,'FROZEN_VALUE')
        checks[key] = dict(players=sorted(ids),facts=digest(sorted((str(p),v) for p,v in facts.items())),
                           extra=sorted(set(group)-set(map(str,ids))),added=sum(len(x['dynamic']) for x in group.values()))
    return checks


def samples(base, output, db):
    prior = {mid:reason for mid,_,reason in base['sky']}
    groups = defaultdict(list)
    panels, observations = defaultdict(list), defaultdict(list)
    for r in output['panels']+output['fixtures']:
        for mid in set(r.get('bound',[])+[r.get('match')]):
            if mid:
                panels[mid].append([r['url'],r['status'],r.get('sha256')])
    for r in output['observations']:
        for p in set(r['candidates']+[r.get('player')]):
            if p is not None:
                observations[r['match'],str(p)].append(r)
    for key, item in base['missing']:
        what = item[0]
        if what == 'INDEPENDENT_TEAM_CALENDAR':
            window,actual = {},set()
            if db is not None:
                cid,unit = key.split(':')
                window = unit_window(dict(club_id=int(cid),unit=unit))
                actual = {x[0] for x in db.execute('SELECT match_id FROM international_matches '
                    'WHERE ? IN (home_team_key,away_team_key) AND madrid_date>=? AND madrid_date<?',
                    (item[1],window['start'],window['end_exclusive']))}
            observed = {r['match'] for r in output['fixtures'] if r.get('match') in actual and item[1] in r.get('teams',[])}
            groups['calendar'].append(dict(unit=key,team=item[1],prior=item[2:] or None,window=window,
                evidence=sorted(observed),unmatched=sorted(actual-observed),found=bool(observed),resolved=False,
                reason='COVERAGE_BOUNDARY_UNPROVEN' if observed else 'NO_BOUND_CALENDAR'))
        if what not in ('CALLUP_OR_COMPLETE_SHEET','POSITIVE_PARTICIPATION_MINUTES'):
            continue
        p,team,mid,day = item[1]
        category = ('positive' if what.startswith('POSITIVE') else 'no_job' if mid not in prior
                    else 'no_body' if prior[mid]=='SKY_NO_BODY' else 'body')
        observed = observations[mid,str(p)]
        a = db.execute('SELECT * FROM international_appearances WHERE match_id=? AND player_id=?',(mid,p)).fetchone()
        m = db.execute('SELECT madrid_date,home_team_key,away_team_key,duration_minutes FROM international_matches '
                       'WHERE match_id=?',(mid,)).fetchone()
        row = dict(a) if a else {}
        fact = [row[k] for k in ('represented_team_key','participation_status','minutes')] if a else None
        role,value = row.get('participation_status'),row.get('minutes')
        evidence = [digest(row)] if row else []
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='international_fact_evidence'").fetchone():
            evidence.extend(digest(list(x)) for x in db.execute('SELECT * FROM international_fact_evidence '
                            'WHERE match_id=? AND player_id=?',(mid,p)))
        source = [x for x in observed if x.get('player')==str(p) and x.get('team')==team]
        timed = (value is not None and (row.get('reported_minutes')==value or row.get('derived_minutes')==value
                 or any(x['role']==role and x['minutes']==value for x in source)))
        clash = any(x['outcome']=='CONFLICT' or 'CONFLICT' in x['outcome'] or
                    (x['role'] in ('STARTER','SUBSTITUTE_USED') and (x['role']!=role or
                    (value is not None and x['minutes'] not in (None,value)))) for x in source)
        material = any(x[2] for x in panels[mid])
        if not m or m[0]!=day:
            reason = 'DATE_CONFLICT'
        elif team not in m[1:3] or (a and fact[0]!=team):
            reason = 'TEAM_CONFLICT'
        elif not a:
            reason = ('PLAYER_PENDING' if observed else 'NO_EXACT_PLAYER' if material else
                      'NOT_DISPATCHED' if mid not in prior and not panels[mid] else 'NO_BODY')
        elif clash:
            reason = 'CONFLICT'
        elif role not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE','PLAYED_ROLE_UNKNOWN','NOT_IN_MATCHDAY_SQUAD'):
            reason = 'ROLE_PENDING'
        elif category=='positive':
            reason = ('NO_POSITIVE_ROLE' if role not in ('STARTER','SUBSTITUTE_USED') else
                      'UNKNOWN_MINUTES' if value is None else 'NO_POSITIVE_MINUTES' if value<=0 else
                      'CLOCK_PENDING' if not m[3] or value>m[3] or not timed else 'VERIFIED')
        elif role in ('NOT_IN_MATCHDAY_SQUAD','UNUSED_SUBSTITUTE') and (value!=0 or len(evidence)<2):
            reason = 'EXPLICIT_EVIDENCE_PENDING'
        else:
            reason = 'VERIFIED'
        groups[category].append(dict(unit=key,player=str(p),team=team,match=mid,day=day,material=material,
            prior=prior.get(mid),routes=panels[mid],observed=[x['sha256'] for x in observed],fact=fact,
            found=bool(a or source),resolved=reason=='VERIFIED',reason=reason,evidence=evidence))
    groups['children'] = [[url,[r['status'] for r in output['fixtures'] if r['url']==url]] for url in base['held']]
    groups['club'] = [r for r in output['clubs'] if r['url'] in {x['url'] for x in base.get('club',[])}]
    return dict(groups)


def formal(db):
    return ({mid for mid, in db.execute('SELECT match_id FROM international_matches')},
            {(mid,str(p)):[t,r,v] for mid,p,t,r,v in db.execute('SELECT match_id,player_id,represented_team_key,'
                'participation_status,minutes FROM international_appearances')})


def club_formal(db):
    return ({mid for mid, in db.execute('SELECT match_id FROM matches')},
            {(mid,str(p)):[c,r,v] for mid,p,c,r,v in db.execute('SELECT match_id,player_id,club_id,'
                'participation_status,minutes FROM player_match_minutes')})


def delta(before, after, *, revisions=None):
    m,a = before
    n,b = after
    require(m<=n and a.keys()<=b.keys(),'REMOVED_FACT')
    changes = []
    for k,v in b.items():
        if a.get(k)==v:
            continue
        if k in a and (revisions or {}).get(k)==(a[k],v):
            require(a[k][0]==v[0],'REVISION_TEAM')
            changes.append(['REVISE',*k,*v])
        else:
            require(k not in a or (a[k][:2]==v[:2] and a[k][2] is None),'PRIOR_FACT_CHANGED')
            changes.append(['FILL' if k in a else 'ADD',*k,*v])
    require({(r[1],r[2]) for r in changes if r[0]=='REVISE'}==set(revisions or {}),'REVISION_MISMATCH')
    return dict(matches=sorted(n-m),facts=sorted(changes),minutes=sum(
        (r[-1] or 0)-(a[r[1],r[2]][-1] or 0) if r[0]=='REVISE' else (r[-1] or 0) for r in changes))


def persist(db, name, value):
    # Bind large payloads only when they change. The enclosing transaction
    # fixes the snapshot. Outside it the upsert must still decide atomically.
    payload=encoded(value)
    # digest() hashes strings literally, including top-level string states.
    checksum=digest(value if isinstance(value,str) else payload)
    if db.in_transaction and db.execute(
            'SELECT 1 FROM historical_workload_state WHERE name=? AND checksum=?',
            (name,checksum)).fetchone():
        return
    db.execute('INSERT INTO historical_workload_state VALUES(?,?,?) ON CONFLICT(name) DO UPDATE '
               'SET checksum=excluded.checksum,value=excluded.value WHERE checksum!=excluded.checksum',
               (name,checksum,payload))


def _verified_state(db,name):
    """Return the decoded value and its independently recomputed checksum."""
    r = db.execute('SELECT checksum,value FROM historical_workload_state WHERE name=?',(name,)).fetchone()
    if not r:return {},digest({})
    value=json.loads(r[1])
    checksum=digest(value)
    require(checksum==r[0],'RESUME_DIGEST')
    return value,checksum


def resume(db,name):
    return _verified_state(db,name)[0]


from . import plan
from .plan import schedule


def settle(history,queue,output,dated,base,db=None,views=None):
    pending = {kind+':'+str(key):requests for _,_,(kind,key),requests in queue}
    parsed,observed = defaultdict(list),defaultdict(list)
    for r in output['panels']+output['fixtures']+output['clubs']:
        parsed[r['url']].append([r.get('match'),r.get('status'),r.get('sha256')])
    for r in output['observations']:
        observed[r['match']].append(r)
    counts = Counter()
    for name,t in history['tasks'].items():
        key = t['key']
        t['reopen'] = 'DEPENDENCY_OR_SOURCE_CHANGE'
        t['next'] = len(pending.get(name,[]))
        t['target_ids'] = sorted({x[1] for x in t['targets'] if x[1] is not None})
        t['dependency_count'] = len(t['targets'])
        t['parsed'] = [a for url,*_ in t['routes'] for a in parsed[url]]
        match_keys = ({x[0] for x in t['parsed'] if x[0]} if str(key).startswith('fotmob:') else {key})
        t['targets_observed'] = [[r['player'],r['outcome'],r['sha256']] for mid in sorted(match_keys) for r in observed[mid]
                               if r.get('player') in t['target_ids']]
        if t['kind'] in ('management','history'):
            info = history['profile_records'].get(key,{})
            t['profile'] = [info.get('status'),info.get('sha256'),[s for s in dated['spells'] if str(s[1])==key]]
            if key in dated['covered']:
                t['state'] = 'PARTIAL' if name in pending and t['kind']=='management' else 'PROFILE_READ'
            elif info.get('status')=='RETRY':
                t['state'] = 'RETRY'
            elif key in history.get('profile_deferred',[]):
                t['state'] = 'DEFERRED'
            else:
                t['state'] = info.get('status') or 'NO_SOURCE'
        elif any('CONFLICT' in x[1] for x in t['targets_observed']):
            t['state'] = 'CONFLICT'
        elif any(x[2]=='BUDGET_EXHAUSTED' for x in t['routes']):
            t['state'] = 'DEFERRED'
        elif any(x[2] in ('RETRY','TEMPORARILY_FAILED') and x[1]!='RETAINED' for x in t['routes']):
            t['state'] = 'RETRY'
        elif t['routes'] and all(x[1]=='RETAINED' for x in t['routes']):
            t['state'] = 'EXHAUSTED'
        elif t['routes']:
            t['state'] = 'PARTIAL' if any(x[3] for x in t['routes']) else 'NO_BODY'
            if any(x[2]=='REDIRECT_REQUIRES_REVIEW' for x in t['routes']):
                t['state'] = 'REDIRECT_REVIEW'
        if name not in pending and not key.startswith('catalogue:') and t['kind']!='calendar':
            t['state'] = 'CLOSED_OR_REPROJECTED'
        if t['state'] in ('DEFERRED','RETRY'):
            t['reopen'] = 'BUDGET_OR_RETRY_WINDOW'
        counts[t['state']] += 1
    from ops.cloud.historical_target_audit import audit
    history['lineup_trace'] = audit(queue,history['tasks'],output['observations'],db=db,output=output,views=views)
    actions={}
    history.pop('prior_actions',None)
    for key,tr in history['lineup_trace'].items():
        t=history['tasks'].get('lineup:'+key)
        if t is not None:
            t['material_state']='ROWS' if tr.get('physical_rows') else 'BODY' if tr.get('body_refs') else 'UNRESOLVED'
            if t['state']=='NO_SOURCE' and t['material_state']!='UNRESOLVED':
                t['state']='INDIRECT_'+t['material_state']
                counts['NO_SOURCE']-=1
                counts[t['state']]+=1
    return dict(actions={k:v for k,v in actions.items() if k not in ('tasks','pagination')},outcomes=dict(counts),pending=len(pending),new=len(pending.keys()-history['tasks'].keys()),
                runnable=counts['DEFERRED']+counts['RETRY'])


def packages(items,limit=2500):
    # Preserve every distinct raw observation while bounding API response sizes.
    parts = {}
    for i in range(0,len(items),limit):
        parts['observations-%04d'%(i//limit)] = items[i:i+limit]
    index = dict(rows=len(items),digest=digest(items),parts={k:digest(v) for k,v in parts.items()})
    return dict(observations=index,**parts)


def previous_delivery(root,handoff,*,required=None,fetch=None):
    d = handoff.get('latest_delivery',{})
    if d.get('pipeline')!='historical_workload':
        return {}
    checks = {}
    import re
    if required is not None:
        require(set(required)<=d['files'].keys(),'UNKNOWN_REPORT')
    for key,expected in d['files'].items():
        if required is not None and key not in required:
            continue
        require(re.fullmatch('[a-zA-Z0-9_-]+',key) and d['folder']=='historical-workload-','REPORT_PATH')
        path = root/(d['folder']+key+'.json')
        require(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink(),'REPORT_SCOPE')
        if not path.exists() and not fetch:
            raise ValueError('NOT_LOADED_NOT_VERIFIED:'+key)
        if fetch and not path.exists():
            fetch(path.name)
        value = read(path)
        require(digest(value)==expected,'PRIOR_REPORT_DIGEST:'+key)
        checks[key] = dict(sha256=sha(path),bytes=path.stat().st_size)
    return checks


def replay_checkpoint(path):
    args = read(path)
    with closing(sqlite3.connect(Path(args['candidate']).as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory = sqlite3.Row
        prev = resume(db,'views')
        cold,totals,_ = views(db,args['matrix'],args['registrations'],{},args['snapshots'],args['careers'],retained_management=args.get('management'))
        warm,again,changed = views(db,args['matrix'],args['registrations'],prev,args['snapshots'],args['careers'],retained_management=args.get('management'))
        require(not changed and digest(cold)==digest(warm)==digest(prev) and totals==again,'REOPEN_VIEW')
        require(digest(plan.batch_plan(db,args['matrix'],cold,args['careers'],args['records'],inputs=dict(args['scope'],snapshots=args['snapshots']))[0])==_verified_state(db,'queue')[1],'REOPEN_QUEUE')
        require(_verified_state(db,'careers')[1]==digest(args['careers']),'REOPEN_CAREER')
        require(_verified_state(db,'parse-v4')[1]==args['cache'] and
                _verified_state(db,'http')[1]==args['ledger'],'REOPEN_STATE')
        if 'events' in args:require(_verified_state(db,'event-registry')[1]==args['events'],'REOPEN_EVENTS')
        if 'planning' in args:
            material,plan_digest=_verified_state(db,'material-plan')
            ledger,ledger_digest=_verified_state(db,'online')
            require(plan_digest==args['planning'] and material['ledger']==ledger_digest
                    and material['queue']==_verified_state(db,'queue')[1],'REOPEN_PLAN')
            for history in ledger['history'].values():
                for row in history:
                    if row['status']=='CAPTURED':
                        token=row['sha256']
                        require(sha(path.parent/'network'/row['run']/'wire'/token)==token,'REOPEN_ORIGINAL')
        compare_frozen(args['snapshots'],cold)


def followups(previous,diff):
    """Re-evaluate unresolved assignments from committed batches, including fills."""
    by_key={}
    for domain in ('national','club'):
        for op,mid,p,*row in [*previous.get(domain,{}).get('facts',[]),*diff[domain]['facts']]:
            by_key[domain,mid,str(p)]=[op,mid,p,*row]
    return {domain:dict(facts=[v for k,v in by_key.items() if k[0]==domain]) for domain in ('national','club')}


def begin_batch(db,frozen,careers,management,links):
    """FK parents, facts and checkpoint must commit or roll back together."""
    from . import identity
    if not db.in_transaction:db.execute('BEGIN IMMEDIATE')
    return identity.build(db,frozen,careers,management,links)


def apply(candidate,folder,inputs,initial,*,fetch=None,delivery_run=None):
    """Single historical workload transaction, including final views and restart check."""
    from . import cycle,routes,demand,online
    from .view import rolling
    from ..historical_local_state import save
    from squad_pipeline.international_store import migrate
    require(candidate==folder/'candidate.sqlite' and sha(candidate)==initial,'ISOLATED_INPUT')
    matrix=inputs['matrix']
    frozen=inputs['snapshots']
    management=inputs['management']
    careers=inputs['careers']
    require(digest(careers)==inputs['careers_sha'],'CAREER_DIGEST')
    dated=dict(careers=careers,covered={p for p,x in careers.items() if x},
               spells=inputs.get('spells',[]),external=inputs.get('external',{}))
    with closing(sqlite3.connect(candidate)) as db,db:
        db.row_factory=sqlite3.Row
        migrate(db)
        db.execute('PRAGMA foreign_keys=ON')
        previous_views=resume(db,'views')
        ledger=resume(db,'online')
        receipt=None
        if delivery_run:
            progress=read(folder/'progress.json')
            task=progress['binding']['task']
            legacy=[]
            if progress.get('earlier'):
                require(sha(folder/'earlier.json')==progress['earlier'],'HISTORY_DRIFT')
                legacy=read(folder/'earlier.json')
            from .physical import repair
            registry=repair(db,inputs,previous_views,ledger)
            if registry or ledger.get('task') != task:
                keys = online.PersonKeys.context(db,inputs,previous_views)
                if registry:
                    require(not callable(getattr(fetch,'acquire',None)),'REPAIR_OFFLINE_FIRST')
                    online.restate(db,ledger,legacy,registry,keys)
                remap = resume(db,'event-restatement').get('remap',{})
                online.inherit(ledger,folder,task,online.union(db,inputs,previous_views,keys=keys),
                               legacy,keys,remap)
        before=formal(db)
        clubs=club_formal(db)
        if delivery_run and callable(getattr(fetch,'acquire',None)):
            require(inputs.get('offline') and previous_views and 'inventory' in inputs,'BOUND_STOCK_REQUIRED')
            receipt=fetch.acquire(initial)
            if 'stop' in receipt:
                raise ValueError('COLLECTION_STOP:'+receipt['stop']['action'])
            online.receive(folder,ledger,receipt,resume(db,'material-plan'))
        if ledger:inputs=online.overlay(folder,inputs,ledger)
        review=inputs.get('_reviewed_calendar') or {}
        if review.get('kind') in ('appearance_review','event_review'):
            table='event-reviews' if review['kind']=='event_review' else 'appearance-reviews'
            require(review.get('parent')==initial or resume(db,table).get('last')==digest(review),
                    'REVIEW_PARENT')
        inputs=cycle.prepare(db,folder,inputs)
        careers=inputs['careers']
        dated.update(careers=careers,covered={p for p,x in careers.items() if x},spells=inputs.get('spells',[]),external=inputs.get('external',{}))
        current,totals,_=views(db,matrix,inputs.get('spells',[]),{},frozen,careers,retained_management=management)
        compare_frozen(frozen,current)
        fixed=resume(db,'fixed-priority') or {k:sorted(g,key=lambda p:(-g[p]['priority'],p))[:11] for k,g in current.items()}
        baseline=current
        cycle.reuse_index(db,inputs)
        if inputs['_typed'] or inputs['_partial'] or inputs['_calendar_facts']:
            current,_,_=views(db,matrix,inputs.get('spells',[]),current,frozen,careers,retained_management=management)
        retained=resume(db,'assignment-facts')
        if inputs.get('_approved_revisions'):
            keys=inputs['_approved_revisions']
            retained['club']=dict(facts=[r for r in retained.get('club',{}).get('facts',())
                                         if (r[1],str(r[2])) not in keys])
        outstanding=destinations(db,current,retained,current,retained=True,dated=dated)['records'] if retained else []
        queue,catalogue=plan.batch_plan(db,matrix,current,careers,outstanding,inputs=inputs)
        previous=resume(db,'http')
        history,output,changed,identities,cache_digest,base=cycle.run(
            db,folder,inputs,current,queue,previous,careers,fetch,catalogue)
        reopened=output['reopened']
        diff=dict(national=delta(before,formal(db)),club=delta(clubs,club_formal(db),revisions=inputs.pop('_approved_revisions',None)))
        view,totals,dirty=views(db,matrix,inputs.get('spells',[]),current,frozen,careers,retained_management=management)
        checks=compare_frozen(frozen,view)
        # A version change can reproject existing facts before collection.
        # The committed union, not that intermediate projection, is the baseline.
        origin=previous_views or baseline
        routing=destinations(db,view,diff,origin,dated=dated)
        pending=routing['records']
        tracked=followups(retained,diff)
        outstanding=destinations(db,view,tracked,current,dated=dated)['records']
        persist(db,'assignment-facts',tracked)
        if delivery_run:
            envelope=receipt or dict(records=[],plan=[],wire=[],run=delivery_run,eligible=0,holds={})
            tokens={r['sha256'] for r in ledger['attempts'].values()
                    if r['status']=='CAPTURED' and r['run'].startswith(ledger['task']+'-')}
            proofs={}
            before=online.union(db,inputs,origin)
            current_keys=online.PersonKeys.context(db,inputs,view)
            after=online.union(db,inputs,view,keys=current_keys)
            online.mirror_exclusions(ledger,view,current_keys)
            held={(p,t,m,n) for group in origin.values() for p,x in group.items()
                  for day,t,m,n,role in x['unattributed'] if n}
            sources=defaultdict(set)
            for row in output['observations']+output['clubs']:
                if not row.get('match') or row.get('sha256') not in tokens:continue
                for player in row.get('players',[row]):
                    if player.get('player') and player.get('minutes'):
                        sources[str(player['player']),row['match']].add(row['sha256'])
            spans=defaultdict(list)
            for spell,_ in history.get('refreshed_spells',[]):
                c,p,a,b,t,*_=spell
                if t in tokens:spans[str(c),str(p)].append((a,b,t))
            for k,(u,p,day,domain,m,n,role) in after.items():
                if not n or k in before and before[k][5] is not None:continue
                evidence={t for a,b,t in spans[u.split(':')[0],p] if a<=day<b}
                if (p,domain,m,n) not in held:evidence.update(sources[p,m])
                if evidence:proofs[k]=sorted(evidence)
            gain=online.account(ledger,before,after,dict(envelope,proofs=proofs),view,
                                spells=history.get('refreshed_spells',()))
            gain['receipt']=digest(envelope)
            persist(db,'online',ledger)
        low=[]
        scope={}
        after,catalogue=plan.batch_plan(db,matrix,view,careers,outstanding,reviews=low,inputs=inputs,scope=scope)
        persist(db,'unit-discovery',scope)
        aliases=output['physical_ids']
        history['low_frequency']=low
        result=settle(history,after,output,dated,base,db,view)
        next_rules=routes.enumerate_routes(db,inputs,after,careers,history,set(output['withdrawn']))
        if delivery_run:
            import time
            material=plan.material_plan(db,inputs,view,after,catalogue,next_rules,careers,ledger,fixed,time.time())
            material['coverage']['clock_reviews']=output['clock_reviews']
            from .completion import assessment
            material['completion']=assessment(view,matrix,after,material['coverage'],material['items'],ledger)
            persist(db,'material-plan',material)
        next_jobs,_,next_steps=plan.dispatch(after,history,{},next_rules,inputs.get('offline'))
        history['next_dispatch']=next_steps
        actions=history['actions']=routes.describe(history,after,next_steps)
        result.update(history_read=output['history_read'],runnable=len(next_jobs),assessed=len(output['assessed']),decoded=len(output['parsed']),
                      reused_fields=len(output['hits']),low_frequency=len(low),actions={k:v for k,v in actions.items() if k!='tasks'})
        for k,val in [('http',history),('queue',after),('views',view),
                      ('careers',careers),('fixed-priority',fixed)]:
            persist(db,k,val)
        require(not db.execute('pragma foreign_key_check').fetchone(),'FOREIGN_KEY')
        if delivery_run:event_digest=_verified_state(db,'event-registry')[1]
        db.commit()
    args=dict(scope={k:inputs[k] for k in ('matrix','directories','external','spells','calendar_index') if k in inputs},candidate=str(candidate),matrix=matrix,registrations=inputs.get('spells',[]),snapshots=frozen,careers=careers,
              records=outstanding,cache=cache_digest,ledger=digest(history),management=management)
    if delivery_run:
        args['planning']=digest(material)
        args['events']=event_digest
    save(folder/'reopen.json',args)
    replay_checkpoint(folder/'reopen.json')
    def keyed(v):
        return sorted([[u,p,*r] for u,g in v.items() for p,x in g.items() for r in x['included']])
    windows=[]
    pending=list(pending)
    affected={(r['player_id'],r['day']) for r in pending}
    previous_keys={tuple(r) for r in keyed(origin)}
    for _,p,day,*_ in sorted(previous_keys.symmetric_difference(map(tuple,keyed(view))),key=str):
        if (p,day) not in affected:
            pending.append(dict(player_id=p,day=day))
            affected.add((p,day))
    for _,_,player,day,_,_ in reopened:
        if player and (str(player),day) not in affected:
            pending.append(dict(player_id=str(player),day=day))
            affected.add((str(player),day))
    for r in pending:
        p=r['player_id']
        def entries(v):
            return [row for g in v.values() if p in g for row in g[p]['included']]
        old_rows,new_rows=entries(origin),entries(view)
        for i in range(28):
            day=plus(r['day'],i)
            windows.append([p,day,rolling(old_rows,day),rolling(new_rows,day)])
    report=dict(input_sha256=initial,output_sha256=sha(candidate),resume='PASS',replay='PASS',
        counts=result,dispatch=dict(Counter(history['dispatch'].values())),net=routing['net'],diff=diff,changed=changed,
        units=totals,freeze=checks,queue=digest(after),prior=digest(queue),alias=aliases,
        workload=[digest(keyed(origin)),digest(keyed(view))],n=[len(keyed(origin)),len(keyed(view))],
        windows=windows,route=routing,acquired=history['calls'],loaded=history['selected'])
    if delivery_run is None:return report,{}
    require(inputs.get('offline') and not history['calls'] and previous_views,'FULL_PARENT_REQUIRED')
    old=keyed(previous_views)
    new=keyed(view)
    prior_rows={tuple(r) for r in old}
    new_rows={tuple(r) for r in new}
    delta_rows=dict(added=sorted(new_rows-prior_rows,key=str),removed=sorted(prior_rows-new_rows,key=str))
    def assignments(groups):
        return {(unit,p):[row['status'],row['periods']] for unit,g in groups.items() for p,row in g.items()}
    previous_periods,periods=assignments(previous_views),assignments(view)
    delta_rows['membership']=[[unit,p,previous_periods.get((unit,p)),periods.get((unit,p))]
        for unit,p in sorted(previous_periods.keys()|periods.keys())
        if previous_periods.get((unit,p))!=periods.get((unit,p))]
    business=bool(delta_rows['membership'] or old!=new or any(r['facts'] or r['matches'] for r in diff.values()))
    delivery=inputs['delivery']
    files=dict(delta=diff,destinations=routing,acquisition=history,queue=after,
               fixtures=output['fixtures'],panels=output['panels'],dirty=dirty,
               evidence=dict(identities=identities,reopened=reopened,withdrawn=output['withdrawn']),
               changes=delta_rows,stock=dict(windows=inputs['windows'],bodies=inputs['bodies'],
                   captures=inputs['captures'],missing=inputs['missing_material']))
    files.update({u.replace(':','-').replace('/','_'):g for u,g in view.items()})
    if receipt:
        files['transport']=receipt
    report['gain']=gain
    if material and 'completion' in material:
        report['completion']=material['completion']
    report['planning']=digest(material)
    files.update(packages(output['observations']))
    current_files={k:digest(z) for k,z in files.items()}
    report.update(production=True,pipeline='historical_workload',mode='OFFLINE',
        status='COMMITTED',run=delivery_run,source_requests=0,totals=totals,
        accepted=delivery['accepted'],source_ready=delivery['source_ready'],
        snapshot_check=delivery['snapshot_check'],archive_origin=inputs['archive_origin'],
        archive_path=inputs['archive_path'],folder='historical-workload-',files={'spells':delivery['files']['spells'],**current_files},
        changed_files=sorted(current_files),local_delta=dict(business=business,membership=len(delta_rows['membership']),added=len(new_rows-prior_rows),
          removed=len(prior_rows-new_rows),minutes=sum(r[5] or 0 for r in new)-sum(r[5] or 0 for r in old)))
    if receipt:
        require(gain['net']==report['net'],'GAIN_DRIFT')
        report.update(mode='STOCK_WITH_GET',source_requests=len(receipt['wire']),acquired=len(receipt['wire']))
    require(report['net']==report['local_delta']['minutes'],'WORKLOAD_DELTA_DRIFT')
    return report,{'historical-workload-'+k+'.json':z for k,z in files.items()}
