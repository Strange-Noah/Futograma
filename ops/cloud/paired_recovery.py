"""Scoped retained-evidence replay shared by daily ingestion and isolated review."""
from collections import Counter
from datetime import datetime, timezone, timedelta
import json
import os
import re
from hashlib import sha256
from time import monotonic
from urllib.error import URLError
from http.client import IncompleteRead
from pathlib import Path


from ops.cloud import club_reconciliation as cross
from ops.cloud.retained_scope import discover, records
from squad_pipeline import pending_matches as retry
from squad_pipeline.canonical_revalidation import revalidate, replayable
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_fotmob import parse_public_club_match
from squad_pipeline.live_ingest import task
from squad_pipeline.live_parse import COMP, canon, catalogs, sky_detail


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pair(db, archive, cfg, *, prepared=None):
    tag, digest = cfg['tag'], cfg['digest']
    require(sha(archive)==digest, 'ARCHIVE_CHANGED')
    rows = list(db.execute("SELECT * FROM match_retry_queue WHERE state='QUARANTINED'"))
    selected = [r for r in rows if cfg['ids'].get(r['provider'])==r['provider_match_id']
                and ('club' not in cfg or r['club_id']==cfg['club']) and replayable(r)]
    require(len(selected)==2 and {r['provider'] for r in selected}=={'Sky','FotMob'}, 'PAIR_NOT_AVAILABLE')
    selected = {r['provider']:r for r in selected}
    sky, other = selected['Sky'], selected['FotMob']
    c, x = [json.loads(r['candidate_json']) for r in (sky,other)]
    club, day = c['club_id'], c['date']
    require(x['archive_tag']==tag and x.get('archive_digest',digest)==digest
            and x['task_kind']=='CLUB_CROSSCHECK' and x['date']==day and x['club_id']==club
            and all(retry.key(k)==r['match_key'] and k['url']==r['url']
                    for k,r in [(c,sky),(x,other)]), 'UNBOUND_PAIR')
    end = cfg['as_of']
    require(all(r['club_id']==club and r['match_date']==day for r in selected.values()), 'QUEUE_SCOPE_MISMATCH')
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
    # sky_detail already requires exact team names or certified directory short labels
    # tied to both native team IDs. sky_context compares raw names for diagnostics only.
    require(context['confirmed_full_time'] and context['fixture_identity_agrees'] and f['match_date']==day and
            all(canon(claim[k]['name'])==f[k+'_team'] for k in ('home','away')), 'ORDERED_TEAM_MISMATCH')
    require(x['url'] in cache,'SECONDARY_CAPTURE_MISSING')
    src,b=cache[x['url']]
    require(src['status']=='SUCCESS' and sha256(b).hexdigest()==src['sha256'],'SECONDARY_CAPTURE_MISMATCH')
    src=dict(src,provider='FotMob',provider_match_id=x['provider_match_id'],acquired_at=src['response_timestamp'])
    m=parse_public_club_match(b.decode('utf-8','replace'),src,claim,claims)
    secondary=cross.bind(f,own,claim,m)
    require(not x.get('catalog_competition') or COMP.get(x['catalog_competition'])==f['competition_id'],
            'SECONDARY_LABEL_MISMATCH')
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
    registered = sky['canonical_match_id']
    if prior:
        require(registered and not db.execute("""SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id)
            WHERE p.club_id=? AND m.local_date=? AND p.match_id!=?""",(club,day,registered)).fetchone(),
            'EXISTING_SIDE_REVIEW_REQUIRED')
    if registered:
        require(db.execute("""SELECT 1 FROM canonical_fixture_sources WHERE provider='Sky'
            AND provider_match_id=? AND match_id=?""",(sky['provider_match_id'],registered)).fetchone(),
            'SOURCE_BINDING_CONFLICT')
    proof=dict(keys={k:v['match_key'] for k,v in selected.items()}, tag=tag,digest=digest,
               club=club,date=day,label=c['catalog_competition'],competition=str(f['competition_id']),
               raw_label_difference=context['identity_conflict'],detail=context['detail_label'],directory=c['catalog_source']['sha256'],
               primary=rec['sha256'],secondary=src['sha256'],claims=len(claims),labels=labels,
               home=f['home_team'],away=f['away_team'],score=f['score'],kickoff=f['kickoff'],
               squad=dict(counts),events=[e['clock'] for e in own['events'] if e['type']=='sub-on'])
    print('VERIFIED',proof['competition'],f['score'],dict(counts),flush=True)
    if prepared is not None:
        prepared.update(fixture=f, sheet=own, secondary=secondary, source=src, sheets=sheets)
    return proof,c,x,cache


def recover(db, archive, cfg, *, at=None, client=None):
    """No intermediate PENDING or partial aliases survive an interrupted pair."""
    now = at or datetime.now(timezone.utc)
    data = {}
    proof,c,x,cache = pair(db,archive,cfg,prepared=data)
    keys = set(proof['keys'].values())
    if 'inputs' in cfg:
        proof['inputs'] = cfg['inputs']
    require(not db.in_transaction, 'REPLAY_REQUIRES_CLEAN_BOUNDARY')
    with db:
        db.execute('BEGIN IMMEDIATE')
        changed = revalidate(db,now,verified_pairs=dict.fromkeys(keys,proof))
        require(len(changed)==2 and all(e['action']=='PENDING_RETRY' for e in changed),'REVIEW_REQUIRED')
        tasks = list(db.execute("""SELECT * FROM match_retry_queue
            WHERE club_id=? AND match_date=? AND state!='RESOLVED'""",(proof['club'],proof['date'])))
        require({r['match_key'] for r in tasks if r['state']=='PENDING' and
                 retry.dt(r['next_retry_at'])<=now} >= keys,'PAIR_NOT_DUE')
        sheet,fixture = data['sheet'],data['fixture']
        sheet['source']['retained_archive'] = cfg['tag']
        bridge = 'VERIFY_PROVIDER_BRIDGE_BEFORE_CREATE' in (next(r for r in tasks if r['match_key']==proof['keys']['FotMob'])['last_error'] or '')
        if bridge:
            from ops.cloud.club_identity_review import prepare
            settings = json.loads((cross.ROOT/'ops/cloud/runtime.json').read_text())['club_recovery']
            directory = settings.get('identity_directories',{}).get(str(proof['club']))
            proof['identity_checks'] = prepare(db,client,directory,sheet,data['secondary'],cfg['as_of'])
        links = cross.corroboration(db,tasks,data['sheets'],data['secondary'],fixture,proof['club'])
        for player in sheet['players']:
            pid = cross.lookup(db,proof['club'],player)
            if pid is not None:
                [other] = [p for p in data['secondary'] if
                           (str(p['shirt']),p['role'])==(str(player['shirt']),player['role'])]
                hit = db.execute("""SELECT player_id FROM verified_identity_links
                    WHERE provider='FotMob' AND provider_player_id=?""",(other['provider_player_id'],)).fetchone()
                require(not hit or hit[0]==pid, 'INDEPENDENT_PLAYER_ID_CONFLICT')
        from squad_pipeline.club_side import check
        registered = next(r for r in tasks if r['match_key']==proof['keys']['Sky'])['canonical_match_id']
        if registered:
            observed = [(cross.lookup(db,proof['club'],p),p['status'],p['derived_minutes']) for p in sheet['players']]
            state = check(db,registered,proof['club'],observed)
            require(state not in ('COMPLETE','CONFLICT'), 'EXISTING_SIDE_'+state)
            if bridge:
                require(state in ('PARTIAL','MISSING_SIDE'), 'INSUFFICIENT_SIDE_EVIDENCE')
            proof['side_before'] = state
        run = os.environ['GITHUB_RUN_ID']
        out = cross.reconcile(db,fixture,sheet,data['secondary'],data['source'],run,cfg['as_of'],
                              links,{},cross.official_fetcher(None,{},cache))
        require(out['repeat']=='UNCHANGED' and not out['updated_rows'], 'REPLAY_NOT_ACCEPTED')
        if registered:
            require(registered==out['match_id'],'CANONICAL_FIXTURE_CONFLICT')
            if bridge:
                require(check(db,registered,proof['club'],observed)=='COMPLETE','INCOMPLETE_SIDE')
        cross.track(db,x,dict(out),now,commit=False)
        task(db,c,dict(out),run,commit=False,at=now)
        for key in keys:
            row = db.execute("""SELECT state,canonical_match_id,next_retry_at FROM match_retry_queue
                WHERE match_key=?""",(key,)).fetchone()
            require(tuple(row)==('RESOLVED',out['match_id'],None),'QUEUE_CLOSURE_MISMATCH')
        proof.update(match=out['match_id'],bindings=out['bindings'],repeat=out['repeat'])
    return proof


def groups(db):
    """Club and date are only a search index. A collision is never a match decision."""
    index = {}
    for row in db.execute("""SELECT * FROM match_retry_queue WHERE state='QUARANTINED'
            AND provider IN ('Sky','FotMob') ORDER BY first_observed_at,match_key"""):
        if replayable(row):
            index.setdefault((row['club_id'],row['match_date']),[]).append(row)
    for (club,day), rows in index.items():
        if len(rows)!=2 or {r['provider'] for r in rows}!={'Sky','FotMob'}:
            continue
        candidates = {r['provider']:json.loads(r['candidate_json']) for r in rows}
        x = candidates['FotMob']
        tag = x.get('archive_tag') or ''
        if (x.get('task_kind')=='CLUB_CROSSCHECK' and re.fullmatch(r'daily-evidence-\d+',tag)
                and candidates['Sky'].get('catalog_competition') in COMP):
            yield rows,candidates


def reserve(db, at):
    limit = timedelta(hours=retry.policy()['escalate_after_hours'])
    reserved = set()
    for rows,_ in list(groups(db)):
        expired = [r for r in rows if at-retry.dt(r['match_completion_at'] or r['first_observed_at'])>=limit]
        for r in expired:
            db.execute("""UPDATE match_retry_queue SET state='HUMAN_REVIEW',next_retry_at=NULL,
                    escalation_status='MAX_RETRY_AGE_REACHED' WHERE match_key=? AND state='QUARANTINED'""",
                       (r['match_key'],))
        reserved.update(r['match_key'] for r in rows)
    return reserved


def fingerprint(db, rows, candidates, asset):
    from squad_pipeline import (canonical_revalidation, live_parse, international_fotmob,
                                identity_registry, live_ingest, identity_pipeline)
    from ops.cloud import retained_scope, club_identity_review
    from squad_pipeline import club_side
    files = [__file__] + [m.__file__ for m in (cross, canonical_revalidation, live_parse,
             international_fotmob, identity_registry, identity_pipeline, live_ingest, retained_scope, club_identity_review, club_side)]
    club,day = rows[0]['club_id'],rows[0]['match_date']
    label = candidates['Sky']['catalog_competition']
    def select(query, args=()):
        return [tuple(r) for r in db.execute(query,args)]
    evidence = select("""SELECT match_key,candidate_json,evidence_json,last_error FROM match_retry_queue
                WHERE club_id=? AND match_date=? ORDER BY match_key""",(club,day))
    members = """SELECT player_id FROM player_affiliations WHERE club_id=?"""
    identity = [select('SELECT * FROM '+table+' WHERE player_id IN ('+members+') ORDER BY rowid',(club,))
                for table in ('verified_identity_links','verified_name_aliases')]
    settings = json.loads((cross.ROOT/'ops/cloud/runtime.json').read_text())['club_recovery']
    if 'VERIFY_PROVIDER_BRIDGE_BEFORE_CREATE' in str(evidence):
        identity.extend([select("SELECT provider,provider_player_id,player_id FROM verified_identity_links ORDER BY 1,2"),
                         select("SELECT player_id,source_name FROM verified_name_aliases ORDER BY 1,2"),
                         select("SELECT player_id,display_name FROM players ORDER BY 1"),
                         select("SELECT * FROM canonical_provider_entities WHERE kind='TEAM' ORDER BY rowid"),
                         select("""SELECT p.match_id,p.player_id,p.participation_status,p.minutes FROM player_match_minutes p
                                JOIN matches m USING(match_id) WHERE p.club_id=? AND m.local_date=? ORDER BY 1,2""",(club,day)),
                         settings.get('identity_directories',{}).get(str(club))])
    values = [label,COMP[label],[(Path(f).name,sha(Path(f))) for f in files],evidence,identity,
              asset['id'],asset['digest'],asset['size']]
    return sha256(json.dumps(values,default=str,sort_keys=True).encode()).hexdigest()


def metadata(store, tag):
    require(re.fullmatch(r'daily-evidence-\d+',tag),'INVALID_ARCHIVE_TAG')
    data = store.api('GET',store.base+'/releases/tags/'+tag)
    assets = [a for a in data['assets'] if a['name']=='daily-with-audits.tar.gz']
    if not assets:
        raise cross.ArchiveUnavailable('MISSING_ASSET')
    require(len(assets)==1 and data['tag_name']==tag and not data['draft'],'ARCHIVE_SCOPE_MISMATCH')
    asset = assets[0]
    require(re.fullmatch('sha256:[0-9a-f]{64}',asset.get('digest') or '') and
            0<asset['size']<1900000000,'INVALID_ASSET_DIGEST_OR_SIZE')
    return asset


def retrieve(store, asset, work):
    digest = asset['digest'].split(':')[1]
    path = work/('retained-'+digest+'.tar.gz')
    if not path.exists():
        store.download(asset['id'],path)
    require(path.stat().st_size==asset['size'] and sha(path)==digest,'ARCHIVE_CHANGED')
    return path


def checkpoint(db, row, inputs, action, reason):
    event = sha256(('paired:'+inputs).encode()).hexdigest()
    with db:
        db.execute("""INSERT OR IGNORE INTO canonical_revalidation_events VALUES(?,?,?,?,?,?,?)""",
                   (event,'match_retry_queue',row['match_key'],row['failure_classification'],
                    row['failure_classification'],action,json.dumps(dict(inputs=inputs,reason=reason))))


def after_daily(db, client, report, at, work, *, allow_archive):
    """At most one retained archive. Identity requests share the existing daily cap."""
    started = monotonic()
    stats = dict(requests=0,attempts=0,skipped=0,outcomes=[])
    report['paired'] = stats
    pending = list(groups(db))
    # A past terminal outcome must not starve an untouched group.
    def priority(item):
        row = item[0][0]
        return db.execute("""SELECT coalesce(max(rowid),0) FROM canonical_revalidation_events
            WHERE task_key=? AND action LIKE 'PAIR_%'""",(row['match_key'],)).fetchone()[0]
    pending.sort(key=priority)
    for rows,candidates in pending:
        first = rows[0]
        if (not allow_archive or client.budget-client.calls<3 or stats['requests']>=4
                or stats['attempts']):
            stats['outcomes'].append('DEFERRED')
            continue
        x = candidates['FotMob']
        tag = x['archive_tag']
        inputs = None
        try:
            store = cross.release.store('main')
            stats['requests']+=1
            client.calls+=1
            asset = metadata(store,tag)
            inputs = fingerprint(db,rows,candidates,asset)
            event = sha256(('paired:'+inputs).encode()).hexdigest()
            prior = db.execute('SELECT action FROM canonical_revalidation_events WHERE event_id=?',(event,)).fetchone()
            if prior:
                stats['skipped']+=1
                stats['outcomes'].append(prior[0])
                continue
            digest = asset['digest'].split(':')[1]
            require(x.get('archive_digest',digest)==digest,'REPLAY_ARCHIVE_MISMATCH')
            stats['attempts']+=1
            # Account for the API GET and signed asset redirect against the remaining subcap.
            stats['requests']+=2
            client.calls+=2
            path = retrieve(store,asset,work)
            cfg = dict(tag=tag,digest=digest,as_of=at.date().isoformat(),inputs=inputs,
                       club=first['club_id'],ids={r['provider']:r['provider_match_id'] for r in rows})
            if 'VERIFY_PROVIDER_BRIDGE_BEFORE_CREATE' in str([r['last_error'] for r in rows]):
                before = client.calls
                old_hosts = client.hosts
                try:
                    from ops.cloud.club_identity_review import directory_host
                    directories=json.loads((cross.ROOT/'ops/cloud/runtime.json').read_text())['club_recovery']['identity_directories']
                    client.hosts = old_hosts | {directory_host(directories.get(str(first['club_id'])))}
                    proof = recover(db,path,cfg,at=at,client=client)
                finally:
                    client.hosts = old_hosts
                    stats['requests'] += client.calls-before
            else:
                proof = recover(db,path,cfg,at=at)
            stats['outcomes'].append('RESOLVED')
            stats['accepted'] = proof
        except (cross.ArchiveUnavailable,OSError,URLError,IncompleteRead,RuntimeError) as exc:
            if isinstance(exc,RuntimeError) and str(exc)!='NETWORK_BUDGET_EXHAUSTED' and not str(exc).startswith(('GITHUB_HTTP_','ASSET_DOWNLOAD_HTTP_')):
                raise
            stats['outcomes'].append('TEMPORARY_UNAVAILABLE')
            stats['reason'] = type(exc).__name__
            break
        except (ValueError,KeyError,StopIteration,cross.IdentityError,cross.Conflict) as exc:
            reason = str(exc).split(':')[0][:80]
            action = 'PAIR_CONFLICT' if any(w in reason for w in
                      ('DISPUTED','AMBIGUOUS','CONFLICT','MISMATCH','CHANGED','UNBOUND')) else 'PAIR_INSUFFICIENT'
            stats['outcomes'].append(action)
            stats['reason'] = reason
            if inputs and reason not in ('ARCHIVE_CHANGED','UNAVAILABLE_DIRECTORY','PROFILE_NOT_AVAILABLE'):
                checkpoint(db,first,inputs,action,reason)
    stats['seconds'] = round(monotonic()-started,3)
    report['requests']+=stats['requests']
    if any(outcome!='RESOLVED' for outcome in stats['outcomes']):
        report['state']='OPEN'
