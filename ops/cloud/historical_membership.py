"""Typed management evidence. Bind the provider ID before interpreting dates."""
from dataclasses import dataclass,asdict
from pathlib import Path
import datetime,hashlib,json,re
from squad_pipeline.source_interface import EvidenceStore,SourceRequest,SourceService
from squad_pipeline.live_parse import Tree
from squad_pipeline.identity_sources import key
from squad_pipeline.managed_roster import add_event, decision
from squad_pipeline.international_store import digest


@dataclass(frozen=True)
class MembershipEvidence:
    player_id:int
    club_id:int
    event_type:str
    effective_from:str
    end_exclusive:str
    source:str
    evidence_sha256:str
    counterpart_club_id:int|None=None


def profile_tasks(db,groups):
    for pid,items in sorted(groups.items(),key=lambda pair:(-len({x['unit'] for x in pair[1]}),int(pair[0]))):
        for provider,native in db.execute('SELECT provider,provider_player_id FROM verified_identity_links WHERE player_id=? ORDER BY provider,provider_player_id',(int(pid),)):
            if provider=='DFB' and str(native).isdigit():
                yield dict(player=int(pid),native=str(native),provider=provider,
                           url='https://datencenter.dfb.de/en/profile/'+str(native))


def acquire_profile(task,service):
    request=SourceRequest(task['provider'],'match',task['url'],'Verified player registration history',expected_ids={'player':task['native']},policy='LIVE_ALLOWED')
    result=service.acquire(request)
    return dict(task=task,outcome=result.outcome,reason=result.reason,
                artifact=asdict(result.artifact) if result.artifact else None)


def close_exact(holds,obligation,start,end):
    """Half-open subtraction, preserving all other parties, reasons and proof bindings."""
    fields=('player_id','club_id','obligation_type','evidence_binding')
    if not all(obligation.get(k) is not None for k in fields) or start>=end:
        raise ValueError('MISSING_OBLIGATION_KEY')
    for hold in holds:
        if any(hold.get(k)!=obligation[k] for k in fields) or hold.get('applicable_interval')!=obligation.get('applicable_interval'):
            yield hold
            continue
        left,right=hold['applicable_interval']
        if left>=end or right<=start:
            yield hold
            continue
        if left<start:yield dict(hold,applicable_interval=[left,start])
        if end<right:yield dict(hold,applicable_interval=[end,right])


def fetch_profile(service,task):
    import gzip,base64
    from squad_pipeline.source_redirects import fetch_public_redirects
    if task['url']!='https://datencenter.dfb.de/en/profile/'+task['native'] or not task['native'].isdigit():
        raise ValueError('INVALID_DIRECTORY')
    try:
        meta,body=fetch_public_redirects(service.client,task['url'],'verified historical registration',
                allowed_hosts={'datencenter.dfb.de'},path_allowed=lambda p:bool(re.fullmatch('/en/data-center/people/[a-z0-9-]+/player',p)))
    except (RuntimeError,ValueError) as exc:
        return dict(task=task,status='RETRY',reason=str(exc))
    if sum(r.get('size',0) for r in service.client.records)>service.max_bytes:
        return dict(task=task,status='RETRY',reason='BYTE_BUDGET')
    if meta.get('http_status')!=200 or meta.get('status')!='SUCCESS':
        code=meta.get('http_status')
        return dict(task=task,status='EXHAUSTED' if code in (403,404) or meta.get('error')=='ROBOTS_DISALLOWED' else 'RETRY',
                    reason=meta.get('error') or str(code))
    return dict(task=task,status='FOUND',url=meta['url'],observed=meta['response_timestamp'],
                body=base64.b64encode(gzip.compress(body,mtime=0)).decode(),
                sha256=hashlib.sha256(body).hexdigest(),
                origin=[dict(url=x['url'],location=x['location'],http_status=x['http_status'])for x in meta.get('redirect_chain',[])])


def dfb(db,record,cid):
    import gzip,base64
    from ops.cloud.historical_match_report import require
    task=record['task']
    body=gzip.decompress(base64.b64decode(record['body'],validate=True))
    if hashlib.sha256(body).hexdigest()!=record['sha256']:raise ValueError('PROFILE_DIGEST')
    chain=record['origin']
    require(len(chain)==1 and chain[0]['url']==task['url']=='https://datencenter.dfb.de/en/profile/'+task['native']
            and chain[0]['location']==record['url'] and chain[0]['http_status']in (301,302,307,308)
            and re.fullmatch('https://datencenter.dfb.de/en/data-center/people/[a-z0-9-]+/player',record['url']),'PROFILE_REDIRECT')
    links=db.execute("select player_id from verified_identity_links where provider='DFB' and provider_player_id=?",(task['native'],)).fetchall()
    require(len(links)==1 and links[0][0]==task['player'],'PROFILE_BINDING')
    name=db.execute('select display_name from players where player_id=?',(task['player'],)).fetchone()[0]
    club=db.execute('select name from clubs where club_id=?',(cid,)).fetchone()[0]
    tree=Tree(body.decode()).root
    require([key(x.txt().split(' - Player profile')[0])for x in tree.all(tag='title')]==[key(name)],'PROFILE_NAME')
    for row in tree.all(tag='tr'):
        if 'c-Table-dropdown-trigger' not in row.attrs.get('class',''):continue
        interval=re.fullmatch(re.escape(club)+r' \d+ (\d{4}-\d{2}-\d{2}) (\d{4}-\d{2}-\d{2})(?: \d+)+',' '.join(row.txt().split()))
        if not interval:continue
        first,last=map(datetime.date.fromisoformat,interval.groups())
        require(first<last,'INVALID_PERIOD')
        yield MembershipEvidence(task['player'],cid,'FIRST_TEAM',first.isoformat(),(last+datetime.timedelta(days=1)).isoformat(),record['url'],record['sha256'])


def apply_periods(db,record,obligations):
    from ops.cloud.historical_match_report import require
    result=[]
    for cid in sorted({int(x['unit'].split(':')[0])for x in obligations}):
        proofs=list(dfb(db,record,cid))
        for day in sorted({x['date'] for x in obligations if int(x['unit'].split(':')[0])==cid}):
            matches=[p for p in proofs if p.effective_from<=day<p.end_exclusive]
            if not matches:continue
            require(len(matches)==1,'OVERLAPPING_REGISTRATION')
            ev=matches[0]
            prior=decision(db,cid,ev.player_id,day)
            if prior['state']=='INCLUDED':continue
            require(prior['state']=='UNKNOWN' and prior.get('status')!='RETURN_UNVERIFIED','MANAGEMENT_CONFLICT')
            require(not db.execute("""SELECT 1 FROM club_management_events WHERE player_id=? AND club_id!=?
                AND status IN ('FIRST_TEAM','LOAN_IN','CLUB_MANAGED_DEVELOPMENT') AND verification_status='VERIFIED'
                AND coalesce(effective_from,observed_on)<=? AND (end_exclusive IS NULL OR end_exclusive>?)""",
                (ev.player_id,cid,day,day)).fetchone(),'COUNTERPART_CONFLICT')
            # Attribute only applicable observations inside the documented retrospective senior period.
            end=(datetime.date.fromisoformat(day)+datetime.timedelta(days=1)).isoformat()
            eid=add_event(db,cid,ev.player_id,ev.event_type,day,record['observed'][:10],
                          [dict(asdict(ev),provider='DFB',url=ev.source,sha256=ev.evidence_sha256)],
                          'Dated senior team career record with verified federation identity',end_exclusive=end)
            require(decision(db,cid,ev.player_id,day)['state']=='INCLUDED','UNRESOLVED_REGISTRATION')
            result.append(dict(day=day,event=eid,proof=asdict(ev)))
    return result
