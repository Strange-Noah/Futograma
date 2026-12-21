"""Join pending lineup obligations to actual evidence, including changed task keys."""
from collections import defaultdict


def audit(queue, tasks, observations):
    links = defaultdict(set)
    seen = defaultdict(list)
    for name, task in tasks.items():
        for mid, status, _ in task.get('parsed', ()):
            if mid and status in {'BOUND', 'PARSED'}:
                links[mid].add(name)
    for row in observations:
        seen[row.get('match')].append(row)
    results = {}
    for _, _, (kind, key), targets in queue:
        if kind != 'lineup':
            continue
        direct = 'lineup:' + key
        ids = {str(t[1]) for t in targets if t[1] is not None}
        names = sorted(links[key] | ({direct} if direct in tasks else set()))
        proofs = [p for name in names for p in tasks[name].get('parsed', ())]
        matches = {key}
        if key.startswith('fotmob:'):
            matches.update(mid for mid, status, _ in proofs if mid and status in {'BOUND','PARSED'})
        rows = [r for mid in sorted(matches) for r in seen[mid]]
        matched = [r for r in rows if str(r.get('player')) in ids]
        review = [r for r in rows if ids.intersection(map(str, r.get('candidates') or []))]
        results[key] = dict(prior=names, direct=direct in tasks,
            bound=any(p[1]=='BOUND' and p[0] in matches for p in proofs),
            parsed=any(p[1]=='PARSED' and p[0] in matches for p in proofs),
            rows=len(rows), targets=sorted(ids),
            confirmed_ids=sorted({str(r['player']) for r in matched}),
            unresolved=[dict(candidates=sorted(ids.intersection(map(str,r['candidates']))),
                             status=r['outcome'], evidence=r.get('sha256')) for r in review],
            state=('OBSERVED' if matched else 'IDENTITY_REVIEW' if review else
                   'NO_TARGET_OBSERVATION' if rows else 'NO_ROWS'))
    return results
