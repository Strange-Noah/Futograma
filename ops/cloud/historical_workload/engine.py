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
from .view import views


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


def snapshot(store, handoff, work):
    result = {}
    targets = {k.replace(':','-').replace('/','_')+'.json.gz':k for k in handoff['accepted_snapshots']}
    for tag in handoff['workstream_checkpoint']['static']['releases']:
        release = store.api('GET',store.base+'/releases/tags/'+tag)
        for item in release['assets']:
            key = targets.get(item['name'])
            if not key:
                continue
            path = work/item['name']
            store.download(item['id'],path)
            require('sha256:'+sha(path)==item['digest'],'STATIC_DIGEST')
            obj = json.loads(gzip.decompress(path.read_bytes()))
            expected = handoff['accepted_snapshots'][key]['sha256']
            require(obj['unit_key']==key and obj['original']['sha256']==expected
                    and digest(obj['facts'])==obj['facts_sha256'], 'SNAPSHOT_CHANGED')
            counts = {k:len(obj['facts'][k+'_appearances']) for k in ('club','national')}
            require(all(n==obj['counts'][k+'_rows'] for k,n in counts.items()), 'SNAPSHOT_ROWS')
            result[key] = dict(tag=tag,asset=item['name'],sha256=sha(path),database=expected,
                               facts=obj['facts_sha256'],rows=counts,players=len(obj['frozen_roster']['player_ids']))
    require(set(result)==set(targets.values()),'MISSING_SNAPSHOT')
    return result


def samples(base, output, db):
    prior = {mid:reason for mid,_,reason in base['sky']}
    groups = defaultdict(list)
    panels, observations = defaultdict(list), defaultdict(list)
    for r in output['panels']:
        for mid in set(r['bound']+[r.get('match')]):
            panels[mid].append([r['url'],r['status']])
    for r in output['observations']:
        for p in r['candidates']:
            observations[r['match'],p].append([r['name'],r['role'],r['minutes'],r['outcome']])
    for key, item in base['missing']:
        what = item[0]
        if what == 'INDEPENDENT_TEAM_CALENDAR':
            groups['calendar'].append([key,item[1],item[2] if len(item)>2 else None,
                [r['match'] for r in output['fixtures'] if item[1] in r.get('teams',[])]])
        if what in ('CALLUP_OR_COMPLETE_SHEET','POSITIVE_PARTICIPATION_MINUTES'):
            p,team,mid,day = item[1]
            category = ('positive' if what.startswith('POSITIVE') else 'no_job' if mid not in prior
                        else 'no_body' if prior[mid]=='SKY_NO_BODY' else 'body')
            evidence = observations[mid,str(p)]
            fact = db.execute('SELECT represented_team_key, participation_status,minutes FROM international_appearances '
                              'WHERE match_id=? AND player_id=?',(mid,p)).fetchone()
            groups[category].append(dict(unit=key,player=str(p),team=team,match=mid,day=day,
                    prior=prior.get(mid),routes=panels[mid],observed=evidence,fact=list(fact) if fact else None,
                    reason='FACT' if fact else 'CANDIDATE' if evidence else 'NO_ROUTE' if not panels[mid]
                           else 'NO_EXACT_PLAYER' if any(x[1]=='PARSED' for x in panels[mid]) else 'SOURCE_PENDING'))
    groups['children'] = [[url,[r['status'] for r in output['fixtures'] if r['url']==url]] for url in base['held']]
    groups['club'] = output['clubs']
    return dict(groups)


def formal(db):
    return ({mid for mid, in db.execute('SELECT match_id FROM international_matches')},
            {(mid,str(p)):[t,r,v] for mid,p,t,r,v in db.execute('SELECT match_id,player_id,represented_team_key,'
                'participation_status,minutes FROM international_appearances')})


def club_formal(db):
    return ({mid for mid, in db.execute('SELECT match_id FROM matches')},
            {(mid,str(p)):[c,r,v] for mid,p,c,r,v in db.execute('SELECT match_id,player_id,club_id,'
                'participation_status,minutes FROM player_match_minutes')})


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


def schedule(views):
    tasks = defaultdict(list)
    for key,group in views.items():
        for rank,x in enumerate(sorted(group.values(),key=lambda r:(-r['priority'],r['player']))):
            p = x['player']
            refs = [('minutes',mid) for _,mid,_ in x['missing_minutes']]
            refs.extend(('lineup',mid) for _,mid,_ in x['possible'])
            refs.extend(('calendar',t) for t,*_ in x['links'] if str(t).startswith('national:'))
            if x['unattributed'] or x['status']=='PENDING':
                refs.append(('management',p))
            if not x['observed'] and x['status']!='EXCLUDED':
                refs.append(('history',p))
            for kind,ident in set(refs):
                tasks[kind,str(ident)].append([key,p,rank,x['priority']])
    main, explore = [], []
    for key,req in tasks.items():
        item = [sum(x[3] for x in req),len(req),list(key),sorted(req)]
        (main if any(x[2]<11 for x in req) else explore).append(item)
    main.sort(reverse=True)
    explore.sort(reverse=True)
    for i,item in enumerate(explore):
        main.insert(min(i*5+4,len(main)),item)
    return main


def packages(items,limit=2500):
    # Preserve every distinct raw observation while bounding API response sizes.
    parts = {}
    for i in range(0,len(items),limit):
        parts['observations-%04d'%(i//limit)] = items[i:i+limit]
    index = dict(rows=len(items),digest=digest(items),parts={k:digest(v) for k,v in parts.items()})
    return dict(observations=index,**parts)


def previous_delivery(root,handoff):
    d = handoff.get('latest_delivery',{})
    if d.get('pipeline')!='historical_workload':
        return {}
    checks = {}
    import re
    for key,expected in d['files'].items():
        require(re.fullmatch('[a-zA-Z0-9_-]+',key) and d['folder']=='historical-workload-','REPORT_PATH')
        path = root/(d['folder']+key+'.json')
        require(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink(),'REPORT_SCOPE')
        value = read(path)
        require(digest(value)==expected,'PRIOR_REPORT_DIGEST:'+key)
        checks[key] = dict(sha256=sha(path),bytes=path.stat().st_size)
    return checks


def apply(store,handoff,work,root,checkpoint,matrix,receipt,parent,modules):
    run = os.environ['GITHUB_RUN_ID']
    checked = previous_delivery(root,handoff)
    candidate = local_path(read(checkpoint)['candidate'])
    initial = handoff['database_sha256']
    require(sha(candidate)==initial and all(candidate.resolve()!=(ROOT/x['database']).resolve()
            for x in handoff['accepted_snapshots'].values()),'ISOLATED_INPUT')
    track = handoff['workstream_checkpoint']
    prior = track['autonomous']
    spec = read(root/'historical-replay-inputs.json')
    archive = stock.index(ROOT/'.cloud')
    bundles = packs.references(root,track,spec,initial)
    hints = packs.unpack(root,bundles,work,archive)
    sources = read(root/'historical-reviewed-reports.json') if (root/'historical-reviewed-reports.json').exists() else {}
    zones = sources.get('national',{}).get('venue_zones',{})
    refs = dict(prior.get('reviewed_sources',{}))
    refs.update(handoff['latest_delivery'].get('reviewed_sources',{}).get('by_url',{}))
    frozen = snapshot(store,handoff,work)
    receipt('workload-restore',snapshots=len(frozen),bodies=len(archive[0]))
    with closing(sqlite3.connect(candidate)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS historical_workload_state(name TEXT PRIMARY KEY,checksum TEXT,value TEXT)')
        base = resume(db,'baseline') or baseline(handoff)
        cache = resume(db,'parse-v1')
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
        from .collect import profiles,venue_map
        dated = profiles(db)
        zones = {**venue_map(),**zones}
        history = collect(db,base,resume(db,'http'),refs,archive,work,prior,
                          resume(db,'queue') or schedule(views(db,matrix,registrations,{})[0]),dated['careers'],previous)
        from .collect import acquire_histories
        history['career_batch'] = acquire_histories(db,store,work,read(root/'historical-source-inputs.json'),
                                                    previous,prior,history,dated['covered'])
        if history['career_batch']['found']:
            dated = profiles(db)
        registrations.extend(dated['spells'])
        persist(db,'http',history)
        receipt('workload-acquired',calls=history['calls'],bytes=history['bytes'],waiting=history['waiting'])
        output = replay(db,base,refs,archive,hints,zones,cache,dated['careers'])
        after = formal(db)
        diff = delta(before,after)
        club_after = club_formal(db)
        club_diff = delta(club_before,club_after)
        diff['domains'] = dict(club=club_diff,national=dict(diff))
        for key in ('minutes','facts','matches'):
            diff[key] = diff[key]+club_diff[key]
        receipt('workload-evidence',matches=len(diff['matches']),facts=len(diff['facts']),parsed=len(cache))
        groups = samples(base,output,db)
        view,totals,dirty = views(db,matrix,registrations,previous)
        require(len(view)==len(matrix['units']) and all(k in view for k in frozen),'SCOPE')
        queue = schedule(view)
        persist(db,'baseline',base)
        persist(db,'parse-v1',cache)
        persist(db,'views',view)
        persist(db,'partial',output)
        persist(db,'queue',queue)
        replay(db,base,refs,archive,hints,zones,resume(db,'parse-v1'),dated['careers'])
        require(formal(db)==after and club_formal(db)==club_after,'REPLAY_DRIFT')
        again,check,changed = views(db,matrix,registrations,resume(db,'views'))
        require(not changed and totals==check and digest(view)==digest(again) and
                digest(schedule(again))==digest(queue),'CHECKPOINT_DRIFT')
        require(not db.execute('PRAGMA foreign_key_check').fetchone(),'FOREIGN_KEY')
        schema = {t:[x[1] for x in db.execute('PRAGMA table_info('+t+')')] for t in
            ('squad_observations','validation_roster_membership','player_match_minutes','verified_identity_links','matches')}
    current = sha(candidate)
    prefix = 'historical-workload-'
    report = dict(mode='AUTONOMOUS',pipeline='historical_workload',modules=modules,
        status='VERIFIED_INCREMENT' if current!=initial else 'REPLAY_VERIFIED',source_ready=handoff['source_ready'],
        accepted=len(frozen),phase='WORKLOAD',source_requests=history['calls'],waiting=history['waiting'],holds=history['holds'],ordinary_export='NOT_RUN',
        run='https://github.com/Strange-Noah/Futograma-data/actions/runs/'+run,input_sha256=initial,
        output_sha256=current,parent=parent,audit_followup=dict(rounds=0),batches=[],
        counts=dict(matches=len(diff['matches']),appearances=sum(x[0]=='ADD' for x in diff['facts']),
                    filled=sum(x[0]=='FILL' for x in diff['facts']),minutes=diff['minutes'],
                    parsed=len(cache),dirty=len(dirty),queue=len(queue)),
        totals=totals,samples={k:len(v) for k,v in groups.items()},snapshot_check=frozen,
        reasons={k:dict(Counter(x.get('status') or x.get('outcome') for x in v)) for k,v in output.items()},
        directory_batch=history.get('calendar_batch'),career_batch=history["career_batch"],profile_spells=len(dated['spells']),profile_sources=dated['captures'],replay='PASS',resume='PASS',schema=schema,folder=prefix)
    files = dict(spells=dated,acquisition=history,delta=diff,regression=groups,fixtures=output['fixtures'],panels=output['panels'],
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
