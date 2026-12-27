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


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def store_json(path, obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    with path.open('xb') as stream:
        stream.write(gzip.compress(raw, mtime=0) if path.suffix == '.gz' else raw)


def audit_units(candidate, expected, calendar, archives, output):
    if not re.fullmatch('[a-f0-9]{64}', expected) or sha(candidate) != expected:
        raise ValueError('CANDIDATE_MISMATCH')
    path = candidate.parent / 'input.json'
    progress = json.loads((candidate.parent / 'progress.json').read_bytes())
    if progress['database'] != expected or progress['binding']['input'] != sha(path):
        raise ValueError('INPUT_MISMATCH')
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
        for row in inputs['matrix']['units']:
            w = unit_window(row)
            unit = str(row['club_id'])+':'+row['unit']
            end = (date.fromisoformat(w['end_exclusive'])-timedelta(days=1)).isoformat()
            windows = fifa_windows(body, record['url'], record['observed_at'], w['start'], end)
            service = SourceService(store, 'historical-review', set(), max_calls=0)
            adapter = RetainedAdapter(db, temp, row['club_id'], windows, source_service=service)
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
    bound = dict(database=expected, calendar=record['sha256'], input=sha(path), units=summary)
    store_json(output/'audit.json', bound)
    with closing(sqlite3.connect(candidate.resolve().as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        summarize(db,inputs['matrix'],bound,output)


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


def summarize(db, matrix, summary, output):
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
    review['minute_review'] = cov['minute_reviews']
    review['original_management'] = cov['management']
    review['issuer'] = 'CANDIDATE_AUDIT_NO_PROMOTION'
    review['audit_snapshot'] = {k:summary[k] for k in ('database','input','calendar')}
    for unit, record in review['units'].items():
        row = summary['units'][unit]
        path = output/row['file']
        if sha(path) != row['sha256'] or row['stages'] != ['R1','R2','R5','R3_R4','R6']:
            raise ValueError('AUDIT_PROOF_MISMATCH')
        with gzip.open(path) as stream:
            result = json.load(stream)
        counts = Counter()
        work = defaultdict(lambda:defaultdict(list))
        for finding in result['resolutions']:
            label = disposition(finding, views[unit])
            counts[label] += 1
            if label == 'RETAINED_RESOLUTION':
                continue
            work[label][finding['player']].append(finding['claim_key'])
        record.update(finding_counts=dict(counts), audit_file=row['file'],
                      official_windows=row['windows'], by_player=dict(work),
                      final_gaps=len(result['final_gaps']), r6=dict(Counter(
                          f['state'] for f in result['resolutions'])))
        if not record['inherited_accepted']:
            if work:
                record['open_issues'].append('R6_REVIEW')
            record['review'] = ('EVIDENCE_REQUIRED' if record['open_issues']
                                else 'INDEPENDENT_ACCEPTANCE_REQUIRED')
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
