"""Reverse club review. Reopen contradictions, never overwrite the candidate."""
from collections import Counter,defaultdict
from hashlib import sha256
import json
import re

from squad_pipeline.live_parse import field_conflict
from .historical_grid import build
from .historical_panel_review import compare,labels,read_panel,recover_bench,shirt_history
from .historical_workload.engine import resume

PLAYED={'STARTER','SUBSTITUTE_USED'}


def findings(rows,observations,baseline):
    """Check source-first, including people outside the managed roster."""
    for bound,raw in zip(rows,observations,strict=True):
        pid=bound['id']
        role=raw.get('status')
        value=raw.get('derived_minutes')
        previous=baseline.get(pid)
        if previous is None:
            yield 'P0',bound,'MISSING_PERSON' if role in PLAYED else 'LIST_ONLY'
            continue
        minutes,status=previous
        if role in PLAYED and status not in PLAYED:
            yield 'P1',bound,'PLAYED_NOT_RECORDED'
        elif role=='UNUSED_SUBSTITUTE' and status in PLAYED:
            yield 'P1',bound,'UNUSED_AGAINST_PLAY'
        elif role in PLAYED and role!=status:
            yield 'P1',bound,'ROLE'
        if role in PLAYED and value is not None and (minutes is None or abs(minutes-value)>5):
            yield 'P2',bound,'MINUTES'
        if raw.get('issue') and raw.get('events'):
            events=raw['events']
            entry=next((v for t,v in events if t=='sub-on'),None)
            exit_=next((v for t,v in events if t=='sub-off'),None)
            conflict=field_conflict(raw['role']=='bench',entry,exit_,events)
            if conflict:
                yield 'P1',bound,conflict


def refs(db,mid,match):
    """Join match and player evidence by digest. Directory pages cannot substitute for a sheet."""
    native=defaultdict(set)
    sources={}
    def add(s):
        if s and s.get('provider') and s.get('url') and re.fullmatch('[a-f0-9]{64}',s.get('sha256') or ''):
            sources[s['sha256']]=s
    for provider,key,raw in db.execute('SELECT provider,provider_match_id,evidence_json FROM canonical_fixture_sources WHERE match_id=?',(mid,)):
        if key:native[provider].add(str(key).rstrip('/').rsplit('/',1)[-1] if provider=='Sky' else str(key))
        add(json.loads(raw or '{}'))
    for raw, in db.execute('SELECT evidence_json FROM player_match_minutes WHERE match_id=?',(mid,)):
        obj=json.loads(raw or '{}')
        for s in obj.get('sources',[obj.get('source')]):add(s)
    metadata=json.loads(match['metadata_json'] or '{}').get('source_evidence',[])
    for s in metadata:add(s)
    for token,s in sorted(sources.items()):
        provider=s['provider']
        if provider not in {'Sky','FotMob','UEFA','BUNDESLIGA','LALIGA','DFB','PSG','PlayerStats'}:continue
        url=s.get('report_url') or s['url'] if provider=='UEFA' else s['url']
        if provider=='PSG' and '/matches/' not in url:continue
        keys=native[provider]
        key=next(iter(keys)) if len(keys)==1 else str(s.get('provider_match_id') or '')
        if provider=='DFB' and key and not url.rstrip('/').endswith(key):continue
        if provider=='UEFA':
            report=re.search(r'/(\d+)_FR\.pdf$',url)
            if not report:continue
            key=report[1]
        if provider=='FotMob' and not key:
            key=url.split('#')[-1].rsplit('/',1)[-1]
        if provider=='Sky':
            key=url.rstrip('/').rsplit('/',1)[-1]
        if keys and key not in keys:continue
        yield token,dict(s,url=url,provider_match_id=key)


def adjudicated(task,checks,decisions,baseline):
    """Reopen on changed signals, missing primary evidence or a changed selection."""
    pid=task['person']
    for check in checks:
        record=decisions.get(check['match'],{}).get(pid)
        if not record or task not in record.get('disputes',()):
            continue
        if not check['timed'] or check['partial'] or check['sha256']!=record['proof']['sha256']:
            continue
        _,role,value=record['after']
        if baseline.get(pid)!=(value,role):
            continue
        primary=[row for row in check['rows'] if row['id']==pid]
        if len(primary)==1 and (primary[0]['status'],primary[0]['minutes'])==(role,value):
            return dict(task,selected=check['sha256'],status=role,minutes=value)
    return None


def audit_event(db,cid,event,by_match,names,ids,read,history=None,decisions=None):
    baseline={}
    flags=defaultdict(set)
    checks=[]
    holds=Counter()
    additional=set()
    incomplete=set()
    for mid in event['ids']:
        for pid,pair in by_match[mid].items():
            if pid in baseline and baseline[pid]!=pair:incomplete.add('ALIAS_CONFLICT')
            baseline[pid]=pair
    bound_ids=set()
    for mid in event['ids']:
        match=dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
        people={str(p):dict(display_name=n,source_name=s,shirt_number=num,role=role)
                for p,n,s,num,role in db.execute("""SELECT o.player_id,p.display_name,o.source_name,
                o.shirt_number,o.role FROM squad_observations o JOIN players p USING(player_id)
                WHERE o.match_id=? AND o.club_id=?""",(mid,cid))}
        for token,source in refs(db,mid,match):
            body=read(token)
            if not body:continue
            if sha256(body).hexdigest()!=token:raise ValueError('INTEGRITY_DIGEST')
            if source['provider']=='UEFA' and not body.startswith(b'%PDF'):continue
            try:
                if source['provider']=='PlayerStats':
                    source=dict(source,sheet_body=read(source['lineup']['sha256']))
                    if not source['sheet_body']:
                        holds['MISSING_LINEUP']+=1
                        continue
                players=read_panel(body,source,match,cid)
                rows,missing=compare(players,people,names,ids)
                if source['provider']=='FotMob':
                    from .historical_joint_review import native_bench
                    native_bench(rows,players,ids)
                if history:
                    recover_bench(rows,players,people,names,ids,history,event['ids'])
            except (ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
                holds[source['provider']+':'+type(exc).__name__]+=1
                continue
            bound_ids.update(r['id'] for r in rows if r['id'])
            missing_used=sorted(p for p in missing if p in baseline and baseline[p][1] in PLAYED)
            for pid in missing_used:flags['P0',pid,'MISSING_FROM_SOURCE'].add(token)
            for priority,p,reason in findings(rows,players,baseline):
                if reason=='LIST_ONLY':
                    additional.add(p['name'])
                    continue
                key=p['id'] or p['name']
                if reason=='MISSING_PERSON' and p['id'] in people:
                    reason='MISSING_FROM_VIEW'
                flags[priority,key,reason].add(token)
            for bound,player in zip(rows,players):
                bound.update(status=player.get('status'),minutes=player.get('derived_minutes'),
                             previous=baseline.get(bound['id']))
                if player.get('events'):bound['events']=player['events']
                for endpoint in ('entry','exit','actions'):
                    if player.get(endpoint) is not None:bound[endpoint]=player[endpoint]
            issues=sorted({p['issue'] for p in players if p.get('issue')})
            checks.append(dict(provider=source['provider'],match=mid,sha256=token,rows=rows,
                               partial=any(p.get('partial_bench')for p in players),
                               timed=not issues and all(p.get('derived_minutes') is not None for p in players),
                               issues=issues))
    if checks:
        for pid in baseline.keys()-bound_ids:
            if baseline[pid][1] in PLAYED:
                flags['P0',pid,'MISSING_FROM_SOURCE'].update(c['sha256'] for c in checks)
    if not checks:incomplete.add('SHEET_UNVERIFIED')
    elif all(c['partial'] for c in checks):incomplete.add('PARTIAL_BENCH')
    if not any(c['timed'] for c in checks):incomplete.add('TIMELINE_UNVERIFIED')
    tasks=[dict(priority=k[0],person=k[1],reason=k[2],sources=sorted(v))
           for k,v in sorted(flags.items(),key=lambda kv:str(kv[0]))]
    # Carry the binding through to closeout even when no minutes are known.
    listings=defaultdict(list)
    for check in checks:
        for row in check['rows']:
            if row['basis']=='CLUB_ALIAS_SHIRT':
                listings[row['id']].append(dict(witness=row['witness'],source=check['sha256'],
                    status=row['status'],minutes=row['minutes']))
    cleared=[]
    pending=[]
    for task in tasks:
        verified=adjudicated(task,checks,decisions or {},baseline)
        if verified:
            cleared.append(verified)
        else:
            pending.append(task)
    return dict(adjudicated=cleared,recovered_listings=dict(listings),day=event['day'],ids=event['ids'],sources=checks,unverified=sorted(incomplete),
                additional_listings=sorted(additional),tasks=pending,parse_holds=dict(holds))


def review(db,units,read):
    """One packet per physical team match. No filtering by existing gaps or total minutes."""
    grid=build(db,{},active=set(units))
    views=resume(db,'views')
    decisions=resume(db,'appearance-reviews').get('facts',{})
    ids=defaultdict(set)
    for pid,native in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        ids[str(native)].add(str(pid))
    output={}
    names={}
    histories={}
    for unit,g in grid.items():
        cid=int(unit.split(':')[0])
        if cid not in names:
            names[cid]=labels(db,cid)
            histories[cid]=shirt_history(db,cid)
        by_match=defaultdict(dict)
        for pid,person in views[unit].items():
            for day,domain,mid,value,role in person['included']:
                if domain=='C':by_match[mid][pid]=(value,role)
        events=[audit_event(db,cid,e,by_match,names[cid],ids,read,histories[cid],decisions) for e in g['events']]
        output[unit]=dict(events=events,reverse=g['reverse'],outside=g['positive_outside'],
                          counts=dict(Counter(t['priority'] for e in events for t in e['tasks'])),
                          incomplete=sum(bool(e['unverified']) for e in events))
    return output
