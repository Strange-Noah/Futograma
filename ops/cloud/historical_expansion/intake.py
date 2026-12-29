"""Isolated club calendars. The parent is read only and is never a deployment target."""
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from zoneinfo import ZoneInfo

from ops.cloud.historical_collection import HistoricalService
from ops.cloud.historical_workload.demand import season_fields
from ops.cloud.historical_workload.adapters import revision
from ops.cloud.historical_scope import season_year
from squad_pipeline.source_interface import EvidenceStore, SourceRequest
from squad_pipeline.international_discovery import competition_fixture_hints

CATALOGUE = re.compile(r'https://www\.fotmob\.com/leagues/([1-9]\d*)/overview/[a-z0-9-]+[?]season=(\d{4}(?:-\d{4})?)')
STOP = {'ACCESS_RESTRICTED', 'ROBOTS_DISALLOWED', 'RATE_LIMITED', 'BUDGET_EXHAUSTED'}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    temp = path.with_suffix('.part')
    with temp.open('w', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    temp.replace(path)


def records(root):
    path = root / 'audit/live_deployment/http_requests.jsonl'
    if path.is_file():
        for line in path.read_text().splitlines():
            yield json.loads(line)


def data(record, root):
    path = (root / record['path']).resolve(strict=True)
    require(path.is_relative_to(root.resolve()), 'CAPTURE_BOUNDARY')
    raw = path.read_bytes()
    require(len(raw) == record['size'] and hashlib.sha256(raw).hexdigest() == record['sha256'], 'CAPTURE_DIGEST')
    return raw


def service(root, host, budget, seconds=7200):
    client = HistoricalService(EvidenceStore(root), 'history-' + str(time.time_ns()), {host},
                               max_calls=budget, max_bytes=6000000 * budget)
    state = root / 'origin-holds.json'
    client.configure(read(state) if state.exists() else {}, 'expansion', time.monotonic() + seconds)
    return client


def stopped(client, result, root):
    if result.outcome in STOP or result.reason == 'ROBOTS_UNAVAILABLE':
        if client.holds:
            write(root / 'origin-holds.json', {'origin_holds': client.checkpoint({},time.time())})
        return True
    return False


def previous(root):
    good = {}
    for r in records(root):
        if r['http_status'] == 200 and r['purpose'] != 'robots':
            if r['url'] in good:
                require(r['sha256'] == good[r['url']]['sha256'], 'CAPTURE_REVISION_REVIEW')
            good[r['url']] = r
    return good


def queue(catalog, exclude):
    """Interleave all open units. Shared matches consume a single request."""
    groups = defaultdict(list)
    for mid, row in sorted(catalog.items(), key=lambda pair: pair[1]['event']['kickoff']):
        if mid not in exclude:
            for unit in row['units'].values():
                groups[unit].append(mid)
    seen = set()
    while any(groups.values()):
        for unit in sorted(groups):
            if groups[unit]:
                mid = groups[unit].pop(0)
                if mid not in seen:
                    seen.add(mid)
                    yield mid


class Intake:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.work = self.root / 'work'
        self.parent = self.root / 'inputs/build.sqlite'
        for path in (self.work, self.parent):
            require(path.resolve(strict=True) == path, 'INPUT_BOUNDARY')
        self.scope = read(self.work / 'scope.json')
        self.teams = {str(c['id']): c for c in self.scope['teams']}
        require(self.teams and len(self.teams) == len(self.scope['teams']), 'DUPLICATE_TEAM')
        require(all(re.fullmatch('[1-9][0-9]*', k) and ZoneInfo(t['tz']) for k,t in self.teams.items()), 'TEAM_SCOPE')
        years = [season_year(s) for s in self.scope['seasons']]
        require(years and len(set(years)) == len(years), 'SEASON_SCOPE')
        with self.parent.open('rb') as f:
            require(hashlib.file_digest(f, 'sha256').hexdigest() == self.scope['origin_sha256'], 'PARENT_DIGEST')

    def span(self, stamp, cid):
        dt = datetime.fromisoformat(stamp)
        require(dt.tzinfo, 'MISSING_ZONE')
        require(cid in self.teams, 'CLUB_SCOPE')
        day = dt.astimezone(ZoneInfo('Europe/Madrid')).date()
        start = day.year - (day.month < 7)
        return f'{start}/{(start+1)%100:02}', 'H1' if day.month >= 7 else 'H2', str(day)

    def db(self):
        return sqlite3.connect(self.parent.as_uri() + '?mode=ro&immutable=1', uri=True)

    def archive(self):
        db = self.db()
        try:
            def get(key):
                return json.loads(db.execute('select value from historical_workload_state where name=?', (key,)).fetchone()[0])
            return get('parse-v4'), get('bound-urls')
        finally:
            db.close()

    def directories(self):
        acquired = previous(self.work)
        urls = self.scope['catalogues']
        client = service(self.work, 'www.fotmob.com', len(urls)+3)
        for url in urls:
            match = CATALOGUE.fullmatch(url)
            require(match, 'UNBOUND_DIRECTORY')
            if url in acquired:
                data(acquired[url],self.work)
                continue
            req = SourceRequest('FotMob','fixture_catalogue',url,'Historical edition',
                                expected_ids={'competition':match[1]},policy='LIVE_ALLOWED')
            result = client.acquire(req)
            print(match.groups(), result.outcome, result.reason, flush=True)
            if stopped(client,result,self.work):
                break

    def build(self):
        cache, urls = self.archive()
        directory, archive, review = {}, {}, []
        def add(rows, token, url, origin):
            for event in rows:
                units = {}
                for side in ('home','away'):
                    cid = str(event[side]['id'])
                    if cid in self.teams:
                        season, half, _ = self.span(event['kickoff'],cid)
                        if season in self.scope['seasons']:
                            units[cid] = cid+':'+season+'-'+half
                if not units:
                    continue
                mid = event['provider_match_id']
                row = directory.setdefault(mid, dict(event=event, units=units, sources=[]))
                if event != row['event'] or units != row['units']:
                    review.append([mid,'conflicting edition rows',event])
                row['sources'].append([origin,token,url])
        reverse = {v:k for k,v in urls.items()}
        prefix = 'fields-v5:catalogue:'+revision(season_fields)+':'
        for key, fields in cache.items():
            if key.startswith(prefix) and 'matches' in fields:
                token = key.split(':')[3]
                url = reverse.get(token)
                if url in self.scope['catalogues']:
                    add(fields['matches'],token,url,'archive')
        good = previous(self.work)
        for url in self.scope['catalogues']:
            m = CATALOGUE.fullmatch(url)
            require(m,'UNBOUND_DIRECTORY')
            if url not in good:
                if url not in urls:
                    review.append([url,'UNCAPTURED'])
                continue
            try:
                rows = competition_fixture_hints(data(good[url],self.work).decode(), *m.groups())
            except (ValueError, KeyError, TypeError) as exc:
                review.append([url,str(exc)])
                continue
            add(rows,good[url]['sha256'],url,'fresh')
        for key, panel in cache.items():
            if not isinstance(panel,dict) or not panel.get('players') or panel.get('native') not in directory:
                continue
            mid = panel['native']
            url = directory[mid]['event']['url']
            token = urls.get(url)
            if token and token in key.split(':'):
                archive[mid] = dict(token=token,key=key,panel=panel,url=url)
        write(self.work/'catalog.json',directory)
        write(self.work/'retained.json',archive)
        write(self.work/'catalog-review.json',review)
        print('inventory',len(directory),len(archive),len(review),
              Counter(u for g in directory.values() for u in g['units'].values()),flush=True)
        return directory

    def acquire(self, limit):
        catalog = self.build()
        good = previous(self.work)
        conflicts = {r[0] for r in read(self.work/'catalog-review.json')}
        # A parsed bench without the substitution ledger still needs the match body.
        done = {mid for mid,g in catalog.items() if g['event']['url'] in good}
        pending = list(queue(catalog,done | conflicts))[:limit]
        client = service(self.work,'www.fotmob.com',len(pending)+3)
        for mid in pending:
            url = catalog[mid]['event']['url']
            require(mid.isdigit() and url == 'https://www.fotmob.com/match/'+mid, 'UNBOUND_MATCH')
            result = client.acquire(SourceRequest('FotMob','match',url,'Competition-bound club match',
                                                 expected_ids={'match':mid},policy='LIVE_ALLOWED'))
            print(mid,result.outcome,result.reason,flush=True)
            if stopped(client,result,self.work):
                break
