"""Replay a verified pair of competition failures on a disposable private branch."""
from collections import Counter
from datetime import date, datetime, timezone, timedelta
import json
import os
import re
import shutil
import sqlite3
import subprocess

from ops.cloud import club_reconciliation as cross
from ops.cloud.build_pages import stage_data
from ops.cloud.retained_scope import discover, records
from squad_pipeline import pending_matches as retry
from squad_pipeline.canonical_revalidation import revalidate
from squad_pipeline.cloud.all_match_export import export_all_matches
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.quality import inspect, sha, pack
from squad_pipeline.international_fotmob import instant, parse_public_club_match
from squad_pipeline.live_ingest import task
from squad_pipeline.live_parse import COMP, canon, catalogs, sky_detail


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pair(db, archive, cfg):
    tag, digest = cfg['tag'], cfg['digest']
    require(sha(archive)==digest, 'ARCHIVE_CHANGED')
    rows = list(db.execute("""SELECT * FROM match_retry_queue WHERE state='QUARANTINED'
        AND failure_classification='UNSUPPORTED_OR_UNKNOWN_COMPETITION'"""))
    selected = {r['provider']:r for r in rows if cfg['ids'].get(r['provider'])==r['provider_match_id']}
    require(len(selected)==2, 'PAIR_NOT_AVAILABLE')
    sky, other = selected['Sky'], selected['FotMob']
    c, x = [json.loads(r['candidate_json']) for r in (sky,other)]
    club, day = c['club_id'], c['date']
    require(x['archive_tag']==tag and x.get('archive_digest',digest)==digest
            and x['task_kind']=='CLUB_CROSSCHECK' and x['date']==day and x['club_id']==club
            and all(retry.key(k)==r['match_key'] and k['url']==r['url']
                    for k,r in [(c,sky),(x,other)]), 'UNBOUND_PAIR')
    end = cfg['as_of']
    scope,sheets = discover(archive,db,day,end)
    claims = scope[x['provider_match_id']]
    require(len({a['player_provider_id'] for a in claims})>=2,'INSUFFICIENT_HISTORY')
    claim = claims[0]
    require(all(all(a[k]==claim[k] for k in ('home','away','competition_key','kickoff','url'))
                for a in claims) and claim['url']==x['url'], 'DISPUTED_HISTORY')
    labels, cache, directory = {}, {}, []
    for r,body in records(archive):
        url = r['url']
        if r.get('purpose','').startswith('catalog_') and url.startswith('https://www.skysports.com/'):
            tid = int(r['purpose'].split('_')[1])
            entries = catalogs(body,'Sky',tid,end)
            labels[str(tid)] = sorted(set(e['catalog_competition'] for e in entries))
            if tid==club and r['sha256']==c['catalog_source']['sha256'] and url==c['catalog_source']['url']:
                directory.extend(e for e in entries if e['catalog_provider_id']==sky['provider_match_id'])
        if url==x['url'] or r.get('purpose') in ('identity_profile','official_identity'):
            cache[url] = (r,body.encode())
    [entry] = directory
    require(entry['catalog_completed'] and all(c[k]==entry[k] for k in
            ('url','catalog_competition','catalog_home','catalog_away','catalog_team_labels','date')),
            'DIRECTORY_MISMATCH')
    rec,raw = sheets[json.loads(sky['evidence_json'])['source']['sha256']]
    require(rec['url']==c['url'] and c['url'].rsplit('/',1)[1]==sky['provider_match_id'],'DETAIL_MISMATCH')
    context=retry.sky_context(raw,c)
    print('SCOPE',len(labels),sorted(set(sum(labels.values(),[]))-set(COMP)),len(rows),flush=True)
    f,ss=sky_detail(raw,dict(rec,catalog_candidate=c))
    [own]=[s for s in ss if s['club_id']==club]
    require(context['fixture_identity_agrees'] and f['match_date']==day and
            all(canon(claim[k]['name'])==f[k+'_team'] for k in ('home','away')), 'ORDERED_TEAM_MISMATCH')
    require(x['url'] in cache,'SECONDARY_CAPTURE_MISSING')
    src,b=cache[x['url']]
    m=parse_public_club_match(b.decode('utf-8','replace'),src,claim,claims)
    secondary=cross.bind(f,own,claim,m)
    require(len(secondary)==len(own['players']),'SQUAD_SIZE_MISMATCH')
    counts=Counter(p['status'] for p in own['players'])
    for p in own['players']:
        [s]=[a for a in secondary if (str(a['shirt']),a['role'])==(str(p['shirt']),p['role'])]
        require(s['participation_status'] in (p['status'],'BENCH_PARTICIPATION_UNKNOWN'),
                'PARTICIPATION_MISMATCH')
        if s['minutes'] is not None:
            require(abs(s['minutes']-p['derived_minutes'])<5,'MINUTE_CONFLICT')
    prior=db.execute("""SELECT COUNT(*) FROM player_match_minutes JOIN matches USING(match_id)
             WHERE club_id=? AND local_date=?""",(club,day)).fetchone()[0]
    require(prior==0,'EXISTING_SIDE_REVIEW_REQUIRED')
    proof=dict(keys={k:v['match_key'] for k,v in selected.items()}, tag=tag,digest=digest,
               club=club,date=day,label=c['catalog_competition'],competition=str(f['competition_id']),
               detail=context['detail_label'],directory=c['catalog_source']['sha256'],
               primary=rec['sha256'],secondary=src['sha256'],claims=len(claims),labels=labels,
               home=f['home_team'],away=f['away_team'],score=f['score'],kickoff=f['kickoff'],
               squad=dict(counts),events=[e['clock'] for e in own['events'] if e['type']=='sub-on'])
    print('VERIFIED',proof['competition'],f['score'],dict(counts),flush=True)
    return proof,c,x,cache


def recover(db, archive, cfg):
    proof,c,x,cache=pair(db,archive,cfg)
    keys=set(proof['keys'].values())
    pairs=dict.fromkeys(keys,proof)
    now=datetime.now(timezone.utc)
    with db:
        changed=revalidate(db,now,verified_pairs=pairs)
    require(len(changed)==2 and all(e['action']=='PENDING_RETRY' for e in changed),'REVIEW_REQUIRED')
    with sqlite3.connect(db.execute('PRAGMA database_list').fetchone()[2]) as read:
        require(all(read.execute("SELECT state FROM match_retry_queue WHERE match_key=?",(k,)).fetchone()[0]=='PENDING'
                    for k in keys),'REVALIDATION_NOT_DURABLE')
    due={t['retry_queue_key']:t for t in retry.due_candidates(db,now) if not t.get('alternative_source_for')}
    require(set(due)==keys and all(t['durable_pending_retry'] and not t['window_start_utc']
                                  for t in due.values()),'UNEXPECTED_RETRY_SCOPE')
    opts=dict(start=c['date'],end=cfg['as_of'],bounds=(instant(c['date']+'T00:00:00Z'),now),
              asset=cfg['tag'],only={(c['club_id'],x['provider_match_id']):due[retry.key(x)]})
    # Use the normal cross-source registration and fact writer. No provider network.
    [out]=cross.apply(db,archive,opts,None,retained_cache=cache)
    require(out['status']=='NEW_MATCH' and out['repeat']=='UNCHANGED' and not out['updated_rows'],
            'REPLAY_NOT_ACCEPTED')
    task(db,c,out,os.environ['GITHUB_RUN_ID'])
    with db:
        require(not revalidate(db,now,verified_pairs=pairs),'NON_IDEMPOTENT_REOPEN')
    for key in keys:
        row=db.execute("SELECT state,canonical_match_id,next_retry_at FROM match_retry_queue WHERE match_key=?",(key,)).fetchone()
        require(tuple(row)==('RESOLVED',out['match_id'],None),'QUEUE_CLOSURE_MISMATCH')
    require(not cross.apply(db,archive,opts,None,retained_cache=cache),'DUPLICATE_SIDE')
    proof.update(match=out['match_id'],bindings=out['bindings'],repeat=out['repeat'])
    return proof


def validate(db, proof, asof):
    for name in ('player_match_minutes','matches','international_appearances','international_matches',
                 'international_acquisition_queue','match_retry_history','canonical_revalidation_events',
                 'pipeline_checkpoints','live_scan_windows','squad_observations'):
        require(not db.execute(f'SELECT * FROM original.{name} EXCEPT SELECT * FROM main.{name} LIMIT 1').fetchone(),
                'PRIOR_ROW_CHANGED:'+name)
        if name.startswith('international') or name in ('pipeline_checkpoints','live_scan_windows'):
            require(not db.execute(f'SELECT * FROM main.{name} EXCEPT SELECT * FROM original.{name} LIMIT 1').fetchone(),
                    'UNRELATED_DELTA:'+name)
    keys=tuple(proof['keys'].values())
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
