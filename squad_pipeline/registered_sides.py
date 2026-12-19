"""Read-only presence check for registered club sides, independent of retry queues."""
from contextlib import closing
import hashlib
import json
import sqlite3


def registered_sides(db, club_ids):
    """Count sides with rows, not roster completeness or external fixture coverage."""
    tracked = {f"club:{cid}": cid for cid in club_ids}
    if not tracked:
        raise ValueError("NO_TRACKED_CLUBS")
    present = {(str(mid), cid) for mid, cid in db.execute(
        "SELECT DISTINCT match_id, club_id FROM player_match_minutes"
    )}
    missing, pending = [], []
    with_rows = not_finished = 0
    for mid, home, away, raw, state in db.execute("""
        SELECT f.match_id, f.home_key, f.away_key, s.value_json, s.state
        FROM canonical_fixtures f
        LEFT JOIN canonical_field_values s
          ON s.match_id = f.match_id AND s.field = 'match_status'
        WHERE f.domain = 'CLUB' ORDER BY f.match_id
    """):
        status = json.loads(raw) if state == "VERIFIED" and raw else None
        for key in dict.fromkeys((home, away)):
            if key not in tracked:
                continue
            cid = tracked[key]
            if status in ("SCHEDULED", "NOT_STARTED", "STARTED", "IN_PROGRESS"):
                not_finished += 1
            elif status not in ("COMPLETED", "FINISHED"):
                pending.append({"match_id": mid, "club_id": cid})
            elif (str(mid), cid) in present:
                with_rows += 1
            else:
                missing.append({"match_id": mid, "club_id": cid})
    return dict(scope="REGISTERED_CLUB_SIDES", tracked_clubs=len(tracked),
                finished_sides=with_rows + len(missing), with_rows=with_rows,
                zero_rows=missing, status_unverified=pending, not_finished=not_finished)


def snapshot_audit(path, expected_sha256, clubs_path):
    """Only report on the published snapshot. Preserve the primary receipt on failure."""
    try:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected_sha256:
                return {"status": "UNAVAILABLE", "reason": "SNAPSHOT_MISMATCH"}
        clubs = json.loads(clubs_path.read_text(encoding="utf-8"))
        ids = [int(c["club_id"]) for c in clubs if c["enabled"]]
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return dict(status="MEASURED", **registered_sides(db, ids))
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError) as exc:
        return {"status": "UNAVAILABLE", "reason": type(exc).__name__}
