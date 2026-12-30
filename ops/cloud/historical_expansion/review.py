"""Retain the pinned workload audit and a deduplicated, unfrozen evidence queue."""
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import base64
import hashlib
import json
import re
import sqlite3

from squad_pipeline.international_store import digest
from squad_pipeline.reconstruction.calendar import fifa_windows
from squad_pipeline.reconstruction.engine import run
from ops.cloud.historical_frozen_scope import FrozenAdapter, verify_scope
from ops.cloud.historical_coverage import stable_receipt, execution
from squad_pipeline.source_interface import EvidenceStore, SourceService
from ops.cloud.historical_audit_scope import HistoricalScope
from ops.cloud.historical_workload.engine import resume
from ops.cloud.historical_workload.identity import madrid
from ops.cloud.historical_workload.view import plus
from .intake import read, require
from .rosters import canonical


def encode(x):
    return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'))


def freeze_unit(db,unit,cid,start,stop):
    w=dict(club_id=cid,start=start,end_exclusive=stop)
    people=defaultdict(list)
    for p,d in db.execute('select player_id,local_date from squad_observations join matches using(match_id) where club_id=? and local_date>=? and local_date<? order by 2,1',(cid,start,stop)):
        people[str(p)].append(d)
    fc=db.execute("select count(*) from intake_obligations where unit=?",(unit,)).fetchone()[0]
    c=db.execute("select count(*) from intake_sides s join appearance_audit a using(unit,native) where unit=? and a.review='[]' and s.review='[]' and s.unknown=0 and s.starters=11 and exists(select 1 from directory_audit d where d.native=s.native and d.club_id=s.club_id and d.review='[]')",(unit,)).fetchone()[0]
    require(c==fc and c>0,'UNVERIFIED_ROSTER')
    obj=dict(unit_key=unit,unit=w,players={p:dict(observed_dates=x)for p,x in people.items()},player_ids=sorted(map(int,people)),observed_population_accepted=True,missing_squads=[],unresolved_source_entities=[],verified_full_squads=c,catalogue_fixtures=fc,required_squads=fc)
    obj['freeze_sha256']=digest(obj)
    verify_scope(db,obj,w)
    return obj

def engine_reports(source,work,views,units):
    calendar=read(work/'fifa-calendar.json')
    body=base64.b64decode(calendar['body_base64'],validate=True)
    require(hashlib.sha256(body).hexdigest()==calendar['sha256'],'CALENDAR_DIGEST')
    with TemporaryDirectory(dir=work) as temp, closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(source.serialize())
        db.row_factory=sqlite3.Row
        store=EvidenceStore(Path(temp)/'sources',archives=[])
        for unit,cid,start,stop in units:
            cutoff=plus(stop,-1)
            windows=fifa_windows(body,calendar['url'],calendar['observed_at'],start,cutoff)
            scope=HistoricalScope(cid,start,cutoff,views[unit])
            service=SourceService(store,'historical-review',set(),max_calls=0)
            freeze=freeze_unit(db,unit,cid,start,stop)
            adapter=FrozenAdapter(db,temp,cid,windows,source_service=service)
            adapter.bind(freeze,freeze['unit'])
            db.execute('BEGIN')
            try:
                result=run(db,adapter,start,cutoff,mode='INCREMENTAL',max_attempts=None)
            finally:
                db.rollback()
            require(result['stages']==['R1','R2','R5','R3_R4','R6'],'AUDIT_ORDER')
            dependency=digest([freeze['freeze_sha256'],calendar['sha256'],views[unit],
                [list(row) for row in db.execute("select * from intake_assignment where cid=? and day>=? and day<? order by pid,day,domain,mid",(cid,start,stop))]])
            keys=sorted(adapter.sheets)
            verified=verify_scope(db,freeze,freeze['unit'])
            require(len(keys)==len(verified),'SHEET_SET')
            result['execution']=execution(result,freeze['player_ids'],keys,adapter.coverage['observed'],
                                         keys,len(windows),freeze['freeze_sha256'],dependency)
            try:
                receipt=stable_receipt(result,dependency,freeze['freeze_sha256'])
            except ValueError as exc:
                receipt=dict(blocked=str(exc))
            yield unit,cid,dict(receipt=receipt,freeze=freeze,execution=result['execution'],stages=result['stages'],calendar=calendar['sha256'],
                         windows=[[w['start'],w['end'],w['kind'],w['competition']] for w in result['windows']],
                         scope=scope.coverage,metrics=result['metrics'],certified=result['completeness_certified'],
                         findings=[{k:x.get(k) for k in ('player','trigger','canonical','domain','state','on',
                         'opportunities','interval','required_evidence','claim_key')} for x in result['resolutions']])


class Issues:
    def __init__(self):
        self.cases={}

    def add(self,topic,ref,unit,pid,reason,signal=None,minutes=None):
        case=self.cases.setdefault((topic,ref),dict(units=set(),people=set(),reasons=set(),signals={},mins={}))
        if unit:
            case['units'].add(unit)
        if pid is not None:
            case['people'].add(int(pid))
        case['reasons'].add(reason)
        if signal:
            token=encode(signal)
            case['signals'][token]=signal
            if minutes is not None:
                require(case['mins'].get(token,minutes)==minutes,'CASE_VALUE_CONFLICT')
                case['mins'][token]=minutes

    def store(self,db):
        db.execute('''create table intake_remaining(task text primary key,topic text,reference text,
                     units text,people text,reason text,signals text,unallocated_minutes integer)''')
        for (topic,ref),item in sorted(self.cases.items()):
            db.execute('insert into intake_remaining values(?,?,?,?,?,?,?,?)',
                       (digest([topic,ref]),topic,ref,encode(sorted(item['units'])),encode(sorted(item['people'])),
                        encode(sorted(item['reasons'])),encode([item['signals'][k] for k in sorted(item['signals'])]),
                        sum(item['mins'].values()) if item['mins'] else None))


def finding_targets(record):
    """Retain each warning and group related R3 and R4 checks by the same team sheet."""
    if record['state']=='RESOLVED':
        return []
    return sorted(set(record['opportunities'] or ([record['canonical']] if record['canonical'] else [])))


def examine(db,job):
    views=resume(db,'views')
    units=[tuple(row) for row in db.execute('select unit,club_id,start,end_exclusive from intake_units order by 1')]
    db.execute('create table intake_audit(unit text primary key,fingerprint text,report text)')
    from .assessment import Assessment
    assessment=Assessment(db,job)
    issues=Issues()
    sides={}
    for u,c,mid,day,n,review,unused,sha in db.execute('''select s.unit,s.club_id,s.match_id,m.local_date,
              s.players,s.review,s.unused,i.detail_sha from intake_sides s join matches m using(match_id)
              join intake_sources i using(match_id,native)'''):
        roster={str(r[0]) for r in db.execute('select player_id from squad_observations where club_id=? and match_id=?',(c,mid))}
        sides[u,mid]=(day,roster,sha)
        if n!=len(roster) or review!='[]':
            issues.add('CLUB_SHEET',mid+'/'+str(c),u,None,'SIDE_REVIEW')
    for u,cid,report in engine_reports(db,job.work,views,units):
        for x in report['findings']:
            pid=x['player']
            targets=finding_targets(x)
            if not targets and x['state']!='RESOLVED':
                issues.add('INTERVAL',x['claim_key'],u,pid,x['state'],x['interval'])
            for mid in targets:
                if x['domain']=='CLUB' and (u,mid) in sides:
                    day,roster,sha=sides[u,mid]
                    status='OBSERVED_RECHECK' if pid in roster else 'NOT_SEEN_IN_AUDITED_SQUAD'
                    issues.add('CLUB_SHEET',mid+'/'+str(cid),u,pid,x['trigger']+'_'+status,
                               [day,int(pid),sha])
                else:
                    issues.add('MATCH_REVIEW',mid,u,pid,x['trigger'],x['interval'])
        db.execute('insert into intake_audit values(?,?,?)',(u,digest(report),encode(report)))
        if report['receipt'].get('blocked'):
            issues.add('ACCEPTANCE',u,u,None,report['receipt']['blocked'])
        for p,v in views[u].items():
            assessment.scope(u,p,v,report['windows'],issues)
            flags=[]
            if ('NATIONAL_SCOPE',p) in issues.cases:
                flags.append('NATIONAL_SCOPE_REVIEW')
            if v['unattributed']:
                flags.append('MANAGEMENT_REVIEW' if any(row[3]!=0 for row in v['unattributed']) else 'UNUSED_ONLY_UNASSIGNED')
            if v['missing_minutes']:
                flags.append('MINUTES_REVIEW')
            db.execute('update intake_review set status=? where unit=? and player_id=?',(encode(flags),u,p))
    collect(db,job,issues,units,assessment)
    issues.store(db)
    print('review',len(units),Counter(t for t,k in issues.cases))


def locator(day,teams,token):
    """A search group only. Never merge facts or decide team order here."""
    labels=sorted(canonical(x) for x in teams if x)
    if day and len(set(labels))==len(labels)==2:
        return day+'/'+('/'.join(labels))
    return token


def collect(db,job,issues,units,assessment):
    clubs=defaultdict(set)
    for cid,pid in db.execute('select distinct club_id,player_id from squad_observations'):
        clubs[int(pid)].add(cid)
    mapping={(pid,day):cid for pid,day,cid in db.execute(
        "select pid,day,cid from intake_assignment where domain='N' and state='INCLUDED'")}
    for cid,pid,day,domain,mid,n,status in db.execute('select cid,pid,day,domain,mid,minutes,state from intake_assignment'):
        if status not in ('UNKNOWN','CONFLICT','RETURN_UNVERIFIED'):
            continue
        if domain=='C' and n==0 and db.execute("""select 1 from player_match_minutes where club_id=? and
                    player_id=? and match_id=? and participation_status='UNUSED_SUBSTITUTE' and minutes=0""",
                    (cid,pid,mid)).fetchone():
            assessment.mark(pid,day,mid,'UNUSED_SUBSTITUTE_REGISTRATION_UNCONFIRMED',dict(club=cid))
            continue
        if domain=='N' and (pid,day) in mapping:
            continue
        for u,c,a,b in units:
            if c==cid and a<=day<b:
                issues.add('MANAGEMENT',str(cid)+'/'+str(pid),u,pid,domain+'_'+status,[day,domain,mid],n)
    def lead(pid,day,sides,url,reason):
        pid=int(pid)
        if assessment.resolve(pid,day,sides,url):
            return
        key=locator(day,sides,url)
        chosen=mapping.get((pid,day))
        for u,c,a,b in units:
            if c in clubs[pid] and a<=day<b and (chosen is None or chosen==c):
                issues.add('NATIONAL_REPORT',key,u,pid,reason,[pid,url])
    for p,d,url,line,state in db.execute('''select s.pid,s.day,s.report,c.entry,coalesce(t.state,'REPORT_REQUIRED')
            from intake_scope s join intake_caps c using(pid,report)
            left join intake_supplement t on t.pid=s.pid and t.url=s.report
            where s.state!='CORROBORATED_FIXTURE' '''):
        pair=re.search(r'Match report: (.+?) vs[.] (.+?) \d+[–-]\d+',line)
        lead(p,d,pair.groups() if pair else [],url,state)
    for url,state,details in db.execute("select url,status,details from intake_linked where status!='BOUND'"):
        for x in json.loads(details)['claims']:
            lead(x['pid'],x['day'],x['name'].split(' v '),url,state)
    for state,raw in db.execute("select state,data from intake_national where state!='PARSED'"):
        x=json.loads(raw)
        for p in x['targets']:
            if x['kickoff']:
                lead(p,madrid(x['kickoff']),x['teams'],x['url'],state)
            else:
                issues.add('NATIONAL_REPORT',x['url'],None,p,state)
    for group in read(job.work/'national-queue.json').values():
        for x in group:
            lead(x['pid'],madrid(x['kickoff']),x['teams'],x['url'],'PROFILE_REVIEW')
