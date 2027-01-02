"""Bind independent extracts and archived reports to open first-team fixtures.

No HTTP or writes. An explicit fixture binding permits finding names, never
assigning a cause. Use calendar_review separately for reviewed decisions.
"""
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
from urllib.parse import urlsplit

from .calendar_delivery import opened
from .calendar_review import first_team_targets, queue
from .calendar_sources import compare


def investigate(db, tasks, documents):
    senior = first_team_targets(tasks)
    by_fixture = defaultdict(list)
    for (c, m, _), row in senior.items():
        by_fixture[c, m].append(row)
    inherited = {u for r in senior.values() for u in r['reports']}
    links = defaultdict(set)
    texts = {}
    for doc in documents:
        url, body = doc['url'], doc['text']
        address = urlsplit(url)
        if (address.scheme != 'https' or not address.hostname or address.username is not None
                or not isinstance(body, str) or url in texts):
            raise ValueError('bad_investigation_document')
        if 'fixtures' in doc:
            if not doc['fixtures']:
                raise ValueError('empty_fixture_binding')
            for fixture in doc['fixtures']:
                key = fixture['club_id'], fixture['match_id']
                if (key not in by_fixture or
                        by_fixture[key][0]['match_day'] != fixture['match_day']):
                    raise ValueError('wrong_fixture_binding')
                links[key].add(url)
        elif url not in inherited:
            raise ValueError('missing_fixture_binding')
        texts[url] = body
    augmented = {k: dict(r, reports=sorted(set(r['reports']) | links[k[:2]]))
                 for k, r in senior.items()}
    audit = compare(db, augmented, [dict(url=u, text=t) for u, t in texts.items()])
    queries = {(r['club_id'], r['match_id'], r['player_key']): r for r in audit.pop('targets')}
    work = defaultdict(list)
    for (c, m), rows in sorted(by_fixture.items()):
        r = rows[0]
        if len({(p['match_day'], p['dataset'], p['home_team'], p['away_team'])
                for p in rows}) != 1:
            raise ValueError('inconsistent_fixture')
        players = [dict(queries[c, m, p['player_key']], name=p['player_name'],
                        starts=p['season_starts'], run=p['run_games'])
                   for p in sorted(rows, key=lambda p: (-p['season_starts'], p['player_key']))]
        work[r['dataset']].append(dict(club_id=c, match_id=m, match_day=r['match_day'],
                                       dataset=r['dataset'], home=r['home_team'], away=r['away_team'],
                                       supplied=sorted(links[c, m]), players=players))
    def priority(f):
        players = f['players']
        return (-players[0]['starts'], -len(players), f['match_day'], f['club_id'], f['match_id'])
    # Serve both datasets even when the leading provider dominates one season.
    lanes = [sorted(work[k], key=priority) for k in sorted(work)]
    fixtures = [f for pair in zip_longest(*lanes) for f in pair if f]
    return dict(open_cases=len(tasks), targeted=len(senior),
                deferred=dict(Counter(r['management_code'] for k, r in tasks.items() if k not in senior)),
                inherited=len(inherited), additional=len(texts.keys() - inherited),
                states=dict(Counter(r['state'] for r in queries.values())),
                audit=audit, fixtures=fixtures)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('documents', type=Path,
                        help='JSON lines with url, text and optional fixtures (club_id, match_id, match_day)')
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    with closing(opened(raw)) as db, args.documents.open(encoding='utf-8') as f:
        result = investigate(db, queue(db), (json.loads(line) for line in f))
    result['archive_sha256'] = sha256(raw).hexdigest()
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
