"""Run and atomically publish an isolated historical continuation."""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import resource
import time
from collections import Counter
from dataclasses import asdict, replace
from contextlib import closing
from pathlib import Path, PurePosixPath
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from squad_pipeline.coldstart_national import offlineapply
from squad_pipeline.roster_policy import roster_decision
from ops.cloud.historical_batch import continue_batches, discover_gaps, local_path, refresh_matrix, unit_window, write
from ops.cloud.historical_static import publish_static, update_static_progress
from ops.cloud.foundation_acceptance import certificate as certify_foundation
from ops.cloud.foundation_hops import plan as plan_foundation_hops, recover_bound_minutes
from ops.cloud.obligation_execution import adjudicate_packets, observe_packet
from ops.cloud.verify_historical_handoff import relative_path, relocate_json, verify
from squad_pipeline.cloud.export import export
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.quality import inspect, pack, sha
from squad_pipeline.cloud.storage import StaleWriter, UploadFailed
from squad_pipeline.core import ROOT
from squad_pipeline.international_store import digest
from squad_pipeline.roster_initialization import PeriodUnit
from squad_pipeline.reconstruction.calendar import fifa_windows
from squad_pipeline.reconstruction.engine import classify_unperformed_paths, run, shadow_status_closures
from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
from squad_pipeline.source_interface import EvidenceStore, SourceRequest, SourceService


def read(path):
    return json.loads(path.read_text())


def download(store, record, target):
    store.download(record['id'], target)
    if target.stat().st_size != record['size'] or sha(target) != record['sha256']:
        raise ValueError('HISTORICAL_ASSET_DIGEST_MISMATCH')
    return target


class HistoricalStore(GitHubStore):
    """Recover from an ambiguous asset upload on an isolated draft release."""

    def upload(self, release_id, path):
        for delay in (7, 17, 31, None):
            try:
                return super().upload(release_id, path)
            except UploadFailed as error:
                if delay is None or not re.fullmatch(r'ASSET_UPLOAD_HTTP_(429|5[0-9]{2})', str(error)):
                    raise
                release = self.api('GET', f'{self.base}/releases/{release_id}')
                if not release['draft']:
                    raise
                matches = [asset for asset in release['assets'] if asset['name'] == path.name]
                if matches:
                    asset, = matches
                    if (asset['state'] == 'uploaded' and asset['size'] == path.stat().st_size
                            and asset.get('digest') == 'sha256:' + sha(path)):
                        return asset
                    if asset['state'] != 'starter' or asset['size'] != 0:
                        raise
                    self.api('DELETE', f"{self.base}/releases/assets/{asset['id']}")
                print(f'HISTORICAL_ASSET_RETRY={path.name} delay={delay}', flush=True)
                time.sleep(delay)


    def api(self, method, path, data=None, allow404=False):
        response = super().api(method, path, data, allow404)
        if (method == 'GET' and path.startswith(self.base + '/contents/') and
                response and response.get('encoding') == 'none'):
            raw = self.read_content(response)
            if len(raw) != response['size']:
                raise ValueError('HISTORICAL_CONTENT_SIZE_MISMATCH')
            response = dict(response, encoding='base64', content=base64.b64encode(raw).decode())
        if method == 'PATCH' and path == self.base + '/git/refs/heads/' + quote(self.ref, safe='/'):
            if response['object']['sha'] != data['sha'] or data['force'] is not False:
                raise StaleWriter('HISTORICAL_REF_CONFIRMATION_MISMATCH')
            commit = super().api('GET', self.base + '/git/commits/' + data['sha'])
            previous, = commit['parents']
            for delay in (0, 2, 5, 10):
                if delay:
                    time.sleep(delay)
                seen = super().api('GET', self.base + '/git/ref/heads/' + quote(self.ref, safe='/'))['object']['sha']
                if seen == data['sha']:
                    break
                if seen != previous['sha']:
                    raise StaleWriter('HISTORICAL_UNEXPECTED_REF')
            else:
                raise StaleWriter('HISTORICAL_REF_READBACK_PENDING')
        return response

    def read_content(self, item):
        if item.get('encoding') == 'none':
            blob = self.api('GET', self.base + '/git/blobs/' + item['sha'])
            if blob['sha'] != item['sha'] or blob['encoding'] != 'base64':
                raise ValueError('HISTORICAL_BLOB_READBACK_INVALID')
            item = blob
        return base64.b64decode(item['content'])

    def publish_foundation_receipt(self, parent, matrix, records):
        head, pointer = self.head()
        if head != parent:
            raise StaleWriter('FOUNDATION_PROMOTION_PARENT_MOVED')
        payload = {path: (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
                   for path, value in records.items()}
        payload['HISTORICAL_UNIT_MATRIX.json'] = matrix
        old = self.api('GET', self.base + '/git/commits/' + parent)
        entries = []
        for path, body in payload.items():
            blob = self.api('POST', self.base + '/git/blobs',
                            dict(content=base64.b64encode(body).decode(), encoding='base64'))
            entries.append(dict(path=path, mode='100644', type='blob', sha=blob['sha']))
        tree = self.api('POST', self.base + '/git/trees', dict(base_tree=old['tree']['sha'], tree=entries))
        commit = self.api('POST', self.base + '/git/commits',
                          dict(message='Record verified isolated historical checkpoint',
                               tree=tree['sha'], parents=[parent]))
        self.api('PATCH', self.base + '/git/refs/heads/' + quote(self.ref, safe='/'),
                 dict(sha=commit['sha'], force=False))
        actual, restored = self.head()
        if actual != commit['sha'] or pointer != restored:
            raise ValueError('FOUNDATION_PROMOTION_POINTER_CHANGED')
        for path, body in payload.items():
            item = self.api('GET', self.base + '/contents/' + path + '?ref=' + actual)
            if self.read_content(item) != body:
                raise ValueError('FOUNDATION_PROMOTION_READBACK_DIFFERS:' + path)
        return actual


class DeliveryReceipt:
    """Append small phase records to the base historical release, outside the CAS pointer."""

    def __init__(self, store, release_id, root, request, archive_bytes):
        self.store = store
        self.release_id = release_id
        self.root = root
        self.run_id = int(os.environ['GITHUB_RUN_ID'])
        self.start = time.monotonic()
        self.number = 0
        self.unit = request['unit']
        self.archive_bytes = archive_bytes

    def can_start_batch(self, snapshot, worker):
        # One evidence part and the independent candidate restore can coexist.
        snapshot_size = snapshot.stat().st_size
        publish_reserve = snapshot_size + 768 * 1024**2
        # Club batches create fixture-label, ingestion and minute snapshots.
        worker_copies = 3 if worker == 'club' else 4
        worker_reserve = worker_copies * snapshot_size + 256 * 1024**2
        return shutil.disk_usage(self.root).free >= max(publish_reserve, worker_reserve)

    def __call__(self, stage, **counts):
        self.number += 1
        result = dict(
            run=self.run_id, stage=stage, unit=self.unit, sequence=self.number,
            elapsed_seconds=round(time.monotonic()-self.start, 2),
            process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            child_peak_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
            free_bytes=shutil.disk_usage(self.root).free, **counts)
        name = f'historical-stage-{self.run_id}-{self.number:04d}-{stage}.json'
        path = self.root / name
        write(path, result)
        print('HISTORICAL_STAGE=' + json.dumps(result, sort_keys=True), flush=True)
        label = f"{result['elapsed_seconds']}s freeMiB={result['free_bytes']//1048576} rssKiB={result['process_peak_rss_kib']} childKiB={result['child_peak_rss_kib']}"
        for key in ('round', 'batch', 'worker', 'tasks', 'attempts', 'replays', 'outcome',
                    'official_windows', 'parser', 'mapped', 'unmapped', 'source_work_required', 'frozen', 'plan'):
            if key in counts:
                label += f' {key}={counts[key]}'
        try:
            asset = GitHubStore.upload(self.store, self.release_id, path)
            self.store.api('PATCH', self.store.base + '/releases/assets/' + str(asset['id']),
                           dict(label=label[:250]))
        except (URLError, TimeoutError):
            print(f'HISTORICAL_STAGE_MIRROR_DEFERRED={name} transport', flush=True)
        except (UploadFailed, RuntimeError) as error:
            status = re.match(r'(?:ASSET_UPLOAD|GITHUB)_HTTP_(429|5[0-9]{2})\b', str(error))
            if not status:
                raise
            print(f'HISTORICAL_STAGE_MIRROR_DEFERRED={name} HTTP {status[1]}', flush=True)

    def archive(self, work):
        destination = work / 'stage-receipts'
        destination.mkdir()
        for path in sorted(self.root.glob(f'historical-stage-{self.run_id}-*.json')):
            shutil.copyfile(path, destination / path.name)


def overlay_retained_batch(store, handoff, staging, temp):
    """Adopt a verified legacy delta exactly once, before running the current code."""
    delta = handoff.get('latest_evidence_checkpoint', {})
    if (delta.get('original_database_sha256') != handoff['database_sha256']
            or handoff.get('incorporated_evidence_checkpoint') == delta.get('release')):
        return False
    assets = delta['assets']
    receipt = read(download(store, assets['receipt.json'], temp / 'delta-receipt.json'))
    archive = download(store, assets['historical-batch-delta.tar.gz'], temp / 'delta.tar.gz')
    prefix = relative_path(receipt['batch'])
    if (staging / prefix).exists():
        raise ValueError('HISTORICAL_DELTA_BATCH_EXISTS')
    seen = set()
    with tarfile.open(archive, 'r|gz') as stream:
        for member in stream:
            path = relative_path(member.name)
            if not path.is_relative_to(prefix) or path in seen or not (member.isfile() or member.isdir()):
                raise ValueError('UNSAFE_HISTORICAL_DELTA_MEMBER')
            seen.add(path)
            stream.extract(member, staging, filter='data')
    for alias in receipt.get('aliases',[]):
        src = staging / relative_path(alias['source'])
        dest = staging / relative_path(alias['path'])
        if (not dest.resolve().is_relative_to((staging/prefix).resolve()) or dest.exists() or
                not src.resolve().is_relative_to((staging/'.cloud').resolve()) or
                src.is_symlink() or sha(src)!=alias['sha256']):
            raise ValueError('DELTA_ALIAS_BINDING')
        dest.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(src,dest)
    checkpoint = staging / relative_path(handoff['checkpoint'])
    matrix = staging / relative_path(handoff['matrix'])
    for key, target in [('continuation-private.json', checkpoint), ('matrix-private.json', matrix)]:
        verified = download(store, assets[key], temp / key)
        shutil.copyfile(verified, target)
    old = receipt['original_workspace']
    for path in [checkpoint, matrix, *(staging / prefix).rglob('*.json')]:
        relocate_json(path, old, staging)
    candidate = Path(read(checkpoint)['candidate'])
    if not candidate.resolve().is_relative_to((staging / prefix).resolve()) or sha(candidate) != delta['working_candidate_sha256']:
        raise ValueError('HISTORICAL_DELTA_CANDIDATE_MISMATCH')
    return True


def stage(store, handoff, source, temp, automatic=False, observers=None, *, dependencies=None):
    directory = temp / 'restore'
    if dependencies is not None:
        modules = {"__init__.py":"f0c0e39a26a00874d804af1cab47ae789cf87d548b44d1266e3d01ead55d5df7","adapters.py":"140841ef511f7cf684d1ede18c532f59da947cc84497e2e80814ecb9810487fd","adjudicate.py":"91f7d5e69e4fd8c74bfb022beb085e3465e58f13386d77aef46e4a7e5c0c047c","collect.py":"1028e7f240b135e4293367d5f3b3865d2492af3552c7e01fcc154756e5588b8f","completion.py":"acd2cc10ded1d831484c875876d5d767eb27b5138f24b5d8f9fcd47f4d28143e","coverage.py":"e52cca19a3dad8791dedb97899111b91a9401899a752dbea8280e53ae443508c","cycle.py":"5560ccd18a02cade7ce2096c2efee153d727970b2f556beb0cd166c57e77a35b","demand.py":"f7a241244ad8b2a919ca6355bd0165c7cbc88dad00ff16ae06ebac8f9e086ce6","discovery.py":"cec57e6f25389f0c9c886c45c2d0819d731ebccfab8cb9c9c237d25ccb6f5a43","engine.py":"39f58efdf3d4de8ea1c4cb36fa81c84fe759e21d182c95ba2e8c596f1a34f596","facts.py":"0ed5dcc2e0139e2272a28e4798d1f059899c9385e0130751f4076f53f48d6bec","history.py":"c72ee8e0a37612bfd5f9debb232ef1c2949eff8e44b537ad1b1757bdefcec221","identity.py":"74ae14b22f2fe0c575b79b5754b7d19e3de0b7f32571ee4a1e868adcea3c5cd8","matchday.py":"91c36c5b6780821b040e3a74ff800431a4cd63726d298bfdeba4b9dab37db596","online.py":"ae390c51f3ee64de9e8637a4659188fd31a25a80c465778c2d8d59cd7533e042","physical.py":"15f6f4159f2f5fdec8c3c4b96d2193b9e442b7293c4f94613f2e3b58bb2fa9d5","plan.py":"64950183643175eefa929def658c2b97c0a5f8c79f6253a44cf8fe2e6e31b029","report_links.py":"c6787888ce24fc3135d67adb36fa4df11d1d95f841b3797078f5c50c8e1798f3","routes.py":"ad0596038be906a9ebc481551b4cd80d19733678c4ba7e715c23720da3e41405","view.py":"68d70403d941bf02808b296a0d8514ed693a54f89f1c683e792d454df069668c"}
        if {p.name:sha(p) for p in (Path(__file__).parent/'historical_workload').glob('*.py')}!=modules:
            raise ValueError('WORKLOAD_BINDING')
        if automatic:
            if not isinstance(dependencies,dict) or dependencies.get('purpose')!='WINDOW':
                raise ValueError('SCOPED_CONTEXT_REQUIRED')
            return verify(store,handoff,directory,source,dependencies=dependencies)
        return verify(store,handoff,directory,source,dependencies=dependencies)
    verified = verify(store, handoff, directory, source, stream_delivered=automatic,observers=observers)
    if automatic:
        parent_manifest=read(directory/'manifest.json')
        # The verifier has already shared the immutable cache before SQLite extraction.
        # The verified working DB and current Release are retained. The transport
        # gzip is excluded from the archive and no subsequent stage reads it.
        transient=directory/relative_path(parent_manifest['candidate']+'.download.gz')
        if transient.is_file() and not transient.is_symlink():
            verified['transport_bytes']=transient.stat().st_size
            transient.unlink()
        verified['largest_assets']=sorted([(x['size'],x['path']) for x in parent_manifest['files']
             if x['path'] not in verified.get('streamed',{})],reverse=True)[:12]
    write(temp/'streamed.json',verified.get('streamed',{}))
    shutil.copyfile(directory / 'manifest.json', temp / 'verified-parent.json')
    if (verified['source_ready'] != handoff['source_ready'] or
            (handoff.get('matrix_file') and sha(directory / relative_path(handoff['matrix'])) != handoff['matrix_file']['sha256'])):
        matrix_path = directory / relative_path(handoff['matrix'])
        archived = read(matrix_path)
        record = handoff['matrix_file']
        item = store.api('GET', store.base + '/contents/' + record['path'] + '?ref=' + verified['data_commit'])
        raw = base64.b64decode(item['content'])
        if hashlib.sha256(raw).hexdigest() != record['sha256']:
            raise ValueError('FOUNDATION_OVERLAY_MATRIX_DIGEST_MISMATCH')
        matrix = json.loads(raw)
        identity = lambda row: (row['club_id'], row['unit'], row['data_accepted'])
        if ([identity(r) for r in archived['units']] != [identity(r) for r in matrix['units']]
                or matrix['candidate'] != archived['candidate']
                or sum(r['source_ready'] is True for r in matrix['units']) != handoff['source_ready']
                or any(a['source_ready'] and not b['source_ready']
                       for a, b in zip(archived['units'], matrix['units']))):
            raise ValueError('FOUNDATION_OVERLAY_MATRIX_SCOPE_MISMATCH')
        write(matrix_path, matrix)
    applied = overlay_retained_batch(store, handoff, directory, temp)
    target = ROOT / '.cloud'
    if target.exists():
        raise ValueError('EXPECTED_DISPOSABLE_EXECUTION_ROOT')
    for path in (directory / '.cloud').rglob('*.json'):
        relocate_json(path, str(directory), ROOT)
    shutil.move(directory / '.cloud', target)
    # The original verified assets remain in the private Release. The downloaded
    # copies and verification export have no downstream consumers in this runner.
    shutil.rmtree(directory)
    workers = ROOT / 'ops/cloud/historical_continuation_workers'
    for source in workers.rglob('*.py'):
        dest = target / source.relative_to(workers)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    return verified, applied


def retained_store(work):
    root = ROOT / '.cloud'
    index, records = {}, []
    for path in sorted(root.rglob('*.response')):
        if re.fullmatch(r'[a-f0-9]{64}', path.stem):
            index.setdefault(path.stem, []).append(str(path))
    for path in sorted(root.rglob('results-private.json')):
        rows = read(path)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get('outcome') != 'FOUND' or not row.get('artifact'):
                continue
            record = row['artifact']
            if not {'locator', 'request', 'metadata', 'content_sha256'} <= record.keys():
                continue
            locator = Path(record['locator'])
            if not locator.is_absolute():
                locator = path.parent / locator
            records.append(dict(record['metadata'], url=row['url'], sha256=record['content_sha256'],
                                path=str(locator), provider=record['request']['provider']))
    for path in sorted(root.glob('**/artifacts/*.json')):
        entry = read(path)
        if not isinstance(entry,dict) or not {'request','metadata','content_sha256','locator'}<=entry.keys():continue
        detail = entry['request']
        if not detail.get('url'):continue
        locator = path.parent.parent / entry['locator']
        if not locator.resolve().is_relative_to(root.resolve()) or not locator.is_file():continue
        records.append(dict(entry['metadata'], url=detail['url'], sha256=entry['content_sha256'],
                            path=str(locator), provider=detail['provider']))
    return EvidenceStore(work / 'audit-sources', archives=[root], index=index, records=records)


def coverage_projection(db, unit, queries, aliases=None):
    aliases = aliases or {}
    results = []
    for query in queries:
        on, (home, away) = query['date'], query['teams']
        if not unit['start'] <= datetime.date.fromisoformat(on).isoformat() < unit['end_exclusive']:
            raise ValueError('COVERAGE_QUERY_OUTSIDE_SELECTED_UNIT')
        fixtures = db.execute("""
            SELECT m.match_id,m.duration_minutes,m.kickoff_utc FROM international_matches m
            JOIN football_teams h ON h.team_key=m.home_team_key
            JOIN football_teams a ON a.team_key=m.away_team_key
            WHERE lower(h.display_name) IN (lower(?), lower(?))
              AND lower(a.display_name) IN (lower(?), lower(?)) AND m.madrid_date=?
            """, (home, aliases.get(home, home), away, aliases.get(away, away), on)).fetchall()
        coverage = dict(date=on,teams=[home,away], fixture_count=len(fixtures),players={})
        for player in query['players']:
            params = [unit['club_id'], unit['start'], unit['end_exclusive']]
            if isinstance(player, str):
                match = 'lower(p.display_name)=lower(?)'
                params.append(player)
                label = player
            else:
                label = player['label']
                match = """EXISTS (SELECT 1 FROM verified_identity_links i WHERE i.player_id=p.player_id
                                   AND i.provider=? AND i.provider_player_id=?
                                   AND json_extract(i.evidence_json,'$.identity_status')='VERIFIED')"""
                params.extend([player['provider'], player['provider_id']])
            ids = db.execute('''SELECT DISTINCT p.player_id FROM players p JOIN player_match_minutes a USING(player_id)
                                JOIN matches m USING(match_id) WHERE a.club_id=? AND m.local_date>=?
                                AND m.local_date<? AND ''' + match, params).fetchall()
            appearance = None
            status = ('FIXTURE_MISSING' if not fixtures else 'FIXTURE_CONFLICT' if len(fixtures)>1 else
                      'ROSTER_IDENTITY_NOT_UNIQUE' if len(ids)!=1 else 'NO_APPEARANCE_ROW')
            if len(ids)==1 and len(fixtures)==1:
                appearance = db.execute('SELECT participation_status,minutes FROM international_appearances '
                    'WHERE match_id=? AND player_id=?',(fixtures[0][0],ids[0][0])).fetchone()
                if appearance:
                    status = 'EXISTING_NUMERIC_FACT' if appearance[1] is not None else 'MINUTES_UNKNOWN'
            coverage['players'][label] = dict(status=status, fact=list(appearance) if appearance else None)
        if len(fixtures)==1:
            coverage.update(duration=fixtures[0][1],kickoff=fixtures[0][2])
        results.append(coverage)
    return results


def audit_followup(db, audit):
    """Share exact fixture acquisition across independent R3/R4 obligations."""
    opportunities = {(item['domain'], item['canonical']): item['on']
                     for item in audit['final_opportunities']}
    groups = {}
    for claim in audit['resolutions']:
        if claim['state'] == 'RESOLVED':
            continue
        for match in claim.get('opportunities', ()) if claim['trigger'] == 'R3' else (claim['canonical'],):
            domain = claim['domain']
            group = groups.setdefault((domain, match), set())
            group.add(claim['claim_key'])

    tasks = {}
    unmapped = []
    for (domain, match), claims in sorted(groups.items()):
        if domain == 'CLUB':
            sources = db.execute("""
                SELECT provider_match_id, json_extract(evidence_json, '$.url')
                FROM canonical_fixture_sources
                WHERE domain='CLUB' AND match_id=? AND provider='Sky'
            """, (match,))
        else:
            sources = db.execute("""
                SELECT ids.provider_match_id, sources.source_url
                FROM international_match_provider_ids ids
                JOIN persistent_source_evidence sources USING(evidence_id)
                WHERE ids.match_id=? AND ids.provider='Sky'
            """, (match,))
        on = opportunities.get((domain, match))
        found = False
        for native, url in sources:
            if (not on or not isinstance(url, str)
                    or not re.fullmatch(r'https://www\.skysports\.com/football/[a-z0-9-]+/teams/[0-9]+', url)
                    or urlsplit(url).path.rsplit('/', 1)[-1] != str(native)):
                continue
            found = True
            record = tasks.setdefault(str(native), dict(url=url, date=on,
                worker='club' if domain == 'CLUB' else 'national',
                claims=set(), fixtures=set()))
            record['claims'].update(claims)
            record['fixtures'].add((domain, match))
        if not found:
            unmapped.append(dict(domain=domain, match=match, on=on, claims=sorted(claims)))
    requests = [
        dict(item, claims=sorted(item['claims']), fixtures=sorted(item['fixtures']))
        for _, item in sorted(tasks.items())
    ]
    return dict(requests=requests, unmapped=unmapped, exact_fixture_groups=len(groups))


def collect_club_audit_evidence(work, tasks):
    """Capture exact existing club fixtures without rebuilding the candidate per request."""
    directory = work / 'club-audit-sources'
    prior = retained_store(work)
    unavailable = {item['url'] for path in (ROOT / '.cloud').glob('**/club-audit-sources/results-private.json')
                   for item in read(path) if item['outcome'] in {'UNAVAILABLE', 'REDIRECT_REQUIRES_REVIEW'}}
    capture = EvidenceStore(directory)
    service = SourceService(capture, 'historical-club-audit', {'www.skysports.com'},
                            max_calls=2 * len(tasks), max_bytes=12000000 * len(tasks))
    results = []
    requested = set()
    for task in tasks:
        url = task['url']
        request = SourceRequest('Sky', 'match', url, 'Known canonical club audit fixture',
                                expected_ids={'match': url.rsplit('/', 1)[-1]}, policy='LIVE_ALLOWED')
        if url in unavailable or prior.lookup(request).outcome == 'FOUND':
            continue
        requested.add(url)
        response = service.acquire(request)
        results.append(dict(url=url, outcome=response.outcome, reason=response.reason,
                            claims=task['claims'], artifact=asdict(response.artifact) if response.artifact else None))
        directory.mkdir(parents=True, exist_ok=True)
        write(directory / 'results-private.json', results)
        if response.outcome in {'ACCESS_RESTRICTED', 'ROBOTS_DISALLOWED', 'RATE_LIMITED', 'BUDGET_EXHAUSTED'}:
            break
    return requested, Counter(item['outcome'] for item in results)


def collect_national_directories(candidate, unit, work, reviewed_urls):
    """Resolve available team-history inputs from verified national affiliations."""
    with closing(sqlite3.connect(candidate.as_uri() + '?mode=ro', uri=True)) as db:
        teams = db.execute("""
            WITH observed_players AS MATERIALIZED (
                SELECT DISTINCT p.player_id FROM player_match_minutes p JOIN matches f USING(match_id)
                WHERE p.club_id=:club_id AND f.local_date>=:start AND f.local_date<:end_exclusive
            ), source_teams AS (
                SELECT a.team_key FROM national_affiliation_events a JOIN observed_players USING(player_id)
                UNION
                SELECT a.represented_team_key FROM international_appearances a
                JOIN observed_players USING(player_id) JOIN international_matches m USING(match_id)
                WHERE m.madrid_date>=:start AND m.madrid_date<:end_exclusive
            )
            SELECT DISTINCT ids.provider_team_id, teams.level FROM source_teams
            JOIN football_teams teams USING(team_key) JOIN football_team_provider_ids ids USING(team_key)
            WHERE ids.provider='FotMob' AND ids.evidence_id IS NOT NULL
            ORDER BY ids.provider_team_id, teams.level
        """, unit).fetchall()
    retained = retained_store(work)
    directory = work / 'national-directory-sources'
    # Cache restricted outcomes by exact URL as well as successful bodies.
    blocked = set()
    for path in (ROOT / '.cloud').glob('**/national-directory-sources/results-private.json'):
        blocked.update(item['url'] for item in read(path)
                       if item['outcome'] in {'ACCESS_RESTRICTED', 'ROBOTS_DISALLOWED', 'REDIRECT_REQUIRES_REVIEW'})
    service = SourceService(EvidenceStore(directory), 'historical-national-directories',
                            {'www.fotmob.com'}, max_calls=2 * len(teams),
                            max_bytes=max(1, len(teams)) * 8000000)
    cutoff = (datetime.date.fromisoformat(unit['end_exclusive'])-datetime.timedelta(days=1)).isoformat()
    responses = []
    for identity, level in teams:
        if not str(identity).isdigit():
            continue
        base_url = f'https://www.fotmob.com/teams/{identity}/fixtures'
        url = reviewed_urls.get(str(identity), base_url)
        if url != base_url and not re.fullmatch(re.escape(base_url) + r'/[a-z0-9-]+', url):
            raise ValueError('EXACT_REVIEWED_NATIONAL_TEAM_URL_REQUIRED')
        request = SourceRequest('FotMob', 'team_history', url, 'Known senior team fixture history',
                                expected_ids=dict(team=str(identity)),
                                context=dict(start=unit['start'], cutoff=cutoff, level=level),
                                policy='LIVE_ALLOWED')
        if url in blocked or retained.lookup(request).outcome == 'FOUND':
            continue
        acquired, parsed = service.observe(request)
        responses.append(dict(url=url, outcome=acquired.outcome, reason=acquired.reason,
                              parser=parsed.outcome if parsed else None,
                              fixtures=len(parsed.native.get('matches', ())) if parsed else 0,
                              artifact=asdict(acquired.artifact) if acquired.artifact else None))
        directory.mkdir(parents=True, exist_ok=True)
        write(directory / 'results-private.json', responses)
        if acquired.outcome in {'ACCESS_RESTRICTED', 'RATE_LIMITED', 'ROBOTS_DISALLOWED', 'BUDGET_EXHAUSTED'}:
            break
    return {item['url'] for item in responses}, Counter(item['outcome'] for item in responses)


def apply_scoped_national_fixtures(candidate, work, scratch, unit, request, receipt):
    """Use typed directory claims and the preserved national writer for explicit open dates."""
    targets = [item for item in request.get('coverage_queries', ())
               if item['date'] in request.get('national_apply_dates', ())]
    if not targets:
        return dict(matches=0, rows=0, requests=0)
    source = retained_store(work)
    archive = SourceService(source, 'historical-national-match-index', set(), max_calls=0)
    cutoff = (datetime.date.fromisoformat(unit['end_exclusive'])-datetime.timedelta(days=1)).isoformat()
    fixtures = {}
    reviewed = set(request.get('national_directory_urls', {}).values())
    for url in sorted(reviewed):
        match = re.fullmatch(r'https://www\.fotmob\.com/teams/([0-9]+)/fixtures/[a-z0-9-]+', url)
        if not match:
            raise ValueError('EXACT_REVIEWED_NATIONAL_TEAM_URL_REQUIRED')
        observed = SourceRequest('FotMob','team_history',url,'reviewed-team-fixtures',
                                 expected_ids=dict(team=match[1]),
                                 context=dict(start=unit['start'],cutoff=cutoff,level='SENIOR'))
        _, observation = archive.observe(observed)
        if not observation or observation.outcome != 'PARSED':
            continue
        for fixture in observation.native['matches']:
            fixtures[fixture['provider_match_id']] = fixture
    transport = SourceService(EvidenceStore(work / 'national-match-sources'), 'historical-exact-national',
                              {'www.fotmob.com'}, max_calls=2 * len(targets), max_bytes=10000000 * len(targets))
    aliases = request.get('national_team_aliases', {})
    def name(label):
        return aliases.get(label, label).casefold()
    metrics = dict(matches=0, rows=0, requests=0, outcomes=[])
    for query in targets:
        on = query['date']
        if not unit['start'] <= on < unit['end_exclusive']:
            raise ValueError('NATIONAL_APPLY_DATE_OUTSIDE_UNIT')
        candidates = [item for item in fixtures.values()
                      if datetime.datetime.fromisoformat(item['kickoff']).astimezone(ZoneInfo('Europe/Madrid')).date().isoformat() == on
                      and [name(item[side]['name']) for side in ('home','away')] == [name(label) for label in query['teams']]]
        if len(candidates) != 1:
            metrics['outcomes'].append(dict(date=on, status='UNIQUE_TYPED_FIXTURE_REQUIRED', candidates=len(candidates)))
            continue
        fixture = candidates[0]
        native = str(fixture['provider_match_id'])
        with closing(sqlite3.connect(candidate.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            previous = coverage_projection(db, unit, [query], aliases)[0]
            exact = db.execute("""
                SELECT match_id FROM international_match_provider_ids
                WHERE provider='FotMob' AND provider_match_id=?
            """, (native,)).fetchone()
            if previous['fixture_count'] and not exact:
                metrics['outcomes'].append(dict(date=on, status='EXISTING_FIXTURE_REQUIRES_PROVIDER_BRIDGE'))
                continue
            if all(value['status']=='EXISTING_NUMERIC_FACT' for value in previous['players'].values()):
                continue
            if db.execute("""
                    SELECT 1 FROM international_acquisition_queue
                    WHERE entity_type='MATCH' AND provider='FotMob' AND provider_entity_id=?
                      AND state IN ('QUARANTINED','HUMAN_REVIEW')""", (native,)).fetchone():
                metrics['outcomes'].append(dict(date=on, status='EXISTING_PROVIDER_QUARANTINE'))
                continue
            ids = {}
            for selected in query['players']:
                details = selected if isinstance(selected, dict) else dict(label=selected)
                links = db.execute("""
                    SELECT DISTINCT links.provider_player_id, players.player_id
                    FROM verified_identity_links links JOIN players USING(player_id)
                    WHERE provider='FotMob' AND json_extract(links.evidence_json,'$.identity_status')='VERIFIED'
                      AND (lower(players.display_name)=lower(?) OR links.provider_player_id=?)
                """, (details['label'], str(details.get('provider_id', '')))).fetchall()
                if details.get('provider_id'):
                    links = [row for row in links if str(row[0]) == str(details['provider_id'])]
                if len(links) == 1 and roster_decision(db, unit['club_id'], links[0][1], on)['included']:
                    ids[str(links[0][0])] = links[0][1]
        if not ids:
            metrics['outcomes'].append(dict(date=on, status='NO_VERIFIED_APPLICABLE_PLAYER'))
            continue
        detail = SourceRequest('FotMob','match',fixture['url'],'exact-reviewed-national-match',
                               expected_ids=dict(match=native), policy='LIVE_ALLOWED')
        response = archive.acquire(replace(detail, policy='ARCHIVE_ONLY'))
        if response.outcome in {'NOT_REQUESTED', 'ARCHIVE_LOCATOR_UNRESOLVED'}:
            response = transport.acquire(detail)
            metrics['requests'] += 1
            detail_store = transport.store
        else:
            detail_store = archive.store
        if response.outcome != 'FOUND':
            metrics['outcomes'].append(dict(date=on, status=response.outcome))
            continue
        artifact = response.artifact
        raw = detail_store.read(artifact)
        capture = dict(url=fixture['url'], status='SUCCESS', provider_match_id=native,
                       sha256=artifact.content_sha256, body=raw,
                       path=str(detail_store.root / artifact.locator),
                       fetched_at=artifact.metadata.get('response_timestamp'))
        trial = scratch / 'national-trial.sqlite'
        with closing(sqlite3.connect(candidate.as_uri() + '?mode=ro', uri=True)) as db, closing(sqlite3.connect(trial)) as copy:
            db.backup(copy)
            copy.row_factory = sqlite3.Row
            result = offlineapply(copy, dict(fixtures={native: fixture}, managing_club_id=unit['club_id']),
                                  [capture], ids, on)
            copy.commit()
        if result['new_player_facts']:
            inspect(trial)
            os.replace(trial, candidate)
            metrics['matches'] += result['new_matches']
            metrics['rows'] += result['new_player_facts']
        else:
            trial.unlink()
        metrics['outcomes'].append(dict(date=on, status='WRITER_CHECKED', result=result))
    write(work / 'national-match-application.json', metrics)
    receipt('national-match-done', attempts=metrics['requests'],
            new_matches=metrics['matches'], new_rows=metrics['rows'])
    return metrics


def runtime_report(candidate, matrix, key, handoff, config, destination, request, receipt, round_number, *, frozen=None, registrations=None):
    row = next(row for row in matrix['units'] if f'{row["club_id"]}:{row["unit"]}' == key)
    unit = unit_window(row)
    work = destination.parent
    adjudicated = Counter()
    audit_adopted = False
    followup = dict(requests=[], unmapped=[], exact_fixture_groups=0)
    candidate = candidate.resolve()
    begin, end = unit['start'], unit['end_exclusive']
    cutoff = (datetime.date.fromisoformat(end) - datetime.timedelta(days=1)).isoformat()
    _, obligations = discover_gaps(candidate, dict(matrix, units=[row]), config.get('catalogues', ()))
    calendar = None
    if config.get('calendar'):
        calendar = ROOT / relative_path(config['calendar'])
    calendars = []
    calendar_evidence = 'NONE'
    calendar_parse = None
    calendar_issue = None
    if calendar is None and request.get('use_fifa_calendar'):
        url = 'https://inside.fifa.com/tournament-organisation/international-match-calendars'
        local = retained_store(work)
        svc = SourceService(local, 'historical-calendar', {'inside.fifa.com'}, max_calls=2)
        entry = SourceRequest('FIFA','calendar',url,'international-match-calendar',policy='CACHE_FIRST')
        acquired, parsed = svc.observe(replace(entry, policy='ARCHIVE_ONLY'))
        if acquired.outcome in {'NOT_REQUESTED', 'ARCHIVE_LOCATOR_UNRESOLVED'}:
            acquired, parsed = svc.observe(entry)
            if acquired.artifact and acquired.outcome == 'FOUND':
                local.root.mkdir(parents=True, exist_ok=True)
                write(local.root / 'results-private.json', [dict(
                    url=url, outcome='FOUND', artifact=asdict(acquired.artifact))])
        calendar_evidence = acquired.outcome
        calendar_parse = parsed.outcome if parsed else None
        if acquired.artifact and acquired.outcome == 'FOUND':
            stamp = acquired.artifact.metadata.get('response_timestamp') or acquired.artifact.metadata.get('observed_on')
            if stamp:
                try:
                    precision = 'DAY' if len(stamp) == 10 else 'TIMESTAMP'
                    calendars = fifa_windows(local.read(acquired.artifact), url, stamp, begin, cutoff,
                                             time_precision=precision, observation=parsed)
                except ValueError as error:
                    calendar_issue = str(error)
            else:
                calendar_issue = 'SOURCE_OBSERVATION_TIMESTAMP_MISSING'
    if calendar is not None:
        observed = config.get('calendar_observed_at') or datetime.datetime.fromtimestamp(
            calendar.stat().st_mtime, datetime.timezone.utc).isoformat()
        calendars = fifa_windows(calendar.read_bytes(),
                    'https://inside.fifa.com/tournament-organisation/international-match-calendars',
                    observed, begin, cutoff)
    receipt('calendar', round=round_number, acquisition=calendar_evidence,
            parser=calendar_parse, official_windows=len(calendars), issue=calendar_issue)
    # Audit operates on a disposable SQLite copy. Its disposition and evidence
    # remain separate from the existing whole-unit acceptance gate.
    from ops.cloud.historical_layers import reserve
    reserve(candidate.stat().st_size,shutil.disk_usage(work).free)
    audit_copy = work / 'audit-input.sqlite'
    with closing(sqlite3.connect(candidate.as_uri() + '?mode=ro', uri=True)) as src, closing(
            sqlite3.connect(audit_copy)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(audit_copy)) as db:
        db.row_factory = sqlite3.Row
        service = SourceService(retained_store(work),
                                'historical-delivery-audit', set(), max_calls=0)
        from ops.cloud.historical_frozen_scope import FrozenAdapter
        adapter_type = FrozenAdapter if frozen else RetainedAdapter
        adapter = adapter_type(db, ROOT / '.cloud', unit['club_id'], calendars, source_service=service)
        if frozen:
            adapter.bind(frozen, unit, registrations)
        try:
            receipt('audit-start', round=round_number, candidate_bytes=candidate.stat().st_size)
            audit = run(db, adapter, begin, cutoff, mode='BACKFILL' if frozen else 'INCREMENTAL', max_attempts=None)
            receipt('audit-done', round=round_number, **audit['metrics'])
            required = {(finding['domain'],mid,finding['player']) for finding in audit['gaps']
                        for mid in finding.get('opportunities', ())}
            required.update((finding['domain'],finding['canonical'],finding['player'])
                            for finding in audit['opportunities']
                            if finding.get('challenge') or finding['state'] in ('CONFLICT','INSUFFICIENT_COVERAGE'))
            packets = [item for item in adapter.candidate_packets.values()
                       if (item['domain'],item['match_id'],str(item['player_id'])) in required]
            decisions = adjudicate_packets(db, packets, service, cutoff)
            adjudicated.update(item.get('result',item)['state'] for item in decisions)
            write(work / 'adjudication-private.json', decisions)
            audit_adopted = bool(adjudicated['RECORDED_NEW'] or adjudicated['SUPPLEMENTED_UNKNOWN'])
            if audit_adopted:
                audit = run(db, adapter, begin, cutoff, mode='BACKFILL' if frozen else 'INCREMENTAL', max_attempts=None)
                db.commit()
            if frozen and request.get('dependency'):
                from ops.cloud.historical_coverage import execution
                from ops.cloud.historical_coverage import panel_receipt
                audit['panels']=panel_receipt(adapter.sheets,audit['opportunities'],audit['final_opportunities'],adapter.formal_panel)
                audit['execution']=execution(audit,frozen['player_ids'],list(adapter.sheets),
                     adapter.coverage['observed'],[r[0] for r in db.execute("""SELECT DISTINCT m.match_id FROM matches m
                     JOIN player_match_minutes p USING(match_id) WHERE p.club_id=? AND m.local_date BETWEEN ? AND ?""",
                     (unit['club_id'],begin,cutoff))],len(calendars),frozen['freeze_sha256'],request['dependency'])
            write(work / 'audit-private.json', audit)
            followup = audit_followup(db, audit)
            receipt('audit-mapped', round=round_number, mapped=len(followup['requests']),
                    unmapped=len(followup['unmapped']), coverage=adapter.coverage)
            write(work / 'audit-followup-private.json', followup)
            audit_summary = dict(stages=audit['stages'], metrics=audit['metrics'],
                                 shadow_closed_ancillary_paths=shadow_status_closures(audit['resolutions']),
                                 retained_calendar_supplied=bool(calendars), retained_source_calls=service.parse_calls,
                                 adapter_coverage=adapter.coverage, official_window_count=len(calendars),
                                 calendar_coverage=audit['calendar_coverage'],
                                 resolution_states=dict(Counter(item.get('state') for item in audit['resolutions'])))
        except (ValueError, OSError, sqlite3.Error) as exc:
            if audit_adopted:
                raise
            audit_summary = dict(status='AUDIT_INPUT_BLOCKER', detail=str(exc))
        projection = coverage_projection(db, unit, request.get('coverage_queries', ()),
                                       request.get('national_team_aliases', {}))
        club = db.execute("""
            SELECT m.competition_id,count(DISTINCT m.match_id),count(*),
                   count(p.minutes),sum(nullif(m.kickoff, '') IS NULL)
            FROM player_match_minutes p JOIN matches m USING(match_id)
            WHERE p.club_id=? AND m.local_date>=? AND m.local_date<?
            GROUP BY m.competition_id ORDER BY m.competition_id
        """, (unit['club_id'], begin, end)).fetchall()
    if audit_adopted:
        inspect(audit_copy)
        candidate = audit_copy
    else:
        audit_copy.unlink()
    checks = config.get('unit_plans', {})
    result = dict(unit=key, whole_unit_plan_present=key in checks, data_accepted=row['data_accepted'],
                  source_ready=row['source_ready'], audit=audit_summary, adjudication=dict(adjudicated),
                  club_coverage=[list(item) for item in club],
                  club_coverage_columns=['competition_id','matches','appearances','numeric_minutes','missing_kickoff_rows'],
                  pending=obligations[key])
    result['coverage_queries'] = projection
    result['calendar_evidence'] = calendar_evidence
    result['calendar_parser'] = calendar_parse
    result['calendar_issue'] = calendar_issue
    closed = handoff.get('latest_evidence_checkpoint', {}).get('official_selection', {})
    if handoff.get('latest_evidence_checkpoint', {}).get('unit') == key:
        result['reused_verified_appearances'] = sum(
            len(records) for fixture in closed.get('verified_existing_appearances', ())
            for records in fixture['players'].values())
    write(destination, result)
    result['audit_followup'] = dict(exact_fixture_groups=followup['exact_fixture_groups'],
                                    mapped_source_requests=len(followup['requests']),
                                    unmapped_fixture_groups=len(followup['unmapped']))
    return result, candidate, followup['requests']


def write_whole_unit_inputs(work, key, candidate, matrix, config, report):
    """Bind known acceptance inputs without replacing the approved acceptance gate."""
    row = next(row for row in matrix['units'] if f'{row["club_id"]}:{row["unit"]}' == key)
    unit = unit_window(row)
    season, half = row['unit'].split('-')
    freeze_key = PeriodUnit(season=season, half=half, **unit).key
    root = ROOT / '.cloud'
    frozen = {}
    candidates = []
    for path in sorted(root.rglob('*.json')):
        if not any(word in path.name.lower() for word in ('freeze', 'frozen', 'union', 'cohort', 'roster', 'population', 'plan', 'acceptance')):
            continue
        doc = read(path)
        if not isinstance(doc, dict):
            continue
        for item in [doc, *(value for value in doc.values() if isinstance(value, dict))]:
            if item.get('unit_key') not in (None, freeze_key, key):
                continue
            bound = item.get('unit')
            if not isinstance(bound, dict) or any(bound.get(field) != value for field, value in unit.items()):
                continue
            fingerprint = item.get('freeze_sha256')
            if (item.get('observed_population_accepted') is True and isinstance(item.get('player_ids'), list)
                    and fingerprint and fingerprint == digest({k: v for k, v in item.items() if k != 'freeze_sha256'})):
                output = path
                if item is not doc:
                    output = work / ('verified-freeze-' + fingerprint + '.json')
                    write(output, item)
                frozen.setdefault(fingerprint, (output, len(item['player_ids'])))
            else:
                candidates.append(dict(path=str(path.relative_to(ROOT)), accepted=item.get('observed_population_accepted'),
                                       has_fingerprint=bool(fingerprint), has_player_ids=isinstance(item.get('player_ids'), list)))
    audit = report['audit']
    open_work = {state: count for state, count in audit.get('resolution_states', {}).items()
                 if state != 'RESOLVED' and count}
    approved_plan = config.get('unit_plans', {}).get(key)
    missing = []
    if len(frozen) != 1:
        missing.append('UNIQUE_VERIFIED_FROZEN_POPULATION')
    if not str(row.get('national_coverage', '')).startswith('PASS / VERIFIED'):
        missing.append('VERIFIED_APPLICABLE_NATIONAL_COVERAGE')
    if not audit.get('stages') or open_work or audit.get('metrics', {}).get('unperformed_paths'):
        missing.append('COMPLETE_R1_R6_DISPOSITION')
    if not approved_plan:
        missing.append('APPROVED_WHOLE_UNIT_ACCEPTANCE_PLAN')
    path = work / 'whole-unit-input-plan.json'
    write(path, dict(
        unit=unit, unit_key=key, source=str(candidate.relative_to(ROOT)),
        source_sha256=sha(candidate),
        frozen_populations=[dict(path=str(path.relative_to(ROOT)), sha256=fingerprint, players=count)
                            for fingerprint, (path, count) in frozen.items()],
        candidate_freeze_records=candidates, national_scope=report['pending'], open_audit_work=open_work,
        approved_plan=approved_plan, missing=missing))
    return dict(path=str(path.relative_to(ROOT)), frozen_population_count=len(frozen),
                frozen_player_counts=sorted(n for _, n in frozen.values()),
                candidate_freeze_record_count=len(candidates),
                approved_plan_present=bool(approved_plan), missing=missing)


def sync_delivery_matrix(matrix, report):
    """Project verified runtime observations without promoting a unit."""
    row = next(row for row in matrix['units']
               if f'{row["club_id"]}:{row["unit"]}' == report['unit'])
    if row['data_accepted']:
        return matrix
    audit = report['audit']
    if set(audit.get('stages', ())) == {'R1', 'R2', 'R5', 'R3_R4', 'R6'}:
        open_count = sum(count for state, count in audit['resolution_states'].items()
                         if state != 'RESOLVED')
        row['R1_R6'] = (
            f'EXECUTED / OPEN: {open_count} unresolved audit obligations'
            if open_count else 'EXECUTED / WHOLE-UNIT ACCEPTANCE PENDING'
        )
        row['audit_execution'] = dict(
            status='EXECUTED', metrics=audit['metrics'],
            resolution_states=audit['resolution_states'], action=report['run'])
    elif audit.get('status') == 'AUDIT_INPUT_BLOCKER':
        row['audit_execution'] = dict(status='INPUT_BLOCKER', action=report['run'])
        if row.get('R1_R6') == 'NOT TESTED / UNKNOWN':
            row['R1_R6'] = 'NOT EXECUTED / INPUT BLOCKER'

    columns = report['club_coverage_columns']
    coverage = [dict(zip(columns, values, strict=True)) for values in report['club_coverage']]
    row['club_competition_coverage'] = coverage
    fixture_count = sum(item['matches'] for item in coverage)
    player_rows = sum(item['appearances'] for item in coverage)
    numeric_minutes = sum(item['numeric_minutes'] for item in coverage)
    missing_kickoff_rows = sum(item['missing_kickoff_rows'] for item in coverage)
    if (fixture_count and fixture_count == row['canonical_matches']
            and player_rows == row['canonical_player_rows']
            and numeric_minutes == player_rows and not missing_kickoff_rows
            and row.get('fixture_catalogue_completion', '').startswith('PASS')):
        row['canonical_scope'] = 'VERIFIED_COMPETITIVE_CATALOGUE;CANONICAL_FIXTURES_HAVE_KICKOFF'
        row['remaining_identity_minutes'] = (
            'All canonical club player-match rows have numeric minutes. '
            'National scope and whole-unit audit disposition remain subject to acceptance.'
        )
    return matrix

class EvidenceArchiveWriter:
    """Split a single compressed tar stream before the GitHub asset size limit."""

    def __init__(self, output, limit=512 * 1024**2, *, retain=None):
        self.output = output
        self.limit = limit
        self.retain = retain
        self.parts = []
        self.records = []
        self.bound_parts = []
        self.offset = 0
        self.stream = None
        self.part_size = 0
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data):
        self.digest.update(data)
        self.size += len(data)
        data = memoryview(data)
        total = len(data)
        while data:
            if self.stream is None or self.part_size == self.limit:
                self.close()
                path = self.output / f'historical-evidence-part-{self.offset+len(self.parts)+1:04d}.gz'
                self.parts.append(path)
                self.stream = path.open('xb')
                self.part_size = 0
            take = min(len(data), self.limit - self.part_size)
            self.stream.write(data[:take])
            self.part_size += take
            data = data[take:]
        return total

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
            if self.retain is not None:
                path = self.parts[-1]
                record = self.retain(path)
                self.bound_parts.append(record)
                self.records.append({key: record[key] for key in ('name', 'size', 'sha256')})
                path.unlink()


def build_bundle(candidate, progress, matrix, output, retain, handoff, *, inherit=False):
    from ops.cloud.historical_layers import bundle
    parent = output / 'verified-parent.json'
    if sha(parent) != handoff['manifest_asset']['sha256']:
        raise ValueError('PARENT_MANIFEST_CHANGED')
    files, archive = bundle(ROOT, candidate, read(parent), handoff['evidence_assets'],
                            EvidenceArchiveWriter(output, retain=retain),read(output/'streamed.json'),inherit=inherit)
    manifest = output / 'historical-manifest.json'
    write(manifest, dict(files=files, original_workspace=read(parent)['original_workspace'] if inherit else str(ROOT),
             candidate=str(candidate.relative_to(ROOT)), candidate_sha256=sha(candidate),
             evidence_archive=archive,
             units=len(matrix['units']), accepted=progress['accepted'], source_ready=progress['source_ready']))
    retain(manifest)
    return manifest


def national_numeric(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute('SELECT count(minutes) FROM international_appearances').fetchone()[0]


def refresh_retained_unit_inputs(work, matrix, config, candidate, continuation):
    """Rebind signed inputs against the exact audit snapshot without reacquiring evidence."""
    current = sha(candidate)
    rebound = {}
    for row in matrix['units']:
        if row['data_accepted']:
            continue
        key = f'{row["club_id"]}:{row["unit"]}'
        action = row.get('audit_execution', {}).get('action', '')
        run_id = action.rsplit('/', 1)[-1]
        if not run_id.isdigit():
            continue
        tag = key.replace(':', '-').replace('/', '_')
        delivery = continuation / ('delivery-' + run_id)
        candidates = (delivery / tag / 'scope.json', delivery / 'scope.json')
        for path in candidates:
            if not path.is_file():
                continue
            latest = read(path)
            if latest.get('unit') != key:
                continue
            previous = latest.get('whole_unit_input_plan', {}).get('path')
            if not previous:
                continue
            old = ROOT / relative_path(previous)
            if not old.is_file() or read(old).get('source_sha256') != current:
                continue
            output = work / tag
            output.mkdir(parents=True, exist_ok=True)
            status = write_whole_unit_inputs(output, key, candidate, matrix, config, latest)
            row['whole_unit_input_plan'] = status
            rebound[key] = status
            break
    return rebound


def matrix_targets(matrix, config, preferred):
    plans = config.get('unit_plans', {})
    ranked = []
    for row in matrix['units']:
        key = f'{row["club_id"]}:{row["unit"]}'
        if row['data_accepted']:
            continue
        known = row.get('audit_execution', {}).get('resolution_states', {})
        remaining = sum(count for state, count in known.items() if state != 'RESOLVED')
        ranked.append(((not row['source_ready'], key != preferred, key not in plans,
                        not bool(known), remaining, key), key))
    return [key for _, key in sorted(ranked)]


def run_unit(request, key, handoff, repository, config_path, config, checkpoint,
             matrix_path, state_before, rebuild_sha, adopted, work, temp, receipt):
    before = len(state_before['batches'])
    numeric_before = national_numeric(Path(state_before['candidate']))
    sources = request.get('sources', ())
    probe = request.get('probe') == 'retained-audit'
    if probe and sources:
        raise ValueError('RETAINED_AUDIT_PROBE_REQUIRES_NO_SOURCES')
    state = state_before if probe else continue_batches(
        config_path, checkpoint.parent, key, sources,
        national_only=request.get('scope') == 'national',
        duration_certificates=request.get('duration_certificates', ()),
        selection_certificates=request.get('selection_certificates', ()), receipt=receipt)
    receipt('initial-batches-done', batches=len(state['batches'])-before)
    # The exporter reads the historical snapshot; publish only after the last
    # round has passed verification. A blocked source is preserved in its receipt.
    selected_matrix = read(matrix_path)
    selected_row = next(row for row in selected_matrix['units']
                        if f'{row["club_id"]}:{row["unit"]}' == key)
    active_candidate = Path(state['candidate']).resolve()
    if request.get('national_apply_dates') and any(
            active_candidate == ROOT / relative_path(snap['database'])
            for snap in handoff['accepted_snapshots'].values()):
        raise ValueError('ACCEPTED_SNAPSHOT_IMMUTABLE')
    national_apply = apply_scoped_national_fixtures(
        active_candidate, work, temp, unit_window(selected_row), request, receipt)
    if national_apply['rows']:
        write(matrix_path, refresh_matrix(selected_matrix, active_candidate))
    offered = {item['url'].rsplit('/', 1)[-1] for item in sources}
    followup_batches = 0
    direct_requests = set()
    direct_outcomes = Counter()
    directory_outcomes = Counter()
    directory_checked = False
    rounds = 0
    while True:
        rounds += 1
        round_work = work / f'round-{rounds:03d}'
        round_work.mkdir()
        candidate = Path(state['candidate']).resolve()
        matrix = read(matrix_path)
        report, candidate, mapped = runtime_report(
            candidate, matrix, key, handoff, config, round_work / 'scope.json', request, receipt, rounds)
        if probe:
            inputs = write_whole_unit_inputs(round_work, key, candidate, matrix, config, report)
            receipt('probe-done', audited_unit=key, audit=report['audit'],
                    followup=report['audit_followup'], verified_inputs=inputs)
            return None, candidate, matrix
        if str(candidate) != state['candidate']:
            state['candidate'] = str(candidate)
            write(checkpoint, state)
            matrix = refresh_matrix(matrix, candidate)
            write(matrix_path, matrix)
        if report['data_accepted']:
            break
        next_sources = [
            item for item in mapped if item['url'].rsplit('/', 1)[-1] not in offered
            and (request.get('scope') != 'national' or item['worker'] != 'club')
        ]
        directories_found = 0
        if not directory_checked and report['pending'].get('applicable_national_scope_requires_evidence'):
            directory_checked = True
            selected = next(row for row in matrix['units'] if f'{row["club_id"]}:{row["unit"]}' == key)
            requests, outcomes = collect_national_directories(
                candidate, unit_window(selected), round_work, request.get('national_directory_urls', {}))
            direct_requests.update(requests)
            directory_outcomes.update(outcomes)
            directories_found = outcomes['FOUND']
            receipt('national-discovery-done', round=rounds, attempts=len(requests), outcome=dict(outcomes))
        if not next_sources and not directories_found:
            break
        offered.update(item['url'].rsplit('/', 1)[-1] for item in next_sources)
        club = [item for item in next_sources if item['worker'] == 'club']
        national = [item for item in next_sources if item['worker'] != 'club']
        captured = 0
        if club and not any(direct_outcomes[state] for state in ('ACCESS_RESTRICTED', 'RATE_LIMITED', 'ROBOTS_DISALLOWED')):
            receipt('direct-audit-start', round=rounds, tasks=len(club))
            requests, outcomes = collect_club_audit_evidence(round_work, club)
            direct_requests.update(requests)
            direct_outcomes.update(outcomes)
            captured = outcomes['FOUND']
            receipt('direct-audit-done', round=rounds, attempts=len(requests), outcome=dict(outcomes))
        batch_count = len(state['batches'])
        if national and state['state'] not in {
                'ACCESS_RESTRICTED', 'RATE_LIMITED', 'ROBOTS_DISALLOWED', 'RESOURCE_CHECKPOINT'}:
            state = continue_batches(config_path, checkpoint.parent, key, national,
                                     national_only=request.get('scope') == 'national', receipt=receipt)
        delta = len(state['batches']) - batch_count
        followup_batches += delta
        if not captured and not directories_found and not delta and read(matrix_path) == matrix:
            break
    report['audit_followup'].update(rounds=rounds, executed_batches=followup_batches,
                                    direct_outcomes=dict(direct_outcomes),
                                    national_directory_outcomes=dict(directory_outcomes))
    duration_result = checkpoint.parent / 'duration-obligations.json'
    if request.get('duration_certificates') and duration_result.exists():
        report['duration_exceptions'] = read(duration_result)
    selection_failures = checkpoint.parent / 'selection-obligations.json'
    if request.get('selection_certificates') and selection_failures.exists():
        report['selection_exceptions'] = read(selection_failures)
    batches = state['batches'][before:]
    report['selection_reconciliation'] = [item for batch in batches
        if (check := Path(batch['queue']).parent / 'selection-reconciliation.json').exists() for item in read(check)]
    proofs = []
    for batch in state['batches']:
        folder = Path(batch['queue']).parent
        binding = folder / 'verified-durations.json'
        if not binding.exists():
            continue
        results = {item['url']:item for item in read(Path(batch['fixture_exceptions']))}
        for native, proof in read(binding).items():
            actual = next((result for url,result in results.items() if url.rsplit('/',1)[-1] == native), {})
            proofs.append(dict(native_id=native, teams=proof['teams'], status=actual.get('state'),
                               detail=actual.get('reason'), authorized_minutes=120,
                               raw_sha256=proof['match_sha256'], official_sha256=proof['official_sha256']))
    if proofs:
        report['duration_receipts'] = proofs
    fields = ('new_matches','new_player_match_rows','new_national_matches','new_national_player_rows','minutes_recovered')
    report.update(status='CHECKPOINT_VERIFIED', batches=len(batches),
                  counts={field:sum(batch.get(field, 0) or 0 for batch in batches) for field in fields},
                  source_requests=len(direct_requests | {url for batch in batches for url in batch['attempted_urls']}),
                  replayed_source_requests=len({url for batch in batches for url in batch.get('replayed_urls', ())}),
                  new_national_numeric_minutes=national_numeric(candidate)-numeric_before,
                  state=state['state'], ordinary_export='PASS', reused_legacy_delta=adopted,
                  accepted=sum(row['data_accepted'] for row in matrix['units']),
                  source_ready=sum(row['source_ready'] for row in matrix['units']),
                  run=f'https://github.com/{repository}/actions/runs/{os.environ["GITHUB_RUN_ID"]}')
    if request.get('national_apply_dates') and any(
            query['fixture_count'] > 1 for query in report.get('coverage_queries', ())):
        raise ValueError('SCOPED_NATIONAL_DUPLICATE_NO_PUBLICATION')
    report['rebuild_base_sha256'] = rebuild_sha
    report['national_match_application'] = national_apply
    report['counts']['new_national_matches'] += national_apply['matches']
    report['counts']['new_national_player_rows'] += national_apply['rows']
    report['source_requests'] += national_apply['requests']
    report['whole_unit_input_plan'] = write_whole_unit_inputs(work, key, candidate, matrix, config, report)
    write(work / 'scope.json', report)
    sync_delivery_matrix(matrix, report)
    write(matrix_path, matrix)
    return report, candidate, matrix


def acceptance_input_inventory(handoff, config, matrix):
    """Describe independently retained acceptance inputs without altering their identity."""
    examples = {}
    for key, metadata in handoff['accepted_snapshots'].items():
        accepted = ROOT / relative_path(metadata['receipt'])
        database = ROOT / relative_path(metadata['database'])
        result = read(accepted)
        examples[key] = dict(database_bytes=database.stat().st_size,
                             receipt_fields=sorted(result),
                             receipt_bytes=accepted.stat().st_size,
                             source_snapshot_sha256=metadata['sha256'])
    cohort = handoff.get('next_action', {}).get('cohorts')
    cohort_path = ROOT / relative_path(cohort) if cohort else None
    indexed = dict(path=cohort, present=bool(cohort_path and cohort_path.is_file()))
    if indexed['present']:
        result = read(cohort_path)
        indexed['record_type'] = type(result).__name__
        if isinstance(result, dict):
            indexed['fields'] = sorted(result)
            indexed['has_observed_population_fingerprint'] = 'freeze_sha256' in result
    state = read(ROOT / relative_path(handoff['checkpoint']))
    protected = {Path(state[field]).resolve() for field in ('candidate', 'reference')}
    protected.update(ROOT / relative_path(item['database']) for item in handoff['accepted_snapshots'].values())
    for batch in state['batches']:
        protected.update(Path(batch[field]).resolve() for field in ('candidate', 'reference'))
    transients = set()
    for batch in state['batches']:
        if batch.get('ordinary_export') != 'PASS':
            continue
        folder = Path(batch['queue']).parent
        for prefix in ('fixture-labels-', 'ingestion-', 'minutes-', 'reference-'):
            for stage in folder.glob(prefix + '*'):
                for name in ('candidate.sqlite', 'reference.sqlite'):
                    item = stage / name
                    if item.is_file() and not item.is_symlink() and item.resolve() not in protected:
                        transients.add(item.resolve())
    audit_replay = {}
    continuation = (ROOT / relative_path(handoff['checkpoint'])).parent
    for row in matrix['units']:
        if row['data_accepted'] or not row['source_ready']:
            continue
        key = f'{row["club_id"]}:{row["unit"]}'
        tag = key.replace(':', '-').replace('/', '_')
        execution = row.get('audit_execution', {})
        run_id = execution.get('action', '').rsplit('/', 1)[-1]
        if not run_id.isdigit():
            continue
        delivery = continuation / ('delivery-' + run_id)
        for folder in (delivery / tag, delivery):
            scope = folder / 'scope.json'
            if not scope.is_file():
                continue
            summary = read(scope)
            if summary.get('unit') != key:
                continue
            paths = sorted(folder.glob('round-*/audit-private.json'))
            if paths:
                audit = read(paths[-1])
                if audit.get('metrics') == execution.get('metrics'):
                    audit_replay[key] = dict(**classify_unperformed_paths(audit['resolutions']),
                                             shadow_closed_ancillary_paths=shadow_status_closures(audit['resolutions']),
                                             unresolved=execution['metrics']['source_work_required'],
                                             conflicts=execution['metrics']['conflicts'])
                break
    return dict(accepted_snapshots=examples, indexed_cohort=indexed,
                configured_unit_plans=sorted(config.get('unit_plans', {})), audit_replay=audit_replay,
                transient_files=len(transients), transient_bytes=sum(path.stat().st_size for path in transients))


def run_foundations(work, handoff, config_path, config, checkpoint, matrix_path, before, receipt):
    """Use one shared club-source queue for unfinished foundational coverage."""
    keys = ('new_matches', 'new_player_match_rows', 'new_national_matches',
            'new_national_player_rows', 'minutes_recovered')
    matrix = read(matrix_path)
    open_rows = [row for row in matrix['units'] if not row['source_ready']]
    if not open_rows:
        raise ValueError('NO_UNFINISHED_FOUNDATIONS')
    prior = Path(before['candidate']).resolve()
    active = dict(matrix, units=open_rows)
    tasks, gaps = discover_gaps(prior, active, config.get('catalogues', ()))
    club_tasks = sum(value[2] == 'club' for value in tasks.values())
    receipt('foundation-gaps', units=len(open_rows), tasks=club_tasks,
            outcome={key: {k: v for k, v in item.items() if k != 'source_mapping_examples'}
                     for key, item in gaps.items()})
    state = continue_batches(config_path, checkpoint.parent, national_only=False,
                             foundations_only=True, receipt=receipt)
    matrix = read(matrix_path)
    candidate = Path(state['candidate']).resolve()
    active = dict(matrix, units=[row for row in matrix['units'] if not row['source_ready']])
    tasks, remaining = discover_gaps(candidate, active, config.get('catalogues', ()))
    batches = state['batches'][len(before['batches']):]
    report = dict(mode='SOURCE_READY_FOUNDATIONS', status='CHECKPOINT_VERIFIED', state=state['state'],
                  accepted=sum(row['data_accepted'] for row in matrix['units']),
                  source_ready=sum(row['source_ready'] for row in matrix['units']),
                  counts={key: sum(batch.get(key, 0) or 0 for batch in batches) for key in keys},
                  source_requests=len({url for batch in batches for url in batch['attempted_urls']}),
                  ordinary_export='PASS', audit_followup=dict(rounds=0),
                  foundations=dict(before=gaps, remaining=remaining, initial_club_tasks=club_tasks,
                                   remaining_club_tasks=sum(value[2] == 'club' for value in tasks.values())),
                  run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    write(matrix_path, matrix)
    write(work / 'scope.json', report)
    return report, candidate, matrix


def acquire_foundation_checkpoint(work, handoff, config, matrix, checkpoint, store, receipt):
    """Preserve shared club inputs independently of the copy-heavy canonical writer."""
    candidate = Path(read(checkpoint)['candidate']).resolve()
    active = dict(matrix, units=[row for row in matrix['units'] if not row['source_ready']])
    tasks, gaps = discover_gaps(candidate, active, config.get('catalogues', ()))
    selected = [dict(url=url, claims=[], dates=sorted(days))
                for url, days, kind in tasks.values() if kind == 'club']
    selected.sort(key=lambda item: item['url'])
    receipt('foundation-capture-start', tasks=len(selected), units=len(active['units']))
    requested, outcomes = collect_club_audit_evidence(work, selected)
    summary = dict(candidate_sha256=handoff['database_sha256'], queue=selected,
                   scope_gaps=gaps, requested=len(requested), outcomes=dict(outcomes),
                   canonical_writes=0)
    if not requested:
        receipt('foundation-capture-done', tasks=len(selected), attempts=0, outcome={})
        return
    write(work / 'foundation-source-checkpoint.json', summary)
    archive = work / 'foundation-source-evidence.tar.gz'
    with tarfile.open(archive, 'w:gz') as target:
        target.add(work / 'club-audit-sources', arcname='club-audit-sources')
        target.add(work / 'foundation-source-checkpoint.json', arcname='foundation-source-checkpoint.json')
    tag = 'historical-foundation-evidence-' + os.environ['GITHUB_RUN_ID']
    release = store.api('POST', store.base + '/releases', dict(
        tag_name=tag, target_commitish=store.ref, name='Historical foundational source checkpoint',
        body='Exact captured club-source evidence; canonical candidate is unchanged.', draft=True))
    asset = store.upload(release['id'], archive)
    size, checksum = store.download(asset['id'], None)
    if (size, checksum) != (archive.stat().st_size, sha(archive)):
        raise ValueError('FOUNDATION_SOURCE_CHECKPOINT_READBACK_MISMATCH')
    store.api('PATCH', store.base + '/releases/' + str(release['id']), dict(draft=False))
    receipt('foundation-capture-done', attempts=len(requested), outcome=dict(outcomes),
            tasks=len(selected), release=tag, asset_id=asset['id'], sha256=checksum, bytes=size)


def capture_foundation_hops(work, handoff, matrix, checkpoint, store, receipt, limit, prior_evidence=()):
    """Capture new verified alternative routes without creating SQLite copies."""
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError('INVALID_FOUNDATION_HOP_LIMIT')
    candidate = Path(read(checkpoint)['candidate']).resolve()
    tasks = plan_foundation_hops(candidate, matrix['units'])
    processed = set()
    for index, item in enumerate(prior_evidence):
        source = work / f'prior-foundation-hop-{index:03d}.tar.gz'
        download(store, item, source)
        with tarfile.open(source) as package:
            previous = json.load(package.extractfile('foundation-hop-receipt.json'))
        processed.update(row['request']['url'] for row in previous['rows']
                         if row['outcome'] in {'FOUND', 'ACCESS_RESTRICTED', 'ROBOTS_DISALLOWED'})
    tasks = [task for task in tasks if task[0].url not in processed]
    receipt('foundation-hops-planned', tasks=len(tasks), previously_checked=len(processed))
    capture = EvidenceStore(work / 'sources')
    retained = retained_store(work)
    service = SourceService(capture, 'historical-foundation-hops', {'www.fotmob.com'},
                            max_calls=2 * limit, max_bytes=32_000_000)
    outcomes, observations, attempted = Counter(), [], 0
    for request, units in tasks:
        acquired = retained.lookup(request)
        if acquired.outcome == 'FOUND':
            body = retained.read(acquired.artifact)
            artifact = capture.import_body(request, body, acquired.artifact.metadata,
                                           acquired.artifact.authority)
            acquired, result = service.observe(request, artifact)
        else:
            if attempted >= limit:
                break
            attempted += 1
            acquired, result = service.observe(request)
        outcomes[acquired.outcome] += 1
        observations.append(dict(request=asdict(request), obligations=units,
                                 outcome=acquired.outcome, reason=acquired.reason,
                                 artifact=asdict(acquired.artifact) if acquired.artifact else None,
                                 observation=asdict(result) if result else None))
        if acquired.outcome in {'ACCESS_RESTRICTED', 'ROBOTS_DISALLOWED', 'RATE_LIMITED', 'BUDGET_EXHAUSTED'}:
            break
    write(work / 'foundation-hop-receipt.json', dict(
        candidate_sha256=handoff['database_sha256'], planned=len(tasks),
        requested=attempted, outcomes=dict(outcomes), rows=observations))
    archive = work / 'foundation-hop-evidence.tar.gz'
    with tarfile.open(archive, 'w:gz') as package:
        package.add(work / 'foundation-hop-receipt.json', arcname='foundation-hop-receipt.json')
        if (work / 'sources').is_dir():
            package.add(work / 'sources', arcname='sources')
    tag = 'historical-foundation-hops-' + os.environ['GITHUB_RUN_ID']
    release = store.api('POST', store.base + '/releases', dict(
        tag_name=tag, target_commitish=store.ref, draft=True,
        name='Historical foundation alternative-source evidence'))
    asset = store.upload(release['id'], archive)
    if store.download(asset['id'], None) != (archive.stat().st_size, sha(archive)):
        raise ValueError('FOUNDATION_HOPS_READBACK_MISMATCH')
    store.api('PATCH', store.base + '/releases/' + str(release['id']), dict(draft=False))
    receipt('foundation-hops-captured', release=tag, tasks=len(tasks),
            attempts=attempted, outcome=dict(outcomes), asset_id=asset['id'])


def replay_foundation_minutes(store, handoff, request, matrix, checkpoint, work, receipt):
    """Replay only an immutable source package into the disposable cloud candidate."""
    source = request['retained_minute_evidence']
    if source['candidate_sha256'] != handoff['database_sha256']:
        raise ValueError('BOUND_HOP_BASE_FINGERPRINT_MISMATCH')
    archive = work / 'retained-minute-evidence.tar.gz'
    download(store, source, archive)
    extracted = work / 'retained-minute-input'
    extracted.mkdir()
    with tarfile.open(archive) as package:
        for item in package:
            path = PurePosixPath(item.name)
            if (path.is_absolute() or '..' in path.parts or not (item.isfile() or item.isdir())
                    or path.parts[0] not in {'profile-discovery.tar.gz', 'bound-replay.json', 'sources'}):
                raise ValueError('BOUND_HOP_ARCHIVE_MEMBER_INVALID')
            package.extract(item, extracted, filter='data')
    with tarfile.open(extracted / 'profile-discovery.tar.gz') as profiles:
        observations = json.load(profiles.extractfile('foundation-hop-receipt.json'))
    if observations['candidate_sha256'] != handoff['database_sha256']:
        raise ValueError('BOUND_HOP_PROFILE_BASE_MISMATCH')
    candidate = local_path(read(checkpoint)['candidate'])
    if sha(candidate) != handoff['database_sha256'] or any(
            candidate == ROOT / relative_path(snap['database'])
            for snap in handoff['accepted_snapshots'].values()):
        raise ValueError('BOUND_HOP_REQUIRES_UNMODIFIED_DISPOSABLE_BASE')
    result = recover_bound_minutes(candidate, observations['rows'], work / 'minute-replay',
                                   extracted, in_place=True)
    minutes = result['outcomes'].get('SUPPLEMENTED_UNKNOWN', 0)
    if minutes != source['expected_minutes'] or minutes < 1:
        raise ValueError('BOUND_HOP_EXPECTED_INCREMENT_NOT_VERIFIED')
    from collections import Counter
    fields = ('club_id', 'match_id', 'player_id', 'participation_status', 'minutes')
    expected = read(extracted / 'bound-replay.json')['decisions']
    actual = read(work / 'minute-replay' / 'bound-replay.json')['decisions']
    def changes(items):
        return Counter(tuple(item['result']['after'][field] for field in fields)
                       for item in items if item['result']['state'] == 'SUPPLEMENTED_UNKNOWN')
    if changes(expected) != changes(actual):
        raise ValueError('BOUND_HOP_REPLAY_FACTS_DIFFER')
    matrix = refresh_matrix(matrix, candidate)
    report = dict(mode='RETAINED_FOUNDATION_MINUTES', status='VERIFIED_CANONICAL_MINUTE_INCREMENT',
                  accepted=sum(row['data_accepted'] for row in matrix['units']),
                  source_ready=sum(row['source_ready'] for row in matrix['units']),
                  counts=dict(new_matches=0, new_player_match_rows=0, new_national_matches=0,
                              new_national_player_rows=0, minutes_recovered=minutes),
                  source_requests=0, ordinary_export='PASS', audit_followup=dict(rounds=0),
                  replay=result, run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    write(work / 'scope.json', report)
    receipt('foundation-minutes-verified', new_minutes=minutes, holds=result['held'])
    return report, candidate, matrix




def replay_retained_national_fixture(store, handoff, request, matrix, checkpoint, work, receipt, config):
    """Replay a new independently verified national fixture without revising accepted rows."""
    from ops.cloud.historical_national_fixture import apply_fixture
    candidate = local_path(read(checkpoint)['candidate'])
    if (sha(candidate) != handoff['database_sha256']
            or any(candidate == ROOT / relative_path(snapshot['database'])
                   for snapshot in handoff['accepted_snapshots'].values())):
        raise ValueError('NATIONAL_FIXTURE_REPLAY_REQUIRES_DISPOSABLE_BASE')
    row = next(r for r in matrix['units'] if f'{r["club_id"]}:{r["unit"]}' == request['unit'])
    if not row['source_ready'] or row['data_accepted']:
        raise ValueError('NATIONAL_FIXTURE_REPLAY_REQUIRES_OPEN_SOURCE_READY_UNIT')
    archive = download(store, request['retained_national_fixture'], work / 'retained-national-fixture.tar.gz')
    retained = work / 'national-fixture-sources'
    retained.mkdir()
    with tarfile.open(archive) as package:
        for entry in package:
            path = PurePosixPath(entry.name)
            if (path.is_absolute() or '..' in path.parts or not (entry.isfile() or entry.isdir())
                    or path.parts[0] not in {'national-fixture-input.json', 'bodies'}):
                raise ValueError('INVALID_NATIONAL_FIXTURE_ARCHIVE')
            package.extract(entry, retained, filter='data')
    packet = read(retained / 'national-fixture-input.json')
    packets = packet.get('fixtures') or [packet]
    registration = None
    if any(entry.get('kind') in ('VERIFIED_KNOCKOUT', 'DFB_SENIOR', 'NAMED_FRIENDLY') for entry in packets):
        def pinned(name):
            item = store.api('GET',store.base + '/contents/' + name + '?ref=' + os.environ['GITHUB_SHA'])
            return json.loads(store.read_content(item))
        audit = handoff['workstream_checkpoint']['audit']
        proof = pinned(audit['registration_source'])
        if proof['unit'] != request['unit']:
            raise ValueError('REGISTRATION_UNIT_DIFFERS')
        frozen = pinned(audit['recovered_frozen_inputs'])['units'][proof['unit']]
        registration = (frozen, read(ROOT / relative_path(proof['cohorts'])), proof['source'])
    result = Counter()
    outcomes = []
    fields = ('new_matches', 'new_player_facts', 'known_minutes')
    with closing(sqlite3.connect(candidate)) as db, db:
        db.row_factory = sqlite3.Row
        for entry in packets:
            metrics = apply_fixture(db, entry, retained, unit_window(row), registered_scope=registration)
            outcomes.append(metrics)
            result.update({field: metrics[field] for field in fields})
            replay = apply_fixture(db, entry, retained, unit_window(row), registered_scope=registration)
            if replay['new_matches'] or replay['new_player_facts']:
                raise ValueError('RETAINED_NATIONAL_FIXTURE_NOT_IDEMPOTENT')
        if dict(result) != request['expected_increment']:
            raise ValueError('RETAINED_NATIONAL_FIXTURE_INCREMENT_DIFFERS')
    inspect(candidate)
    matrix = refresh_matrix(matrix, candidate)
    report = dict(mode='RETAINED_NATIONAL_FIXTURE', status='VERIFIED_CANONICAL_NATIONAL_INCREMENT',
                  unit=request['unit'], accepted=sum(r['data_accepted'] for r in matrix['units']),
                  source_ready=sum(r['source_ready'] for r in matrix['units']),
                  counts=dict(new_matches=0, new_player_match_rows=0, new_national_matches=result['new_matches'],
                              new_national_player_rows=result['new_player_facts'], minutes_recovered=0),
                  new_national_numeric_minutes=result['known_minutes'],
                  source_requests=0, ordinary_export='PASS', audit_followup=dict(rounds=0),
                  run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    if registration:
        from ops.cloud.historical_frozen_scope import verified_registrations, international_scope
        folder = work / 'post-ingest'
        folder.mkdir()
        frozen, cohort, proof = registration
        window = unit_window(row)
        with closing(sqlite3.connect(candidate.as_uri() + '?mode=ro', uri=True)) as reader:
            reader.row_factory = sqlite3.Row
            registrations = verified_registrations(reader, frozen, cohort, proof)
            scope = international_scope(reader, frozen, window, registrations)
        audit, audited, _ = runtime_report(candidate, matrix, request['unit'], handoff, config,
            folder / 'review.json', request, receipt, 1, frozen=frozen, registrations=registrations)
        if audited != candidate or audit['audit'].get('status') == 'AUDIT_INPUT_BLOCKER':
            raise ValueError('NATIONAL_INCREMENT_AUDIT_REQUIRES_REVIEW')
        audit['run'] = report['run']
        sync_delivery_matrix(matrix, audit)
        inputs = write_whole_unit_inputs(folder,request['unit'],candidate,matrix,config,audit)
        if scope['pending']:
            inputs['missing'].append('DATED_MEMBERSHIP_OR_MINUTES')
        report.update(replayed=outcomes, evidence=request['retained_national_fixture'],
                      audit=audit['audit'], audit_followup=dict(audit['audit_followup'],rounds=1),
                      observed_national_scope=scope, whole_unit_input_plan=inputs,
                      input_sha256=handoff['database_sha256'], output_sha256=sha(candidate),
                      audit_sha256=sha(folder / 'audit-private.json'))
    write(work / 'national-fixture-verdict.json', dict(report=report, replay=outcomes))
    receipt('national-fixture-verified', new_matches=result['new_matches'], new_rows=result['new_player_facts'])
    return report, candidate, matrix


def replay_retained_national(store, handoff, request, matrix, checkpoint, work, receipt):
    source = request['retained_national_evidence']
    candidate = local_path(read(checkpoint)['candidate'])
    baseline = handoff['database_sha256']
    if (sha(candidate) != baseline or any(candidate == ROOT / relative_path(snap['database'])
                                          for snap in handoff['accepted_snapshots'].values())):
        raise ValueError('NATIONAL_REPLAY_REQUIRES_DISPOSABLE_BASE')
    archive = work / 'retained-national-evidence.tar.gz'
    download(store, source, archive)
    extracted = work / 'national-replay-evidence'
    extracted.mkdir()
    with tarfile.open(archive) as package:
        for item in package:
            path = PurePosixPath(item.name)
            if (path.is_absolute() or '..' in path.parts or not (item.isfile() or item.isdir())
                    or path.parts[0] not in {'national-obligation-receipt.json', 'artifacts', 'bodies'}):
                raise ValueError('INVALID_NATIONAL_REPLAY_MEMBER')
            package.extract(item, extracted, filter='data')
    retained = read(extracted / 'national-obligation-receipt.json')
    if retained['candidate_sha256'] != baseline:
        raise ValueError('NATIONAL_REPLAY_BASE_CHANGED')
    packet = retained['packet']
    if packet['domain'] != 'NATIONAL' or packet['artifact']['request']['policy'] != 'ARCHIVE_ONLY':
        raise ValueError('NATIONAL_REPLAY_REQUIRES_ARCHIVED_NATIONAL_SOURCE')
    raw = packet['artifact']
    native = str(raw['request']['expected_ids']['match'])
    provider = raw['request']['provider']
    service = SourceService(EvidenceStore(extracted), 'historical-national-replay', set())
    from ops.cloud.historical_unit import artifact as load_artifact
    supplied = load_artifact(raw)
    with closing(sqlite3.connect(candidate)) as db:
        db.row_factory = sqlite3.Row
        acquired, parsed = observe_packet(db, packet, service)
        if acquired.outcome != 'FOUND' or not parsed or not (
                parsed.completeness.get('source_identity') and parsed.completeness.get('squad')):
            raise ValueError('EXACT_NATIONAL_SOURCE_REPLAY_NOT_VERIFIED')
        if packet.get('official_qualifier_evidence'):
            fixture = db.execute('SELECT * FROM international_matches WHERE match_id=?',
                                 (packet['match_id'],)).fetchone()
        else:
            fixture = db.execute(
                'SELECT m.* FROM international_matches m JOIN international_match_provider_ids v USING(match_id) '
                'WHERE m.match_id=? AND v.provider=? AND v.provider_match_id=?',
                (packet['match_id'], provider, native)).fetchone()
        if not fixture or fixture['kickoff_utc'] != supplied.request.context.get('kickoff'):
            raise ValueError('NATIONAL_REPLAY_FIXTURE_BINDING_MISMATCH')
        sides = []
        for key in ('home_team_key', 'away_team_key'):
            rows = db.execute(
                'SELECT provider_team_id FROM football_team_provider_ids '
                'WHERE provider=? AND team_key=? AND evidence_id IS NOT NULL',
                (provider, fixture[key])).fetchall()
            if len(rows) != 1:
                raise ValueError('EXACT_REPLAY_TEAM_ID_REQUIRED')
            sides.append(str(rows[0][0]))
        if sides != [str(sheet['provider_team_id']) for sheet in parsed.native['sheets']]:
            raise ValueError('NATIONAL_REPLAY_ORDERED_TEAMS_DIFFER')
        actual = adjudicate_packets(db, [packet], service, fixture['madrid_date'])
    fields = ('match_id', 'player_id', 'represented_team_key', 'participation_status', 'minutes')
    def changes(decisions):
        return Counter((item['result']['state'], *(item['result']['after'][field] for field in fields))
                       for item in decisions if item.get('result', {}).get('state') in {'RECORDED_NEW', 'SUPPLEMENTED_UNKNOWN'})
    facts = changes(actual)
    if not facts or facts != changes(retained['decisions']):
        raise ValueError('NATIONAL_REPLAY_FACTS_DIFFER')
    inspect(candidate)
    matrix = refresh_matrix(matrix, candidate)
    new_rows = sum(n for key, n in facts.items() if key[0] == 'RECORDED_NEW')
    new_minutes = sum(facts.values())
    report = dict(mode='RETAINED_NATIONAL_OBLIGATION', status='VERIFIED_CANONICAL_NATIONAL_INCREMENT',
                  unit=request['unit'], accepted=sum(row['data_accepted'] for row in matrix['units']),
                  source_ready=sum(row['source_ready'] for row in matrix['units']),
                  counts=dict(new_matches=0, new_player_match_rows=0, new_national_matches=0,
                              new_national_player_rows=new_rows, minutes_recovered=new_minutes - new_rows),
                  source_requests=0, ordinary_export='PASS', audit_followup=dict(rounds=0),
                  run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    write(work / 'national-replay-verdict.json', dict(report=report, decisions=actual))
    receipt('national-obligation-verified', new_national_player_rows=new_rows, verified_numeric_facts=new_minutes)
    return report, candidate, matrix




def replay_retained_club_fixtures(store, handoff, request, matrix, checkpoint, work, receipt):
    from ops.cloud.historical_club_fixtures import apply_club_fixtures
    candidate = local_path(read(checkpoint)['candidate'])
    if (sha(candidate) != handoff['database_sha256']
            or any(candidate == ROOT / relative_path(snapshot['database'])
                   for snapshot in handoff['accepted_snapshots'].values())):
        raise ValueError('CLUB_FIXTURE_REPLAY_REQUIRES_DISPOSABLE_BASE')
    row = next(r for r in matrix['units'] if f'{r["club_id"]}:{r["unit"]}' == request['unit'])
    if row['source_ready'] or row['data_accepted']:
        raise ValueError('CLUB_FIXTURE_REPLAY_REQUIRES_OPEN_FOUNDATION_UNIT')
    bench = request['matrix_mode'] == 'RETAINED_CLUB_BENCH_REPORT'
    archive = download(store, request['retained_club_fixture'], work / 'retained-club-fixtures.tar.gz')
    retained = work / 'club-fixture-sources'
    retained.mkdir()
    with tarfile.open(archive) as package:
        for entry in package:
            path = PurePosixPath(entry.name)
            if (path.is_absolute() or '..' in path.parts or not (entry.isfile() or entry.isdir())
                    or path.parts[0] not in {'club-fixtures-input.json', 'fifa-bench-input.json', 'fifa-identity-input.json', 'official-bench-input.json', 'bodies'}):
                raise ValueError('INVALID_CLUB_FIXTURE_ARCHIVE')
            package.extract(entry, retained, filter='data')
    service = SourceService(EvidenceStore(retained), 'historical-club-fixture-replay', set(), max_calls=0)
    unit = dict(unit_window(row), unit=row['unit'])
    if bench:
        from ops.cloud.historical_fifa_bench import admit_roster_identities, apply_bench_batch
        identity_input = retained / 'fifa-identity-input.json'
        identities = read(identity_input) if identity_input.is_file() else None
        records = identities['records'] if identities else read(retained / 'fifa-bench-input.json')
        additional = retained / 'official-bench-input.json'
        with closing(sqlite3.connect(candidate)) as db, db:
            db.row_factory = sqlite3.Row
            if identities:
                admit_roster_identities(db, identities['identities'], service, unit)
            outcome = apply_bench_batch(db, records, service, unit, admit_missing=bool(identities))
            if additional.is_file():
                from ops.cloud.historical_complete_bench import apply_batch
                extra = read(additional)
                bench_outcome = apply_batch(db, extra, service, unit)
                outcome['supplemented'] += bench_outcome['supplemented']
                if bench_outcome['new_rows']:
                    outcome['new_rows'] = outcome.get('new_rows', 0) + bench_outcome['new_rows']
                replayed_bench = apply_batch(db, extra, service, unit)
                if replayed_bench['supplemented'] or replayed_bench['new_rows']:
                    raise ValueError('OFFICIAL_BENCH_EVENT_REPLAY_NOT_IDEMPOTENT')
            if outcome != request['expected_increment']:
                raise ValueError('FIFA_BENCH_REPORT_INCREMENT_DIFFERS')
            repeated = apply_bench_batch(db, records, service, unit, admit_missing=bool(identities))
            if repeated['supplemented'] or repeated.get('new_rows') or repeated['unbound'] != outcome['unbound']:
                raise ValueError('FIFA_BENCH_REPORT_NOT_IDEMPOTENT')
        inspect(candidate)
        matrix = refresh_matrix(matrix, candidate)
        report = dict(mode='RETAINED_CLUB_BENCH_REPORT', status='VERIFIED_CANONICAL_MINUTE_INCREMENT',
                      unit=request['unit'], accepted=sum(r['data_accepted'] for r in matrix['units']),
                      source_ready=sum(r['source_ready'] for r in matrix['units']),
                      counts=dict(new_matches=0, new_player_match_rows=outcome.get('new_rows', 0), new_national_matches=0,
                                  new_national_player_rows=0, minutes_recovered=outcome['supplemented']),
                      new_numeric_rows=outcome.get('new_rows', 0), unresolved_source_identities=outcome['unbound'], source_requests=0, ordinary_export='PASS',
                      audit_followup=dict(rounds=0),
                      run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
        write(work / 'fifa-bench-verdict.json', dict(report=report, outcome=outcome))
        receipt('club-fifa-bench-verified', minutes_recovered=outcome['supplemented'], unbound=outcome['unbound'])
        return report, candidate, matrix
    payloads = read(retained / 'club-fixtures-input.json')
    counts = Counter()
    results = []
    with closing(sqlite3.connect(candidate)) as db, db:
        db.row_factory = sqlite3.Row
        for config in payloads.get('batches') or [payloads]:
            delta, detail = apply_club_fixtures(db, config, service, unit)
            counts.update(delta)
            results.extend(detail)
            replay, _ = apply_club_fixtures(db, config, service, unit)
            if any(replay.values()):
                raise ValueError('RETAINED_CLUB_FIXTURE_NOT_IDEMPOTENT')
        if dict(counts) != request['expected_increment']:
            raise ValueError('RETAINED_CLUB_FIXTURE_INCREMENT_DIFFERS')
    inspect(candidate)
    matrix = refresh_matrix(matrix, candidate)
    report = dict(mode='RETAINED_CLUB_FIXTURE', status='VERIFIED_CANONICAL_CLUB_INCREMENT', unit=request['unit'],
                  accepted=sum(r['data_accepted'] for r in matrix['units']),
                  source_ready=sum(r['source_ready'] for r in matrix['units']),
                  counts=dict(new_matches=counts['new_matches'], new_player_match_rows=counts['new_player_match_rows'],
                              new_national_matches=0, new_national_player_rows=0, minutes_recovered=0),
                  new_numeric_rows=counts['numeric_rows'], unresolved_on_new_fixtures=[
                      dict(match=r['canonical_match'], count=len(r['unresolved_provider_players'])) for r in results
                      if r['unresolved_provider_players']],
                  source_requests=0, ordinary_export='PASS', audit_followup=dict(rounds=0),
                  run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    write(work / 'club-fixture-verdict.json', dict(report=report, fixtures=results))
    receipt('club-fixture-verified', new_matches=counts['new_matches'], new_rows=counts['new_player_match_rows'],
            numeric_rows=counts['numeric_rows'])
    return report, candidate, matrix


def replay_retained_club(store, handoff, request, matrix, checkpoint, work, receipt):
    """Reproduce numeric enrichments from archived, already scoped club packets."""
    candidate = local_path(read(checkpoint)['candidate'])
    baseline = handoff['database_sha256']
    if (sha(candidate) != baseline or any(candidate == ROOT / relative_path(snap['database'])
                                          for snap in handoff['accepted_snapshots'].values())):
        raise ValueError('CLUB_REPLAY_REQUIRES_DISPOSABLE_BASE')
    archive = work / 'retained-club-evidence.tar.gz'
    download(store, request['retained_club_evidence'], archive)
    extracted = work / 'club-replay-evidence'
    extracted.mkdir()
    with tarfile.open(archive) as package:
        for item in package:
            path = PurePosixPath(item.name)
            if (path.is_absolute() or '..' in path.parts or not (item.isfile() or item.isdir())
                    or path.parts[0] not in {'club-obligation-receipt.json', 'artifacts', 'bodies'}):
                raise ValueError('INVALID_CLUB_REPLAY_MEMBER')
            package.extract(item, extracted, filter='data')
    retained = read(extracted / 'club-obligation-receipt.json')
    if retained['candidate_sha256'] != baseline:
        raise ValueError('CLUB_REPLAY_BASE_CHANGED')
    service = SourceService(EvidenceStore(extracted), 'historical-archived-club-obligations', set())
    actual = []
    with closing(sqlite3.connect(candidate)) as db:
        db.row_factory = sqlite3.Row
        for on, packets in sorted(retained['packet_groups'].items()):
            for packet in packets:
                if packet['domain'] != 'CLUB' or packet['artifact']['request']['policy'] != 'ARCHIVE_ONLY':
                    raise ValueError('RETAINED_CLUB_PACKET_REQUIRED')
                match = db.execute('SELECT local_date FROM matches WHERE match_id=?',
                                   (packet['match_id'],)).fetchone()
                if not match or match[0] != on:
                    raise ValueError('RETAINED_CLUB_MATCH_SCOPE_DIFFERS')
            actual.extend(adjudicate_packets(db, packets, service, on))
    fields = ('club_id', 'match_id', 'player_id', 'participation_status', 'minutes')
    def changes(decisions):
        return Counter((item['result']['state'], *(item['result']['after'][field] for field in fields))
                       for item in decisions
                       if item.get('result', {}).get('state') in {'RECORDED_NEW', 'SUPPLEMENTED_UNKNOWN'})
    facts = changes(actual)
    if not facts or facts != changes(retained['decisions']):
        raise ValueError('CLUB_REPLAY_FACTS_DIFFER')
    inspect(candidate)
    matrix = refresh_matrix(matrix, candidate)
    new_rows = sum(n for key,n in facts.items() if key[0] == 'RECORDED_NEW')
    total = sum(facts.values()) - new_rows
    report = dict(mode='RETAINED_CLUB_OBLIGATIONS', status='VERIFIED_CANONICAL_MINUTE_INCREMENT',
                  accepted=sum(row['data_accepted'] for row in matrix['units']),
                  source_ready=sum(row['source_ready'] for row in matrix['units']),
                  counts=dict(new_matches=0, new_player_match_rows=new_rows, new_national_matches=0,
                              new_national_player_rows=0, minutes_recovered=total),
                  source_requests=0, ordinary_export='PASS', audit_followup=dict(rounds=0),
                  club_minutes={club:sum(n for key,n in facts.items() if key[1]==club and key[0]=='SUPPLEMENTED_UNKNOWN')
                                for club in sorted({key[1] for key in facts})},
                  run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    write(work / 'club-replay-verdict.json', dict(report=report, decisions=actual))
    receipt('club-obligations-verified', new_minutes=total, new_club_player_rows=new_rows)
    return report, candidate, matrix



def verify_foundation(store, request, row, candidate, work):
    """Run the retained source certificate against the exact candidate facts."""
    archive = download(store, request['foundation_evidence'], work / 'foundation-evidence.tar.gz')
    retained = work / 'foundation-sources'
    retained.mkdir()
    with tarfile.open(archive) as package:
        for entry in package:
            path = PurePosixPath(entry.name)
            if (path.is_absolute() or '..' in path.parts or not (entry.isfile() or entry.isdir())
                    or path.parts[0] not in {'foundation-input.json', 'bodies'}):
                raise ValueError('INVALID_FOUNDATION_SCOPE_ARCHIVE')
            package.extract(entry, retained, filter='data')
    service = SourceService(EvidenceStore(retained), 'historical-foundation-certification', set(), max_calls=0)
    verdict = certify_foundation(candidate, row, read(retained / 'foundation-input.json'), service)
    freeze = verdict['population']
    if freeze['freeze_sha256'] != request['expected_freeze_sha256']:
        raise ValueError('FOUNDATION_FREEZE_INDEPENDENT_REPLAY_DIFFERS')
    return admit_foundation(request,row,verdict,candidate)


def admit_foundation(request,row,verdict,candidate):
    freeze=verdict['population']
    count = len(verdict['fixtures'])
    row.update(source_ready=True, canonical_matches=count, fixture_catalogue_completion=f'PASS / VERIFIED: {count} competitive fixtures',
               xi_bench=f'Verified {count}/{count} complete XI and bench inputs',
               canonical_scope='VERIFIED_COMPETITIVE_CATALOGUE;CANONICAL_FIXTURES_HAVE_KICKOFF',
               verification_scope='INDEPENDENT_CLOUD_REPLAY', canonical_player_rows=verdict['club_player_rows'],
               numeric_minutes=verdict['club_player_rows'], unknown_minutes=0,
               remaining_identity_minutes='All club records have numeric minutes. National scope and whole-unit audit remain open.',
               acceptance_assessment='APPLICABLE_NATIONAL_SCOPE_AND_UNIT_VERDICT_REQUIRED',
               next_action='Verify applicable national coverage and complete R1–R6 and whole-unit acceptance',
               next_action_priority=1)
    report = dict(unit=request['unit'], status='SOURCE_READY_INDEPENDENT_REPLAY_PASS', matches=count,
                  competitions=verdict['competitions'], club_player_rows=verdict['club_player_rows'],
                  frozen_players=len(freeze['player_ids']), freeze_sha256=freeze['freeze_sha256'],
                  database_sha256=sha(candidate), evidence=request['foundation_evidence'],
                  run=f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    return report, verdict


def next_review(request, report, prior, eligible, verified):
    """One bounded follow-on job, only for changed inputs after measured progress."""
    queue = request.get('next_review_units', [])
    if not queue or request.get('continuation_of'):
        return []
    if (not isinstance(queue, list) or len(queue) > 3 or len(set(queue)) != len(queue)
            or not set(queue) <= eligible - set(report['audits'])):
        raise ValueError('INVALID_FOLLOWUP_SCOPE')
    advanced = False
    for key, result in report['audits'].items():
        metrics = result['audit'].get('metrics', {})
        if not result.get('audit_sha256') or metrics.get('conflicts', 1):
            return []
        if prior.get(key) is not None and metrics['source_work_required'] < prior[key]:
            advanced = True
    if not advanced:
        return []
    return [k for k in queue if verified.get(k, {}).get('database_sha256') != report['database']
            or verified[k].get('code') != report['code']]


def reconcile_units(store, handoff, request, matrix, candidate, config, work, receipt, parent):
    """Recount the authoritative snapshots and audit open scopes without promoting partial facts."""
    from ops.cloud.historical_batch import recount
    snapshots = handoff['accepted_snapshots']
    rows = {f'{r["club_id"]}:{r["unit"]}': r for r in matrix['units']}
    if len(rows) != handoff['total'] or set(snapshots) != {k for k,r in rows.items() if r['data_accepted']}:
        raise ValueError('MATRIX_ACCEPTED_SET_MISMATCH')
    eligible = {k for k,r in rows.items() if r['source_ready'] and not r['data_accepted']}
    targets = request['retained_audit_units']
    if len(set(targets)) != len(targets) or not 1 <= len(targets) <= 3 or not set(targets) <= eligible:
        raise ValueError('REVIEW_SCOPE_INVALID')
    if sha(candidate) != handoff['database_sha256']:
        raise ValueError('REVIEW_CANDIDATE_CHANGED')
    def private(path):
        file = store.api('GET', store.base + '/contents/' + path + '?ref=' + parent)
        return json.loads(store.read_content(file))
    freeze_path = handoff['workstream_checkpoint']['foundation_freezes']
    index = private(freeze_path)
    indexed = {**private(handoff['workstream_checkpoint']['audit']['recovered_frozen_inputs'])['units'],
               **index['units']}
    action = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    report = dict(code=request['code_commit'], parent=parent, action=action, database=handoff['database_sha256'],
                  units={}, audits={}, corrected=[], recovered=[], open_inputs={})
    records = {}
    folder = 'reports/historical/' + os.environ['GITHUB_RUN_ID']
    if request.get('continuation_of'):
        folder += '/continuation' + os.environ.get('HIST_BATCH','')
    prior = {k: rows[k].get('audit_execution', {}).get('metrics', {}).get('source_work_required')
             for k in targets}
    proof_file = handoff['workstream_checkpoint']['audit'].get('registration_source')
    supplement = private(proof_file) if proof_file else {}
    for key, row in rows.items():
        snapshot = snapshots.get(key)
        db = ROOT / relative_path(snapshot['database']) if snapshot else candidate
        old = row.get('club_competition_coverage')
        if not recount(db, row):
            raise ValueError('REVIEW_EMPTY_SCOPE:' + key)
        if old != row['club_competition_coverage']:
            report['corrected'].append(key)
        report['units'][key] = dict(source_ready=row['source_ready'], accepted=row['data_accepted'],
            sha256=snapshot['sha256'] if snapshot else report['database'], matches=row['canonical_matches'],
            rows=row['canonical_player_rows'], minutes=row['club_minutes'], unknown=row['unknown_minutes'],
            national_observed_rows=row['canonical_national_player_rows'],
            national_unknown=row['canonical_national_player_rows']-row['national_numeric_minutes'])
        if key not in eligible:
            continue
        scope = work / key.replace('/', '_').replace(':', '-')
        scope.mkdir()
        result = dict(audit={}, pending={'status': 'REQUIRES_VERIFIED_APPLICABILITY'})
        registrations = {}
        if supplement.get('unit') == key:
            from ops.cloud.historical_frozen_scope import verified_registrations
            cohort = read(ROOT / relative_path(supplement['cohorts']))
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as con:
                registrations = verified_registrations(con, indexed[key], cohort, supplement['source'])
        if key in targets:
            result, updated, _ = runtime_report(db, matrix, key, handoff, config, scope / 'review.json',
                                                request, receipt, targets.index(key)+1, frozen=indexed.get(key), registrations=registrations)
            if updated != db and registrations:
                raise ValueError('REVIEW_REGISTRATIONS_REQUIRE_ISOLATED_AUDIT')
            if updated != db:
                raise ValueError('REVIEW_NEEDS_SERIAL_CANDIDATE_COMMIT:' + key)
            result['run'] = action
            sync_delivery_matrix(matrix, result)
            report['audits'][key] = result
            if (scope / 'audit-private.json').exists():
                audit = read(scope / 'audit-private.json')
                result['path_review'] = classify_unperformed_paths(audit['resolutions'])
                detail = read(scope / 'audit-followup-private.json')
                records[folder + '/' + scope.name + '-followup.json'] = detail
                result['audit_sha256'] = sha(scope / 'audit-private.json')
        status = write_whole_unit_inputs(scope, key, db, matrix, config, result)
        inputs = read(ROOT / status['path'])
        entries = inputs['frozen_populations']
        if len(entries) == 1:
            freeze = read(ROOT / relative_path(entries[0]['path']))
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as con:
                ids = {str(v[0]) for v in con.execute(
                    'SELECT DISTINCT p.player_id FROM player_match_minutes p JOIN matches m USING(match_id) '
                    'WHERE p.club_id=? AND m.local_date>=? AND m.local_date<?', tuple(unit_window(row).values()))}
            if ids != set(map(str,freeze['player_ids'])):
                status['missing'].append('OBSERVED_ROSTER_RECONCILIATION')
            elif key not in indexed:
                index['units'][key] = freeze
                report['recovered'].append(key)
            elif indexed[key] != freeze:
                raise ValueError('REVIEW_FREEZE_CONFLICT')
            status['freeze_sha256'] = freeze['freeze_sha256']
            from ops.cloud.historical_frozen_scope import international_scope, verify_scope
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as con:
                con.row_factory = sqlite3.Row
                status['verified_sheets'] = len(verify_scope(con, freeze, unit_window(row)))
                national = international_scope(con, freeze, unit_window(row), registrations)
                national['review_registrations'] = registrations
                status['observed_cohorts'] = national['cohorts']
                records[folder + '/' + scope.name + '-national.json'] = national
                if national['pending']:
                    status['missing'].append('DATED_MEMBERSHIP_OR_MINUTES')
                if sum(national['cohorts'].values()) != row['canonical_national_player_rows']:
                    raise ValueError('NATIONAL_INPUT_CARDINALITY_MISMATCH')
        elif key in indexed:
            status['index_conflict'] = True
        status['national_scope'] = row.get('national_coverage')
        status.pop('path')
        report['open_inputs'][key] = status
    matrix_bytes = (json.dumps(matrix, ensure_ascii=False, indent=2) + '\n').encode()
    handoff['matrix_file']['sha256'] = hashlib.sha256(matrix_bytes).hexdigest()
    summary = folder + '/review.json'
    checkpoint = handoff['workstream_checkpoint']['audit']
    checkpoint.update(ready_units=sorted(eligible), latest_review=summary, review_action=action)
    verified = checkpoint.setdefault('verified_reviews', {})
    for key, result in report['audits'].items():
        if result.get('audit_sha256'):
            verified[key] = dict(path=summary, audit_sha256=result['audit_sha256'],
                                 database_sha256=report['database'], code=report['code'])
    follow = next_review(request, report, prior, eligible, verified)
    report['next_units'] = follow
    checkpoint['next_review_units'] = follow
    handoff['next_action']['review'] = summary
    marker = private('HANDOFF_READY')
    marker.update(actions_url=action, expected_parent=parent)
    records.update({summary:report, 'historical-handoff.json':handoff, freeze_path:index, 'HANDOFF_READY':marker})
    published = store.publish_foundation_receipt(parent, matrix_bytes, records)
    if follow:
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print('verified_head=' + published, file=output)
    receipt('matrix-readback', checked=len(rows), recovered=report['recovered'], corrected=report['corrected'])


def publish_foundation(store, handoff, request, matrix, checkpoint, work, receipt, parent):
    """Advance the matrix and freeze binding while retaining the verified database asset."""
    key = request['unit']
    row = next(row for row in matrix['units'] if f'{row["club_id"]}:{row["unit"]}' == key)
    candidate = local_path(read(checkpoint)['candidate'])
    if row['source_ready'] or row['data_accepted'] or sha(candidate) != handoff['database_sha256']:
        raise ValueError('FOUNDATION_PROMOTION_REQUIRES_EXACT_OPEN_UNIT')
    report, verdict = verify_foundation(store, request, row, candidate, work)
    freeze = verdict['population']
    report.update(source_ready=sum(r['source_ready'] for r in matrix['units']),
                  accepted=sum(r['data_accepted'] for r in matrix['units']))
    freeze_path = 'historical-foundation-freezes.json'
    freeze_file = store.api('GET', store.base + '/contents/' + freeze_path + '?ref=' + parent, allow404=True)
    freezes = json.loads(store.read_content(freeze_file)) if freeze_file else {'units': {}}
    if key in freezes['units']:
        raise ValueError('FOUNDATION_FREEZE_ALREADY_REGISTERED')
    freezes['units'][key] = freeze
    matrix_bytes = (json.dumps(matrix, ensure_ascii=False, indent=2) + '\n').encode()
    handoff.update(source_ready=report['source_ready'], latest_foundation_acceptance=report,
                   matrix_file=dict(path='HISTORICAL_UNIT_MATRIX.json', sha256=hashlib.sha256(matrix_bytes).hexdigest()))
    handoff['workstream_checkpoint'] = dict(handoff.get('workstream_checkpoint', {}), foundation_freezes=freeze_path)
    path = store.base + '/contents/HANDOFF_READY?ref=' + parent
    marker = json.loads(base64.b64decode(store.api('GET', path)['content']))
    marker.update(source_ready=report['source_ready'], actions_url=report['run'], expected_parent=parent)
    store.publish_foundation_receipt(parent, matrix_bytes, {
        'historical-handoff.json': handoff, freeze_path: freezes, 'HANDOFF_READY': marker,
        'historical-foundation-acceptance.json': dict(report, fixtures=verdict['fixtures'])})
    receipt('foundation-promotion-verified', source_ready=report['source_ready'],
            matches=report['matches'], frozen=len(freeze['player_ids']), freeze_sha256=freeze['freeze_sha256'])


def publication_workspace(temp, db_bytes, disk_free, ram_free, shm_free):
    """Reserve for the gzip, its full download, a second SQLite and a bounded delta."""
    reserve=db_bytes+512*1024**2
    if disk_free>=reserve:return temp
    if shm_free>=reserve and ram_free>=reserve+768*1024**2:
        return Path('/dev/shm')
    raise ValueError('HISTORICAL_PUBLISH_CAPACITY_INSUFFICIENT')


def publication_path(temp,candidate):
    import tempfile
    shared=Path('/dev/shm')
    avail=0
    if shared.is_dir() and os.access(shared,os.W_OK) and Path('/proc/meminfo').is_file():
        m=re.search(r'^MemAvailable:\s+(\d+) kB',Path('/proc/meminfo').read_text(),re.M)
        if m:avail=int(m[1])*1024
    location=publication_workspace(temp,candidate.stat().st_size,shutil.disk_usage(temp).free,avail,
                                   shutil.disk_usage(shared).free if avail else 0)
    if location!=temp:
        # Only on the existing ephemeral Actions host. Never move or remove a restore asset.
        if os.environ.get('GITHUB_ACTIONS')!='true':raise ValueError('EPHEMERAL_ACTIONS_REQUIRED')
        location=Path(tempfile.mkdtemp(prefix='historical-verify-',dir=location))
    return location/'candidate.sqlite.gz'


def retained_path(entry_path, name, error):
    # Both local and hosted callers supply the handoff FILE, never a directory.
    if not entry_path.is_file() or entry_path.is_symlink():
        raise ValueError('RETAINED_HANDOFF_FILE_REQUIRED')
    base = entry_path.parent.resolve()
    if not isinstance(name, str) or not name or Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError(error)
    source = base / name
    if source.resolve() != source or not source.is_file():
        raise ValueError(error)
    return source


def retained_inputs(handoff, entry_path, request):
    track = handoff.get('workstream_checkpoint', {})
    audit = track.get('audit', {})
    freezes = {}
    for name in (audit.get('recovered_frozen_inputs'), track.get('foundation_freezes')):
        if not name:
            continue
        path = retained_path(entry_path, name, 'RECOVERED_FREEZE_INPUT_PATH_INVALID')
        units = read(path)['units']
        if not isinstance(units, dict) or not units:
            raise ValueError('RECOVERED_FREEZE_INPUT_EMPTY')
        for freeze in units.values():
            fingerprint = freeze.get('freeze_sha256')
            if (freeze.get('observed_population_accepted') is not True
                    or fingerprint != digest({k: v for k, v in freeze.items() if k != 'freeze_sha256'})):
                raise ValueError('RECOVERED_FREEZE_FINGERPRINT_MISMATCH')
            freezes[fingerprint] = freeze
    calendar = None
    name = request.get('calendar_input') or audit.get('calendar_input')
    if name:
        path = retained_path(entry_path, name, 'RETAINED_CALENDAR_INPUT_PATH_INVALID')
        material = read(path)
        url = 'https://inside.fifa.com/tournament-organisation/international-match-calendars'
        raw = base64.b64decode(material['body_base64'], validate=True)
        if material['url'] != url or hashlib.sha256(raw).hexdigest() != material['sha256']:
            raise ValueError('RETAINED_CALENDAR_FINGERPRINT_MISMATCH')
        datetime.datetime.fromisoformat(material['observed_at'])
        calendar = (material['sha256'],raw,material['observed_at'])
    return freezes,calendar


def install_retained_inputs(handoff, entry_path, request, config):
    freezes,calendar = retained_inputs(handoff,entry_path,request)
    if freezes:
        root = ROOT / '.cloud' / 'recovered-observed-freezes'
        root.mkdir(exist_ok=True)
        for fingerprint,freeze in freezes.items():
            target = root / ('freeze-' + fingerprint + '.json')
            if target.exists() and read(target) != freeze:
                raise ValueError('RECOVERED_FREEZE_CONTENT_CONFLICT')
            if not target.exists():
                write(target, freeze)
    if calendar:
        token,raw,stamp = calendar
        path = ROOT / '.cloud' / ('fifa-calendar-' + token + '.response')
        if path.exists() and sha(path) != token:
            raise ValueError('RETAINED_CALENDAR_CONTENT_CONFLICT')
        if not path.exists():
            path.write_bytes(raw)
        config.update(calendar=str(path.relative_to(ROOT)), calendar_observed_at=stamp)


def run_delivery(request_path, entry_path, base_checkout):
    handoff, request = read(entry_path), read(request_path)
    if request.get('workload')=='player-v1':
        raise ValueError('USE_BOUND_LOCAL_JOURNAL')
    ref = handoff['data_ref']
    repository = os.environ['GITHUB_REPOSITORY']
    parent = os.environ['GITHUB_SHA']
    follow_head = os.environ.get('HISTORICAL_VERIFIED_HEAD')
    automatic=request.get('matrix_mode')=='AUTONOMOUS'
    if automatic:
        from ops.cloud.historical_controller import has_pending
    if follow_head and automatic:
        marker=read(entry_path.parent/'HANDOFF_READY')
        state=handoff['workstream_checkpoint']['autonomous']
        prev=subprocess.check_output(['git','rev-parse','HEAD^'],cwd=entry_path.parent,text=True).strip()
        if (state['epoch']!=os.environ['GITHUB_RUN_ID'] or not has_pending(state)
                or marker['expected_parent']!=prev or marker['actions_url'].split('/')[-1]!=state['epoch']
                or state['source_sha256']!=handoff['database_sha256']):
            raise StaleWriter('AUTONOMOUS_PARENT_CHANGED')
        parent=follow_head
        request=dict(request,expected_parent=prev,database_sha256=state['source_sha256'],
                     continuation_of=prev)
    elif follow_head:
        marker = read(entry_path.parent / 'HANDOFF_READY')
        tasks = handoff['workstream_checkpoint']['audit']['next_review_units']
        if (not tasks or os.environ['GITHUB_EVENT_NAME'] != 'push'
                or request.get('probe') != 'matrix-review' or not set(tasks) <= set(request['next_review_units'])
                or marker['expected_parent'] != parent or marker['actions_url'].split('/')[-1] != os.environ['GITHUB_RUN_ID']
                or subprocess.check_output(['git','rev-parse','HEAD^'],cwd=entry_path.parent,text=True).strip()!=parent
                or subprocess.check_output(['git','rev-parse','HEAD'],cwd=entry_path.parent,text=True).strip()!=follow_head):
            raise StaleWriter('HISTORICAL_CONTINUATION_MISMATCH')
        request = dict(mode='deliver', probe='matrix-review', expected_parent=follow_head,
                       continuation_of=parent, unit=tasks[0], retained_audit_units=tasks,
                       database_sha256=handoff['database_sha256'],code_commit=request['code_commit'])
        parent = follow_head
    if (repository != 'Strange-Noah/Futograma-data' or not ref.startswith('codex/historical-')
            or os.environ['GITHUB_REF'] != 'refs/heads/' + ref):
        raise ValueError('ISOLATED_HISTORICAL_RUNNER_REQUIRED')
    store = HistoricalStore(repository, os.environ['GH_TOKEN'], ref)
    head, pointer = store.head()
    if head != parent or request['database_sha256'] != pointer['current']['database']['sha256'] or (
            request['database_sha256'] != handoff['database_sha256']):
        raise StaleWriter('HISTORICAL_REQUEST_PARENT_MISMATCH')
    code = subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip()
    if request['code_commit'] != code:
        raise ValueError('HISTORICAL_REQUEST_CODE_MISMATCH')
    temp = Path(os.environ['RUNNER_TEMP']) / 'historical-delivery'
    temp.mkdir(exist_ok=False)
    receipt = DeliveryReceipt(store, pointer['current']['release_id'], temp, dict(request,unit='automatic') if automatic else request,
                              handoff['evidence_asset']['size'])
    if follow_head:
        receipt.number = 1000 * int(os.environ.get("HIST_BATCH","1"))
    receipt('restore-start', evidence_bytes=handoff['evidence_asset']['size'])
    observers = None
    if automatic and request.get('workload')=='player-v1':
        from ops.cloud.historical_workload.engine import stream_observers
        observers = stream_observers(handoff,temp)
    verified, adopted = stage(store, handoff, base_checkout, temp, automatic, observers)
    receipt('restore-done', evidence_files=verified['evidence_files'], streamed_snapshots=sum(k.endswith('.sqlite') and '/batch-' not in k for k in verified.get('streamed',{})),
            archived_trials=sum('/batch-' in k and k.endswith('.sqlite') for k in verified.get('streamed',{})),
            streamed_transport=sum(k.endswith('.tar.gz') for k in verified.get('streamed',{})),
            shared_bytes=verified.get('shared_bytes',0),transport_bytes=verified.get('transport_bytes',0),
            largest_assets=verified.get('largest_assets',[]))
    if verified['data_commit'] != parent:
        raise StaleWriter('HISTORICAL_RESTORE_PARENT_MISMATCH')
    config_path = ROOT / relative_path(handoff['runner_config'])
    checkpoint = ROOT / relative_path(handoff['checkpoint'])
    matrix_path = ROOT / relative_path(handoff['matrix'])
    if automatic:
        if request.get('sources') or request.get('rebuild_from_previous_sha256') or request.get('expected_increment'):
            raise ValueError('AUTONOMOUS_INPUT_CONFLICT')
        if request.get('probe'):raise ValueError('AUTOMATIC_REPLAY_CONFLICT')
    key = request.get('unit')
    if not automatic and not re.fullmatch(r'\d+:\d{4}/\d{2}-H[12]', key):
        raise ValueError('INVALID_HISTORICAL_UNIT')
    state_before = read(checkpoint)
    rebuild_sha = request.get('rebuild_from_previous_sha256')
    if rebuild_sha:
        previous = pointer.get('previous')
        if not previous or previous['database']['sha256'] != rebuild_sha:
            raise ValueError('REBUILD_REQUIRES_EXACT_VERIFIED_PREVIOUS_DATABASE')
        candidate = Path(state_before['candidate']).resolve()
        if any(candidate == ROOT / relative_path(snap['database']) for snap in handoff['accepted_snapshots'].values()):
            raise ValueError('ACCEPTED_SNAPSHOT_IMMUTABLE')
        restored = temp / 'historical-rebuild.sqlite'
        previous_head, _ = store.restore(restored, previous=True)
        if previous_head != parent or sha(restored) != rebuild_sha:
            raise ValueError('REBUILD_PREVIOUS_DATABASE_HASH_MISMATCH')
        os.replace(restored, candidate)
        Path(str(restored) + '.download.gz').unlink()
        write(matrix_path, refresh_matrix(read(matrix_path), candidate))
        receipt('rebuild-restored', database_sha256=rebuild_sha)
    config = read(config_path)
    install_retained_inputs(handoff, entry_path, request, config)
    work = checkpoint.parent / ('delivery-' + os.environ['GITHUB_RUN_ID'] + ('-review-'+os.environ['HIST_BATCH'] if automatic and follow_head else ''))
    work.mkdir()
    matrix = read(matrix_path)
    if request.get('probe') == 'matrix-review':
        if rebuild_sha or adopted or request.get('sources'):
            raise ValueError('REVIEW_REQUIRES_VERIFIED_SHARED_BASE')
        reconcile_units(store, handoff, request, matrix, local_path(state_before['candidate']),
                        config, work, receipt, parent)
        return
    if request.get('probe') == 'foundation-acceptance':
        if rebuild_sha or request.get('sources'):
            raise ValueError('FOUNDATION_ACCEPTANCE_REQUIRES_STANDARD_SCOPE')
        publish_foundation(store, handoff, request, matrix, checkpoint, work, receipt, parent)
        return
    if request.get('probe') == 'foundation-hops':
        if rebuild_sha or request.get('sources'):
            raise ValueError('FOUNDATION_HOPS_REQUIRES_VERIFIED_SHARED_BASE')
        capture_foundation_hops(work, handoff, matrix, checkpoint, store, receipt,
                                request.get('hop_limit', 12), request.get('prior_hop_evidence', ()))
        targets = request.get('retained_audit_units', [])
        eligible = {f"{row['club_id']}:{row['unit']}" for row in matrix['units']
                    if row['source_ready'] and not row['data_accepted']}
        if len(targets) != len(set(targets)) or not set(targets) <= eligible:
            raise ValueError('RETAINED_AUDIT_REQUIRES_OPEN_SOURCE_READY_UNIT')
        for target in targets:
            unit_work = work / ('audit-' + target.replace(':', '-').replace('/', '_'))
            unit_work.mkdir()
            audited = dict(request, probe='retained-audit', unit=target)
            run_unit(audited, target, handoff, repository, config_path, config, checkpoint,
                     matrix_path, state_before, None, adopted, unit_work, temp, receipt)
        return
    if request.get('probe') == 'foundation-source-checkpoint':
        if rebuild_sha or request.get('sources'):
            raise ValueError('FOUNDATION_SOURCE_CAPTURE_REQUIRES_STANDARD_SCOPE')
        acquire_foundation_checkpoint(work, handoff, config, matrix, checkpoint, store, receipt)
        return
    if request.get('probe') == 'accepted-static':
        if rebuild_sha or request.get('sources'):
            raise ValueError('STATIC_PROJECTION_MUST_USE_EXACT_ACCEPTED_INPUTS')
        status = handoff.get('workstream_checkpoint', {}).get('static', {})
        selected = sorted(set(request.get('static_units', status.get('pending', {}))) - set(status.get('units', [])))
        if not selected:
            receipt('static-no-pending-units')
            return
        projection = publish_static(store, handoff, config, matrix, work, receipt, selected,
                                    request.get('recovered_frozen_inputs'))
        revised = update_static_progress(status, projection)
        if store.head()[0] != parent:
            raise StaleWriter('STATIC_DELIVERY_HANDOFF_PARENT_MOVED')
        path = store.base + '/contents/historical-handoff.json'
        previous = store.api('GET', path + '?ref=' + parent)
        handoff['workstream_checkpoint'] = dict(handoff.get('workstream_checkpoint', {}), static=revised)
        content = (json.dumps(handoff, ensure_ascii=False, indent=2) + '\n').encode()
        updated = store.api('PUT', path, dict(branch=store.ref, sha=previous['sha'],
                         message='Record independently verified static delivery retry',
                         content=base64.b64encode(content).decode()))
        actual = store.api('GET', path + '?ref=' + updated['commit']['sha'])
        if base64.b64decode(actual['content']) != content:
            raise ValueError('STATIC_DELIVERY_HANDOFF_READBACK_MISMATCH')
        return
    if request.get('probe') == 'acceptance-input-inventory':
        if rebuild_sha or request.get('sources'):
            raise ValueError('INPUT_INVENTORY_MUST_BE_READ_ONLY')
        inventory = acceptance_input_inventory(handoff, config, matrix)
        eligible = {f'{row["club_id"]}:{row["unit"]}': row for row in matrix['units']
                    if row['source_ready'] and not row['data_accepted']}
        recovered = {}
        candidate_sha = sha(ROOT / relative_path(matrix['candidate']))
        for unit_key, freeze in request.get('recovered_frozen_inputs', {}).items():
            if unit_key not in eligible:
                raise ValueError('RECOVERED_FREEZE_REQUIRES_OPEN_SOURCE_READY_UNIT')
            unit = unit_window(eligible[unit_key])
            if (freeze.get('observed_population_accepted') is not True
                    or not freeze.get('player_ids')
                    or any(freeze.get('unit', {}).get(k) != v for k, v in unit.items())
                    or freeze.get('freeze_sha256') != digest(
                        {k: v for k, v in freeze.items() if k != 'freeze_sha256'})):
                raise ValueError('RECOVERED_FREEZE_FINGERPRINT_MISMATCH')
            recovered[unit_key] = dict(
                fingerprint=freeze['freeze_sha256'], players=len(freeze['player_ids']),
                candidate_sha256=candidate_sha,
                approved_plan_present=unit_key in config.get('unit_plans', {}))
        receipt('acceptance-input-inventory', **inventory, recovered_observed_freezes=recovered)
        return
    workload = automatic and request.get('workload') == 'player-v1'
    if request.get('workload') and not workload:
        raise ValueError('UNKNOWN_WORKLOAD_PIPELINE')
    extra_records = {}
    if automatic:
        from ops.cloud.historical_autonomy import apply,exercise_static
        report,candidate,matrix=apply(store,handoff,work,entry_path.parent,checkpoint,config,matrix,receipt,parent,
                 fault=request.get('interrupt_after')=='ACQUIRE_SOURCE' and not follow_head,max_jobs=request.get('max_jobs',4))
        if request.get('static_regression') and not follow_head:
            regression=temp/'isolated-replay'
            regression.mkdir()
            try:
                report['static_regression']=exercise_static(store,handoff,config,matrix,regression,receipt)
            except (ValueError,KeyError,URLError,OSError,UploadFailed) as error:
                report['static_regression']=dict(status='RETRY_STATIC_ONLY',error=str(error)[:180])
                receipt('regression-hold',reason=type(error).__name__)

        reports=[report]
        write(matrix_path,matrix)
    elif request.get('matrix_mode') == 'SERIAL_RETAINED_BENCH':
        tasks = request['tasks']
        if (not 1 <= len(tasks) <= 4 or len({item['unit'] for item in tasks}) != len(tasks)
                or request['unit'] != tasks[0]['unit'] or adopted or rebuild_sha or request.get('sources')
                or any(item['matrix_mode'] != 'RETAINED_CLUB_BENCH_REPORT'
                       or item['expected_increment']['supplemented'] <= 0 for item in tasks)):
            raise ValueError('INVALID_RETAINED_BENCH_BATCH')
        reports = []
        previous = handoff['database_sha256']
        for number, task in enumerate(tasks):
            if store.head()[0] != parent:
                raise StaleWriter('HISTORICAL_BATCH_PARENT_MOVED')
            folder = work / f'retained-{number}'
            folder.mkdir()
            result, candidate, matrix = replay_retained_club_fixtures(
                store, dict(handoff, database_sha256=previous), task, matrix, checkpoint, folder, receipt)
            after = sha(candidate)
            if previous == after or not result['counts']['minutes_recovered']:
                raise ValueError('NO_VERIFIED_BENCH_INCREMENT')
            result.update(input_sha256=previous, output_sha256=after, evidence=task['retained_club_fixture'])
            previous = after
            reports.append(result)
            write(folder / 'verified.json', result)
        report = dict(reports[-1], mode=request['matrix_mode'], units=reports,
                      counts={field:sum(r['counts'][field] for r in reports) for field in reports[0]['counts']})
        report.pop('input_sha256')
        report.pop('evidence')
        report.pop('unit')
        write(matrix_path, matrix)
        write(work / 'scope.json', report)
    elif request.get('matrix_mode') in {'RETAINED_CLUB_FIXTURE', 'RETAINED_CLUB_BENCH_REPORT'}:
        if rebuild_sha or request.get('probe') or request.get('sources'):
            raise ValueError('CLUB_FIXTURE_REPLAY_REQUIRES_STANDARD_SCOPE')
        report, candidate, matrix = replay_retained_club_fixtures(
            store, handoff, request, matrix, checkpoint, work, receipt)
        write(matrix_path, matrix)
        reports = [report]
    elif request.get('matrix_mode') == 'RETAINED_CLUB_OBLIGATIONS':
        if rebuild_sha or request.get('probe') or request.get('sources'):
            raise ValueError('CLUB_REPLAY_REQUIRES_STANDARD_SCOPE')
        report, candidate, matrix = replay_retained_club(
            store, handoff, request, matrix, checkpoint, work, receipt)
        if request.get('foundation_evidence'):
            row = next(row for row in matrix['units'] if f'{row["club_id"]}:{row["unit"]}' == request['unit'])
            if row['source_ready'] or row['data_accepted']:
                raise ValueError('FOUNDATION_PROMOTION_REQUIRES_EXACT_OPEN_UNIT')
            foundation, verdict = verify_foundation(store, request, row, candidate, work)
            report['source_ready'] = sum(row['source_ready'] for row in matrix['units'])
            foundation.update(source_ready=report['source_ready'], accepted=report['accepted'])
            report['foundation_acceptance'] = dict(foundation, fixtures=verdict['fixtures'])
            write(work / 'observed-population-freeze.json', verdict['population'])
            write(work / 'foundation-acceptance.json', report['foundation_acceptance'])
            receipt('foundation-promotion-verified', source_ready=report['source_ready'],
                    matches=foundation['matches'], frozen=foundation['frozen_players'])
        write(matrix_path, matrix)
        reports = [report]
    elif request.get('matrix_mode') == 'RETAINED_NATIONAL_FIXTURE':
        if rebuild_sha or request.get('probe') or request.get('sources'):
            raise ValueError('NATIONAL_FIXTURE_REPLAY_REQUIRES_STANDARD_SCOPE')
        report, candidate, matrix = replay_retained_national_fixture(
            store, handoff, request, matrix, checkpoint, work, receipt, config)
        write(matrix_path, matrix)
        reports = [report]
    elif request.get('matrix_mode') == 'RETAINED_NATIONAL_OBLIGATION':
        if rebuild_sha or request.get('probe') or request.get('sources'):
            raise ValueError('NATIONAL_REPLAY_REQUIRES_STANDARD_SCOPE')
        report, candidate, matrix = replay_retained_national(
            store, handoff, request, matrix, checkpoint, work, receipt)
        write(matrix_path, matrix)
        reports = [report]
    elif request.get('matrix_mode') == 'RETAINED_FOUNDATION_MINUTES':
        if rebuild_sha or request.get('probe') or request.get('sources'):
            raise ValueError('BOUND_HOP_REPLAY_REQUIRES_STANDARD_SCOPE')
        report, candidate, matrix = replay_foundation_minutes(
            store, handoff, request, matrix, checkpoint, work, receipt)
        write(matrix_path, matrix)
        reports = [report]
    elif request.get('matrix_mode') == 'SOURCE_READY_FOUNDATIONS':
        if rebuild_sha or request.get('probe') or request.get('sources'):
            raise ValueError('FOUNDATION_DELIVERY_REQUIRES_STANDARD_CONTINUATION')
        report, candidate, matrix = run_foundations(
            work, handoff, config_path, config, checkpoint, matrix_path, state_before, receipt)
        reports = [report]
    else:
        sweep = request.get('matrix_mode') == 'OPEN_UNITS'
        if sweep and (rebuild_sha or request.get('probe')):
            raise ValueError('MATRIX_RUN_REQUIRES_STANDARD_CONTINUATION')
        cycle_path = checkpoint.parent / 'matrix-cycle.json'
        prior = read(cycle_path) if sweep and cycle_path.exists() else {}
        pending = set(prior.get('pending', ()))
        targets = matrix_targets(matrix, config, key) if sweep else [key]
        if pending:
            targets = [target for target in targets if target in pending] or targets
        if not targets:
            raise ValueError('NO_OPEN_HISTORICAL_UNIT')
        reports = []
        for index, target in enumerate(targets):
            # Deadline reserve for packaging and readback in the existing 35 minute job.
            if reports and time.monotonic() - receipt.start >= 23 * 60:
                receipt('matrix-checkpoint', completed=len(reports), pending=len(targets)-index)
                break
            scoped = dict(request)
            if target != key:
                for option in ('coverage_queries', 'sources', 'duration_certificates', 'selection_certificates',
                               'national_apply_dates', 'national_team_aliases', 'national_directory_urls'):
                    scoped.pop(option, None)
            unit_work = work / target.replace(':', '-').replace('/', '_') if sweep else work
            unit_work.mkdir(exist_ok=True)
            receipt.unit = target
            report, candidate, matrix = run_unit(scoped, target, handoff, repository, config_path, config,
                checkpoint, matrix_path, read(checkpoint), rebuild_sha, adopted, unit_work, temp, receipt)
            if report is None:
                return
            reports.append(report)
            receipt('unit-finished', outcome=report['state'],
                    source_work_required=report['audit'].get('metrics', {}).get('source_work_required'),
                    frozen=report['whole_unit_input_plan']['frozen_population_count'],
                    plan=report['whole_unit_input_plan']['approved_plan_present'])
            if sweep:
                write(cycle_path, dict(selected=targets, completed=[r['unit'] for r in reports],
                                       pending=targets[len(reports):]))
        report = reports[-1]
        if sweep:
            totals = Counter()
            for entry in reports:
                totals.update(entry['counts'])
            report = dict(report, matrix_cycle=dict(
                **read(cycle_path), counts=dict(totals),
                numeric_minutes=sum(r['new_national_numeric_minutes'] for r in reports),
                source_requests=sum(r['source_requests'] for r in reports),
                units={r['unit']: dict(metrics=r['audit'].get('metrics', {}),
                                       outcomes=r['audit'].get('resolution_states', {}),
                                       state=r['state'], counts=r['counts'],
                                       sources=r['source_requests'], plan=r['whole_unit_input_plan'])
                       for r in reports}))
            write(work / 'scope.json', report)
    batches = read(checkpoint)['batches'][len(state_before['batches']):]
    rounds = sum(r['audit_followup']['rounds'] for r in reports)
    if request.get('verify_frozen_inputs'):
        rebound = refresh_retained_unit_inputs(work / 'frozen-plan-refresh', matrix, config,
                                                candidate, checkpoint.parent)
        report['retained_plan_refresh'] = rebound
        write(matrix_path, matrix)
        write(work / 'scope.json', report)
        receipt('matrix-frozen-inputs', represented=len(rebound),
                frozen=sum(item['frozen_population_count'] for item in rebound.values()),
                approved_plans=sum(item['approved_plan_present'] for item in rebound.values()))
    # Keep every previously accepted independent reference and validate any new receipt.
    snapshots = dict(handoff['accepted_snapshots'])
    for row in matrix['units']:
        row_key = f'{row["club_id"]}:{row["unit"]}'
        if row['data_accepted'] and row_key not in snapshots:
            acceptance_receipt = Path(row['acceptance_receipt'])
            accepted = Path(row['accepted_candidate'])
            verdict = read(acceptance_receipt)
            if verdict.get('data_accepted') is not True or verdict.get('sqlite_sha256') != sha(accepted):
                raise ValueError('INVALID_NEW_UNIT_ACCEPTANCE')
            snapshots[row_key] = dict(receipt=str(acceptance_receipt.relative_to(ROOT)),
                                      database=str(accepted.relative_to(ROOT)),sha256=sha(accepted))
    if len(snapshots) != report['accepted']:
        raise ValueError('ACCUMULATED_ACCEPTANCE_COUNT_MISMATCH')
    static_status = dict(handoff.get('workstream_checkpoint', {}).get('static', {}))
    delivered = set(static_status.get('units', []))
    pending_static = set(static_status.get('pending', {}))
    static_targets = sorted((set(snapshots) | pending_static) - delivered)
    def deliver_static(selected):
        static_work=temp/('accepted-static-'+digest(selected)[:20])
        static_work.mkdir()
        try:
            projection = publish_static(store, dict(handoff, accepted_snapshots=snapshots),
                                        config, matrix, static_work, receipt, selected)
        except (OSError, RuntimeError, ValueError) as error:
            # Persist the accepted snapshot and retry only the downstream delivery.
            projection = dict(release=None, results={
                key: dict(status='STATIC_DELIVERY_RETRY_REQUIRED', reason=type(error).__name__)
                for key in selected})
            receipt('automatic-static-deferred', error_type=type(error).__name__)
        return projection
    if static_targets and not automatic:
        projection=deliver_static(static_targets)
        static_status=update_static_progress(static_status,projection)
        report['automatic_static']=projection
    if automatic and not workload:
        from ops.cloud.historical_controller import checkpoint_only,static_queue
        static_status=static_queue(handoff,static_status,snapshots,report,deliver_static)
        write(work/'scope.json',report)
        if report['input_sha256']==report['output_sha256'] and snapshots==handoff['accepted_snapshots']:
            receipt('control-checkpoint',phase=report['phase'])
            receipt.archive(work)
            state=handoff['workstream_checkpoint']['autonomous']
            folder='reports/historical/'+os.environ['GITHUB_RUN_ID']+'/control-'+os.environ.get('HIST_BATCH','0')
            records={'historical-autonomous-receipt.json':report}
            if report.get('promotions'):
                if report['source_ready']!=handoff['source_ready']+len(report['promotions']):
                    raise ValueError('FOUNDATION_INCREMENT_MISMATCH')
                handoff.update(source_ready=report['source_ready'],latest_foundation_acceptance=report['promotions'][-1])
                streams=handoff['workstream_checkpoint']
                streams['foundations'].update(source_ready=report['source_ready'],remaining_units=len(matrix['units'])-report['source_ready'],
                    status=f"SOURCE_READY_{report['source_ready']}_OF_{len(matrix['units'])}")
                registry=read(entry_path.parent/streams['foundation_freezes'])
                for promotion in report['promotions']:
                    unit=promotion['unit']
                    if unit in registry['units']:raise ValueError('DUPLICATE_FREEZE')
                    registry['units'][unit]=streams['promoted_freezes'][unit]
                    records[folder+'/foundation-'+promotion['freeze_sha256']+'.json']=promotion
                records[streams['foundation_freezes']]=registry
                records['historical-foundation-acceptance.json']=report['promotions'][-1]
            for name,checksum in state.get('sidecars',{}).items():
                if name not in ('directory.json','senior-directory.json','foundation-hop-receipt.json','scope-ledger.json','catalogues.json','coverage-obligations.json') or sha(work/name)!=checksum:
                    raise ValueError('CONTROL_RESPONSE_CHANGED')
                records[folder+'/'+name]=read(work/name)
            state['control_folder']=folder
            published=checkpoint_only(store,entry_path.parent,handoff,parent,matrix,records)
            if report['phase']=='RESOURCE_CHECKPOINT':
                with open(os.environ['GITHUB_OUTPUT'],'a')as output:print('verified_head='+published,file=output)
            return
    quality = inspect(candidate)
    export_pointer = dict(pointer, current=dict(pointer['current'], database=quality))
    export(candidate, temp / 'verified-output-export', parent, export_pointer, ROOT / 'web')
    if automatic:
        report['ordinary_export']='PASS'
        write(work/'scope.json',report)
    from ops.cloud.historical_layers import reserve
    reserve(candidate.stat().st_size//4,shutil.disk_usage(temp).free)
    receipt('bundle-start', batches=len(batches), rounds=rounds)
    receipt.archive(work)
    compressed = publication_path(temp,candidate)
    receipt('publish-reserve', db_bytes=candidate.stat().st_size, temporary_bytes=shutil.disk_usage(compressed.parent).free)
    pack(candidate, compressed)

    def evidence(retain):
        manifest = build_bundle(candidate, report, matrix, temp, retain, handoff)
        archive_record = read(manifest)['evidence_archive']
        receipt('bundle-done', added_bytes=archive_record['added_bytes'], archive_bytes=archive_record['size'], parts=len(archive_record['parts']))

    def companion(new, assets):
        manifest = temp / 'historical-manifest.json'
        archive_record = read(manifest)['evidence_archive']
        info = new['current']
        entry = dict(handoff, code_commit=code, database_version=info['version'],
                     database_sha256=info['database']['sha256'], release=info['tag'],
                     database_asset=assets[compressed.name], manifest_asset=assets[manifest.name],
                     evidence_asset=dict(name='historical-evidence.tar.gz', size=archive_record['size'],
                                         sha256=archive_record['sha256']),
                     evidence_assets=archive_record['parts'], accepted=report['accepted'],
                     source_ready=report['source_ready'], accepted_snapshots=snapshots,
                     latest_delivery=report,
                     cloud_acceptance=dict(status='ASSETS_AND_DATABASE_READBACK_PASS',
                                           path='historical-cloud-acceptance.json',action=report['run'],
                                           expected_parent=parent))
        if entry.get('historical_execution'):
            entry['historical_execution'].update(restore_commit=code)
        streams = entry.get('workstream_checkpoint', {})
        if 'foundations' in streams:
            streams['foundations'].update(candidate=info['version'], source_ready=report['source_ready'],
                remaining_units=len(matrix['units'])-report['source_ready'])
        if report.get('audit_sha256') and 'audit' in streams:
            streams['audit'].setdefault('verified_reviews',{})[report['unit']] = dict(
                path='historical-cloud-acceptance.json',action=report['run'],database_sha256=report['output_sha256'],
                code=code,audit_sha256=report['audit_sha256'])
        if report.get('foundation_acceptance'):
            entry['latest_foundation_acceptance'] = report['foundation_acceptance']
        if static_targets:
            entry['workstream_checkpoint'] = dict(handoff.get('workstream_checkpoint', {}), static=static_status)
        if adopted:
            entry['incorporated_evidence_checkpoint'] = handoff['latest_evidence_checkpoint']['release']
        matrix_bytes = (json.dumps(matrix,ensure_ascii=False,indent=2)+'\n').encode()
        entry['matrix_file'] = dict(path='HISTORICAL_UNIT_MATRIX.json',sha256=hashlib.sha256(matrix_bytes).hexdigest())
        marker = dict(status='HANDOFF_READY',entry='historical-handoff.json',
                      database_version=info['version'], database_sha256=info['database']['sha256'],
                      code_commit=code, expected_parent=parent, actions_url=report['run'],
                      accepted=report['accepted'],source_ready=report['source_ready'],total=len(matrix['units']))
        return {**extra_records, 'historical-handoff.json':entry,
                'historical-cloud-acceptance.json':report,
                'HISTORICAL_UNIT_MATRIX.json':matrix,
                'HANDOFF_READY':marker}

    receipt('publish-start')
    head, published = store.publish(candidate, compressed, parent, code,
                                    evidence=evidence, companion=companion)
    if (automatic and handoff['workstream_checkpoint'].get('autonomous',{}).get('epoch')==os.environ['GITHUB_RUN_ID']
            and report['phase']=='RESOURCE_CHECKPOINT' and has_pending(handoff['workstream_checkpoint']['autonomous'])):
        with open(os.environ['GITHUB_OUTPUT'],'a') as output:
            print('verified_head='+head,file=output)
    print('HISTORICAL_DELIVERY=' + json.dumps(dict(report, data_commit=head,
          version=published['current']['version']), ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--entry', type=Path, required=True)
    parser.add_argument('--base-checkout', type=Path, required=True)
    args = parser.parse_args()
    run_delivery(args.request, args.entry, args.base_checkout)


if __name__ == '__main__':
    main()
