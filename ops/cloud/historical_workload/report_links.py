"""Follow explicit national match links back through saved reports."""
from collections import defaultdict
from itertools import combinations
import re

from .identity import madrid, team
from .online import MATCH
from ..historical_discovery import clock_relation


def report_rows(raw, native):
    """Extract locators only. A previous result never proves a player's presence."""
    from squad_pipeline.identity_sources import next_data
    page = next_data(raw.decode('utf8'))
    g, header, content = page['general'], page['header'], page['content']
    pair = [str(g[s + 'Team']['id']) for s in ('home', 'away')]
    if (str(g['matchId']) != native or not g.get('finished') or g.get('gender') not in (None, 'male')
            or not header['status'].get('finished') or len(set(pair)) != 2
            or pair != [str(t['id']) for t in header['teams']]
            or not all(g.get(s + 'TeamIsNationalTeam') is True for s in ('home', 'away'))):
        return []
    forms = (content.get('matchFacts') or {}).get('teamForm') or []
    groups = [('matchFacts.teamForm.' + str(i), rows, side)
              for i, (rows, side) in enumerate(zip(forms, pair))] if len(forms) == 2 else []
    groups.append(('h2h.matches', (content.get('h2h') or {}).get('matches') or [], None))
    result = []
    for path, rows, side in groups:
        for i, r in enumerate(rows):
            try:
                teams = [r[s] for s in ('home', 'away')]
                ids = [str(t['id']) for t in teams]
                names = [t['name'] for t in teams]
                if (not all(re.fullmatch('[1-9][0-9]*', n) for n in ids) or ids[0] == ids[1]
                        or not all(isinstance(n, str) and n.strip() for n in names)):
                    continue
                if side:
                    if [str(t['id']) for t in teams if t.get('isOurTeam') is True] != [side]:
                        continue
                    link, stamp, score = r['linkToMatch'], r['date']['utcTime'], r['score']
                    tip = r['tooltipText']
                    if (ids != [str(tip[s + 'TeamId']) for s in ('home', 'away')]
                            or clock_relation(stamp, tip['utcTime']) != 'COMPATIBLE'
                            or re.sub(r'\s+', '', score) != str(tip['homeScore'])+'-'+str(tip['awayScore'])):
                        continue
                    competition = None
                else:
                    status = r['status']
                    if (set(ids) != set(pair) or not status.get('finished') or status.get('cancelled')
                            or status.get('awarded')):
                        continue
                    link, stamp, score = r['matchUrl'], status['utcTime'], status['scoreStr']
                    competition = str(r['league']['id'])
                    if not competition.isdigit():
                        continue
                ref = re.fullmatch(r'/matches/[a-zA-Z0-9-]+/[a-zA-Z0-9]+#([1-9][0-9]*)', link)
                day = madrid(stamp)
                if (not ref or ref[1] == native or not '2024-07-01' <= day < '2026-07-01'
                        or not re.fullmatch(r'\d+\s*-\s*\d+', score)):
                    continue
                result.append(dict(kind='calendar', via='report', day=day, ids=ids, teams=names,
                                   competition=competition, kickoff=stamp, native=ref[1],
                                   parent_day=madrid(g['matchTimeUTCDate']), path='content.' + path + '.' + str(i), score=re.sub(r'\s+', '', score)))
            except (ValueError, KeyError, TypeError, AttributeError, IndexError):
                continue
    return result


def extend_index(index, inputs, fields, removed, bindings, existing=None):
    """One hop per committed inventory. Reject contradictory parents before dispatch."""
    from .discovery import dated_id
    from squad_pipeline.international_discovery import level
    if not bindings or not fields:
        return
    known = {r['native'] for group in index.values() for r in group}
    offers = defaultdict(list)
    stock = {**inputs.get('bodies', {}), **inputs.get('captures', {})}
    for url, token in sorted(stock.items()):
        match = MATCH.fullmatch(url)
        if not match or token in removed or token not in fields.paths:
            continue
        try:
            rows = fields.read('report-links', token, report_rows, match[1])
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            continue
        for row in rows:
            if any(level(name) != 'SENIOR' for name in row['teams']):
                continue
            offers[row['native']].append(dict(row, sha256=token, url=url))
    for native, rows in sorted(offers.items()):
        first = rows[0]
        names = list(map(team, first['teams']))
        if any(r['ids'] != first['ids'] or list(map(team, r['teams'])) != names
               or r['score'] != first['score']
               for r in rows):
            continue
        if any(clock_relation(a['kickoff'], b['kickoff']) != 'COMPATIBLE' for a, b in combinations(rows, 2)):
            continue
        leagues = {r['competition'] for r in rows if r['competition']}
        if len(leagues) > 1:
            continue
        claim = next((r for r in rows if r['competition']), first)
        # A single bound side can direct a search. It cannot supply the
        # opponent's identity, or create a new game on its own.
        verified = [name for name, n in zip(names, claim['ids'])
                    if dated_id(bindings, name, claim['day']) == n]
        for name in verified:
            inputs.setdefault('_backlinks', {}).setdefault(name, []).append(claim)
        if not verified or native in known:
            continue
        if len(verified) < 2:
            # An unbound opponent may only lead back to an existing unique match.
            if any(nid != n for name,n in zip(names,claim['ids'])
                   for nid,a,b in bindings.get(name,()) if a <= claim['day'] < b):
                continue
        candidates = {mid for mid,kick in (existing or {}).get((*names, claim['score']), ())
                      if clock_relation(kick, claim['kickoff']) == 'COMPATIBLE'}
        if len(candidates) == 1:
            claim = dict(claim, required_match=next(iter(candidates)))
        elif len(verified) < 2 or candidates:
            continue
        for name in verified:
            index[name].append(claim)


def route_backwards(reviews, context, inputs, ledger, materials, add):
    """Search towards an unpaid date. Never credit or adjudicate an intermediate game as the target."""
    from .online import key
    from .routes import native_url
    stock = {**inputs.get('bodies', {}), **inputs.get('captures', {})}
    for case in reviews:
        if (case['scope'] != 'MANAGED' or case['level'] != 'SENIOR' or case['domain'] != 'N'
                or case['conflict'] or case['role'] not in ('STARTER', 'SUBSTITUTE_USED')):
            continue
        target = case['key']
        if any(target in m['targets'] and not m.get('explore') for m in materials.values()):
            continue
        game = context.get(('N', case['match']), {})
        day = game.get('day')
        if not day or len(game.get('sides', [])) != 2:
            continue
        # Every subsequent hop must shorten the remaining interval. If the
        # previous page did not expose a closer match, the route stops.
        reached = [goal['via_day'] for item in ledger.get('attempts', {}).values()
                   for goal in item.get('backtrack', []) if goal['target'] == target]
        bound = min(reached, default='9999')
        alternatives = []
        for name in game['sides']:
            for row in inputs.get('_backlinks', {}).get(name, ()):
                url = native_url(row['native'])
                if (not day < row['day'] < bound or url in stock or key(url) in ledger.get('history', {})
                        or row['day'] >= row['parent_day']):
                    continue
                alternatives.append((row['day'], url, name, row))
        if not alternatives:
            continue
        _, url, name, row = min(alternatives, key=lambda r: r[:3])
        trace = dict(target=target, match=case['match'], day=day, side=name, via_day=row['day'],
                     parent=row['url'], sha256=row['sha256'], path=row['path'])
        add(url,'report','backtrack:'+case['match']+':'+case['player'],target,
            0,0,False,trace,explore=True)
        item=materials.get(key(url))
        if item and target in item['targets']:
            item.setdefault('backtrack', []).append(trace)
