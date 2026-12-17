"""Read-only Actions rehearsal. Run from a separate harness beside pinned application code."""
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from unittest.mock import patch

from ops.cloud import club_reconciliation as cross, competition_replay as replay, phase3_ci_gate
from ops.cloud.retained_scope import records
from squad_pipeline import pending_matches, roster_refresh
from squad_pipeline.cloud import incremental
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.quality import inspect, sha, pack, unpack

check = replay.require


def report(label, **values):
    print(label, json.dumps(values, sort_keys=True), flush=True)


def stats(db, cfg):
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM match_retry_queue WHERE match_key IN (?,?)", tuple(cfg["keys"].values()))]
    check(len(rows) == 2 and all(cfg["keys"][r["provider"]] == r["match_key"] for r in rows), "PAIR_KEYS")
    state = {}
    for row in rows:
        c = json.loads(row["candidate_json"])
        state[row["provider"]] = dict(state=row["state"], attempts=row["attempt_count"],
            label=c.get("catalog_competition"), digest=bool(c.get("archive_digest")),
            due=row["next_retry_at"], classification=row["failure_classification"],
            linked=row["canonical_match_id"] == cfg["match"])
    results = db.execute("""SELECT count(DISTINCT match_id),count(*),coalesce(sum(minutes),0)
        FROM player_match_minutes JOIN matches USING(match_id) WHERE local_date=? AND club_id=?""",
                         (cfg["day"], cfg["club"])).fetchone()
    return dict(tasks=state, matches=results[0], rows=results[1], minutes=results[2])


def incremental_probe(root, cfg, archive, base, accepted):
    """Replace only external responses, roster and national refresh. No task injection."""
    dbfile = root / "incremental.sqlite"
    shutil.copyfile(base, dbfile)
    at = datetime.now(timezone.utc)
    with sqlite3.connect(dbfile) as db:
        db.row_factory = sqlite3.Row
        report("BEFORE", **stats(db, cfg))
        check(db.execute("SELECT COUNT(*) FROM match_retry_queue WHERE state='PENDING'").fetchone()[0] == 0,
              "OTHER_PENDING_WORK")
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

    events = []
    def observe(db, *args, **kwargs):
        check("verified_pairs" not in kwargs, "UNEXPECTED_OVERRIDE")
        changed = original(db, *args, **kwargs)
        events.extend((k, r["action"]) for r in changed for k, key in cfg["keys"].items()
                      if r["task_key"] == key)
        return changed

    from squad_pipeline import canonical_revalidation
    original = canonical_revalidation.revalidate
    def no_network(*args, **kwargs):
        raise AssertionError("UNEXPECTED_NETWORK")
    with ExitStack() as stack:
        stack.enter_context(patch("socket.socket.connect", no_network))
        stack.enter_context(patch.object(roster_refresh, "refresh", return_value={}))
        stack.enter_context(patch.object(incremental, "acquire", profile_inputs))
        stack.enter_context(patch.object(incremental.Client, "fetch", fetch))
        stack.enter_context(patch.object(incremental, "fetch_fixture_discovery", fetch))
        stack.enter_context(patch.object(cross, "fetch_fixture_discovery", fetch))
        stack.enter_context(patch.object(canonical_revalidation, "revalidate", observe))
        previous = stack.enter_context(patch.object(cross, "previous_input", wraps=cross.previous_input))
        with redirect_stdout(io.StringIO()):
            result = incremental.run(dbfile, root, isolated=True, at=at)
        archive_attempts = previous.call_count
    inspect(dbfile)
    with sqlite3.connect(dbfile) as db:
        db.row_factory = sqlite3.Row
        state = stats(db, cfg)
        db.execute("ATTACH DATABASE ? AS accepted", (accepted.as_uri() + "?mode=ro",))
        query = """SELECT player_id, participation_status, minutes FROM {}.player_match_minutes
                   JOIN {}.matches USING(match_id) WHERE club_id=? AND local_date=?"""
        args = (cfg["club"], cfg["day"]) * 2
        same = all(not db.execute(query.format(a,a)+" EXCEPT "+query.format(b,b),args).fetchone()
                   for a,b in (("main","accepted"),("accepted","main")))
        run = json.loads(db.execute("SELECT payload_json FROM live_runs ORDER BY started_at DESC LIMIT 1").fetchone()[0])
        statuses = [(r["status"], str(r.get("error","")).split(":")[0:2])
                    for r in run["results"] if r["club_id"] == cfg["club"] and r["match_date"] == cfg["day"]]
        report("INCREMENTAL", **state, exact_load=same, events=events, retained_groups=archive_attempts,
               primary=statuses, recovery=len(result["club_recovery"]["results"]), exit=result["club_exit"],
               catalogs=sum(r["status"]=="SUCCESS" for r in run["catalogs"]), profiles=len(set(profiles)),
               unavailable=len(misses))
    # An independent, untouched copy exercises the age gate without advancing any real clock.
    aged = root / "aged.sqlite"
    shutil.copyfile(base, aged)
    with sqlite3.connect(aged) as db:
        db.row_factory = sqlite3.Row
        original(db, at + timedelta(hours=pending_matches.policy()["escalate_after_hours"]+1))
        report("AGED", **stats(db, cfg))


def main():
    repo = "Strange-Noah/Futograma-data"
    env = os.environ
    check(env["GITHUB_REPOSITORY"] == repo and env["GITHUB_REF"].startswith("refs/heads/codex/")
          and env["GITHUB_EVENT_NAME"] == "push" and env["FUTBOL_CLOUD_ENABLED"] == "false"
          and env["FUTBOL_AUTHORITY_HANDOVER"] == "UNCONFIRMED", "SANDBOX_ONLY")
    root = require_hosted() / ".cloud"
    root.mkdir(exist_ok=True)
    cfg = json.loads(env["REHEARSAL"])
    check(re.fullmatch(r"acceptance/[a-z0-9_-]+",cfg["ref"]) and env["FUTBOL_DATA_REF"] == cfg["ref"], "REF")
    code, tree = subprocess.check_output(["git","rev-parse","HEAD","HEAD^{tree}"], text=True).split()
    check((code,tree)==(cfg["software"],cfg["tree"]), "CODE")
    primary = GitHubStore(repo, env["GITHUB_TOKEN"])
    candidate = GitHubStore(repo, env["GITHUB_TOKEN"], cfg["ref"])
    runs = primary.api("GET","/repos/Strange-Noah/Futograma/actions/runs?head_sha="+code+"&per_page=100")
    check(len(runs["workflow_runs"])==runs["total_count"] and
          phase3_ci_gate.verify(runs["workflow_runs"],code,tree,None,env,"3.14")== (cfg["ci"],"live"), "CI")
    base, accepted = root/"base.sqlite", root/"accepted.sqlite"
    parent, old = primary.restore(base)
    head, new = candidate.restore(accepted)
    check(parent==cfg["parent"] and head==cfg["candidate"] and new["previous"]==old["current"]
          and new["generation"]==old["generation"]+1 and new["current"]["code_commit"]==code
          and sha(base)==cfg["base"] and sha(accepted)==cfg["target"], "STALE")
    if cfg.get("archive"):
        with sqlite3.connect(accepted) as db:
            db.row_factory = sqlite3.Row
            report("ACCEPTANCE", **stats(db, cfg))
    # Disposable compression and readback only. No credentials in the probe phase.
    packed, restored = root/"candidate.gz", root/"readback.sqlite"
    pack(accepted, packed)
    unpack(packed, restored)
    check(sha(restored)==cfg["target"], "READBACK")
    site = replay.build(restored,root,head,dict(new,dataset_ref=cfg["ref"]),code,cfg["as_of"])
    report("PREFLIGHT", exact_ci=cfg["ci"], current_verified=True, previous_verified=True, **site)
    if cfg.get("archive"):
        archive = root / "evidence.tar.gz"
        primary.download(cfg["archive"],archive)
        check(sha(archive)==cfg["digest"], "ARCHIVE")
        with patch.dict(os.environ, GITHUB_TOKEN=""):
            incremental_probe(root,cfg,archive,base,accepted)
    check(primary.head()==(parent,old) and candidate.head()==(head,new)
          and sha(base)==cfg["base"] and sha(accepted)==cfg["target"], "DRIFT")
    print("READ_ONLY_REHEARSAL_OK")


if __name__ == "__main__":
    main()
