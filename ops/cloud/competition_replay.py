"""Replay a verified pair of competition failures on a disposable private branch."""
from collections import Counter
from datetime import date, datetime, timezone, timedelta
import json
import os
import re
import shutil
import sqlite3
import subprocess

from ops.cloud.build_pages import stage_data
from squad_pipeline.cloud.all_match_export import export_all_matches
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.quality import inspect, sha, pack


from ops.cloud.paired_recovery import pair, recover, require


def validate(db, proof, asof, *, daily=False):
    for name in ('player_match_minutes','matches','international_appearances','international_matches',
                 'international_acquisition_queue','match_retry_history','canonical_revalidation_events',
                 'pipeline_checkpoints','live_scan_windows','squad_observations'):
        if daily and name in ('pipeline_checkpoints','live_scan_windows'):
            continue
        require(not db.execute(f'SELECT * FROM original.{name} EXCEPT SELECT * FROM main.{name} LIMIT 1').fetchone(),
                'PRIOR_ROW_CHANGED:'+name)
        if name.startswith('international') or name in ('pipeline_checkpoints','live_scan_windows'):
            require(not db.execute(f'SELECT * FROM main.{name} EXCEPT SELECT * FROM original.{name} LIMIT 1').fetchone(),
                    'UNRELATED_DELTA:'+name)
    keys=tuple(proof['keys'].values())
    if not daily:
        require(not db.execute("""SELECT * FROM original.match_retry_queue WHERE match_key NOT IN (?,?)
                  EXCEPT SELECT * FROM main.match_retry_queue LIMIT 1""",keys).fetchone(),'OTHER_TASK_CHANGED')
    delta=list(db.execute("SELECT * FROM main.player_match_minutes EXCEPT SELECT * FROM original.player_match_minutes"))
    require(delta and {(r['match_id'],r['club_id']) for r in delta}=={(proof['match'],proof['club'])}
            and len({r['player_id'] for r in delta})==len(delta),'FACT_SCOPE_CHANGED')
    require(len(list(db.execute('SELECT * FROM main.matches EXCEPT SELECT * FROM original.matches')))==1,
            'DUPLICATE_MATCH')
    counts=Counter(r['participation_status'] for r in delta)
    require(counts['STARTER']==11 and all(counts[k]==v for k,v in proof['squad'].items())
            and all(r['minutes'] is not None for r in delta),'STATUS_MISMATCH')
    n=0
    for row in delta:
        params=(proof['club'],row['player_id'])
        for window in (7,14,28):
            start=(date.fromisoformat(asof)-timedelta(days=window-1)).isoformat()
            expected=db.execute("""SELECT COALESCE(SUM(minutes),0),count(*)-count(minutes)
                FROM player_match_minutes JOIN matches USING(match_id)
                WHERE club_id=? AND player_id=? AND local_date BETWEEN ? AND ? AND match_state='COMPLETED'""",
                (*params,start,asof)).fetchone()
            actual=db.execute("""SELECT minutes,unknown_rows FROM live_rollups
                WHERE club_id=? AND player_id=? AND as_of=? AND window_days=?""",(*params,asof,window)).fetchone()
            require(actual is not None and tuple(actual)==tuple(expected),'ROLLING_MISMATCH')
            n+=1
    proof.update(rows=len(delta),minutes=sum(r['minutes'] for r in delta),statuses=dict(counts),
                 rolling_checks=n,queues={k:dict(db.execute('SELECT state,count(*) FROM '+k+' GROUP BY state'))
                 for k in ('match_retry_queue','international_acquisition_queue')})


def build(path, root, head, pointer, code, asof):
    site=root/'site'
    manifest=export_all_matches(path,site,head,pointer,asof,acceptance=False)
    check=stage_data(site/'data',root/'pages',pointer,head,code)
    for name in ('index.html','style.css','app.js'):
        shutil.copyfile(require_hosted()/'web'/name,root/'pages'/name)
    data=json.loads((root/'pages/data/browser.json').read_bytes())
    require(len(data['clubs'])==6 and not manifest['acceptance_dataset'],'EXPORT_SCOPE')
    club=Counter()
    national=Counter()
    for pid,rows in data['records'].items():
        for r in rows:
            if r['match_type']=='CLUB':
                club[(int(pid),r['match_id'],int(r['club_id']),r['minutes'],r['participation_status'])]+=1
            else:
                national[(int(pid),r['match_id'],r['minutes'])]+=1
    with sqlite3.connect(path) as db:
        require(club==Counter(db.execute('SELECT player_id,match_id,club_id,minutes,participation_status FROM player_match_minutes')),
                'CLUB_EXPORT_MISMATCH')
        require(national==Counter(db.execute('SELECT player_id,match_id,minutes FROM international_appearances')),
                'TOTAL_EXPORT_MISMATCH')
    return dict(check,club_rows=sum(club.values()),national_rows=sum(national.values()),
                club_minutes=sum((r[3] or 0)*n for r,n in club.items()),
                total_minutes=sum((r[3] or 0)*n for r,n in club.items())+sum((r[2] or 0)*n for r,n in national.items()))


def main():
    root=require_hosted()/'.cloud'
    root.mkdir(exist_ok=True)
    cfg=json.loads(os.environ['REPLAY_CONFIG'])
    repo=os.environ['GITHUB_REPOSITORY']
    ref=os.environ['GITHUB_REF_NAME']
    source=os.environ['GITHUB_SHA']
    code=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    require(repo=='Strange-Noah/Futograma-data' and re.fullmatch(r'codex/current-cup-replay-[0-9]+',ref)
            and code==cfg['code'] and os.environ['FUTBOL_CLOUD_ENABLED']=='false'
            and os.environ['FUTBOL_AUTHORITY_HANDOVER']=='UNCONFIRMED','ISOLATION_REQUIRED')
    token=os.environ['GITHUB_TOKEN']
    primary=GitHubStore(repo,token)
    isolated=GitHubStore(repo,token,ref)
    require(primary.head()[0]==cfg['parent'] and isolated.head()[0]==source,'STALE_INPUT')
    original=root/'original.sqlite'
    parent,pointer=primary.restore(original)
    require(parent==cfg['parent'] and pointer['current']['database']['sha256']==cfg['sqlite'],'PARENT_CHANGED')
    require(isolated.head()[1]==pointer,'CANDIDATE_ALREADY_EXISTS')
    release=primary.api('GET',primary.base+'/releases/tags/'+cfg['tag'])
    [asset]=[a for a in release['assets'] if a['name']=='daily-with-audits.tar.gz']
    require(asset['id']==cfg['asset'] and asset['digest']=='sha256:'+cfg['digest'],'ASSET_CHANGED')
    arc=primary.download(asset['id'],root/'input.tar.gz')
    path=root/'candidate.sqlite'
    shutil.copyfile(original,path)
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    proof=recover(db,arc,cfg)
    db.execute("ATTACH DATABASE ? AS original",(original.as_uri()+'?mode=ro',))
    validate(db,proof,cfg['as_of'])
    db.close()
    require(sha(original)==cfg['sqlite'],'BASE_CHANGED')
    info=inspect(path)
    staged=dict(dataset_ref=ref,current=dict(version='isolated-preflight',database=info,code_commit=code))
    preflight=build(path,root,source,staged,code,cfg['as_of'])
    print('PREFLIGHT',proof['rows'],proof['minutes'],proof['statuses'],preflight,flush=True)
    archive=root/'database.sqlite.gz'
    pack(path,archive)
    require(primary.head()[0]==parent and isolated.head()[0]==source,'STALE_BEFORE_CANDIDATE')
    head,new=isolated.publish(path,archive,source,code)
    restored=root/'readback.sqlite'
    require(isolated.restore(restored)==(head,new) and sha(restored)==info['sha256'],'RESTORE_FAILED')
    final=root/'final'
    final.mkdir()
    site=build(restored,final,head,dict(new,dataset_ref=ref),code,cfg['as_of'])
    require(primary.head()[0]==parent,'PARENT_ADVANCED')
    result=dict(parent=parent,source=source,head=head,version=new['current']['version'],
                run=os.environ['GITHUB_RUN_ID'],proof=proof,site=site,ci=cfg['ci'])
    print('ACCEPTED_CANDIDATE',json.dumps(result,sort_keys=True),flush=True)


if __name__=='__main__':
    main()
