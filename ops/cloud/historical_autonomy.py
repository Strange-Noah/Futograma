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
            if hold.get('club_id',cid)!=cid:continue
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
                from ops.cloud.historical_membership import federation_transfer
                typed=federation_transfer(pid,cid,url,body,person,profile,hold['official_until'])
                boundaries=(typed.effective_from,typed.end_exclusive) if typed else None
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


def apply(*args,**kwargs):
    from ops.cloud.historical_controller import apply as execute
    return execute(*args,**kwargs)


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
            # Exercise the actual retry scheduler on a copy, never edit the accepted queue.
            from ops.cloud.historical_controller import static_queue
            isolated=dict(workstream_checkpoint=dict(autonomous=dict(progress=dict(delivery_progress=0),phase='COMPLETE')))
            only={unit:accepted[unit]}
            log={}
            failed=static_queue(isolated,{},only,log,lambda keys:dict(release=None,results={
                unit:dict(status='STATIC_DELIVERY_RETRY_REQUIRED',reason='INJECTED_BEFORE_UPLOAD')}))
            saved=json.dumps(isolated)
            check(unit in failed['pending'] and unit not in failed['units'],'FAILED_RETRY_LOST')
            isolated=json.loads(saved)
            state=isolated['workstream_checkpoint']['autonomous']
            due=state['static_queue']['retry_after']
            check(due is not None,'RETRY_NOT_SCHEDULED')
            # Move the isolated task's clock to its due state without changing process time.
            state['static_queue']['tasks'][0]['retry_after']=0
            def replay(selected):
                return publish_static(store,handoff,config,matrix,work,receipt,selected,{unit:freeze},regression=True)
            recovered=static_queue(isolated,failed,only,log,replay)
            check(recovered['units']==[unit] and not recovered['pending'],'RECOVERY_FAILED')
            result=log['automatic_static'][0]
            actual=result['results'][unit]
            check(actual['status']=='STATIC_EQUIVALENT' and actual['facts_sha256']==prior['facts_sha256'],
                  'REGRESSION_FACTS_CHANGED')
            return dict(result,regression_only=True,prior=tag,retry_recovered=True,retry_due=due)
    raise ValueError('NO_VERIFIED_STATIC_FREEZE')
