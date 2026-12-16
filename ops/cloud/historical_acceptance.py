"""Bound business inputs for the existing frozen review and independent batch executor."""
import json,sqlite3
from pathlib import Path
from ops.cloud.historical_batch import unit_window,write,run,local_path
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest

RULES=('UNIQUE_FREEZE','DATED_MEMBERSHIP','NATIONAL_CALENDAR_CALLUPS_FACTS','R5_BEFORE_R3_R4',
       'R1_R6','NO_OPEN_CONFLICT','NO_UNKNOWN_MINUTES','STABLE','INDEPENDENT_RECEIPT')


def policy():
    return dict(version='whole-unit-v1',rules=digest(RULES),engine=sha(ROOT/'squad_pipeline/reconstruction/engine.py'),scripts={name:sha(Path(__file__).with_name(name+'.py'))
        for name in ('historical_acceptance','historical_batch','historical_frozen_scope','historical_delivery','historical_verdict')})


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
    national=config.get('national_certificates',{}).get(unit)
    calendar=sha(local_path(config['calendar'])) if config.get('calendar') else None
    binding=dependencies(db,unit_window(row),freeze,calendar,[scope,national],policy(),code)
    missing=[]
    if not row['source_ready'] or row['unknown_minutes']:missing.append('CLUB_SCOPE')
    if scope['pending']:missing.append('DATED_MEMBERSHIP_OR_MINUTES')
    if not calendar or not str(row.get('national_coverage','')).startswith('PASS / VERIFIED') or not national:
        missing.append('VERIFIED_APPLICABLE_NATIONAL_COVERAGE')
    if national:
        for item in ('membership','calendar','callups','appearances','stable'):
            proof=national.get(item)
            if not proof or sha(local_path(proof['path']))!=proof['sha256']:missing.append(item);continue
            record=json.loads(local_path(proof['path']).read_bytes())
            if not all(record.get(k)==v for k,v in dict(unit=unit,sqlite_sha256=current,kind=item,verified=True,
                      freeze_sha256=freeze['freeze_sha256'],code=code).items()):missing.append(item)
    status=('MISSING_TEMPLATE_AUTHORIZATION' if not approved else 'STALE_TEMPLATE' if approved!=policy() else
            'MISSING_BUSINESS_EVIDENCE' if missing else 'READY_TO_COMPILE')
    return dict(unit=unit,dependency=binding,source_sha256=current,approval=approved,code=code,
                national=national,missing=missing,status=status,freeze=freeze['freeze_sha256'])


def compile_acceptance_plan(record,candidate,freeze,work):
    if (record['approval']!=policy() or record['status']!='READY_TO_COMPILE' or record['missing'] or
        record['source_sha256']!=sha(candidate) or not record['national'] or record['freeze']!=freeze['freeze_sha256']
        or digest({k:v for k,v in freeze.items()if k!='freeze_sha256'})!=record['freeze']):
        raise ValueError('INVALID_ACCEPTANCE_INPUT')
    if set(record['national'])!={'membership','calendar','callups','appearances','stable'}:
        raise ValueError('MISSING_INDEPENDENT_EVIDENCE')
    if len(set(entry['sha256'] for entry in record['national'].values()))!=5:
        raise ValueError('DUPLICATE_INDEPENDENT_PROOF')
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
