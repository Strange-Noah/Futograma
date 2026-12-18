"""Isolated read-only verification of a compiler-bound audit. Executed from the private batch directory."""
import json,sys,sqlite3,shutil
from pathlib import Path

def verify(source,out,folder):
    from ops.cloud.historical_frozen_scope import verify_scope
    from ops.cloud.historical_batch import counts,write,local_path
    from squad_pipeline.cloud.quality import sha
    from squad_pipeline.international_store import digest
    def read(name):return json.loads((folder/name).read_bytes())
    plan,freeze,report=map(read,['plan.json','freeze.json','review.json'])
    audit=report['audit']
    metrics=audit['metrics']
    original=read('audit-private.json')
    from collections import Counter
    if (original['metrics']!=metrics or original['stages']!=audit['stages'] or
            dict(Counter(item['state']for item in original['resolutions']))!=audit['resolution_states']):
        raise ValueError('REVIEW_RECEIPT_CONFLICT')
    if (sha(source)!=plan['source_sha256'] or report['unit']!=plan['unit'] or not report['source_ready']
        or audit['stages']!=['R1','R2','R5','R3_R4','R6'] or not audit['retained_calendar_supplied'] or not audit['official_window_count']
        or set(audit['resolution_states'])-{'RESOLVED'}
        or any(metrics.get(k)!=0 for k in ('source_work_required','conflicts','unperformed_paths'))
        or any(metrics.get(k)for k in ('final_gap_count','accepted_challenges','human_pending','pending'))
        or digest({k:v for k,v in freeze.items()if k!='freeze_sha256'})!=freeze['freeze_sha256']):
        raise ValueError('OPEN_UNIT_REVIEW')
    from ops.cloud.historical_coverage import proof_rows,summary,stable_receipt
    from ops.cloud.historical_acceptance import policy
    from contextlib import closing
    if plan['approval']!=policy() or plan['unit']!=freeze['unit_key'].replace(':H','-H'):
        raise ValueError('UNBOUND_TEMPLATE_OR_UNIT')
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True))as db:
        db.row_factory=sqlite3.Row
        clubs=verify_scope(db,freeze,freeze['unit'])
        ex=original['execution']
        if (set(ex['players'])!=set(map(str,freeze['player_ids'])) or set(ex['matches'])!=set(clubs)
            or ex['windows']!=audit['official_window_count']):raise ValueError('AUDIT_SCOPE_MISMATCH')
        supplied=plan['national']
        actual=proof_rows(db,freeze,supplied['directories'],supplied.get('registration'),supplied['investigation'])
        from ops.cloud.historical_coverage import panel_receipt
        formal=[[mid,str(pid),minutes] for mid,pid,grade,minutes,_ in actual['coverage']['dispositions'] if grade=='FORMAL']
        if original.get('panels')!=panel_receipt(clubs,original['opportunities'],original['final_opportunities'],formal):
            raise ValueError('PREFLIGHT_AUDIT_PANEL_MISMATCH')
        if (actual['coverage']!=supplied['coverage'] or actual['missing'] or actual['conflicts'] or actual['sets']!=supplied['sets']
                or summary(actual)['fingerprint']!=supplied['fingerprint']):
            raise ValueError('SCOPE_NOT_VERIFIED')
    stable=stable_receipt(original,plan['dependency'],freeze['freeze_sha256'])
    if read('stable.json')!=stable:raise ValueError('STALE_AUDIT_RECEIPT')
    totals=counts(source,freeze['unit'],freeze['player_ids'])
    if totals['club_unknown_minutes'] or totals['national_unknown_minutes']!=sum(x[3] is None and x[2] in ('NOT_APPLICABLE','SUPPLEMENTARY_OBSERVATION') for x in actual['coverage']['dispositions']):raise ValueError('UNKNOWN_MINUTES')
    out.mkdir()
    from ops.cloud.historical_layers import reserve
    reserve(source.stat().st_size,shutil.disk_usage(out).free)
    shutil.copyfile(source,out/'candidate.sqlite')
    write(out/'SUMMARY_PRIVATE.json',dict(totals,data_accepted=True,sqlite_sha256=sha(source),unit=plan['unit'],
        national_coverage=actual['coverage'],stable=stable,frozen_union_sha256=freeze['freeze_sha256'],review_sha256=sha(folder/'audit-private.json'),metrics=metrics))


if __name__=='__main__':
    sys.path.insert(0,str(Path.cwd()))
    verify(Path(sys.argv[1]),Path(sys.argv[2]),Path(__file__).parent)
