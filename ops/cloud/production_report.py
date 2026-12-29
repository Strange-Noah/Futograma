"""Durable production receipts on a report-only Git branch; never advance the DB authority."""
import argparse,base64,hashlib,json,os,re,sqlite3,subprocess
from pathlib import Path
from datetime import datetime,timezone
from squad_pipeline.core import ROOT,BASE
from squad_pipeline.registered_sides import snapshot_audit
from squad_pipeline.production_schedule import cron, ZONE
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.github_store import GitHubStore
REPORT_REF='production-reports'
def utc():return datetime.now(timezone.utc).isoformat()
def read(path,default=None):return json.loads(path.read_text()) if path.is_file() else default

def match_state(path):
    db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)
    try:
        result={}
        for r in db.execute('SELECT club_id,match_id,player_id,participation_status,minutes FROM player_match_minutes ORDER BY club_id,match_id,player_id'):
            result.setdefault(('CLUB',str(r[1])),[]).append(list(r))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='international_appearances'").fetchone():
            for r in db.execute('SELECT match_id,player_id,represented_team_key,participation_status,minutes FROM international_appearances ORDER BY match_id,player_id'):
                result.setdefault(('NATIONAL',str(r[0])),[]).append(list(r))
        return {k:hashlib.sha256(json.dumps(v,sort_keys=True).encode()).hexdigest() for k,v in result.items()}
    finally:db.close()

def delta(before,after):
    removed=before.keys()-after.keys()
    if removed:raise ValueError('ACCEPTED_MATCH_REMOVED')
    out={}
    for kind in ('CLUB','NATIONAL'):
        old={k:v for k,v in before.items() if k[0]==kind};new={k:v for k,v in after.items() if k[0]==kind}
        out[kind]=dict(new=sum(k not in old for k in new),updated=sum(k in old and v!=old[k] for k,v in new.items()),unchanged=sum(k in old and v==old[k] for k,v in new.items()))
    out['TOTAL']={k:sum(out[t][k] for t in ('CLUB','NATIONAL')) for k in ('new','updated','unchanged')}
    return out

def schedule_check(run, rows):
    from squad_pipeline.production_reliability import timeline, instant
    slot=timeline(run)['expected_trigger']
    earlier=[r for r in rows if r['event']=='schedule' and r['head_branch']=='main'
             and r.get('run_attempt',1)==1 and r['id']!=run['id'] and r['created_at']<run['created_at']]
    if not slot or not earlier:
        return {'state':'NO_COMPARABLE_SLOT'}
    prior=max(earlier,key=lambda r:r['created_at'])
    previous=timeline(prior)['expected_trigger']
    if not previous:
        return dict(state='NO_COMPARABLE_SLOT',prior=prior['id'])
    # Adjacent plan dates can be only 16h17 apart across the clock change.
    day=lambda s:instant(s).astimezone(ZONE).date()
    days=(day(slot)-day(previous)).days
    if days<=0:
        return dict(state='AMBIGUOUS_SLOT',prior=prior['id'])

    return dict(state='SLOT_GAP' if days>1 else 'OBSERVED',prior=prior['id'],
                missing_visible_slots=max(0,days-1),prior_conclusion=prior['conclusion'])


def enrich_timing(s,record):
    # Timing is additive and must never prevent the durable operation receipt.
    try:
        from squad_pipeline.production_reliability import timeline
        run=s.api('GET',s.base+'/actions/runs/'+str(record['run_id']))
        jobs=s.api('GET',s.base+'/actions/runs/'+str(record['run_id'])+'/jobs?per_page=100')
        expression=os.environ.get('FUTOGRAMA_SCHEDULE')
        if run['event']=='schedule' and expression:
            run=dict(run,schedule=expression)
        record=dict(record,schedule=run.get('schedule') or cron(),timing=timeline(dict(run,jobs=jobs['jobs'])))
        from squad_pipeline.production_reliability import freshness as policy_freshness
        failures=[step['name'] for job in jobs['jobs'] for step in job.get('steps',[])
                  if step.get('conclusion') in ('failure','timed_out','cancelled')]
        if failures:
            record['failed_steps']=failures
            record['failure_phase']=failures[0]
        if not record.get('collection_completed') and not record.get('checked_club_status_counts'):
            record['remaining_unresolved_count']=None
        if record.get('after',{}).get('created_at'):
            record['publication_age']=policy_freshness(utc(),record['after']['created_at'])

        if run['event']=='schedule' and record.get('finalized_by_independent_job'):
            try:
                rows=s.api('GET',s.base+'/actions/workflows/data-platform.yml/runs?event=schedule&branch=main&per_page=5')
                check=schedule_check(run,rows['workflow_runs'])
                record['schedule_check']=check
                if check['state']!='OBSERVED':
                    print('::warning::Scheduled update history needs review',check)
                if check.get('prior_conclusion')=='failure' and failures:
                    print('::error::Repeated scheduled failure',failures[0])
                    record['consecutive_schedule_failure']=True
            except Exception as exc:
                record['schedule_check']={'state':'UNAVAILABLE','reason':type(exc).__name__}
    except Exception as exc:
        record=dict(record,timing=dict(state='UNAVAILABLE',error_type=type(exc).__name__))

    return record

def advance_latest(record,previous):
    if record.get('mode')!='update':return not previous
    if record.get('status')=='WINDOW_ALREADY_COMPLETED' or not record.get('collection_completed'):return False
    if not previous:return True
    from squad_pipeline.workload import instant
    if not record.get('started_at') or not previous.get('started_at'):return False
    return instant(record['started_at'])>=instant(previous['started_at'])


def publish(s,record,ref=REPORT_REF):
    if ref=='main' or not (ref==REPORT_REF or ref.startswith('acceptance/reports-')):raise ValueError('REPORT_ONLY_REF_REQUIRED')
    rid=str(record['run_id']);attempt=str(record.get('run_attempt','1'))
    record=enrich_timing(s,record)
    if not re.fullmatch('[0-9]+',rid) or not re.fullmatch('[0-9]+',attempt):raise ValueError('NUMERIC_GITHUB_RUN_REQUIRED')
    existing=s.api('GET',s.base+'/git/ref/heads/'+ref,allow404=True);head=existing['object']['sha'] if existing else None
    if head and 'club_calendar' in record:
        from squad_pipeline.club_calendar import changes
        current=record['club_calendar']
        try:
            item=s.api('GET',s.base+'/contents/reports/production/latest.json?ref='+head,allow404=True)
            prev=contents(s,item)
            if str(prev.get('run_id'))!=rid:
                changes(current,prev.get('club_calendar',{}))
                current['previous_run']=prev.get('run_id')
        except (ValueError,KeyError,RuntimeError,OSError,TypeError,AttributeError):
            current['delta_status']='UNAVAILABLE'
    text=(json.dumps(record,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode()
    paths={'reports/production/latest.json':text,'reports/production/runs/'+rid+'.json':text,'reports/production/attempts/'+rid+'-'+attempt+'.json':text}
    if ref==REPORT_REF and head:
        prev=contents(s,s.api('GET',s.base+'/contents/reports/production/latest.json?ref='+head,allow404=True))
        if not advance_latest(record,prev):
            paths.pop('reports/production/latest.json')
            if str(prev.get('run_id'))==rid:paths.pop('reports/production/runs/'+rid+'.json')
    if not head:paths['README.md']=b'# Production reports only\n\nAuthoritative SQLite is on main, never this branch. Durable reports/production/latest.json and runs/<run-id>.json describe actual operations. Historical attempts are retained. No cleanup is scheduled here.\n'
    entries=[]
    for path,body in paths.items():
        blob=s.api('POST',s.base+'/git/blobs',dict(content=base64.b64encode(body).decode(),encoding='base64'));entries.append(dict(path=path,mode='100644',type='blob',sha=blob['sha']))
    tree_data=dict(tree=entries)
    if head:tree_data['base_tree']=s.api('GET',s.base+'/git/commits/'+head)['tree']['sha']
    tree=s.api('POST',s.base+'/git/trees',tree_data);commit=s.api('POST',s.base+'/git/commits',dict(message='report: '+rid+' attempt '+attempt+' '+record['status'],tree=tree['sha'],parents=[head] if head else []))
    if head:s.api('PATCH',s.base+'/git/refs/heads/'+ref,dict(sha=commit['sha'],force=False))
    else:s.api('POST',s.base+'/git/refs',dict(ref='refs/heads/'+ref,sha=commit['sha']))
    for path,body in paths.items():
        item=s.api('GET',s.base+'/git/blobs/'+next(e['sha'] for e in entries if e['path']==path))
        if base64.b64decode(item['content'])!=body:raise RuntimeError('DURABLE_REPORT_READBACK_FAILED')
    return dict(ref=ref,commit=commit['sha'],latest='reports/production/latest.json' if 'reports/production/latest.json' in paths else None,run='reports/production/runs/'+rid+'.json')

def supplement(report,old,new,terminal,origin="hosted"):
    report["execution_origin"]=origin
    from .daily_outcome import compare
    before,after=match_state(old),match_state(new)
    report['match_counts']=compare(old,new,delta(before,after),before,after)
    report['remaining_unresolved_count']=report['match_counts']['tasks']['remaining']
    report['terminal']={k:v for k,v in terminal.items() if k not in ('club_recovery','audits')}
    report['recovery_or_retry_actions']['club_recovery']=terminal.get('club_recovery',{})
    report['audits']=terminal.get('audits',{})
    workload=terminal.get('club_recovery',{})
    if workload.get('engine'):
        report['legacy_source_count']=report['remaining_unresolved_count']
        report['remaining_unresolved_count']=workload.get('pending')
        report['coverage']=workload['phases'][-1]['coverage']
        report['collection']=workload.get('collection')
        report['conflicts']=workload.get('conflicts')
        report['publishable']=bool(report.get('snapshot_publication',{}).get('published'))
        report['workload_summary']=[{k:phase[k] for k in ('phase','changes','network','directories')}
                                    for phase in workload['phases']]
    report['collection_completed']=True
    if origin=="mac-copy":
        report.update(formal_ingestion=False,transport="NOT_REQUESTED",deployment="NOT_REQUESTED",
                      status="COPY_ONLY",publishable=False)
        return
    report['formal_ingestion']=True
    report['transport']='DELIVERED' if report.get('site_publication') else 'PENDING'
    report['deployment']='AWAIT_INDEPENDENT_READBACK'
    report['delivery_target']={k:report.get('snapshot_publication',{}).get(k) for k in ('version','sha256')}
    report['delivery_target']['data_commit']=report.get('data_commit')
    report['next_action']='SITE_ONLY' if report['transport']=='PENDING' else terminal.get('next_action','VERIFY')
    if report['transport']=='PENDING':report['status']='PUBLISHED_TRANSPORT_PENDING'
    elif workload.get('engine'):
        from .daily_outcome import obligations
        pending=obligations(workload,terminal.get('audits'))
        report['status']='COMPLETED_WITH_SOURCE_ISSUES' if pending else 'COMPLETED'
    elif terminal.get('remaining') or terminal.get('club_exit') or report['match_counts']['tasks']['remaining']:
        report['status']='COMPLETED_WITH_SOURCE_ISSUES'
    else:report['status']='COMPLETED'


def record_projection(report,detail,site):
    day=detail['evidence']['as_of']
    if day!=detail['as_of']:
        raise RuntimeError("unbound_projection_day")
    report.update(status='WINDOW_COMPLETE_NO_CHANGE',formal_ingestion=True,business_changed=False,
                  projection_day=day,transport='PENDING',failure_phase='SITE_TRANSPORT',next_action='SITE_ONLY')
    if site:
        v=site['version']
        if (site['as_of']!=day or v['data_commit']!=report['data_commit']
                or v['data_version']!=report['after']['version']
                or v['code_commit']!=report['after']['code_commit']
                or v['sqlite_sha256']!=report['after']['database']['sha256']):
            raise RuntimeError('unchanged_site_binding')
        report.update(transport='DELIVERED',failure_phase=None,delivery_target=v,
                      deployment='AWAIT_INDEPENDENT_READBACK',next_action='VERIFY_PAGES')


def restore_missing(s,folder,prior,head,pointer):
    from .daily_outcome import read_outcome
    if prior.get("status")=="WINDOW_ALREADY_COMPLETED" or prior.get("before")==pointer["current"]:return
    if prior.get('terminal') or not pointer.get('previous') or prior['mode']!='update':return
    new,old=folder/'child.sqlite',folder/'parent.sqlite'
    if s.restore(new)!=(head,pointer):raise RuntimeError('CHILD_CHANGED')
    outcome=read_outcome(new)
    if not outcome:return
    if s.restore(old,previous=True)!=(head,pointer):raise RuntimeError('PARENT_CHANGED')
    prior.update(before=pointer['previous'],snapshot_publication=dict(published=True,
        version=pointer['current']['version'],sha256=pointer['current']['database']['sha256']),
        recovery_or_retry_actions={},recovered_from_snapshot=True)
    supplement(prior,old,new,outcome)


def contents(s,item):
    if not item:return {}
    if not item.get('content') and item.get('sha'):
        item=s.api('GET',s.base+'/git/blobs/'+item['sha'])
    return json.loads(base64.b64decode(item['content']))


def main():
    require_hosted();a=argparse.ArgumentParser();a.add_argument('--capture',action='store_true');a.add_argument('--finalize',action='store_true');a.add_argument('--job-conclusion',default='failure');a.add_argument('--mode',required=True);args=a.parse_args()
    s=GitHubStore('Strange-Noah/Futograma-data',os.environ['GITHUB_TOKEN']);run=os.environ['GITHUB_RUN_ID'];attempt=os.environ['GITHUB_RUN_ATTEMPT'];folder=ROOT/'.cloud'/('receipt-'+run+'-'+attempt);folder.mkdir(parents=True,exist_ok=True);context=folder/'start.json'
    head,pointer=s.head()
    data_commit=s.api("GET",s.base+"/commits?path=current.json&sha="+head+"&per_page=1")[0]["sha"] if pointer else None
    if args.capture:
        with context.open('x') as f:json.dump(dict(started_at=utc(),head=head,current=pointer['current']),f)
        return
    if args.finalize:
        item=s.api('GET',s.base+'/contents/reports/production/runs/'+run+'.json?ref='+REPORT_REF,allow404=True)
        prior=contents(s,item)
        if prior.get('run_attempt')!=attempt:prior={}
        if not prior:
            prior=dict(schema_version=1,run_id=run,run_attempt=attempt,mode=args.mode,started_at=os.environ.get('WORKFLOW_STARTED_AT'),status='FAILED_OR_INCOMPLETE',collection_completed=False,formal_ingestion=False,match_counts=None,unresolved_source_issues=[],unresolved_state='Unavailable because controller receipt was not produced',snapshot_publication=dict(published=None,result='UNCONFIRMED'),recovery_or_retry_actions=[],application_code_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),reporting_code_commit=os.environ.get('REPORTING_CODE_SHA'))
        if prior.get('after') and prior['after']!=pointer['current']:
            print('SUPERSEDED_REPORT_PRESERVED')
            return
        prior.update(finished_at=utc(),workflow_conclusion=args.job_conclusion,data_commit=data_commit,after=pointer['current'],workflow_url='https://github.com/Strange-Noah/Futograma-data/actions/runs/'+run,finalized_by_independent_job=True,next_scheduled_update_enabled=os.environ.get('SCHEDULER_ENABLED')=='true' and os.environ.get('FUTBOL_CLOUD_ENABLED')=='true' and os.environ.get('FUTBOL_AUTHORITY_HANDOVER')=='CONFIRMED')
        if args.job_conclusion!='success' and not prior.get('formal_ingestion'):
            prior.update(status='FAILED_OR_INCOMPLETE',collection_completed=False,formal_ingestion=False)
        restore_missing(s,folder,prior,head,pointer)
        receipt=publish(s,prior)
        if s.head()[0]!=head:raise RuntimeError('REPORT_CHANGED_DATABASE_AUTHORITY')
        print(json.dumps(dict(status=prior['status'],durable=receipt),indent=2));return
    start=read(context,{})
    work=ROOT/'.cloud'/('hosted-'+run+'-'+attempt+'-'+args.mode);operation=read(work/'result.json',{});detail=read(work/'update/result.json',{});club=read(BASE/'audit/live_deployment/latest_run.json',{})
    # No result is completion evidence when the process died, timed out, or failed a version gate.
    waiting=operation.get('status')=='WAITING_FOR_FIRST_FORMAL_RUN'
    from .daily_outcome import read_outcome
    from squad_pipeline.cloud.quality import sha
    child=work/'update/candidate.sqlite'
    terminal=read_outcome(child) if child.is_file() else {}
    window=read(work/"update/window.json",{})
    claim=start.get("head")
    if window:
        if window["controller"]!=claim or window["owner"]["run"]!=run or window["owner"]["attempt"]!=attempt:
            raise RuntimeError("WINDOW_RECEIPT_MISMATCH")
        claim=window["claim"]
    published=bool(terminal and pointer['current'].get('parent_head')==claim
        and pointer['current']['database']['sha256']==sha(child))
    if terminal:club['club_recovery']=terminal['club_recovery']
    complete=args.mode=='update' and args.job_conclusion=='success' and bool(operation.get('formal_ingestion')) and published
    counts=None;old=work/'update/restored.sqlite';new=work/'update/candidate.sqlite'
    if published and old.is_file() and new.is_file():counts=delta(match_state(old),match_state(new))
    unresolved=[];retry=[];candidate=work/'update/working.sqlite'
    if candidate.is_file():
        db=sqlite3.connect('file:'+str(candidate)+'?mode=ro',uri=True);db.row_factory=sqlite3.Row
        for table,statecol in [('match_retry_queue','state'),('international_acquisition_queue','state')]:
            if db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
                for row in db.execute('SELECT * FROM '+table+" WHERE "+statecol+"<>'RESOLVED'"):
                    item={k:row[k] for k in row.keys() if k in ('match_key','task_key','club_id','player_id','provider','provider_match_id','canonical_match_id','match_id','url','match_date','state','last_attempt_at','attempt_count','next_retry_at','failure_classification','escalation_status','last_error')};unresolved.append(dict(queue=table,**item))
        db.close()
    status='WAITING_FOR_FIRST_FORMAL_RUN' if waiting else ('COMPLETED_WITH_SOURCE_ISSUES' if detail.get('network_exit') else 'COMPLETED') if complete else 'OPERATION_SUCCEEDED' if args.job_conclusion=='success' and operation else 'FAILED_OR_INCOMPLETE'
    report=dict(schema_version=1,run_id=run,run_attempt=attempt,workflow_url='https://github.com/Strange-Noah/Futograma-data/actions/runs/'+run,event=os.environ.get('GITHUB_EVENT_NAME'),mode=args.mode,started_at=start.get('started_at'),finished_at=utc(),workflow_conclusion=args.job_conclusion,status=status,collection_completed=complete,formal_ingestion=complete,application_code_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),reporting_code_commit=os.environ.get('REPORTING_CODE_SHA'),before=start.get('current'),after=pointer['current'],data_commit=data_commit,match_counts=counts,unchanged_definition='Existing accepted matches with identical facts; separately see actually checked club status counts',checked_club_status_counts=club.get('status_counts',{}) if args.mode=='update' else {},catalog_results=club.get('catalogs',[]) if args.mode=='update' else [],unresolved_source_issues=unresolved,remaining_unresolved_count=len(unresolved),snapshot_publication=dict(published=published,result=detail.get('status'),version=pointer['current']['version'],sha256=pointer['current']['database']['sha256']),recovery_or_retry_actions=dict(club_recovery=club.get('club_recovery',{}) if args.mode=='update' else {},policy='72-hour lookback + checkpoint catchup + durable due retries; quarantines not silently retried',missed_window_catchup=club.get('missed_window_catchup',[]),source_results=club.get('results',[]) if args.mode=='update' else []),next_scheduled_update_enabled=os.environ.get('SCHEDULER_ENABLED')=='true' and os.environ.get('FUTBOL_CLOUD_ENABLED')=='true' and os.environ.get('FUTBOL_AUTHORITY_HANDOVER')=='CONFIRMED',schedule=cron(),first_formal_run=os.environ.get('FUTOGRAMA_FIRST_FORMAL_RUN') or json.loads((ROOT/'ops/cloud/runtime.json').read_text())['first_formal_run'],site_publication=operation.get('site'),failure_phase='No successful cloud controller result' if not operation else None)
    if window:
        report.update(window=window['owner']['window'],claim=window,settlement=detail.get('settlement'),evidence=detail.get('evidence'))
    if detail.get('status')=='WINDOW_COMPLETE_NO_CHANGE':
        from squad_pipeline.workload import key
        from squad_pipeline.workload.authority import GitAuthority
        owner=window['owner']
        h,ptr,state=GitAuthority(s).read()
        expected=dict(owner=owner,proof=key(owner,detail['evidence']),version=pointer['current']['version'])
        if (h!=head or h!=detail['settlement'] or ptr!=pointer or state['owner'] or
                state['completed'][owner['window']]!=expected or start['current']!=pointer['current']):
            raise RuntimeError('unchanged_receipt')
        supplement(report,old,candidate,read_outcome(candidate))
        report['proof']=expected['proof']
        record_projection(report,detail,operation.get('site'))
    if detail.get("status")=="WINDOW_ALREADY_COMPLETED":
        report.update(status="WINDOW_ALREADY_COMPLETED",collection_completed=False,formal_ingestion=False,
                      failure_phase=None,next_action="VERIFY_EXISTING_DELIVERY")
    if args.mode=='site' and operation.get('site'):
        report.update(transport='DELIVERED',deployment='AWAIT_INDEPENDENT_READBACK',
                      delivery_target=operation['site']['version'],next_action='VERIFY_PAGES')
    if published:
        supplement(report,old,new,terminal)
        report['registered_club_sides'] = snapshot_audit(
            new, pointer['current']['database']['sha256'], ROOT/'ops/cloud/clubs.json')
        from squad_pipeline.club_calendar import audit
        report['club_calendar']=audit(new,report['registered_club_sides'],
                                      club.get('club_recovery',{}).get('calendar'))
    if os.environ.get('SOFTWARE_GATE')=='failure':
        report.update(failure_phase='SOFTWARE_VERIFICATION_FAILED',collection_completed=False,
                      remaining_unresolved_count=None)
    receipt=publish(s,report)
    if s.head()[0]!=head:raise RuntimeError('REPORT_CHANGED_DATABASE_AUTHORITY')
    print(json.dumps(dict(report=report,durable=receipt),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
