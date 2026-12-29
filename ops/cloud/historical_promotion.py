"""Independent, local-only promotion. No store or workflow capability."""
from copy import deepcopy
from collections import Counter
from contextlib import closing
from pathlib import Path
import gzip,json,sqlite3
from squad_pipeline.international_store import digest
from squad_pipeline.cloud.quality import sha
from . import historical_acceptance as rules
from .historical_batch import recount,unit_window,write,local_path
from .historical_static import build_local
from .historical_local_state import read,save
from .historical_local import require
from .historical_workload.engine import verify_snapshot,resume
from .historical_catalogue import season_scope


def minute_status(people,key,plan):
    from .historical_workload.coverage import minute_disposition
    coverage=plan.get('coverage',{})
    advisory={(c['player'],c['domain'],c['match'],c['role'])
              for c in coverage.get('minute_reviews',()) if c['unit']==key
              and minute_disposition(c,coverage['resolution'].get(c['key']))=='YOUTH_SOURCE_LIMIT'}
    missing=[(p,*r) for p,x in people.items() for r in x['missing_minutes']]
    allowed=[r for r in missing if r in advisory]
    return dict(missing_minutes=len(missing),youth_source_limits=allowed,
                blocking_minutes=len(missing)-len(allowed))


def inspect_unit(db,candidate,row,people,catalogue):
    from .historical_batch import unit_window
    current=deepcopy(row)
    populated=recount(candidate,current)
    w=unit_window(row)
    expected,league=season_scope(db,row)
    from .historical_secondary import confirm_cup
    held=[]
    resolved=[]
    for native,edition,reason in catalogue.get('held',[]):
        ref=catalogue.get('replacements',{}).get(str(native)+'/'+edition)
        if (not ref or reason not in ('EMPTY','EDITION_DRIFT') or
                (str(native),edition) not in expected):
            held.append([native,edition,reason])
            continue
        try:
            proof=confirm_cup(db,row,native,edition,ref,local_path(ref['path']).read_bytes())
        except (TypeError,ValueError,KeyError,OSError):
            held.append([native,edition,reason])
        else:
            resolved.append(proof)
    fixtures=db.execute("""SELECT COUNT(DISTINCT match_id) FROM matches WHERE ? IN (home_id,away_id)
        AND local_date>=? AND local_date<? AND match_state='COMPLETED'""",tuple(w.values())).fetchone()[0]
    missing=max(0,fixtures-current['canonical_matches']) if populated else fixtures
    complete=bool((catalogue.get('season_complete') or
                  (resolved and catalogue.get('other_checks_complete') is True))
                  and not held and league and
                  catalogue.get('missing')==0 and catalogue.get('bound')==fixtures and fixtures)
    ready=bool(populated and not missing and current['canonical_matches']==fixtures and
               not current['unknown_minutes'] and (complete or (row['source_ready'] and
               row['canonical_matches']==fixtures and row['canonical_player_rows']==current['canonical_player_rows'])))
    key=str(row['club_id'])+':'+row['unit']
    plan={}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='historical_workload_state'").fetchone():
        saved=resume(db,'material-plan')
        if (any(c['unit']==key and c.get('disposition')=='YOUTH_SOURCE_LIMIT'
                for c in saved.get('coverage',{}).get('minute_reviews',()))
                and saved.get('ledger')==digest(resume(db,'online'))
                and resume(db,'views').get(key)==people):
            plan=saved
    return dict(source_ready=ready,inherited_source=bool(row['source_ready']),catalogue_complete=complete,
                required_editions=expected,held=held,cup_proofs=resolved,compared_missing=catalogue.get('missing'),
                club_missing=missing,fixtures=fixtures,minutes_pending=current['unknown_minutes'],
                management=dict(Counter(x['status'] for x in people.values())),
                unresolved_dates=sum(len(x['unattributed']) for x in people.values()),
                possible=sum(len(x['possible']) for x in people.values()),
                **minute_status(people,key,plan),
                data_accepted=False,static_delivered=False)


def install_local(matrix,previous,key,meta,database,freeze,verdict,folder,release,*,expected):
    require(digest([matrix,previous])==expected,'STALE_PARENT')
    require(key not in previous or previous[key]==meta,'FROZEN_CHANGED')
    result=deepcopy(matrix)
    snapshots=deepcopy(previous)
    row,=[r for r in result['units'] if str(r['club_id'])+':'+r['unit']==key]
    require(verdict['unit']==key and row['source_ready'] and (not row['data_accepted'] or key in previous),
            'UNIT_BINDING')
    snapshots[key]=meta
    detail,path=build_local(key,unit_window(row),meta,database,freeze,verdict,folder,release)
    require(bool(path) and detail['status']=='STATIC_EQUIVALENT','STATIC_NOT_VERIFIED')
    payload=json.loads(gzip.decompress(path.read_bytes()))
    require(verify_snapshot(payload,key,meta['sha256'])==freeze['freeze_sha256'],'STATIC_DRIFT')
    row.update(data_accepted=True,static_delivered=True)
    manifest=dict(unit=key,asset=path.name,sha256=sha(path),facts=detail['facts_sha256'],
                  frozen=freeze['freeze_sha256'],counts=detail['counts'])
    return dict(matrix=result,snapshots=snapshots,manifest=manifest)


def promote(candidate,matrix,previous,key,dependencies,code,work,expected):
    """One unit on a checked isolated copy. Recompilation is mandatory after any change."""
    from .historical_delivery import runtime_report
    from .historical_coverage import stable_receipt
    require(digest([matrix,previous])==expected and sha(candidate)==dependencies['database']
            and code==dependencies['code'],'STALE_PARENT')
    trial=deepcopy(matrix)
    row,=[x for x in trial['units'] if str(x['club_id'])+':'+x['unit']==key]
    require(key not in previous and not row['data_accepted'],'FROZEN_CHANGED')
    freeze=dependencies.get('freeze')
    with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        status=inspect_unit(db,candidate,row,dependencies['people'],dependencies['catalogue'])
        if not freeze:
            return dict(status,reason='MISSING_FREEZE')
        from .historical_frozen_scope import bound_population,verify_scope,international_scope
        try:
            freeze=bound_population(freeze)
            verified=verify_scope(db,freeze,unit_window(row))
        except (KeyError,ValueError,TypeError) as exc:
            return dict(status,reason='INVALID_FREEZE',missing=[str(exc)])
        row.update(source_ready=status['source_ready'],unknown_minutes=status['minutes_pending'])
        scope=deepcopy(dependencies['scope'])
        # Recompute rather than trusting the caller's pending flag. Preserve all independent gaps.
        observed=international_scope(db,freeze,unit_window(row),dependencies.get('registrations'))
        if observed['pending']:
            scope['pending']=observed['pending']
        # A verified unused substitute represents the club on that day only.
        # Require the same day, fixture, role and explicit zero in the verified
        # union and canonical facts. No contract or international duty follows.
        only=[]
        for player,person in dependencies['people'].items():
            for day,domain,mid,minutes,role in person['unattributed']:
                if domain!='C' or role!='UNUSED_SUBSTITUTE' or minutes!=0:
                    continue
                if str(player) not in verified.get(mid,{}) or person.get('conflicts'):
                    continue
                if any(a<=day<b and (kind=='EXCLUDED' or state in ('CONFLICT','RETURN_UNVERIFIED'))
                       for a,b,kind,state,*_ in person.get('periods',())):
                    continue
                if db.execute('''SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id)
                       JOIN squad_observations s USING(match_id,club_id,player_id)
                       WHERE p.club_id=? AND p.match_id=? AND p.player_id=? AND m.local_date=?
                       AND p.minutes=0 AND p.participation_status='UNUSED_SUBSTITUTE' AND s.role='bench' ''',
                       (row['club_id'],mid,int(player),day)).fetchone():
                    only.append([str(player),mid,day])
        status['matchday_only']=len(only)
        status['pending_attribution']=status['unresolved_dates']-len(only)
        scope['verified_matchday_only']=only
        scope['competition_replay']=status['cup_proofs']
        scope['review_gaps']=[name for name,open_ in [
            ('CLUB_CATALOGUE',not status['catalogue_complete']),
            ('UNRESOLVED_WORKLOAD_MINUTES',status['blocking_minutes']),
            ('UNATTRIBUTED_WORKLOAD',status['pending_attribution'])] if open_]
        scope['observed_scope']=observed
        record=rules.assess(db,row,freeze,scope,dependencies['config'],code,dependencies['approved'],
                            dependencies['database'])
    if record['status']!='READY_TO_COMPILE':
        return dict(status,reason=record['status'],missing=record['missing'],dependency=record['dependency'],
                    national_digest=record['national']['fingerprint'],national_missing=record['national']['missing'],
                    national_conflicts=record['national']['conflicts'])
    path=rules.compile_acceptance_plan(record,candidate,freeze,local_path(work))
    from squad_pipeline.core import ROOT
    config=dict(dependencies['config'])
    config['calendar']=str(local_path(config['calendar']).relative_to(ROOT))
    _,out,_=runtime_report(candidate,trial,key,dependencies['handoff'],config,
        path.parent/'review.json',dict(dependency=record['dependency']),lambda *a,**k:None,1,
        frozen=freeze,registrations=dependencies.get('registrations'))
    require(out==candidate and sha(candidate)==record['source_sha256'],'REASSESS_CHANGED_INPUT')
    write(path.parent/'stable.json',stable_receipt(read(path.parent/'audit-private.json'),
          record['dependency'],freeze['freeze_sha256']))
    if not rules.independent(path,candidate,row):
        return dict(status,reason='INDEPENDENT_REJECTED')
    meta=dict(database=row['accepted_candidate'],receipt=row['acceptance_receipt'],sha256=record['source_sha256'])
    # Independent success is not a delivery receipt. Commit the pair only after local readback.
    row['data_accepted']=False
    require(digest([matrix,previous])==expected,'STALE_PARENT')
    return install_local(trial,previous,key,meta,local_path(meta['database']),freeze,
                         read(local_path(meta['receipt'])),work,dependencies['handoff']['release'],
                         expected=digest([trial,previous]))


def acceptance(root,db,inputs,binding,restored,dest):
    from .historical_validation_replay import snapshots
    inp=root/'inputs'/binding['parent']
    h=read(inp/'historical-handoff.json')
    matrix=read(inp/h['matrix_file']['path'])
    originals=snapshots(root,h)
    folder=dest/'local-only'
    folder.mkdir(exist_ok=True)
    views=resume(db,'views')
    cat=inputs('acquisition')['catalogue']
    audit=h['workstream_checkpoint']['audit']
    freezes={**read(inp/audit['recovered_frozen_inputs'])['units'],
             **read(inp/h['workstream_checkpoint']['foundation_freezes'])['units']}
    from .historical_frozen_scope import bound_population
    for unit, entry in h['workstream_checkpoint'].get('promoted_freezes', {}).items():
        original = bound_population(entry)
        require(freezes.setdefault(unit, original) == original, 'AMBIGUOUS_FREEZE')
    key=restored['positive']
    meta=h['accepted_snapshots'][key]
    database=root/'restore'/meta['database']
    verdict=read(root/'restore'/meta['receipt'])
    archive=root/'restore'/meta['database'].split('/independent/')[0]
    plan=read(archive/'plan.json')
    require(sha(database)==plan['source_sha256']==verdict['sqlite_sha256']==meta['sha256'] and
            sha(archive/'verdict.py')==plan['approval']['scripts']['historical_verdict'] and
            sha(archive/'audit-private.json')==verdict['review_sha256'] and
            read(archive/'stable.json')==verdict['stable'] and
            verdict==originals[key]['original_acceptance'],'ARCHIVE_BINDING')
    # Never grant today's approval to an archived template. Exercise the real
    # verdict gate against the old audit and the exact original candidate.
    from .historical_verdict import verify
    archive_trial=folder/'archived-audit'
    archive_trial.mkdir(exist_ok=True)
    for name in ('audit-private.json','review.json','stable.json','plan.json'):
        (archive_trial/name).write_bytes((archive/name).read_bytes())
    write(archive_trial/'freeze.json',originals[key]['frozen_roster'])
    require(plan['approval']!=rules.policy(),'EXPECTED_ARCHIVED_TEMPLATE')
    try:
        verify(database,archive_trial/'forbidden',archive_trial)
    except ValueError as error:
        gate=str(error)
        require(gate=='UNBOUND_TEMPLATE_OR_UNIT','UNEXPECTED_VERDICT_GATE')
    else:
        raise ValueError('STALE_APPROVAL_ACCEPTED')
    checked={}
    expected=digest([matrix,h['accepted_snapshots']])
    for row in matrix['units']:
        if row['data_accepted']:
            continue
        name=str(row['club_id'])+':'+row['unit']
        deps=dict(code=binding['code'],database=binding['database'],people=views[name],
            freeze=freezes.get(name),catalogue=cat[name],config={},scope=dict(pending=True),
            approved=plan['approval'])
        checked[name]=promote(root/'baseline.sqlite',matrix,h['accepted_snapshots'],name,
                              deps,binding['code'],folder,expected)
    holds=Counter(x[2] for item in checked.values() for x in item['held'])
    require(len(checked)==17 and holds['WRONG_DATES']==28 and holds['EMPTY_OR_CONFLICTING_EDITION']==2,
            'CATALOGUE_DRIFT')
    trial=deepcopy(matrix)
    row,=[r for r in trial['units'] if str(r['club_id'])+':'+r['unit']==key]
    row.update(data_accepted=False)
    before={k:v for k,v in h['accepted_snapshots'].items() if k!=key}
    def rebuild(m,s):
        return install_local(m,s,key,meta,database,originals[key]['frozen_roster'],verdict,
                             folder,h['release'],expected=digest([m,s]))
    new=rebuild(trial,before)
    repeat=rebuild(new['matrix'],new['snapshots'])
    require(new==repeat and new['snapshots']==h['accepted_snapshots'] and
            json.loads(gzip.decompress((folder/new['manifest']['asset']).read_bytes()))==originals[key]
            and digest([matrix,h['accepted_snapshots']])==expected,'POSITIVE_OR_FREEZE_DRIFT')
    save(folder/'candidate.json',new)
    return dict(units=checked,held=dict(holds),positive='ARCHIVED_RECONSTRUCTION_ONLY',
                projection=new['manifest'],idempotent=True,unchanged_snapshots=digest(new['snapshots']),
                current_template_approved=plan['approval']==rules.policy(),verdict_gate=gate,new_units=0)
