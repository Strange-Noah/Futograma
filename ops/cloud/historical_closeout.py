"""Offline closeout review. Never promotes a unit or writes the input database."""
import argparse
import base64
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from squad_pipeline.reconstruction.calendar import fifa_windows
from squad_pipeline.reconstruction.engine import run
from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
from squad_pipeline.source_interface import EvidenceStore, SourceService
from .historical_batch import unit_window
from .historical_workload.engine import resume
from .historical_audit_scope import HistoricalScope


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def store_json(path, obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    with path.open('xb') as stream:
        stream.write(gzip.compress(raw, mtime=0) if path.suffix == '.gz' else raw)


def audit_units(candidate, expected, calendar, archives, output, *, projection=None):
    if not re.fullmatch('[a-f0-9]{64}', expected) or sha(candidate) != expected:
        raise ValueError('CANDIDATE_MISMATCH')
    path = candidate.parent / 'input.json'
    progress = json.loads((candidate.parent / 'progress.json').read_bytes())
    if progress['database'] != expected or progress['binding']['input'] != sha(path):
        raise ValueError('INPUT_MISMATCH')
    provenance = {}
    if projection is not None:
        # Validate the original journal first. A review projection is separate
        # from a committed batch and cannot become a new recovery pointer.
        from .historical_workload.engine import replay_checkpoint
        target, report = projection
        reopen = target.parent/'reopen.json'
        if (target.resolve() == candidate.resolve() or target.samefile(candidate)
                or report['input_sha256'] != expected or report['source_requests'] != 0
                or report['resume'] != 'PASS' or report['replay'] != 'PASS'
                or report['output_sha256'] != sha(target)
                or sha(target.parent/'input.json') != sha(path)
                or json.loads(reopen.read_bytes())['candidate'] != str(target.resolve())):
            raise ValueError('PROJECTION_MISMATCH')
        replay_checkpoint(reopen)
        provenance = dict(review_only=True, parent_database=expected)
        candidate, expected = target, report['output_sha256']
    inputs = json.loads(path.read_bytes())
    record = json.loads(calendar.read_bytes())
    body = base64.b64decode(record['body_base64'], validate=True)
    if hashlib.sha256(body).hexdigest() != record['sha256']:
        raise ValueError('CALENDAR_MISMATCH')
    index = defaultdict(list)
    for root in archives:
        for f in root.iterdir():
            if re.fullmatch(r'[0-9a-f]{64}(?:\.response)?', f.name) and f.is_file() and not f.is_symlink():
                index[f.name[:64]].append(str(f.resolve()))
    output.mkdir(exist_ok=False)
    summary = {}
    with TemporaryDirectory(dir=output) as temp, closing(sqlite3.connect(
            candidate.resolve().as_uri()+'?mode=ro&immutable=1', uri=True)) as source, closing(
            sqlite3.connect(Path(temp)/'audit.sqlite')) as db:
        source.backup(db)
        db.row_factory = sqlite3.Row
        store = EvidenceStore(Path(temp)/'sources', archives=archives, index=index)
        views = resume(db, 'views')
        for row in inputs['matrix']['units']:
            w = unit_window(row)
            unit = str(row['club_id'])+':'+row['unit']
            end = (date.fromisoformat(w['end_exclusive'])-timedelta(days=1)).isoformat()
            windows = fifa_windows(body, record['url'], record['observed_at'], w['start'], end)
            service = SourceService(store, 'historical-review', set(), max_calls=0)
            scope = HistoricalScope(row['club_id'], w['start'], end, views[unit])
            adapter = RetainedAdapter(db, temp, row['club_id'], windows, source_service=service,
                                      historical_scope=scope)
            # Each unit starts with the same evidence. Audit writes are ephemeral.
            db.execute('BEGIN')
            try:
                result = run(db, adapter, w['start'], end, mode='INCREMENTAL', max_attempts=None)
            finally:
                db.rollback()
            filename = unit.replace(':','-').replace('/','_')+'.json.gz'
            store_json(output/filename, result)
            summary[unit] = dict(coverage=adapter.coverage, metrics=result['metrics'],
                                 stages=result['stages'], windows=len(windows), file=filename,
                                 sha256=sha(output/filename))
            print(unit, len(windows), result['metrics']['opportunities'],
                  Counter(r['state'] for r in result['resolutions']), flush=True)
    if sha(candidate) != expected:
        raise ValueError('CANDIDATE_CHANGED')
    bound = dict(database=expected, calendar=record['sha256'], input=sha(path), units=summary, **provenance)
    store_json(output/'audit.json', bound)
    with closing(sqlite3.connect(candidate.resolve().as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        summarize(db,inputs['matrix'],bound,output,archives)


def disposition(finding, group):
    """Reconcile audit denominators, without overriding a single R6 decision."""
    if finding['state'] == 'RESOLVED':
        return 'RETAINED_RESOLUTION'
    if finding['state'] in ('PENDING', 'CONFLICT'):
        return finding['state']
    player = group.get(str(finding['player']))
    if not player:
        return 'POPULATION_MISMATCH'
    a, b = finding['interval']
    if not any(t == 'FIRST_TEAM' and lo < b and hi > a
               for lo, hi, t, *_ in player['periods']):
        return 'OUTSIDE_CONFIRMED_INTERVAL'
    if finding['trigger'] == 'R3':
        return 'INTERVAL_REVIEW'
    kind = 'C' if finding['domain'] == 'CLUB' else 'N'
    same = [r for r in player['included'] if r[1] == kind and r[2] == finding['canonical']]
    if same:
        return 'STATUS_IN_VIEW' if same[0][3] is not None else 'STATUS_UNRESOLVED'
    if any(r[0] == finding.get('on') and r[1] == kind for r in player['included']):
        return 'CHECK_EVENT_ALIAS'
    return 'MATCHDAY_EVIDENCE'


def sheet_inventory(db):
    """A complete-squad flag prioritizes re-use, never proves a particular absence."""
    result = defaultdict(set)
    for cid, mid, raw in db.execute(
            'SELECT club_id,match_id,payload_json FROM validation_match_sheets'):
        sheet = json.loads(raw)
        if sheet.get('complete_squad') is True and not sheet.get('issues'):
            result[str(cid),mid].add('VALIDATION_SHEET')
    for cid, mid, raw in db.execute("""SELECT DISTINCT p.club_id,m.match_id,m.metadata_json
            FROM matches m JOIN player_match_minutes p USING(match_id)"""):
        data = json.loads(raw or '{}')
        if any(s.get('complete_squad') is True for s in data.get('source_evidence', [])):
            result[str(cid),mid].add('FIXTURE_METADATA')
    return result


def review_bench(db, cid, mid, packet, archives):
    """Use the player evidence reference when match metadata only points at a calendar."""
    from .historical_workload.facts import club_detail
    ids = {str(r[0]) for r in db.execute("""SELECT provider_match_id FROM canonical_fixture_sources
          WHERE domain='CLUB' AND provider='FotMob' AND match_id=?""", (mid,))}
    if len(ids) != 1:
        return
    native = ids.pop()
    refs = set()
    for raw, in db.execute("""SELECT evidence_json FROM player_match_minutes
            WHERE club_id=? AND match_id=?""", (int(cid),mid)):
        src = json.loads(raw or '{}').get('source') or {}
        token = src.get('sha256')
        if (src.get('url') == 'https://www.fotmob.com/match/'+native
                and token and re.fullmatch('[a-f0-9]{64}', token)):
            refs.add(token)
    evidence = []
    for token in sorted(refs):
        found = next((path for root in archives for path in (root/token,root/(token+'.response'))
                      if path.is_file() and not path.is_symlink()), None)
        if not found:
            continue
        raw = found.read_bytes()
        if hashlib.sha256(raw).hexdigest() != token:
            raise ValueError('BENCH_HASH_MISMATCH')
        try:
            panel = club_detail(raw,native)
        except (KeyError, ValueError, TypeError, AttributeError, RuntimeError):
            continue
        own = [q for q in panel['players'] if str(q.get('club'))==cid]
        if (sum(q['group']=='starters' for q in own)!=11
                or len({q['native'] for q in own})!=len(own)
                or any(q['state']=='IDENTITY_REVIEW' for q in own)):
            continue
        bench = [q for q in own if q['group'] in ('subs','bench')]
        if not bench:
            continue
        hits = []
        for player in bench:
            people = {str(x[0]) for x in db.execute("""SELECT player_id FROM verified_identity_links
                WHERE provider='FotMob' AND provider_player_id=?""", (player['native'],))}
            if len(people)!=1 or not people.intersection(packet['players']):
                continue
            sub = player['role']=='SUBSTITUTE_USED'
            swap = any(player['native'] in s['players'] for s in panel['swaps'])
            hits.append(dict(player=people.pop(), locator=player['path'],
                             signal='CHECK_APPEARANCE' if sub or swap else 'LISTED_ONLY'))
        evidence.append(dict(sha256=token, bench_rows=len(bench), hits=hits))
    if evidence:
        packet.update(bench_sources=evidence, action='VERIFY_RETAINED_BENCH')


def summarize(db, matrix, summary, output, archives):
    from .historical_workload.completion import assessment, reconcile_official, assignment_evidence
    views = resume(db, 'views')
    plan = resume(db, 'material-plan')
    ledger = resume(db, 'online')
    queue = resume(db, 'queue')
    from squad_pipeline.international_store import digest
    if plan['queue'] != digest(queue) or plan['ledger'] != digest(ledger):
        raise ValueError('STALE_PLAN')
    cov = plan['coverage']
    if 'official_covered' not in cov:
        cov['official_covered'], cov['official_unmatched'] = reconcile_official(db, cov['official'], views)
    assignment_evidence(db, cov['spans'])
    review = assessment(views, matrix, queue, cov, plan['items'], ledger)
    review['clock_reviews'] = cov.get('clock_reviews', [])
    review['independent_calendar'] = cov.get('independent_calendar', {})
    review['minute_review'] = cov['minute_reviews']
    review['original_management'] = cov['management']
    review['issuer'] = 'CANDIDATE_AUDIT_NO_PROMOTION'
    review['audit_snapshot'] = {k:summary[k] for k in ('database','input','calendar')}
    from .historical_integrity import review as reverse_review
    def read(token):
        for root in archives:
            for name in (token,token+'.response'):
                path=root/name
                if path.is_file() and not path.is_symlink():
                    return path.read_bytes()
    db.row_factory=sqlite3.Row
    active=[u for u,r in review['units'].items() if not r['inherited_accepted']]
    reverse=reverse_review(db,active,read)
    store_json(output/'reverse.json.gz',reverse)
    review['reverse_sha256']=sha(output/'reverse.json.gz')
    from .historical_joint_review import joint_review
    match_days = dict(db.execute('SELECT match_id,local_date FROM matches'))
    available = sheet_inventory(db)
    for unit, record in review['units'].items():
        row = summary['units'][unit]
        path = output/row['file']
        if sha(path) != row['sha256'] or row['stages'] != ['R1','R2','R5','R3_R4','R6']:
            raise ValueError('AUDIT_PROOF_MISMATCH')
        with gzip.open(path) as stream:
            result = json.load(stream)
        counts = Counter()
        work = defaultdict(lambda:defaultdict(list))
        packets = {}
        coverage = row['coverage']
        record['club_inputs'] = coverage.get('accepted_club_fixtures', 0)
        record['club_scope_check'] = ('SNAPSHOT_ONLY' if not record['club_inputs'] and
                                      record['club_days'] else 'COMPARE_DISTINCT_EVENTS')
        for finding in result['resolutions']:
            label = disposition(finding, views[unit])
            counts[label] += 1
            if label == 'RETAINED_RESOLUTION':
                continue
            work[label][finding['player']].append(finding['claim_key'])
            if label == 'MATCHDAY_EVIDENCE' and finding['domain'] == 'CLUB':
                mid = finding['canonical']
                markers = sorted(available[unit.split(':')[0],mid])
                packet = packets.setdefault(mid, dict(day=finding['on'], indicators=markers,
                    action='VERIFY_RETAINED_ROSTER' if markers else 'LOCATE_XI_AND_BENCH',
                    players=[]))
                packet['players'].append(finding['player'])
        for mid, packet in packets.items():
            statuses = dict(db.execute('''SELECT participation_status,count(*)
                FROM player_match_minutes WHERE club_id=? AND match_id=?
                GROUP BY participation_status''', (int(unit.split(':')[0]),mid)))
            packet['starters'] = statuses.get('STARTER', 0)
            packet['unused'] = statuses.get('UNUSED_SUBSTITUTE', 0)
            packet['players'] = sorted(set(packet['players']))
            if not packet['indicators'] and packet['starters'] == 11:
                packet['action'] = ('RECONCILE_BENCH_SCOPE' if packet['unused']
                                    else 'CHECK_BENCH_COVERAGE')
            if packet['action'] == 'CHECK_BENCH_COVERAGE':
                review_bench(db,unit.split(':')[0],mid,packet,archives)
        record['matchday_packets'] = packets
        record.update(finding_counts=dict(counts), audit_file=row['file'],
                      official_windows=row['windows'], by_player=dict(work),
                      final_gaps=len(result['final_gaps']), r6=dict(Counter(
                          f['state'] for f in result['resolutions'])))
        if not record['inherited_accepted']:
            record['joint_review'] = joint_review(result['resolutions'], reverse[unit]['events'], match_days)
            result=reverse[unit]
            record['reverse_review']=dict(counts=result['counts'],incomplete=result['incomplete'],
                                          fixtures=len(result['events']),
                                          recovered_listings=sum(len(e['recovered_listings'])
                                                                 for e in result['events']))
            if result['incomplete'] or not result['events']:
                record['open_issues'].append('REVERSE_UNVERIFIED')
            if result['counts'] or result['outside'] or result['reverse']:
                record['open_issues'].append('REVERSE_RECONCILIATION')
            if row['coverage'].get('unmatched_national_keys'):
                record['open_issues'].append('NATIONAL_FACT_RECONCILIATION')
            if row['coverage'].get('unmatched_club_positives'):
                record['open_issues'].append('CLUB_FACT_RECONCILIATION')
            if work:
                record['open_issues'].append('R6_REVIEW')
            record['review'] = ('EVIDENCE_REQUIRED' if record['open_issues']
                                else 'INDEPENDENT_ACCEPTANCE_REQUIRED')
    review['workload_fingerprint'] = review.pop('fingerprint')
    review['audit_fingerprint'] = digest(review)
    store_json(output/'closeout.json.gz', review)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('expected')
    parser.add_argument('calendar', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--archive', type=Path, action='append', default=[])
    args = parser.parse_args()
    audit_units(args.candidate, args.expected, args.calendar,
                [args.candidate.parent, *args.archive], args.output)


if __name__ == '__main__':
    main()
