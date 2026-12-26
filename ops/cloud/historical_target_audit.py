"""Join pending lineup obligations to actual evidence, including changed task keys."""
from collections import defaultdict


def report_refs(match, material, parsed):
    """Only bound report observations or typed fixture/panel bodies qualify."""
    if not match:return []
    return sorted(set(parsed.get(match,())) |
        {r['sha256'] for r in material if r.get('sha256') and
         r.get('source') in ('11v11','Sky','FotMob')})


def audit(queue, tasks, observations, *, db=None, output=None, views=None):
    from .historical_workload.facts import evidence_index,bound_person
    if db is not None:
        aliases,sides,loads,numbers=evidence_index(db,output,views)
    physical_ids=(output or {}).get('physical_ids',{})
    links = defaultdict(set)
    seen = defaultdict(list)
    for name, task in tasks.items():
        for mid, status, _ in task.get('parsed', ()):
            if mid and status in {'BOUND', 'PARSED'}:
                links[mid].add(name)
    for row in observations:
        seen[physical_ids.get(row.get('match'),row.get('match'))].append(row)
    parsed_reports=defaultdict(set)
    for kind in ('fixtures','panels','clubs'):
        for row in (output or {}).get(kind,()):
            if row.get('match') and row.get('sha256'):
                parsed_reports[physical_ids.get(row['match'],row['match'])].add(row['sha256'])
    results = {}
    for _, _, (kind, key), targets in queue:
        if kind != 'lineup':
            continue
        direct = 'lineup:' + key
        ids = {str(t[1]) for t in targets if t[1] is not None}
        names = sorted(links[key] | ({direct} if direct in tasks else set()))
        proofs = [p for name in names for p in tasks[name].get('parsed', ())]
        matches = {physical_ids.get(key,key)}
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
        if db is None:
            continue
        prior=tasks.get(direct,{})
        physical=aliases.get(key,set()) if key.startswith('fotmob:') else {physical_ids.get(key,key)}
        actual=next(iter(physical)) if len(physical)==1 else None
        material=list(seen.get(actual,())) if actual else []
        unique={}
        for r in material:
            for pid in ids.intersection({str(r.get('player')),*map(str,r.get('candidates') or [])}):
                status=bound_person(db,r,pid,sides[actual,pid],numbers)
                k=(actual,r.get('team'),pid,r.get('source'),r.get('native'),r.get('sha256'))
                unique[k]=dict(player=pid,team=r.get('team'),provider=r.get('source'),
                    native=r.get('native'),minutes=r.get('minutes'),sha256=r.get('sha256'),
                    side=r.get('side'),name=r.get('name'),role=r.get('role'),
                    status=status,observed=str(r.get('player'))==pid)
        facts=[list(x) for x in db.execute('SELECT player_id,represented_team_key,minutes '
            'FROM international_appearances WHERE match_id=? ORDER BY player_id',(actual,))
            if str(x[0]) in ids and (not sides[actual,str(x[0])] or x[1] in sides[actual,str(x[0])])]
        observed={x['player'] for x in unique.values() if x['observed'] and x['status']=='FACT_BOUND'}
        raw=report_refs(actual,material,parsed_reports)
        observations_bound=sorted({x['player'] for x in unique.values() if x['observed'] and x['status'] not in
                           ('DATE_OR_SIDE_CONFLICT','MISSING_MATCH_PROOF','OPPOSING_SIDE')})
        results[key].update(target_observations=observations_bound,primary=any(x[2]<11 for x in targets),old=prior.get('state'),
            direct_routes=len(prior.get('routes',())),body_refs=raw,
            unique_rows=len({(r.get('team'),r.get('source'),r.get('native'),r.get('name'),r.get('sha256')) for r in material}),
            physical=actual,physical_rows=len(material),binding='UNIQUE' if actual else 'UNRESOLVED_ALIAS',
            parsed_rows=bool(material),identity=list(unique.values()),verified_targets=sorted(observed),
            facts=facts,loads=sorted(pid for pid in ids if (actual,pid) in loads),
            action='CHECK_ALIAS' if not actual else 'REVIEW_ID' if unique and not observations_bound else
                   'CHECK_REMAINING_TARGETS' if material and raw else 'REPARSE' if raw else 'DISCOVER_SOURCE')
    return results


def funnel(history,rows,links):
    """One URL per request and one source row per player observation, joined by body."""
    from collections import Counter
    by_body={r['sha256']:r for r in history['requests'] if r.get('sha256')}
    by_key={(x['origin']['sha256'],x['origin']['native']):x for x in links}
    tasks={}
    for k,t in history['tasks'].items():
        tasks[k]=dict(state=t['state'],routes=t['routes'],next=t.get('next'),targets=t.get('target_ids',[]),
                      selected=bool(t['routes']))
    loss=Counter()
    stages=[]
    for r in rows['observations']:
        src=by_body.get(r.get('sha256'),{})
        x=by_key.get((r['sha256'],r.get('native')))
        reason=('COUNTED' if x and x['keys'] else 'MANAGEMENT_OR_ALIAS' if x else
                'MATCH' if not r['match'] else 'IDENTITY' if not r.get('player') else
                'LISTED' if r['role']=='LISTED' else 'CLOCK' if r['minutes'] is None else r['outcome'])
        loss[reason]+=1
        stages.append([r['sha256'],r.get('native'),r['team'],r['player'],r['match'],r['outcome'],reason,
                       bool(x and any(z['top'] for z in x['units'])),src.get('demands',[])])
    return dict(tasks=tasks,exit=sorted(history['retired']),stages=stages,loss=dict(loss),
        unselected=history['unselected'],urls=len(history['requests']),bodies=len(by_body),
        events=len({x['match'] for x in rows['fixtures'] if x.get('match')}),
        people=len({x['player'] for x in rows['observations'] if x.get('player')}))
