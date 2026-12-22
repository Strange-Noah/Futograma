"""Isolated historical workload runner. Called after verified restore, before normal export."""
from collections import Counter, defaultdict
from contextlib import closing
import gzip
import json
import os
import sqlite3
from pathlib import Path
from ops.cloud import historical_material_index as packs, historical_squad_material as stock
from ops.cloud.historical_batch import local_path, write, unit_window
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest, encoded
from .facts import replay, require
from .view import views, plus, destinations


from ops.cloud.historical_dependencies import windowed


def read(path):
    return json.loads(path.read_bytes())


def baseline(prior):
    d = prior['latest_delivery']
    unit = {x['match']:x['unit'] for x in d['fixture_admission']['review']}
    comps = {x['match']:str(x.get('directory_check',{}).get('competition','')) for x in d['fixture_admission']['review']}
    return dict(database=prior['database_sha256'], directories=d['national_production']['directories'],
                held=[r['url'] for r in d['national_production']['child_details']
                      if r.get('reason') == 'NO_FROZEN_TEAM_LINK'],
                club=[dict(x,unit=unit[x['url']],competition=comps[x['url']]) for x in d['catalogue_followup'] if x['url'] in unit],
                missing=[[u,m] for u,x in d['graded_scope'].items() for m in x['missing']],
                sky=d['national_replay']['sky']['review'])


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


def snapshot(store,handoff,work,stream_dir=None):
    from ops.cloud.historical_static import project
    from .facts import rows
    result,inputs = {},{}
    targets = {k.replace(':','-').replace('/','_')+'.json.gz':k for k in handoff['accepted_snapshots']}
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
            actual = {(v[1],v[2]):v for field in ('included','unattributed','supplementary') for v in x[field]}
            actual.update({(r['other'][1],r['other'][2]):r['other'] for r in x.get('overlaps',[])})
            for row in values:
                merged = actual[row[1],row[2]]
                require(merged==row or (row[3] is None and merged[:3]==row[:3] and merged[4]==row[4]),'FROZEN_VALUE')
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


@windowed
def delta(before, after):
    m,a = before
    n,b = after
    require(m<=n and a.keys()<=b.keys(),'REMOVED_FACT')
    changes = []
    for k,v in b.items():
        if a.get(k)==v:
            continue
        require(k not in a or (a[k][:2]==v[:2] and a[k][2] is None),'PRIOR_FACT_CHANGED')
        changes.append(['FILL' if k in a else 'ADD',*k,*v])
    return dict(matches=sorted(n-m),facts=sorted(changes),minutes=sum(r[-1] or 0 for r in changes))


def persist(db, name, value):
    db.execute('INSERT INTO historical_workload_state VALUES(?,?,?) ON CONFLICT(name) DO UPDATE '
               'SET checksum=excluded.checksum,value=excluded.value WHERE checksum!=excluded.checksum',
               (name,digest(value),encoded(value)))


def resume(db,name):
    r = db.execute('SELECT checksum,value FROM historical_workload_state WHERE name=?',(name,)).fetchone()
    if r:
        value = json.loads(r[1])
        require(digest(value)==r[0],'RESUME_DIGEST')
        return value
    return {}


@windowed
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
                if (domain,mid) in missing:
                    refs['minutes',str(mid)].add((day,plus(day,1)))
            for day,mid,t in x['possible']+x.get('explore',[]):
                refs['lineup',str(mid)].add((day,plus(day,1)))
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
                tasks[task].append([key,p,rank,x['priority'],sorted(map(list,windows)),x.get('dependency')])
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


@windowed
def settle(history,queue,output,dated,base,db=None,views=None):
    pending = {kind+':'+key:requests for _,_,(kind,key),requests in queue}
    legacy = {x[1][2] for _,x in base['missing'] if x[0] in ('CALLUP_OR_COMPLETE_SHEET','POSITIVE_PARTICIPATION_MINUTES')}
    parsed,observed = defaultdict(list),defaultdict(list)
    for r in output['panels']+output['fixtures']+output['clubs']:
        parsed[r['url']].append([r.get('match'),r.get('status'),r.get('sha256')])
    for r in output['observations']:
        observed[r['match']].append(r)
    counts = Counter()
    for name,t in history['tasks'].items():
        key = t['key']
        t['outside_legacy'] = key not in legacy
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
    natives=defaultdict(set)
    if db is not None:
        for p,n in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
            if str(n).isdigit():
                natives[str(p)].add(str(n))
        for p,r in dated.get('snapshot_links',{}).items():
            natives[p].add(str(r['native']))
    actions=recommend(history['tasks'],queue,history['lineup_trace'],history.get('pages',{}),
        history.pop('prior_actions',{}),low=history.get('low_frequency',[]),processed=True,holds=history.get('holds'),natives=natives)
    history['actions']=actions
    legacy_counts=dict(counts)
    for key,tr in history['lineup_trace'].items():
        t=history['tasks'].get('lineup:'+key)
        if t is not None:
            t['material_state']='ROWS' if tr.get('physical_rows') else 'BODY' if tr.get('body_refs') else 'UNRESOLVED'
            if t['state']=='NO_SOURCE' and t['material_state']!='UNRESOLVED':
                t['legacy_state']=t['state']
                t['state']='INDIRECT_'+t['material_state']
                counts['NO_SOURCE']-=1
                counts[t['state']]+=1
    return dict(legacy_outcomes=legacy_counts,actions={k:v for k,v in actions.items() if k not in ('tasks','pagination')},outcomes=dict(counts),pending=len(pending),new=len(pending.keys()-history['tasks'].keys()),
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
        if fetch and not path.exists():
            fetch(path.name)
        value = read(path)
        require(digest(value)==expected,'PRIOR_REPORT_DIGEST:'+key)
        checks[key] = dict(sha256=sha(path),bytes=path.stat().st_size)
    return checks


def withheld(candidate,base,refs,archive,hints,zones,cache,careers,output):
    """Only the ephemeral copy sees an unknown minute. Preserve represented team and role."""
    keys = sorted({(r['match'],r['player']) for r in output['observations']
                   if r['outcome']=='EXISTING' and r['minutes'] and r.get('player')})
    if not keys:
        return dict(status='NO_COMPATIBLE_CLOCK',business_increment=0)
    with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(':memory:')) as trial:
        source.backup(trial)
        trial.row_factory = sqlite3.Row
        before = formal(trial)
        chosen = []
        for k in keys:
            old = before[1].get(k)
            if not old or not old[2] or old[1] not in ('STARTER','SUBSTITUTE_USED'):
                continue
            trial.execute('UPDATE international_appearances SET minutes=NULL,reported_minutes=NULL,derived_minutes=NULL '
                          'WHERE match_id=? AND player_id=?',k)
            trial.execute('DELETE FROM international_fact_evidence WHERE match_id=? AND player_id=?',k)
            chosen.append(k)
            if len(chosen)==8:
                break
        replay(trial,base,refs,archive,hints,zones,cache,careers)
        after = formal(trial)
        rebuilt = [list(k) for k in chosen if before[1][k]==after[1].get(k)]
        return dict(status='REBUILT' if rebuilt else 'PENDING',business_increment=0,chosen=chosen,rebuilt=rebuilt,
                    other_drift=sum(v!=after[1].get(k) for k,v in before[1].items() if k not in chosen))


def replay_checkpoint(path):
    args = read(path)
    with closing(sqlite3.connect(Path(args['candidate']).as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory = sqlite3.Row
        prev = resume(db,'views')
        cold,totals,_ = views(db,args['matrix'],args['registrations'],{},args['snapshots'],args['careers'])
        warm,again,changed = views(db,args['matrix'],args['registrations'],prev,args['snapshots'],args['careers'])
        require(not changed and digest(cold)==digest(warm)==digest(prev) and totals==again,'REOPEN_VIEW')
        require(digest(schedule(cold,args['careers'],args['records']))==digest(resume(db,'queue')),'REOPEN_QUEUE')
        require(digest(resume(db,'parse-v4'))==args['cache'] and
                digest(resume(db,'http'))==args['ledger'],'REOPEN_STATE')
        compare_frozen(args['snapshots'],cold)


@windowed
def apply(store,handoff,work,root,checkpoint,matrix,receipt,parent,modules,*,local=None):
    run = (local['url'] if local else
           'https://github.com/Strange-Noah/Futograma-data/actions/runs/'+os.environ['GITHUB_RUN_ID'])
    checked = local['checked'] if local else previous_delivery(root,handoff)
    candidate = local_path(read(checkpoint)['candidate'])
    initial = local['input'] if local else handoff['database_sha256']
    require(sha(candidate)==initial and all(candidate.resolve()!=(ROOT/x['database']).resolve()
            for x in handoff['accepted_snapshots'].values()),'ISOLATED_INPUT')
    track = handoff['workstream_checkpoint']
    prior = track['autonomous']
    spec = read(root/'historical-replay-inputs.json')
    archive = stock.index(ROOT/'.cloud')
    bundles = packs.references(root,track,spec,handoff['database_sha256'])
    hints = packs.unpack(root,bundles,work,archive)
    sources = read(root/'historical-reviewed-reports.json') if (root/'historical-reviewed-reports.json').exists() else {}
    zones = sources.get('national',{}).get('venue_zones',{})
    refs = dict(prior.get('reviewed_sources',{}))
    refs.update(handoff['latest_delivery'].get('reviewed_sources',{}).get('by_url',{}))
    frozen,snapshots = local['frozen'] if local else snapshot(store,handoff,work)
    receipt('workload-restore',snapshots=len(frozen),bodies=len(archive[0]))
    with closing(sqlite3.connect(candidate)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        # Read-only acquisition planning precedes the write transaction.
        db.execute('CREATE TABLE IF NOT EXISTS historical_workload_state(name TEXT PRIMARY KEY,checksum TEXT,value TEXT)')
        base = resume(db,'baseline') or baseline(handoff)
        cache = resume(db,'parse-v4')
        previous = resume(db,'views')
        before = formal(db)
        club_before = club_formal(db)
        registrations = []
        proof = read(root/track['audit']['registration_source'])
        cohort = read(ROOT/proof['cohorts'])
        for pid,x in cohort['classifications'].items():
            ev = x.get('evidence') or {}
            if (ev.get('source_sha256')==proof['source']['sha256'] and ev.get('scope')=='SENIOR_REGISTRATION'
                    and ev.get('authority')=='OFFICIAL' and ev.get('source_status')=='SUCCESS' and ev.get('effective_from')
                    and ev.get('end_exclusive') and ev in x['decision'].get('evidence',[])
                    and ev.get('official_clubs')==[proof['unit'].split(':')[0]] and x['decision']['cohort']=='FIRST_TEAM'):
                registrations.append([int(ev['official_clubs'][0]),int(pid),ev['effective_from'],
                                      ev['end_exclusive'],ev['source_sha256']])
        from .collect import collect
        from .collect import profiles,venue_map,snapshot_profiles
        supplemental = snapshot_profiles(db,snapshots)
        old_http = resume(db,'http')
        dated = profiles(db,supplemental,old_http.get('pages'))
        zones = {**venue_map(),**zones}
        audit = read(root/'historical-workload-origin.json')
        origin = {domain:dict(facts=[r for b in audit for r in b['delta'][domain]['facts']])
                  for domain in ('club','national')}
        current,_,_ = views(db,matrix,registrations+dated['spells'],{},snapshots,dated['careers'])
        more = resume(db,'later-keys')
        for domain,values in more.items():
            origin[domain]['facts'].extend(values)
        start = destinations(db,current,origin,current,retained=True,dated=dated)
        reviews=[]
        tasks = schedule(current,dated['careers'],start['records'],reviews)
        planned=recommend(old_http.get('tasks',{}),tasks,old_http.get('lineup_trace',{}),
            old_http.get('pages',{}),old_http.get('actions',{}).get('tasks',{}),holds=old_http.get('holds'))
        live=[row for row in tasks if planned['tasks'][':'.join(row[2])]['action'] in
              ('NEW_TASK','FETCH_PENDING','NEXT_PAGE','DISCOVERY_REQUIRED','COVERAGE_GAP')]
        history = collect(db,base,old_http,refs,archive,work,prior,live,dated['careers'],current,matrix)
        history['execution_plan']=planned
        history['low_frequency']=reviews
        from .collect import acquire_histories
        history['career_batch'] = acquire_histories(db,store,work,read(root/'historical-source-inputs.json'),
                                                    current,prior,history,dated['covered'],supplemental,archive[0])
        for name,task in old_http.get('tasks',{}).items():
            if name in planned['tasks']:
                history['tasks'].setdefault(name,task)
        if history['career_batch']['found'] or history.get('pages'):
            dated = profiles(db,supplemental,history.get('pages'))
        registrations.extend(dated['spells'])
        db.execute('BEGIN IMMEDIATE')
        receipt('workload-acquired',calls=history['calls'],bytes=history['bytes'],waiting=history['waiting'])
        output = replay(db,base,refs,archive,hints,zones,cache,dated['careers'])
        history['season_index']=output.pop('personal')
        after = formal(db)
        diff = delta(before,after)
        club_after = club_formal(db)
        club_diff = delta(club_before,club_after)
        diff['domains'] = dict(club=club_diff,national=dict(diff))
        for key in ('minutes','facts','matches'):
            diff[key] = diff[key]+club_diff[key]
        receipt('workload-evidence',matches=len(diff['matches']),facts=len(diff['facts']),parsed=len(cache))
        groups = samples(base,output,db)
        view,totals,dirty = views(db,matrix,registrations,previous,snapshots,dated['careers'])
        require(len(view)==len(matrix['units']) and all(k in view for k in snapshots),'SCOPE')
        checks = compare_frozen(snapshots,view)
        routing = destinations(db,view,diff['domains'],previous,dated=dated)
        flows = destinations(db,view,origin,current,retained=True,dated=dated)
        pending = flows['records']+routing['records']
        flows['scope_checks'] = dict(Counter(r['scope_check']['state'] for r in flows['records'] if 'scope_check' in r))
        for domain,items in diff['domains'].items():
            more.setdefault(domain,[]).extend(r for r in items['facts'] if r[0]=='ADD')
        persist(db,'later-keys',more)
        history['low_frequency']=[]
        queue = schedule(view,dated['careers'],pending,history['low_frequency'])
        outcome = settle(history,queue,output,dated,base,db,view)
        persist(db,'http',history)
        persist(db,'baseline',base)
        persist(db,'parse-v4',cache)
        persist(db,'views',view)
        persist(db,'partial',output)
        persist(db,'queue',queue)
        replay(db,base,refs,archive,hints,zones,resume(db,'parse-v4'),dated['careers'])
        require(formal(db)==after and club_formal(db)==club_after,'REPLAY_DRIFT')
        again,check,changed = views(db,matrix,registrations,resume(db,'views'),snapshots,dated['careers'])
        require(not changed and totals==check and digest(view)==digest(again) and
                digest(schedule(again,dated["careers"],pending))==digest(queue),'CHECKPOINT_DRIFT')
        require(not db.execute('PRAGMA foreign_key_check').fetchone(),'FOREIGN_KEY')
        schema = {t:[x[1] for x in db.execute('PRAGMA table_info('+t+')')] for t in
            ('squad_observations','validation_roster_membership','player_match_minutes','verified_identity_links','matches')}
    import subprocess,sys
    from ops.cloud.historical_batch import recount
    for row in matrix['units']:
        key = str(row['club_id'])+':'+row['unit']
        if not row['data_accepted']:
            if not recount(candidate,row):
                row.update(canonical_matches=0,canonical_player_rows=0,numeric_minutes=0,unknown_minutes=0,
                           club_minutes=0,club_competition_coverage=[],canonical_national_matches=0,
                           canonical_national_player_rows=0,national_numeric_minutes=0)
            row['working'] = totals[key]
            require(row['club_minutes']==totals[key]['knownClub'],'MATRIX_WORKLOAD')
    matrix['candidate'] = str(candidate.relative_to(ROOT))
    state = (local['temp'] if local else Path(os.environ['RUNNER_TEMP'])/'historical-delivery')/'restart-input.json'
    write(state,dict(candidate=str(candidate),matrix=matrix,registrations=registrations,snapshots=snapshots,
                     careers=dated['careers'],records=pending,cache=digest(cache),ledger=digest(history)))
    subprocess.run([sys.executable,'-B','-m','ops.cloud.historical_workload.engine',str(state)],check=True,cwd=ROOT)
    experiment = None
    if not diff['facts'] and not diff['matches']:
        experiment = withheld(candidate,base,refs,archive,hints,zones,cache,dated['careers'],output)
    current = sha(candidate)
    prefix = 'historical-workload-'
    report = dict(mode='AUTONOMOUS',pipeline='historical_workload',modules=modules,
        status='VERIFIED_INCREMENT' if diff['facts'] or diff['matches'] else 'REPLAY_VERIFIED',source_ready=handoff['source_ready'],
        accepted=len(frozen),phase='WORKLOAD',source_requests=history['calls'],waiting=history['waiting'],holds=history['holds'],ordinary_export='NOT_RUN',
        run=run,input_sha256=initial,
        output_sha256=current,parent=parent,audit_followup=dict(rounds=0),batches=[],
        counts=dict(matches=len(diff['matches']),appearances=sum(x[0]=='ADD' for x in diff['facts']),
                    filled=sum(x[0]=='FILL' for x in diff['facts']),minutes=diff['minutes'],
                    parsed=len(cache),dirty=len(dirty),queue=len(queue)),
        totals=totals,holdout=experiment,dispatch=outcome,origin=flows['breakdown'],net=routing['net'],business_changes=len(routing['changes']),samples={k:len(v) for k,v in groups.items()},snapshot_check=frozen,
        reasons={k:dict(Counter(x.get('status') or x.get('outcome') for x in v)) for k,v in output.items()},
        directory_batch=history.get('calendar_batch'),career_batch=history["career_batch"],profile_spells=len(dated['spells']),profile_sources=dated['captures'],replay='PASS',resume='PASS',schema=schema,folder=prefix)
    files = dict(destinations=routing,origin_flow=flows,frozen=checks,spells=dated,acquisition=history,delta=diff,regression=groups,fixtures=output['fixtures'],panels=output['panels'],
                 examples={k:list(v.values())[:2] for k,v in view.items()},dirty=dirty,queue=queue)
    for k,v in view.items():
        files[k.replace(':','-').replace('/','_')] = v
    files.update(packages(output['observations']))
    report['previous_files'] = checked
    report['files'] = {k:digest(v) for k,v in files.items()}
    track['workload'] = dict(code=handoff['historical_execution']['code_commit'],database=current,
                             prefix=prefix,baseline=base['database'],modules=modules)
    receipt('workload-verified',**report['counts'])
    return report,candidate,{prefix+k+'.json':v for k,v in files.items()}


if __name__=='__main__':
    import sys
    replay_checkpoint(Path(sys.argv[1]))

@windowed
def recommend(tasks,queue,trace,pages,prior=None,*,low=(),policy=None,processed=False,holds=None,natives=None):
    """Describe work, never grant authority to perform it. Scope every dependency."""
    from . import facts,collect,history,view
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
