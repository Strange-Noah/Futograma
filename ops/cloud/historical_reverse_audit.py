"""Read-only audit of a historical candidate. No production keys or ledger inputs."""
from collections import Counter, defaultdict
from datetime import date
from itertools import combinations
import json


def scan(views):
    """Flag adjacent appearances for review, never merge on this signal."""
    by_player=defaultdict(list)
    loads={}
    for unit,people in views.items():
        for pid,person in people.items():
            for day,domain,match,minutes,role in person['included']:
                key=(pid,domain,match)
                if key in loads:raise ValueError('MULTIPLE_ASSIGNMENTS')
                loads[key]=(unit,day,minutes,role)
                if minutes is not None and minutes>0:
                    by_player[pid,domain].append((date.fromisoformat(day),match))
    flags=Counter()
    for (_,domain),games in by_player.items():
        for (d,m),(e,n) in combinations(sorted(games),2):
            if (e-d).days<=1:
                flags[(domain,*sorted((m,n)))]+=1
    return loads,flags


def source_pairs(flags,packets):
    """Keep unsupported or unbound pairs visible, including opaque event IDs."""
    evidence=defaultdict(set)
    for token,packet in packets.items():
        for key in ('clubs','fixtures','panels'):
            for row in packet['output'].get(key,()):
                if row.get('match') and row.get('sha256')==token:
                    evidence[row['match']].add(token)
    for (domain,a,b),n in sorted(flags.items()):
        yield dict(domain=domain,matches=[a,b],players=n,
                   independent_bodies=bool(evidence[a]-evidence[b] and evidence[b]-evidence[a]),
                   review_required=True)


def read(db):
    def state(name):
        return json.loads(db.execute(
            'SELECT value FROM historical_workload_state WHERE name=?',(name,)).fetchone()[0])
    rows,pairs=scan(state('views'))
    return dict(appearances=len(rows),minutes=sum(r[2] or 0 for r in rows.values()),
                review=list(source_pairs(pairs,state('sheet-records'))))


def compare(before,after):
    """Raw row deltas are never certified as credit without source-level review."""
    left,_=scan(before)
    right,_=scan(after)
    positive=lambda row:row[2] is not None and row[2]>0
    return dict(additions={k:v for k,v in right.items() if positive(v) and k not in left},
                missing={k:v for k,v in left.items() if positive(v) and k not in right},
                changed={k:(left[k],right[k]) for k in left.keys()&right.keys() if left[k]!=right[k]})


if __name__=='__main__':
    import sqlite3
    import sys
    from pathlib import Path
    from contextlib import closing
    with closing(sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        print(json.dumps(read(db),sort_keys=True))
