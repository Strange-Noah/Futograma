"""Replay retained, digest-checked national evidence after membership changes."""
import hashlib, re
from pathlib import Path

def retained(db,base,cutoff):
    # Reuse original acquisitions. An association change can affect participation
    # even when a previous match_day task is no longer in the active queue.
    used=set()
    for url,h,at,asset in db.execute("""SELECT DISTINCT r.url,r.digest,r.acquired,r.asset
        FROM wl_response r JOIN wl_claim c ON c.response=r.id
        WHERE json_extract(c.payload,'$.national')=1
        ORDER BY r.acquired DESC,r.id""").fetchall():
        if (url,h) in used or not at or at>cutoff or not re.fullmatch('[0-9a-f]{64}',h):continue
        path=base/h
        if not path.is_file():continue
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=h:raise ValueError('corrupt index')
        used.add((url,h))
        yield dict(url=url,sha256=h,acquired_at=at,asset=asset),raw
