"""Bound business inputs for the existing frozen review and independent batch executor."""
import json,sqlite3
from pathlib import Path
from ops.cloud.historical_batch import unit_window,write,run,local_path
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest

RULES=('UNIQUE_FREEZE','DATED_MEMBERSHIP','NATIONAL_CALENDAR_CALLUPS_FACTS','R5_BEFORE_R3_R4',
       'R1_R6','NO_OPEN_CONFLICT','NO_MATERIAL_UNKNOWN_MINUTES','national-graded-v4','STABLE','INDEPENDENT_RECEIPT')


def policy():
    modules=('historical_workload/facts.py','historical_workload/identity.py','historical_workload/view.py',
             'historical_workload/adjudicate.py','historical_workload/engine.py','historical_grid.py')
    bindings={path:sha(Path(__file__).parent/path) for path in modules}
    return dict(version='whole-unit-v4',scope_modules=bindings,adapter=sha(ROOT/'squad_pipeline/reconstruction/retained_adapter.py'),rules=digest(RULES),engine=sha(ROOT/'squad_pipeline/reconstruction/engine.py'),scripts={name:sha(Path(__file__).with_name(name+'.py'))
        for name in ('historical_promotion','historical_international_results','historical_secondary','historical_interrupted','historical_event_review','historical_club_bulletin','historical_national_window','historical_national_checks','historical_scope_replay','historical_sheet_scope','historical_integrity','historical_panel_review','historical_joint_review','historical_calendar_review','historical_acceptance','historical_batch','historical_frozen_scope','historical_delivery','historical_verdict','historical_coverage','historical_scope_policy','historical_catalogue','foundation_acceptance','historical_national','historical_national_sheet','historical_dfb','historical_uefa_sheet','historical_reviewed_sources','historical_static','historical_controller','historical_layers','historical_membership','historical_match_report','historical_allocation','historical_routes','historical_squad_material','historical_official')})


def dependencies(db,window,freeze,calendar,evidence,rules,code):
    cid,start,end=(window[k]for k in ('club_id','start','end_exclusive'))
    ids=sorted(set(map(int,freeze['player_ids'])))
    marks=','.join('?'for i in ids)
    def rows(query,args):
        return digest(sorted(digest(list(x)) for x in db.execute(query,args)))
    clubs=' FROM matches WHERE ? IN (home_id,away_id) AND local_date>=? AND local_date<?'
    unit=(cid,start,end)
    data=dict(freeze=freeze,calendar=calendar,evidence=evidence,rules=rules,code=code,
              matches=rows('SELECT *'+clubs,unit))
    for name in ('player_match_minutes','squad_observations','canonical_fixture_sources'):
        data[name]=rows(f'SELECT * FROM {name} WHERE match_id IN (SELECT match_id'+clubs+')',unit)
    for name in ('verified_identity_links','club_management_events','players','national_affiliation_events'):
        data[name]=rows(f'SELECT * FROM {name} WHERE player_id IN ({marks})',ids)
    data['national']=rows(f"""SELECT m.*,a.* FROM international_matches m LEFT JOIN international_appearances a USING(match_id)
          WHERE madrid_date>=? AND madrid_date<? AND (a.player_id IN ({marks}) OR
          home_team_key IN (SELECT team_key FROM national_affiliation_events WHERE player_id IN ({marks})) OR
          away_team_key IN (SELECT team_key FROM national_affiliation_events WHERE player_id IN ({marks})))""",[start,end]+ids*3)
    # Include additions to the full scoped sets, not just old witness row IDs.
    tables={r[0]for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for name in ('player_eligibility','validation_roster_membership','international_fact_evidence','live_conflicts','canonical_field_values'):
        if name not in tables:continue
        columns={r[1]for r in db.execute('PRAGMA table_info('+name+')')}
        if 'player_id' in columns:
            data[name]=rows(f'SELECT * FROM {name} WHERE player_id IN ({marks})',ids)
        elif 'match_id' in columns:
            data[name]=rows(f'SELECT * FROM {name} WHERE match_id IN (SELECT match_id'+clubs+')',unit)
    return digest(data)


def assess(db,row,freeze,scope,config,code,approved,current):
    unit=str(row['club_id'])+':'+row['unit']
    from ops.cloud.historical_coverage import proof_rows,summary
    refs=dict(config.get('team_directories',{}))
    from ops.cloud.historical_coverage import directory
    alternatives={}
    for team,choices in config.get('annual_refs',{}).items():
        for alternate in choices:
            if any(alternate[k]!=freeze['unit'][k] for k in ('start','end_exclusive')):continue
            try:directory(db,team,freeze['unit'],alternate)
            except (ValueError,TypeError,KeyError,OSError) as exc:
                alternatives.setdefault(team,[]).append([alternate,str(exc)[:180]])
                continue
            refs[team]=alternate
            break
    registration=config.get('dated_registrations',{}).get(unit)
    path=config.get('profile_directory')
    investigation=dict(unit=unit,scope_reviews=config.get('scope_reviews',{}).get(unit,[]),
                       surveys=config.get('survey_refs',{}).get(unit,{}),alternatives=alternatives,calendar=config.get('calendar'),players=path,sha256=sha(local_path(path)) if path else None,
                       holds=[x for x in config.get('national_holds',[]) if unit in x['unit_keys']])
    if config.get('window_evidence'):
        investigation['window_evidence']=config['window_evidence']
    if config.get('independent_panels'):
        investigation['independent_panels']=config['independent_panels']
    if config.get('retained_sheets'):
        investigation['retained_sheets']=str(local_path(config['retained_sheets']))
    raw=proof_rows(db,freeze,refs,registration,investigation)
    national=dict(summary(raw),team_keys=raw["teams"])
    if config.get('scope_work'):
        folder=local_path(config['scope_work'])
        write(folder/('scope-'+national['fingerprint']+'.json'),raw)
    if not raw['missing'] and not raw['conflicts']:
        national.update(investigation=investigation,sets=raw['sets'],directories={k:refs[k]for k in raw['teams'] if k in refs},registration=registration)
    calendar=sha(local_path(config['calendar'])) if config.get('calendar') else None
    binding=dependencies(db,unit_window(row),freeze,calendar,[scope,national],policy(),code)
    missing=[]
    if not row['source_ready'] or row['unknown_minutes']:missing.append('CLUB_SCOPE')
    if scope['pending']:missing.append('DATED_MEMBERSHIP_OR_MINUTES')
    missing.extend(scope.get('review_gaps',()))
    if not calendar:missing.append('FIFA_CALENDAR')
    missing.extend(sorted(national['missing']))
    if national['conflicts']:missing.append('NATIONAL_CONFLICT')
    status=('MISSING_TEMPLATE_AUTHORIZATION' if not approved else 'STALE_TEMPLATE' if approved!=policy() else
            'MISSING_BUSINESS_EVIDENCE' if missing else 'READY_TO_COMPILE')
    return dict(unit=unit,dependency=binding,source_sha256=current,approval=approved,code=code,
                national=national,missing=missing,status=status,freeze=freeze['freeze_sha256'])


def compile_acceptance_plan(record,candidate,freeze,work):
    if (record['approval']!=policy() or record['status']!='READY_TO_COMPILE' or record['missing'] or
        record['source_sha256']!=sha(candidate) or not record['national'] or record['freeze']!=freeze['freeze_sha256']
        or digest({k:v for k,v in freeze.items()if k!='freeze_sha256'})!=record['freeze']):
        raise ValueError('INVALID_ACCEPTANCE_INPUT')
    from ops.cloud.historical_coverage import KINDS
    national=record['national']
    from ops.cloud.historical_national import VERSION
    coverage=national.get('coverage',{})
    if (coverage.get('version')!=VERSION or not national.get('investigation') or
        any(not isinstance(national.get('sets',{}).get(k),list) for k in KINDS)
        or (not coverage.get('empty_proof') and not all(national['sets'][k] for k in KINDS))
        or national.get('missing') or national.get('conflicts')):
        raise ValueError('MISSING_INDEPENDENT_EVIDENCE')
    folder=work/record['dependency']
    folder.mkdir(exist_ok=True)
    script=folder/'verdict.py'
    script.write_bytes(Path(__file__).with_name('historical_verdict.py').read_bytes())
    write(folder/'freeze.json',freeze)
    plan=dict(record,source=str(candidate),freeze=str(folder/'freeze.json'),
              steps=[dict(script=str(script),expect=dict(data_accepted=True,sqlite_sha256=record['source_sha256']))])
    write(folder/'plan.json',plan)
    return folder/'plan.json'


def independent(path,candidate,row):
    plan=json.loads(path.read_bytes())
    expected=dict(script=str(path.parent/'verdict.py'),expect=dict(data_accepted=True,sqlite_sha256=sha(candidate)))
    if (plan['steps']!=[expected] or plan['approval']!=policy() or plan['source']!=str(candidate)
        or sha(local_path(expected['script']))!=policy()['scripts']['historical_verdict']):
        raise ValueError('UNTRUSTED_EXECUTOR')
    result=run(path,path.parent/'independent')
    if result['acceptance']!='SEE_EXISTING_UNIT_ACCEPTANCE' or result['stages_completed']!=1:return False
    details=json.loads(local_path(result['detailed_receipt']).read_bytes())
    receipt=local_path(details['steps'][0]['details'])
    verdict=json.loads(receipt.read_bytes())
    if verdict.get('data_accepted') is not True or verdict['sqlite_sha256']!=sha(candidate) or sha(local_path(details['candidate']))!=sha(candidate):
        raise ValueError('VERDICT_BINDING')
    row.update(data_accepted=True,acceptance_receipt=str(receipt),accepted_candidate=details['candidate'])
    return True


def sync_audit(row,verdict,audit,action):
    """Only correct presentation after a bound independent verdict. Never grant acceptance."""
    key=str(row['club_id'])+':'+row['unit']
    if (row.get('data_accepted') is not True or verdict.get('data_accepted') is not True
            or verdict.get('unit')!=key or not verdict.get('stable') or not verdict.get('review_sha256')
            or audit.get('stages')!=['R1','R2','R5','R3_R4','R6']
            or not verdict.get('metrics') or verdict['metrics']!=audit.get('metrics')):
        raise ValueError('ACCEPTED_AUDIT_BINDING')
    if 'audit_execution' in row:
        row.setdefault('previous_audit_execution',row['audit_execution'])
    row.update(R1_R6='PASS / VERIFIED: scoped disposition in acceptance receipt',
               acceptance_assessment='DATA-ACCEPTED',
               audit_execution=dict(status='EXECUTED',metrics=verdict['metrics'],action=action,
                                    resolution_states=audit['resolution_states'],stages=audit['stages'],
                                    review_sha256=verdict['review_sha256'],stable=verdict['stable']))
    for field in ('next_action','next_action_priority'):
        row.pop(field,None)


def refresh_accepted_audit(rows,handoff):
    """Repair stale pending labels using the promoted snapshot and its matching completed audit."""
    latest=handoff.get('latest_delivery',{})
    for entry in latest.get('audit_followup',{}).get('reviews',[]):
        key=entry['unit']
        row=rows[key]
        snap=handoff['accepted_snapshots'].get(key)
        if (not snap or not row.get('data_accepted') or entry.get('mode')=='DIAGNOSTIC_ONLY'
                or entry.get('source')!=snap['sha256'] or not entry.get('audit')
                or 'WHOLE-UNIT ACCEPTANCE PENDING' not in row.get('R1_R6','')):
            continue
        verdict=json.loads(local_path(snap['receipt']).read_bytes())
        if verdict.get('sqlite_sha256')!=snap['sha256']:raise ValueError('ACCEPTED_SNAPSHOT_MISMATCH')
        sync_audit(row,verdict,entry['audit'],latest['run'])
