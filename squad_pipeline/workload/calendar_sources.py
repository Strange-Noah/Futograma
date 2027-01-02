"""Audit text already obtained for shared report links. No network or database writes."""
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re

from .calendar_delivery import opened
from .calendar_review import queue
from .omissions import folded


def locations(text, targets):
    """Find every full name or unique short form. All are leads, even exact names."""
    owners = defaultdict(set)
    for row in targets:
        name = folded(row['player_name']).strip()
        if name:
            owners[name.split()[-1].casefold()].add(row['player_key'])
    for row in targets:
        name = folded(row['player_name']).strip()
        if len(name) < 3:
            continue
        last = name.split()[-1]
        unique = len(owners[last.casefold()]) == 1
        if last == name and not unique:
            continue
        # Some publishers render a hyphenated name with a space. Preserve
        # offsets and surface both spellings for manual identity review.
        def spelling(part):
            return r'(?:-|\s+)'.join(map(re.escape, part.split('-')))
        full = r'\s+'.join(map(spelling, name.split()))
        forms = [f'(?P<full>{full})']
        if last != name and unique and len(last) >= 3:
            forms.append(r'(?<!-)' + spelling(last) + r'(?!-\w)')
        pattern = r'(?<!\w)(?:' + '|'.join(forms) + r')(?!\w)'
        for hit in re.finditer(pattern, text, re.I):
            yield dict(player_key=row['player_key'], span=list(hit.span()),
                       short=last == name or not hit['full'])


def audit(tasks, documents):
    """Consume {url, text} records, one per source. A missing body stays visible."""
    bound = defaultdict(lambda: defaultdict(list))
    for (club, match, _), row in tasks.items():
        for url in set(row['reports']):
            bound[url][club, match].append(row)
    result = {}
    for doc in documents:
        url, text = doc['url'], doc['text']
        if url not in bound or url in result or not isinstance(text, str):
            raise ValueError('unbound_or_duplicate_source')
        item = result[url] = dict(url=url, state='EMPTY', matches=[])
        if not text.strip():
            continue
        item.update(chars=len(text), text_sha256=sha256(text.encode()).hexdigest())
        normalized = folded(text)
        for (club, match), rows in sorted(bound[url].items()):
            hits = list(locations(normalized, sorted(rows, key=lambda row: row['player_key'])))
            if hits:
                item['matches'].append(dict(club_id=club, match_id=match, locations=hits))
        item['state'] = 'LOCATED' if item['matches'] else 'NO_LOCATOR'
    for url in bound:
        result.setdefault(url, dict(url=url, state='UNPROVIDED', matches=[]))
    return dict(sources=len(bound), states=dict(Counter(r['state'] for r in result.values())),
                records=[result[u] for u in sorted(result)])


def compare(db, tasks, documents):
    """Audit the same URL and fixture for an open player and the original subjects.

    Count unique URL / side / fixture / player links. Excerpts can miss names.
    The control group is selected on evidence and is not an estimate of recall.
    """
    subjects = defaultdict(dict)
    for (club, match, player), row in tasks.items():
        for url in row['reports']:
            subjects[url, club, match][player] = ('open', row)
    for row in db.execute("""SELECT DISTINCT e.source_url,e.club_id,e.match_id,e.player_key,c.player_name
            FROM en_calendar_evidence e JOIN en_player_calendar c USING(club_id,match_id,player_key)
            WHERE e.evidence_type='MATCH_REPORT' AND c.domain='C'"""):
        k = row['source_url'], row['club_id'], row['match_id']
        if k in subjects:
            subjects[k].setdefault(row['player_key'], ('control', row))
    docs = list(documents)
    result = audit(tasks, docs)
    bodies = {d['url']: folded(d['text']) for d in docs}
    counts = {g: Counter() for g in ('control', 'open')}
    located, available = set(), set()
    for (url, club, match), people in subjects.items():
        body = bodies.get(url, '')
        hits = {h['player_key'] for h in locations(body, [r for _, r in people.values()])}
        for player, (group, _) in people.items():
            counts[group]['links'] += 1
            counts[group]['with_text'] += int(bool(body.strip()))
            counts[group]['with_name'] += int(player in hits)
            if group == 'open' and body.strip():
                available.add((club, match, player))
                if player in hits:
                    located.add((club, match, player))
    result['comparison'] = counts
    # Give each open case its own lookup, including fixtures with no inherited link.
    targets = []
    for k, r in sorted(tasks.items()):
        state = ('NAME_REVIEW' if k in located else 'OTHER_SUBJECT_OR_PARTIAL' if k in available
                 else 'NO_TEXT' if r['reports'] else 'NO_SHARED_REPORT')
        targets.append(dict(club_id=k[0], match_id=k[1], player_key=k[2], state=state,
                            query=f'"{r["player_name"]}" {r["home_team"]} {r["away_team"]} '
                                  f'{r["match_day"]} {r["competition_code"]}'))
    result['targets'] = targets
    return result


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('documents', type=Path, help='UTF-8 JSON lines with url and text')
    parser.add_argument('--compare', action='store_true', help='include controls and targeted lookups')
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    with closing(opened(raw)) as db, args.documents.open(encoding='utf-8') as f:
        documents = (json.loads(line) for line in f)
        result = compare(db, queue(db), documents) if args.compare else audit(queue(db), documents)
    result['archive_sha256'] = sha256(raw).hexdigest()
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
