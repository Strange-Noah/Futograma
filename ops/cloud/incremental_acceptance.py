"""Read-only Actions rehearsal. Run only on a disposable copy of the latest verified snapshot."""
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import io
import json
import os
from time import monotonic
from collections import Counter
import re
import shutil
import sqlite3
import subprocess
from unittest.mock import patch

from ops.cloud import club_reconciliation as cross, competition_replay as replay, paired_recovery as pairs
from ops.cloud.retained_scope import records
from squad_pipeline import pending_matches, roster_refresh
from squad_pipeline.cloud import incremental
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.quality import inspect, sha

check = replay.require


def report(event, **values):
    print(event, json.dumps(values, sort_keys=True), flush=True)


def connect(path):
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def population(db):
    return dict(db.execute("""SELECT state,count(*) FROM match_retry_queue GROUP BY state"""))


def exercise(root, base, primary, at):
    with connect(base) as db:
        eligible=list(pairs.groups(db))
        report("SCOPE", eligible=len(eligible), states=population(db),
               unresolved=dict(db.execute("""SELECT failure_classification,count(*) FROM match_retry_queue
                   WHERE state!='RESOLVED' GROUP BY failure_classification""")),
               missing_sides=db.execute("""SELECT count(*) FROM (SELECT DISTINCT q.club_id,q.match_date
                   FROM match_retry_queue q WHERE q.state!='RESOLVED' AND NOT EXISTS(
                   SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id)
                   WHERE p.club_id=q.club_id AND m.local_date=q.match_date))""").fetchone()[0])
        check(eligible,"NO_ELIGIBLE_GROUP")
        tag=eligible[0][1]['FotMob']['archive_tag']
    asset=pairs.metadata(primary,tag)
    archive=pairs.retrieve(primary,asset,root)
    report('ARCHIVE',tag=tag,asset=asset['id'],size=asset['size'],digest=asset['digest'])
    cache, profiles = {}, []
    for rec, body in records(archive):
        requested = rec.get("requested_url") or rec["url"]
        profile = re.fullmatch(r"https://www\.fotmob\.com/players/[0-9]+", requested)
        data = body.encode()
        if sha256(data).hexdigest() != rec["sha256"]:
            continue
        dest = root / rec["sha256"]
        if not dest.exists():
            dest.write_bytes(data)
        safe = dict(rec, path=str(dest.relative_to(root.parent)))
        cache[requested] = cache[rec["url"]] = (safe, data)
        if profile:
            profiles.append(requested)

    misses = []
    def fetch(client, url, purpose, *args, **kwargs):
        if url not in cache:
            misses.append(purpose)
            raise ValueError("NO_RETAINED_RESPONSE")
        rec, body = cache[url]
        client.records.append(dict(rec))
        return dict(rec), body

    def profile_inputs(db, read, *args, **kwargs):
        for url in sorted(set(profiles)):
            read(url, "profile")
        return {}


    runs = 0
    def run(path, when, label, interrupt=False):
        nonlocal runs
        runs += 1
        from squad_pipeline import live_ingest
        block=[]
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                # Separate the log ID from the business clock on repeated runs.
                current = when + timedelta(microseconds=runs)
                return current.astimezone(tz) if tz else current.replace(tzinfo=None)
        def no_network(*args,**kwargs):
            block.append(True)
            raise AssertionError('PROVIDER_NETWORK_FORBIDDEN')
        def check_tag(store, requested):
            check(requested==tag,'WRONG_RELEASE')
            return asset
        # Saved provider bytes only. Production archive lookup/download ran above.
        started=monotonic()
        with ExitStack() as stack:
            stack.enter_context(patch("socket.socket.connect", no_network))
            stack.enter_context(patch.object(roster_refresh, "refresh", return_value={}))
            stack.enter_context(patch.object(incremental, "acquire", profile_inputs))
            stack.enter_context(patch.object(incremental.Client, "fetch", fetch))
            stack.enter_context(patch.object(incremental, "fetch_fixture_discovery", fetch))
            stack.enter_context(patch.object(cross, "fetch_fixture_discovery", fetch))
            stack.enter_context(patch.object(pairs, "metadata", check_tag))
            stack.enter_context(patch.object(live_ingest, "datetime", Clock))
            stack.enter_context(patch.object(pending_matches,"clock",return_value=when))
            if interrupt:
                stack.enter_context(patch.object(pairs,'task',side_effect=Interrupted))
            with redirect_stdout(io.StringIO()):
                result=incremental.run(path,root,isolated=True,at=when)
        check(not block,'UNEXPECTED_NETWORK')
        with connect(path) as db:
            run=json.loads(db.execute("SELECT payload_json FROM live_runs ORDER BY rowid DESC LIMIT 1").fetchone()[0])
            paired=result['club_recovery'].get('paired',{})
            proof=paired.get('accepted',{})
            report(label,seconds=round(monotonic()-started,3),states=population(db),
                   paired={k:v for k,v in paired.items() if k!='accepted'},match=proof.get('match'),
                   catalogs=sum(r['status']=='SUCCESS' for r in run['catalogs']),profiles=len(set(profiles)),
                   unavailable=dict(Counter(misses)),exit=result['club_exit'],results=run['status_counts'],
                   provider_network=len(block),window=run['window_start_utc'])
            misses.clear()
            check(sum(r['status']=='SUCCESS' for r in run['catalogs'])==12,'CATALOG_SCOPE')
            return proof

    path=root/'incremental.sqlite'
    shutil.copyfile(base,path)
    proof=run(path,at,'DAILY')
    check(proof,'NO_DAILY_RECOVERY')
    asof=at.date().isoformat()
    def audit(path, proof, day):
        with connect(path) as db:
            db.execute("ATTACH DATABASE ? AS original",(base.as_uri()+"?mode=ro",))
            replay.validate(db,proof,day,daily=True)
            for provider,key in proof['keys'].items():
                row=db.execute("""SELECT q.state,q.canonical_match_id,q.provider_match_id,
                     q.first_observed_at=o.first_observed_at FROM match_retry_queue q
                     JOIN original.match_retry_queue o USING(match_key) WHERE q.match_key=?""",(key,)).fetchone()
                check(row[0]=='RESOLVED' and row[1]==proof['match'] and row[3], 'PAIR_CLOSURE')
                report('SOURCE',provider=provider,status=row[0],match=row[1],native=row[2])
            report("ACCEPTED",**{k:proof[k] for k in ('match','raw_label_difference','label','competition','home','away','date',
                  'score','kickoff','claims','bindings','statuses','rows','minutes','rolling_checks','queues')})
    audit(path,proof,asof)
    check(not run(path,at,'REPEAT'),'DUPLICATE_REPLAY')
    audit(path,proof,asof)
    info=inspect(path)
    code=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    data=dict(dataset_ref=os.environ['FUTBOL_DATA_REF'],current=dict(version='isolated-replay',database=info,code_commit=code))
    build=replay.build(path,root,os.environ['GITHUB_SHA'],data,code,asof)
    report("WEBSITE",**build)
    # Only the clock changes on an independent copy. Attempt a fault after the first closure.
    later=max(at,datetime.fromisoformat(proof['kickoff'].replace('Z','+00:00'))+timedelta(hours=98))
    copy=root/'late.sqlite'
    shutil.copyfile(base,copy)
    try:
        run(copy,later,'INTERRUPTED',True)
    except Interrupted:
        with connect(copy) as db:
            check(len(list(pairs.groups(db)))==len(eligible),'PARTIAL_CLOSURE')
            check(not db.execute("SELECT 1 FROM matches WHERE match_id=?",(proof['match'],)).fetchone(),'PARTIAL_WRITE')
        report("ATOMIC",rollback=True)
    else:
        raise ValueError('FAULT_NOT_REACHED')
    late=run(copy,later+timedelta(seconds=1),'RESUME')
    # Local entity IDs can differ between independent restorations.
    check(late and all(late[k]==proof[k] for k in
          ('keys','club','date','home','away','kickoff','competition','score','primary','secondary')),
          'RESUME_FAILED')
    audit(copy,late,later.date().isoformat())
    with connect(copy) as db:
        db.execute("ATTACH DATABASE ? AS baseline",(path.as_uri()+"?mode=ro",))
        def players(prefix,match):
            return sorted(map(tuple,db.execute("SELECT player_id,minutes,participation_status FROM "+
                           prefix+".player_match_minutes WHERE match_id=?",(match,))))
        check(players('main',late['match'])==players('baseline',proof['match']),'RESUME_FACT_MISMATCH')
    aged=root/'aged.sqlite'
    shutil.copyfile(base,aged)
    check(not run(aged,at+timedelta(hours=169),'AGE_GATE'),'AGE_BYPASS')
    with connect(aged) as db:
        for key in proof['keys'].values():
            check(db.execute("SELECT state FROM match_retry_queue WHERE match_key=?",(key,)).fetchone()[0]
                  =='HUMAN_REVIEW','AGE_RESET')
    report("POLICY",age_gate=True,normal_resume=True)


class Interrupted(Exception):
    pass


def main():
    root=require_hosted()/'.cloud'
    root.mkdir(exist_ok=True)
    repo=os.environ['GITHUB_REPOSITORY']
    check(repo=='Strange-Noah/Futograma-data' and os.environ['GITHUB_REF_NAME'].startswith('codex/')
          and os.environ['GITHUB_EVENT_NAME']=='push' and os.environ['FUTBOL_CLOUD_ENABLED']=='false'
          and os.environ['FUTBOL_AUTHORITY_HANDOVER']=='UNCONFIRMED'
          and os.environ['FUTBOL_DATA_REF'].startswith('acceptance/'),'ISOLATION')
    primary=GitHubStore(repo,os.environ['GITHUB_TOKEN'])
    base=root/'original.sqlite'
    head,pointer=primary.restore(base)
    check(head==os.environ['REVIEW_PARENT'],'STALE_PARENT')
    report("PARENT",head=head,generation=pointer['generation'],sha=sha(base))
    exercise(root,base,primary,datetime.now(timezone.utc))
    check(primary.head()[0]==head and sha(base)==pointer['current']['database']['sha256'],'PARENT_CHANGED')
    report("PASS",head=head,ci=os.environ['REVIEW_CI'])


if __name__=='__main__':
    main()
