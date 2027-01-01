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
        full = r'\s+'.join(map(re.escape, name.split()))
        forms = [f'(?P<full>{full})']
        if last != name and unique and len(last) >= 3:
            forms.append(r'(?<!-)' + re.escape(last) + r'(?!-\w)')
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


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('documents', type=Path, help='UTF-8 JSON lines with url and text')
    args = parser.parse_args()
    raw = args.archive.read_bytes()
    with closing(opened(raw)) as db, args.documents.open(encoding='utf-8') as f:
        result = audit(queue(db), (json.loads(line) for line in f))
    result['archive_sha256'] = sha256(raw).hexdigest()
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
