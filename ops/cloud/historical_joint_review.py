"""Join club R3 and R4 investigations to physical match sheets, without writing facts."""
from collections import defaultdict


def native_bench(rows, panel, links):
    """Provider-specific, directly verified unused substitutes missing from the stored squad."""
    known = {r['id'] for r in rows if r['id']}
    candidates = defaultdict(list)
    for row, item in zip(rows, panel, strict=True):
        if (row['id'] or row['role'] != 'bench' or item['role'] != 'bench'
                or item.get('status') != 'UNUSED_SUBSTITUTE'
                or item.get('derived_minutes') != 0 or not item.get('native')):
            continue
        bound = links.get(str(item['native']), set())
        if len(bound) == 1:
            candidates[next(iter(bound))].append((row, item))
    for pid, group in candidates.items():
        if pid in known or len(group) != 1:
            continue
        row, item = group[0]
        row.update(id=pid, basis='VERIFIED_FOTMOB_UNUSED', witness=str(item['native']))


def joint_review(findings, events, dates):
    """Keep each claim key; share inspection of the same player and physical event."""
    by_id = {}
    for e in events:
        for mid in e['ids']:
            if mid in by_id or dates.get(mid) != e['day']:
                raise ValueError('AMBIGUOUS_CLUB_DAY')
            by_id[mid] = e
    groups = defaultdict(set)
    unbound = []
    for item in findings:
        if item['state'] == 'RESOLVED' or item['domain'] != 'CLUB':
            continue
        trigger = item['trigger']
        ids = item.get('opportunities') if trigger == 'R3' else [item.get('canonical')]
        if not ids:
            unbound.append(item['claim_key'])
        for mid in ids or ():
            e = by_id.get(mid)
            if not e or not item['interval'][0] <= e['day'] < item['interval'][1]:
                unbound.append(item['claim_key'])
                continue
            key = (e['day'], tuple(sorted(e['ids'])), str(item['player']))
            groups[key].add((trigger, item['claim_key']))
    packets = []
    for (day, ids, pid), claims in sorted(groups.items()):
        event = by_id[ids[0]]
        sources = event['sources']
        hits = [(s['sha256'], row) for s in sources for row in s['rows'] if row['id'] == pid]
        complete = [s['sha256'] for s in sources if not s['partial'] and not s['issues']]
        signals = sorted({row['status'] or 'LISTED' for _, row in hits})
        if event['tasks'] or len(set(signals)-{'LISTED'}) > 1:
            result = 'CHECK_CONFLICT'
        elif hits:
            result = 'LISTED'
        elif complete:
            result = 'NO_BOUND_LISTING'
        else:
            result = 'CHECK_BENCH'
        packets.append(dict(day=day, ids=list(ids), player=pid, claims=sorted(claims),
                            result=result, signals=signals, complete=sorted(complete),
                            witnesses=sorted({t for t, _ in hits})))
    return dict(packets=packets, unbound=sorted(set(unbound)))
