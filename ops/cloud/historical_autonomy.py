"""Bounded historical tasks. No production pointer or explicit replay targets."""
import base64
from collections import Counter, defaultdict
from contextlib import closing
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from ops.cloud.historical_batch import discover_gaps, unit_window, write, refresh_matrix
from ops.cloud.historical_frozen_scope import verify_scope, international_scope, verified_registrations
from ops.cloud.historical_static import publish_static
from squad_pipeline.cloud.quality import sha,inspect
from squad_pipeline.identity_sources import key as identity
from squad_pipeline.international_store import digest
from squad_pipeline.live_parse import Tree
from squad_pipeline.managed_roster import add_event,decision
from squad_pipeline.source_interface import EvidenceStore,SourceRequest,SourceService


def load(path):
    return json.loads(path.read_bytes())


def check(ok,why):
    if not ok:
        raise ValueError(why)


def unit_key(row):
    return str(row['club_id'])+':'+row['unit']


def identifier(person,clocks):
    return digest([person,sorted(set(clocks))])


def loan_record(raw,authority,person,profile,cutoff):
    # TFF temporary-transfer register and the original association registration
    # must agree on a full name, birth date and deregistration boundary.
    check(urlsplit(profile['url']).netloc=='datencenter.dfb.de','INVALID_REGISTRATION')
    roster=base64.b64decode(profile['body'],validate=True)
    check(hashlib.sha256(roster).hexdigest()==profile['sha256'],'REGISTRATION_DIGEST')
    layout=' '.join(Tree(roster.decode()).root.txt().split())
    text=' '.join(Tree(raw.decode('cp1254')).root.txt().split())
    name=re.search(r'Player Details ([^<>]{1,90}?) Personal Information Place of Birth',text)
    birth=re.search(r'Date of Birth : (\d+ [A-Za-z]+ \d{4})',text)
    pair=re.findall(r'(\d{2}\.\d{2}\.\d{4}) (\d{2}\.\d{2}\.\d{4}) Foreign Temporary Transfer (\d{2}\.\d{2}\.\d{4})',text)
    if not name or not birth or not pair or authority!='www.tff.org':
        return None
    check(identity(person)==identity(name[1]),'PLAYER_CONFLICT')
    dob=datetime.datetime.strptime(birth[1],'%d %B %Y').date().isoformat()
    check(layout.count(f'{person} (until {cutoff}) {dob}')==1,'REGISTRATION_OR_BIRTH_DATE_CONFLICT')
    dates=[tuple(datetime.datetime.strptime(x,'%d.%m.%Y').date() for x in row)for row in pair]
    matches=[(start,end) for start,end,registered in dates if start.isoformat()==cutoff and start==registered and start<end]
    check(len(matches)==1,'REGISTRATION_END_CONFLICT')
    return cutoff,(matches[0][1]+datetime.timedelta(days=1)).isoformat()


def resolve(db,inputs,holds,profile,work,service):
    outcomes=[];events=[];blocked=set(inputs['blocked'])
    for hold in holds:
        pid=hold['player_id']
        person=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]
        check(person==hold['name'],'HOLD_IDENTITY_CONFLICT')
        for task in inputs['candidates']:
            if task['person_id']!=pid:
                continue
            cid=task['club_id']
            for url in dict.fromkeys(task['routes']):
                host=urlsplit(url).netloc
                check(host in inputs['official_domains'] and url.startswith('https://'),'UNREVIEWED_SOURCE')
                if host in blocked:
                    outcomes.append(dict(url=url,state='HOST_HELD',reason=inputs['blocked'].get(host)))
                    continue
                prior=inputs['cached'].get(url)
                if prior:
                    body=base64.b64decode(prior['body'],validate=True)
                    meta=prior['metadata']
                    check(hashlib.sha256(body).hexdigest()==prior['sha256']==meta['sha256']
                          and meta['returned_resource_url']==url and meta['http_status']==200,'CACHED_BODY_INVALID')
                    origin='CACHE'
                else:
                    result=service.acquire(SourceRequest(host,'match',url,'Dated registration and loan',policy='LIVE_ALLOWED'))
                    if result.outcome!='FOUND':
                        outcomes.append(dict(url=url,state=result.outcome,reason=result.reason))
                        if result.outcome in ('ACCESS_RESTRICTED','RATE_LIMITED','ROBOTS_DISALLOWED','BUDGET_EXHAUSTED'):
                            blocked.add(host)
                        continue
                    body=service.store.read(result.artifact)
                    meta=result.artifact.metadata
                    origin='LIVE'
                boundaries=loan_record(body,host,person,profile,hold['official_until']) if host=='www.tff.org' else None
                outcomes.append(dict(url=url,state='VERIFIED_INTERVAL' if boundaries else 'NO_TYPED_INTERVAL',origin=origin))
                if not boundaries:
                    continue
                start,end=boundaries
                evidence={'url':url,'sha256':hashlib.sha256(body).hexdigest(),'registration':profile['sha256'],
                          'observed':meta['response_timestamp']}
                (work/(evidence['sha256']+'.response')).write_bytes(body)
                check(not db.execute('SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id) WHERE club_id=? AND player_id=? AND local_date>=? AND local_date<?',(cid,pid,start,end)).fetchone(),'LOAN_CLUB_FACT_CONFLICT')
                check(not db.execute('SELECT 1 FROM club_management_events WHERE club_id=? AND player_id=? AND effective_from>=? AND effective_from<? AND status!=?',(cid,pid,start,end,'LOAN_OUT')).fetchone(),'LOAN_EVENT_CONFLICT')
                args=(cid,pid,'LOAN_OUT',start,meta['response_timestamp'][:10],[evidence],'Federation temporary registration and matching club deregistration')
                before=db.total_changes
                event=add_event(db,*args,end_exclusive=end)
                delta=db.total_changes-before
                check(add_event(db,*args,end_exclusive=end)==event and db.total_changes==before+delta,'NON_IDEMPOTENT_EVENT')
                check(decision(db,cid,pid,start)['state']=='EXCLUDED' and decision(db,cid,pid,end)['status']=='RETURN_UNVERIFIED','LOAN_SCOPE_NOT_BOUNDED')
                events.append(dict(event=event,added=delta,club=cid,player=pid,start=start,end_exclusive=end,evidence=evidence))
                break
    return dict(outcomes=outcomes,events=events,requests=service.client.calls)


def dependents(db,rows,freezes,registered):
    from squad_pipeline.roster_policy import dated_roster_decision,latest
    dossiers=latest(db)
    people=defaultdict(list)
    units={}
    for row in rows:
        k=unit_key(row)
        if row['data_accepted'] or not row['source_ready']:
            continue
        freeze=freezes[k]
        window=unit_window(row)
        count=len(verify_scope(db,freeze,window))
        scope=international_scope(db,freeze,window,registered.get(k))
        for item in scope['pending']:
            shadow=dated_roster_decision(db,row['club_id'],item['player'],item['date'],dossiers)
            people[item['player']].append(dict(item,unit=k,dated_review=shadow['cohort']))
        units[k]=dict(frozen=freeze['freeze_sha256'],sheets=count,scope=scope['cohorts'],pending=len(scope['pending']))
    return units,{str(pid):dict(dependency=identifier(pid,[x['date'] for x in values]),dates=values)
                  for pid,values in sorted(people.items())}


def apply(store,handoff,work,root,checkpoint,config,matrix,receipt,parent):
    candidate=Path(load(checkpoint)['candidate']).resolve()
    check(sha(candidate)==handoff['database_sha256'],'CANDIDATE_CHANGED')
    tracking=handoff['workstream_checkpoint']
    audit=tracking['audit']
    source=load(root/'historical-source-inputs.json')
    if source.get('retained_match_reports'):
        from ops.cloud.historical_match_report import consume
        run=os.environ['GITHUB_RUN_ID']
        asset=source['retained_match_reports']
        last=tracking['foundations'].get('retained_reports',{})
        software=handoff['historical_execution']['code_commit']
        done=(last.get('asset')==asset and last.get('output_sha256')==sha(candidate)
              and last.get('code')==software)
        if done:
            receipt('unchanged-inputs',reason='REPORT_AND_DATABASE_VERIFIED')
            return dict(input_sha256=sha(candidate),output_sha256=sha(candidate)),candidate,matrix
        result=consume(store,handoff,asset,candidate,matrix,work,receipt)
        result.update(code=software,run=run)
        tracking['foundations']['retained_reports']=result
        report=dict(mode='AUTONOMOUS',status='VERIFIED_REPORT_INCREMENT' if result['rows'] else 'NO_PROGRESS',
                    source_ready=handoff['source_ready'],accepted=handoff['accepted'],source_requests=0,
                    counts=dict(new_matches=0,new_player_match_rows=0,new_national_matches=0,new_national_player_rows=0,
                                minutes_recovered=result['rows'],new_minutes=result['minutes']),
                    ordinary_export='PASS',audit_followup=dict(rounds=0),reports=result,
                    run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run}",
                    input_sha256=result['input_sha256'],output_sha256=result['output_sha256'])
        write(work/'scope.json',report)
        return report,candidate,matrix
    proof=load(root/audit['registration_source'])
    freezes={}
    for fn in (tracking['foundation_freezes'],audit['recovered_frozen_inputs']):
        freezes.update(load(root/fn)['units'])
    registered=proof['unit']
    from squad_pipeline.core import ROOT
    cohort=load(ROOT/proof['cohorts'])
    svc=SourceService(EvidenceStore(work/'sources'),'historical-resolve',set(source['official_domains']),max_calls=6,max_bytes=4000000)
    with closing(sqlite3.connect(candidate)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN')
        roles=verified_registrations(db,freezes[registered],cohort,proof['source'])
        before,old=dependents(db,matrix['units'],freezes,{registered:roles})
        evidence=resolve(db,source,audit.get('management_holds',[]),proof['source'],work,svc)
        units,people=dependents(db,matrix['units'],freezes,{registered:roles})
    inspect(candidate)
    new=sum(x['added'] for x in evidence['events'])
    from ops.cloud.foundation_hops import plan
    from ops.cloud.historical_delivery import collect_club_audit_evidence
    if not new:
        check(sha(candidate)==handoff['database_sha256'],'UNEXPECTED_DATABASE_CHANGE')
    receipt('dated-scope',events=new,requests=evidence['requests'])
    tasks,gaps=discover_gaps(candidate,dict(matrix,units=[r for r in matrix['units'] if not r['source_ready'] and not r['data_accepted']]),[])
    club=sorted({url for url,days,kind in tasks.values() if kind=='club'})
    urls,results=collect_club_audit_evidence(work,[dict(url=url,claims=[]) for url in club[:6]]) if club else (set(),{})
    routes=plan(candidate,matrix['units'])
    queue=dict(routes=len(routes),types=dict(Counter(req.category for req,targets in routes)),
               club_urls=len(club),attempted=len(urls),results=dict(results))
    receipt('foundation-routing',**queue)
    stage=dict(foundation_queue=queue,registered=registered,units=units,by_player=people,old_rows=sum(len(x['dates'])for x in old.values()),
               input_sha256=handoff['database_sha256'],output_sha256=sha(candidate),
               evidence=evidence,foundation_gaps=gaps,discovered=len(tasks))
    write(work/'scope-ledger.json',stage)
    for event in evidence['events']:
        audit['management_holds']=[x for x in audit['management_holds']if x['player_id']!=event['player']]
    audit['verified_intervals']=audit.get('verified_intervals',[])+[x for x in evidence['events'] if x['added']]
    affected=[k for k in units if k==registered or before[k]!=units[k]]
    audit['invalidated_reviews']={k:audit['verified_reviews'].pop(k)for k in affected if k in audit['verified_reviews']}
    run=os.environ['GITHUB_RUN_ID']
    state=dict(epoch=run,phase='SCOPE_VALIDATED',pending=sorted(units,key=lambda k:(k not in affected,units[k]['pending'],k)),
               checked=[],evidence=evidence,units=units,group_count=len(people),scope_rows=sum(x['pending']for x in units.values()),
               original_rows=stage['old_rows'],foundation_tasks=len(tasks),source_sha256=sha(candidate))
    tracking['autonomous']=state
    receipt('autonomous-inputs',units=len(units),players=len(people),tasks=len(tasks))
    return dict(mode='AUTONOMOUS',foundation_queue=queue,status='VERIFIED_DATED_SCOPE_INCREMENT' if new else 'NO_SCOPE_INCREMENT',source_ready=handoff['source_ready'],
                accepted=handoff['accepted'],counts=dict(new_matches=0,new_player_match_rows=0,new_national_matches=0,
                new_national_player_rows=0,minutes_recovered=0,management_events=new),source_requests=evidence['requests'],
                ordinary_export='PASS',audit_followup=dict(rounds=0),run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run}",
                input_sha256=stage['input_sha256'],output_sha256=stage['output_sha256'],evidence=evidence),candidate,matrix


def progress(handoff,report,records,folder,config,rows,verified,targets):
    state=handoff['workstream_checkpoint']['autonomous']
    check(state['pending'][:len(targets)]==targets,'STALE_UNIT_QUEUE')
    plans={}
    advanced=0
    for unit in targets:
        result=report['audits'][unit]
        inputs=report['open_inputs'][unit]
        item=state['units'][unit]
        obligations=list(inputs['missing'])
        if item['pending'] and 'DATED_MEMBERSHIP_OR_MINUTES' not in obligations:
            obligations.append('DATED_MEMBERSHIP_OR_MINUTES')
        dependencies=dict(unit=unit,freeze=item['frozen'],scope=item['scope'],
            competition=rows[unit]['club_competition_coverage'],audit=result.get('audit_sha256'),
            membership=[x['event'] for x in state['evidence']['events'] if unit.startswith(str(x['club'])+':')],
            software=report['code'])
        plan=dict(dependencies=dependencies,review_sha256=digest(dependencies),
                  source_sha256=report['database'],requirements=obligations,
                  approved_plan=config.get('unit_plans',{}).get(unit),disposition='BLOCKED' if obligations else 'RUN_EXISTING_PLAN')
        plans[unit]=plan
        if result.get('audit_sha256') and not result['audit'].get('metrics',{}).get('conflicts'):
            advanced+=1
        else:
            plan['disposition']='REVIEW_REQUIRED'
    records[folder+'/plans.json']=plans
    state['checked'].extend(targets)
    state['pending']=state['pending'][len(targets):]
    state.setdefault('batches',[]).append(dict(path=folder+'/plans.json',units=targets,verified=advanced))
    state['phase']='CONTINUE' if advanced and state['pending'] else 'NO_PROGRESS' if not advanced else 'WAITING_FOR_EVIDENCE'
    state['retry_after']=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=24)).isoformat()
    return state['pending'] if state['phase']=='CONTINUE' else []


def exercise_static(store,handoff,config,matrix,work,receipt):
    import gzip
    from ops.cloud.historical_delivery import download
    from squad_pipeline.core import ROOT
    accepted=handoff['accepted_snapshots']
    # Reuse original static assets solely to recover the exact independently accepted freeze.
    for tag in reversed(handoff['workstream_checkpoint']['static']['releases']):
        remote=store.api('GET',store.base+'/releases/tags/'+tag)
        for a in sorted(remote['assets'],key=lambda x:x['size']):
            if not a['name'].endswith('.json.gz') or a['size']>4000000:
                continue
            record=dict(id=a['id'],size=a['size'],sha256=a['digest'].split(':')[1])
            prior=json.loads(gzip.decompress(download(store,record,work/'prior.gz').read_bytes()))
            unit=prior['unit_key']
            if unit not in accepted:
                continue
            freeze=prior['frozen_roster']
            check(digest(prior['facts'])==prior['facts_sha256'],'PRIOR_DELIVERY_CORRUPT')
            check(sha(ROOT/accepted[unit]['database'])==accepted[unit]['sha256'],'SNAPSHOT_DRIFT')
            result=publish_static(store,handoff,config,matrix,work,receipt,[unit],{unit:freeze},regression=True)
            actual=result['results'][unit]
            check(actual['status']=='STATIC_EQUIVALENT' and actual['facts_sha256']==prior['facts_sha256'],
                  'REGRESSION_FACTS_CHANGED')
            return dict(result,regression_only=True,prior=tag)
    raise ValueError('NO_VERIFIED_STATIC_FREEZE')
