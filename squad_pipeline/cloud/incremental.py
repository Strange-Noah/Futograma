"""Single daily controller used by production and isolated prelaunch acceptance."""
import json,os,sqlite3,types,hashlib,tarfile
from pathlib import Path
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
from .hosted_guard import require_hosted
from ..core import ROOT,BASE
from ..live_sources import Client,HOSTS
from ..source_redirects import fetch_fixture_discovery
from ..international_incremental import acquire
from ..minute_reconciliation import apply_existing

def bounds(last_completed,at,lookback=72):
    current=at.astimezone(timezone.utc);start=current-timedelta(hours=lookback)
    if last_completed:start=min(start,datetime.fromisoformat(last_completed.replace('Z','+00:00')))
    return start,current

def run(database,work,isolated=False,at=None):
    require_hosted();at=at or datetime.now(timezone.utc);work=Path(work)
    if isolated:
        if os.environ.get('FUTBOL_CLOUD_ENABLED')!='false' or os.environ.get('FUTBOL_AUTHORITY_HANDOVER')!='UNCONFIRMED' or not os.environ.get('FUTBOL_DATA_REF','').startswith('acceptance/'):raise RuntimeError('ISOLATED_REF_AND_DISABLED_AUTHORITY_REQUIRED')
    elif os.environ.get('FUTBOL_CLOUD_ENABLED')!='true' or os.environ.get('FUTBOL_AUTHORITY_HANDOVER')!='CONFIRMED':raise RuntimeError('PRODUCTION_AUTHORITY_REQUIRED')
    settings=json.loads((ROOT/'ops/cloud/runtime.json').read_text())
    if not isolated and at<datetime.fromisoformat(settings['first_formal_run']):raise RuntimeError('FIRST_FORMAL_RUN_NOT_DUE')
    db=sqlite3.connect(database);db.row_factory=sqlite3.Row
    db.execute('CREATE TABLE IF NOT EXISTS pipeline_checkpoints(scope TEXT PRIMARY KEY,completed_at TEXT)')
    old=db.execute("SELECT completed_at FROM pipeline_checkpoints WHERE scope='international'").fetchone();start,end=bounds(old[0] if old else None,at,settings['lookback_hours']);db.commit();db.close()
    os.environ.update(FUTBOL_DATABASE_PATH=str(database),FUTBOL_SETTINGS_PATH=str(ROOT/'ops/cloud/runtime.json'),FUTBOL_RUN_ORIGIN='github_actions_isolated_prelaunch' if isolated else 'github_actions_automatic')
    client=Client('daily-national-'+os.environ['GITHUB_RUN_ID'],budget=750);captures=[]
    HOSTS.update({'www.mancity.com','www.arsenal.com','fcbayern.com','www.psg.fr','www.fcbarcelona.com','www.inter.it','www.fotmob.com'})
    retained_path = os.environ.get('FUTOGRAMA_ISOLATED_RETAINED_PROFILES')
    retained = json.loads(Path(retained_path).read_text()) if isolated and retained_path else {}
    def fetch(url,purpose):
        if url in retained:
            r = retained[url]
            source_path = (ROOT / r['path']).resolve()
            if not source_path.is_relative_to(ROOT):
                raise ValueError('RETAINED_PROFILE_OUTSIDE_RUNNER')
            b = source_path.read_bytes()
            if hashlib.sha256(b).hexdigest() != r['sha256']:
                raise ValueError('RETAINED_PROFILE_HASH_MISMATCH')
            captures.append(r)
            return r,b.decode('utf-8','replace')
        r,b=fetch_fixture_discovery(client,url,purpose);r=dict(r,provider='Sky' if 'www.skysports.com/' in url else 'FotMob');captures.append(r)
        if r['status']!='SUCCESS':raise ValueError('SOURCE_UNAVAILABLE:'+str(r.get('error') or 'HTTP_'+str(r.get('http_status'))))
        return r,b.decode('utf-8','replace')
    from ..roster_refresh import refresh
    from ..international_store import migrate
    from ..managed_roster import migrate as management_migrate,import_verified_history
    from ..pending_matches import migrate as retry_migrate
    db=sqlite3.connect(database);db.row_factory=sqlite3.Row;migrate(db);management_migrate(db);import_verified_history(db);retry_migrate(db)
    from ..canonical_revalidation import revalidate
    from ops.cloud import paired_recovery
    with db:
        reserved=paired_recovery.reserve(db,at) if settings.get('club_recovery') else set()
        revalidate(db,at,reserved=reserved)
    roster=refresh(db,fetch,end.date().isoformat(),'daily-evidence-'+os.environ['GITHUB_RUN_ID']);db.close()
    db=sqlite3.connect(database);db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON')
    asset_ref='daily-evidence-'+os.environ['GITHUB_RUN_ID'];national=acquire(db,fetch,client,start.date().isoformat(),end.date().isoformat(),os.environ['GITHUB_RUN_ID'],asset_ref,not_before_utc=start.isoformat(),not_after_utc=end.isoformat())
    # Actual failed discoveries are durable tasks, so the scan checkpoint can advance without losing them.
    db.execute('INSERT OR REPLACE INTO pipeline_checkpoints VALUES(?,?)',('international',end.isoformat()));db.commit();db.close()
    from .. import live_ingest
    recovery={}
    current_evidence=None
    def recover(db,club_client,report,due):
        nonlocal current_evidence
        from ops.cloud.club_reconciliation import daily
        club_client.blocked.update(client.blocked)
        recovery.update(daily(db,club_client,report,captures,settings['club_recovery'],start,end,asset_ref,due,work))
        if reserved:
            paired_recovery.after_daily(db,club_client,recovery,end,work,allow_archive=not due)
        from squad_pipeline.club_calendar import collect, months
        from ops.cloud.club_history_supply import run as review
        day=end.date()
        before=club_client.calls
        try:
            recovery['discovery']=review(db,club_client,captures+list(club_client.records),
                                         months(day)[0].isoformat(),day.isoformat(),work,due,recovery,end)
        except PermissionError:raise
        except (ValueError,RuntimeError,KeyError,TypeError,OSError,AttributeError) as exc:
            if any(x in str(exc) for x in ('HASH_MISMATCH','INTEGRITY','DIGEST_MISMATCH','PARENT_CHANGED')):raise
            recovery['discovery']=dict(status='UNAVAILABLE',reason=type(exc).__name__)
        try:
            previous=db.execute("SELECT payload_json FROM live_runs WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1").fetchone()
            prior=json.loads(previous[0]).get('club_recovery',{}).get('calendar',{}).get('clubs',{}) if previous else {}
            from ..club_calendar import compare
            if prior:
                try:
                    old_calendar=json.loads(previous[0])['club_recovery']['calendar']
                    result=compare(db,old_calendar)
                    for cid,scope in result['by_club'].items():
                        prior[cid]['review_next']=[k.split(':',1)[1] for k,v in scope['unresolved'].items()
                                                   if v=='STATUS_PENDING']
                except (KeyError,ValueError,TypeError,AttributeError):
                    prior={}
            entries={}
            recovery['calendar']=collect(club_client,report['catalogs'],day,prior,entries=entries)
            from ops.cloud.independent_sheet import collect as corroborate
            recovery['independent_sheets']=corroborate(db,club_client,recovery['calendar'],entries)
        except PermissionError:raise
        except (ValueError,RuntimeError,KeyError,TypeError,OSError,AttributeError) as exc:
            if any(x in str(exc) for x in ('HASH_MISMATCH','INTEGRITY','DIGEST_MISMATCH','PARENT_CHANGED')):raise
            recovery['calendar_error']=type(exc).__name__
        recovery['requests']+=club_client.calls-before
        from ops.cloud.season_recovery import current_inputs
        captures.extend(r.get('reused_source') or r for r in club_client.records
                        if r.get('purpose')=='match_detail' or r.get('reused_source'))
        current_evidence=current_inputs(db,captures+list(club_client.records),asset_ref,work,
                                        recovery,not due and not reserved)
        return recovery
    previous=live_ingest.DB;live_ingest.DB=Path(database)
    try:club_code=live_ingest.run(types.SimpleNamespace(preflight=False,recheck=False,budget=160,max_details=72 if isolated and settings["lookback_hours"]>72 else 36,isolated_prelaunch=isolated,
        recover=recover if settings.get('club_recovery') else None))
    finally:live_ingest.DB=previous
    from ..canonical_adapters import reconcile_failed_sources
    db=sqlite3.connect(database);db.row_factory=sqlite3.Row;reconcile_failed_sources(db);db.commit();db.close()
    if settings.get('club_recovery'):
        from ops.cloud.automatic_club_backfill import after_daily
        recovery['verified_backfill']=after_daily(database,work,end.date().isoformat())
        from ops.cloud.season_recovery import replay as recover_season
        recovery['verified_backfill']['season']=recover_season(database,Path(work),end,recovery.get('calendar'),current_evidence=current_evidence)
        from ..club_duplicate import process
        recovery['verified_backfill']['source_associations']=process(database,end)
    if client.records or recovery:
        from ..live_sources import OUT
        log=OUT/'http_requests.jsonl'
        if log.is_file():
            for line in log.read_text().splitlines():
                item=json.loads(line)
                if item.get('path') and item.get('sha256') and str(item.get('request_timestamp',''))>=str(at.date()):captures.append(item)
    archive=work/'daily-evidence.tar.gz'
    with tarfile.open(archive,'w:gz') as t:
        packed=set()
        if 'verified_backfill' in recovery:
            report=work/'verified-club-backfill.json'
            report.write_text(json.dumps(recovery['verified_backfill'],ensure_ascii=False))
            t.add(report,arcname=report.name)
        for item in captures:
            if not item.get('path'):continue
            if item['path'] in packed:continue
            packed.add(item['path'])
            raw=(ROOT/item['path']).resolve()
            if not raw.is_relative_to(ROOT):raise ValueError('EVIDENCE_OUTSIDE_RUNNER')
            if raw.is_file():
                assert hashlib.sha256(raw.read_bytes()).hexdigest()==item['sha256'];t.add(raw,arcname=item['path'])
                metadata=work/(item['sha256']+'.metadata.json')
                if not metadata.exists():
                    with metadata.open('x') as f:json.dump(item,f)
                    t.add(metadata,arcname='metadata/'+metadata.name)
    return dict(roster=roster,club_exit=club_code,club_recovery=recovery,national=national,retained_profiles_available=len(retained),evidence_archive=str(archive),evidence_tag=asset_ref,isolated=isolated,formal_ingestion=not isolated)
