"""Current season, evidence first. The only effective loads live in the two
existing appearance tables. All wl_* rows are observations or progress."""
import hashlib
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ENGINE = "workload/2"
MADRID = ZoneInfo("Europe/Madrid")


def dump(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def key(*x):
    return hashlib.sha256(dump(x).encode()).hexdigest()


def instant(x):
    t = datetime.fromisoformat(x.replace("Z", "+00:00"))
    if not t.tzinfo:
        raise ValueError("undated")
    return t.astimezone(timezone.utc)


def one(db, sql, args=()):
    r = db.execute(sql, args).fetchone()
    return r[0] if r else None
