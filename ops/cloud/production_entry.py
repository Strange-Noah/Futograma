"""Approved application entrypoint with configured-timezone current-roster publication."""
import json,os,sqlite3,tarfile
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from squad_pipeline.live_sources import HOSTS
from ops.cloud import platform as application
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.all_match_export import export_all_matches

def roster_day(at=None):
    settings=json.loads((ROOT/'ops/cloud/runtime.json').read_text())
    return (at or datetime.now(timezone.utc)).astimezone(ZoneInfo(settings['timezone'])).date().isoformat()

def publish_site(s,work,code_commit,*,settlement=None,as_of=None):
    from urllib.error import URLError
    from http.client import IncompleteRead
    # Retry transport only. An ambiguous commit must be reconciled by readback.
    original,pointer=s.head()
    if settlement is not None and original!=settlement:
        raise RuntimeError('TRANSPORT_BASE_CHANGED')
    if as_of is not None and not settlement:
        raise ValueError('DAILY_SETTLEMENT_REQUIRED')
    site=s.api('GET',s.base+'/git/ref/heads/site')['object']['sha']
    for attempt in range(2):
        try:
            return transport(s,work if not attempt else work.with_name(work.name+'-retry'),code_commit,original,site=site,as_of=as_of)
        except (TimeoutError,ConnectionError,URLError,IncompleteRead,RuntimeError) as exc:
            if isinstance(exc,RuntimeError) and not str(exc).startswith(
                    ('GITHUB_HTTP_500 ','GITHUB_HTTP_502 ','GITHUB_HTTP_503 ','GITHUB_HTTP_504 ')):
                raise
            if attempt or s.head()!=(original,pointer):raise
            if site!=s.api('GET',s.base+'/git/ref/heads/site')['object']['sha']:
                raise RuntimeError('TRANSPORT_CHANGED_CHECK_BEFORE_RETRY') from exc


def transport(s,work,code_commit,expected,*,site,as_of=None):
    work.mkdir(parents=True,exist_ok=False)
    head,p=s.head()
    # For an unchanged settlement the unchanged published bytes were already restored.
    # Never export the working copy (it also contains unpromoted observations).
    source=work.parent/'update'/('restored.sqlite' if as_of is not None else 'candidate.sqlite')
    if not source.is_file():
        source=work/'source.sqlite'
        head,p=s.restore(source)
    from squad_pipeline.cloud.quality import inspect
    inspect(source,p["current"]["database"])
    if head!=expected:raise RuntimeError('TRANSPORT_BASE_CHANGED')
    if s.ref=='main':
        head=s.api('GET',s.base+'/commits?path=current.json&sha='+head+'&per_page=1')[0]['sha']
    p=dict(p,dataset_ref=s.ref)
    from squad_pipeline.cloud.export_publish import validate_export
    folder=work.parent/'update/site'
    if as_of is not None or not (folder/'data/manifest.json').is_file():
        folder=work/'site'
        export_all_matches(source,folder,head,p,as_of or roster_day(),False)
    m=validate_export(source,folder,p,head)
    if as_of is not None and m['as_of']!=as_of:
        raise ValueError('PROJECTION_DATE_MISMATCH')
    application.ensure_ref(s,'site',head)
    files={str(x.relative_to(folder)):x.read_bytes() for x in folder.rglob('*') if x.is_file()}
    files['publication.json']=json.dumps(dict(data_commit=head,version=m['version'],code_commit=code_commit,roster_reference_timezone='Asia/Shanghai')).encode()
    from squad_pipeline.cloud.release_gate import verify_frontend
    verify_frontend(m,p,head,code_commit,files['data/browser.json'])
    if s.head()!=(expected,{k:v for k,v in p.items() if k!='dataset_ref'}):
        raise RuntimeError('TRANSPORT_PARENT_CHANGED')
    commit=application.commit_tree(s,'site',files,'site: '+m['version']['data_version'],expected=site)
    return dict(commit=commit,version=m['version'],as_of=m['as_of'],browser_sha256=m['browser_sha256'])

def audit_queue(db):
    db.execute("""CREATE TABLE IF NOT EXISTS daily_audit_queue(
        club_id INTEGER PRIMARY KEY, first_day TEXT, cutoff TEXT, state TEXT, detail TEXT)""")


def save_audit(db,club,first,cutoff,state,detail):
    if state=='VERIFIED':
        db.execute('DELETE FROM daily_audit_queue WHERE club_id=?',(club,))
    else:
        db.execute("""INSERT INTO daily_audit_queue VALUES(?,?,?,?,?)
            ON CONFLICT(club_id) DO UPDATE SET first_day=min(first_day,excluded.first_day),
            cutoff=max(cutoff,excluded.cutoff),state=excluded.state,detail=excluded.detail""",
            (club,first,cutoff,state,json.dumps(detail)))


def run_audits(database, work, captures, start, cutoff,context=None,*,offline=False):
    """Run the accepted supplementary engine; failures never become football facts."""
    from squad_pipeline.reconstruction.engine import run as audit
    from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
    from squad_pipeline.source_interface import EvidenceStore,SourceService
    work=Path(work);work.mkdir(parents=True,exist_ok=False)
    root=context.root if context else ROOT
    service=SourceService(EvidenceStore(work/'sources',archives=[root,context.objects.root] if context else [root],records=captures),
        'daily-audits-'+(context.run if context else os.environ['GITHUB_RUN_ID']),set(HOSTS),max_calls=0 if offline else 20,max_bytes=12000000)
    db=sqlite3.connect(database);db.row_factory=sqlite3.Row;results=[];errors=[]
    try:
        clubs=[r[0] for r in db.execute('SELECT club_id FROM clubs ORDER BY club_id')]
        audit_queue(db)
        for club in clubs:
            previous=db.execute('SELECT first_day FROM daily_audit_queue WHERE club_id=?',(club,)).fetchone()
            first=min(start,previous[0]) if previous else start
            db.execute('SAVEPOINT supplementary_audit')
            try:
                adapter=RetainedAdapter(db,root,club,source_service=service)
                result=audit(db,adapter,first,cutoff,mode='INCREMENTAL',max_attempts=20)
                payload=json.dumps(result,ensure_ascii=False,sort_keys=True,allow_nan=False)
                (work/('club-'+str(club)+'.json')).write_text(payload+'\n')
                gaps={k:v for k,v in result['metrics'].items() if v and k in
                      ('final_gap_count','pending','conflicts','source_work_required','human_pending','unperformed_paths')}
                state='EVIDENCE_INCOMPLETE' if gaps or 'UNAVAILABLE' in result['calendar_coverage'] else 'VERIFIED'
                item=dict(club_id=club,execution='PASS',metrics=result['metrics'],start=first,cutoff=cutoff,
                          coverage_state=state,remaining=gaps,calendar_coverage=result['calendar_coverage'])
                save_audit(db,club,first,cutoff,state,item)
                results.append(item)
                db.execute('RELEASE supplementary_audit')
            except (sqlite3.DatabaseError,PermissionError):raise
            except Exception as exc:
                db.execute('ROLLBACK TO supplementary_audit');db.execute('RELEASE supplementary_audit')
                errors.append(dict(club_id=club,classification='OPERATIONAL_FAILURE',
                    component='R1_R6',error_type=type(exc).__name__,start=first,cutoff=cutoff,coverage_state='ERROR'))
                save_audit(db,club,first,cutoff,'ERROR',errors[-1])
        db.commit()
    finally:db.close()
    records=[]
    for item in service.client.records:
        item=dict(item)
        if item.get('path'):item['path']=str((service.store.root/item['path']).relative_to(root))
        records.append(item)
    summary=dict(stages=['R1','R2','R5','R3_R4','R6'],clubs=results,operational_errors=errors,
        source_calls=service.client.calls,source_bytes=service.bytes,
        canonical_authority='UNCHANGED;SUPPLEMENTARY_AUDIT_ONLY')
    (work/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    return summary,records

def with_audits(original,context=None):
    def update(database,work,isolated=False,at=None):
        from squad_pipeline.cloud.incremental import bounds
        at=at or datetime.now(timezone.utc);work=Path(work)
        if context is not None and (not isolated or context.origin!="mac-copy" or
                Path(database).resolve()!=context.root/"working.sqlite" or not work.resolve().is_relative_to(context.root)):
            raise PermissionError("local_audit_scope")
        db=sqlite3.connect(database)
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='pipeline_checkpoints'").fetchone()
        checkpoint=db.execute("SELECT completed_at FROM pipeline_checkpoints WHERE scope='international'").fetchone() if exists else None
        db.close();settings=json.loads((ROOT/'ops/cloud/runtime.json').read_text())
        start,end=bounds(checkpoint[0] if checkpoint else None,at,settings['lookback_hours'])
        result=original(database,work,isolated=isolated,at=at)
        captures=[]
        if context is not None:
            captures=result.pop("captures")
            summary,more=run_audits(database,work/"audits",captures,start.date().isoformat(),
                 (end.date()+timedelta(days=1)).isoformat(),context)
            summary["audit_tool_commit"]=context.app
            context.objects.capture(more,context.root)
            final=dict(result,audits=summary,audit_sources=more)
            from .daily_outcome import save
            save(database,work,final,context)
            return final
        with tarfile.open(result['evidence_archive'],'r:gz') as archive:
            for item in archive:
                if item.isfile() and item.name.startswith('metadata/') and item.name.endswith('.json'):
                    captures.append(json.load(archive.extractfile(item)))
        try:
            summary,_=run_audits(database,work/'audits',captures,start.date().isoformat(),(end.date()+timedelta(days=1)).isoformat())
        except (sqlite3.DatabaseError,PermissionError):raise
        except Exception as exc:
            from contextlib import closing
            with closing(sqlite3.connect(database)) as queue,queue:
                audit_queue(queue)
                has_clubs=queue.execute("SELECT 1 FROM sqlite_master WHERE name='clubs'").fetchone()
                for cid, in queue.execute('SELECT club_id FROM clubs') if has_clubs else ():
                    save_audit(queue,cid,start.date().isoformat(),(end.date()+timedelta(days=1)).isoformat(),
                               'NOT_RUN',dict(error=type(exc).__name__))
            summary=dict(operational_errors=[dict(component='R1_R6',classification='OPERATIONAL_FAILURE',error_type=type(exc).__name__)])
        summary['audit_tool_commit']=os.environ.get('REPORTING_CODE_SHA','UNKNOWN')
        (work/'audits').mkdir(parents=True,exist_ok=True)
        (work/'audits/summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
        # Preserve the original archive and all supplementary source evidence.
        combined=work/'daily-with-audits.tar.gz'
        with tarfile.open(result['evidence_archive'],'r:gz') as previous,tarfile.open(combined,'x:gz') as target:
            for item in previous:target.addfile(item,previous.extractfile(item) if item.isfile() else None)
            for path in (work/'audits').rglob('*'):
                if path.is_file():target.add(path,arcname='audits/'+str(path.relative_to(work/'audits')))
        print(json.dumps(dict(supplementary_audits=summary),ensure_ascii=False))
        final=dict(result,audits=summary,evidence_archive=str(combined))
        from .daily_outcome import save
        save(database,work,final)
        return final
    return update


def main():
    application.main()
if __name__=='__main__':main()
