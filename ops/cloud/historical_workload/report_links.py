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
                                   path='content.' + path + '.' + str(i), score=re.sub(r'\s+', '', score)))
            except (ValueError, KeyError, TypeError, AttributeError, IndexError):
                continue
    return result


def extend_index(index, inputs, fields, removed, bindings):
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
            if row['native'] in known or any(level(name) != 'SENIOR' for name in row['teams']):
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
        # A form row has no competition. Require both verified national IDs.
        if not all(dated_id(bindings, name, claim['day']) == n for name, n in zip(names, claim['ids'])):
            continue
        for name in names:
            index[name].append(claim)
