"""Match-specific review of the delivery copy. Never write to the source release."""
from collections import defaultdict
from urllib.parse import urlsplit
import json

from . import key, dump
from .calendar_status import IN, OUT


def queue(db):
    """One task per open club omission. Retain historical fixtures and shared reports."""
    links = defaultdict(set)
    for c, m, u in db.execute("""SELECT club_id,match_id,source_url FROM en_calendar_evidence
            WHERE evidence_type='MATCH_REPORT' AND source_url LIKE 'https://%'"""):
        links[c, m].add(u)
    result = {}
    for row in db.execute("""SELECT * FROM en_absence_queue
            ORDER BY club_id,match_day,match_id,player_key"""):
        c, m, p = row['club_id'], row['match_id'], row['player_key']
        k = (c, m, p)
        if k in result:
            raise ValueError('duplicate_absence_task')
        result[k] = dict(row, reports=sorted(links[c, m]))
    return result


def first_team_targets(tasks):
    """Prioritize by the management record on match day, never by player alone.

    Keep the complete delivery queue for reconciliation. A reviewed player may
    have both development and senior management intervals in the same season.
    """
    return {k: r for k, r in tasks.items() if r['management_code'] == 'FIRST_TEAM'}


def review_fingerprints(db, tasks):
    """Only the same player, match, squad proof and evidence can stay deferred."""
    proofs = {(club, mid): proof for club, mid, proof in db.execute(
        'SELECT club_id,match_id,proof FROM en_squad_evidence')}
    fields = ('match_day', 'kickoff', 'home_team', 'away_team', 'competition_code',
              'player_name', 'role_code', 'reason_basis', 'reason_candidates',
              'evidence_ids', 'external_squad_status', 'reports')
    return {k: key(k, proofs.get(k[:2]), [row[f] for f in fields])
            for k, row in tasks.items()}


def defer_omissions(db, decisions):
    """Record an explicit review decision without changing the factual queue."""
    if not decisions:
        return
    tasks = first_team_targets(queue(db))
    prints = review_fingerprints(db, tasks)
    records = []
    for item in decisions:
        ident = item['club_id'], item['match_id'], item['player_key']
        row = tasks.get(ident)
        if (not row or row['player_name'] != item['player_name']
                or row['match_day'] != item['match_day']):
            raise ValueError('deferred_omission_binding')
        records.append((*ident, prints[ident]))
    db.execute("""CREATE TABLE IF NOT EXISTS en_deferred_omissions(
        club_id INTEGER,match_id TEXT,player_key TEXT,review_fingerprint TEXT NOT NULL,
        PRIMARY KEY(club_id,match_id,player_key)) STRICT""")
    db.executemany('INSERT INTO en_deferred_omissions VALUES(?,?,?,?)', records)


def scheduled_targets(db, tasks):
    """Skip discretionary searches for unchanged deferrals. Keep raw intake intact."""
    active = first_team_targets(tasks)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='en_deferred_omissions'").fetchone():
        return active
    frozen = {(c, m, p): fingerprint for c, m, p, fingerprint in db.execute(
        'SELECT club_id,match_id,player_key,review_fingerprint FROM en_deferred_omissions')}
    prints = review_fingerprints(db, active)
    return {k: row for k, row in active.items() if frozen.get(k) != prints[k]}


def development_queue(db):
    """Additional unresolved managed players eligible for a parallel team sheet.

    Keep the senior queue, news searches and injury boundaries independently scoped.
    A development roster label alone never supplies a reason for a missed game.
    """
    result = {}
    for row in db.execute("""SELECT * FROM en_club_calendar
            WHERE first_team_scope='DEVELOPMENT' AND domain='C' AND scope='managed'
              AND requires_scope_review=0 AND role_code=? AND played=0 AND minutes=0
              AND in_matchday_squad=0 AND reason_status='UNSPECIFIED'
              AND reason_basis='UNSPECIFIED' AND reason_code='UNKNOWN'
              AND injury_period='NONE' AND issues='REASON_UNSPECIFIED'
              AND reason_candidates='[]'
            ORDER BY club_id,match_day,match_id,player_key""", (OUT,)):
        k = row['club_id'], row['match_id'], row['player_key']
        if k in result:
            raise ValueError('duplicate_development_task')
        result[k] = dict(row)
    return result


def reviewed_targets(db, tasks):
    """Join scopes for explicit rosters and dated boundaries, never for general news."""
    additional = development_queue(db)
    if tasks.keys() & additional.keys():
        raise ValueError('overlapping_development_task')
    return {**tasks, **additional}


def parallel_reviews(targets, appearances):
    """Bind only reviewed same-day appearances."""
    from .omissions import development_matches, expand
    reports, _ = development_matches(targets, appearances)
    yield from expand(targets, reports)


def report(db):
    tasks = queue(db)
    senior = len(first_team_targets(tasks))
    scheduled = len(scheduled_targets(db, tasks))
    return dict(first_team=senior, deferred=senior-scheduled, scheduled=scheduled,
                omissions=len(tasks), history=sum(r['dataset']=='history' for r in tasks.values()),
                fixtures=len({(c, m) for c, m, _ in tasks}),
                reports=len({u for r in tasks.values() for u in r['reports']}),
                zero_start=sum(r['season_starts']==0 for r in tasks.values()),
                national_pending=db.execute("""SELECT count(*) FROM en_player_calendar
                    WHERE domain='N' AND role_code='UNKNOWN'""").fetchone()[0])


def signature(rows):
    """Only an exact reviewed fixture and set of named selections can be replayed."""
    return key(sorted((r['club_id'], r['match_id'], r['match_day'], r['kickoff'],
                       r['home_team'], r['away_team'], r['competition_code'],
                       r['player_key'], r['player_name'], r['role_code'],
                       # Match SQLite's REAL affinity even before the delivery insert.
                       float(r['minutes']) if type(r['minutes']) is int else r['minutes'])
                      for r in rows if r['role_code'] in IN))


def check_side(side, review):
    if signature(side) not in (review['before'], review['after']):
        raise ValueError('sheet_review_changed')
    kept = [r for r in side if r['player_key'] != review['hold']]
    selected = [r for r in kept if r['role_code'] in IN]
    if (signature(kept) != review['after'] or len(selected) != review['size']
            or sum(r['role_code']=='STARTER' for r in selected) != 11
            or len({r['player_key'] for r in selected}) != len(selected)
            or any(r['minutes'] is None for r in selected)
            or sum(r['minutes'] for r in selected) != review['minutes']):
        raise ValueError('sheet_review_conflict')
    return kept


def review_sheets(db, rows):
    """Replay approved, fixture-limited exclusions only on the derived database."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='en_reviewed_sheet'").fetchone():
        return
    groups = defaultdict(list)
    for r in rows:
        if r['domain']=='C' and r['dataset']=='current':
            groups[r['club_id'], r['match_id']].append(r)
    held = set()
    for club, mid, raw in db.execute("SELECT club_id,match_id,decision FROM en_reviewed_sheet"):
        data = json.loads(raw)
        score, = db.execute("SELECT score FROM en_fixtures WHERE domain='C' AND match_id=?", (mid,)).fetchone()
        if score != data['score'] or data['club_id'] != club or data['match_id'] != mid:
            raise ValueError('sheet_fixture_changed')
        side = groups[club, mid]
        kept = check_side(side, data)
        if len(kept) != len(side):
            extra, = [r for r in side if r['player_key']==data['hold']]
            if extra['scope']!='pending' or extra['role_code'] not in ('UNUSED_SUBSTITUTE','SUBSTITUTE_USED'):
                raise ValueError('sheet_hold_requires_review')
            held.add((club, mid, data['hold']))
            for table, col in [('source_appearances','player_key'),('source_workload','player_key'),
                               ('en_participation','player_id')]:
                clause = " WHERE dataset='current' AND domain='C' AND club_id=? AND match_id=? AND "+col+"=?"
                args = (club, mid, data['hold'] if col=='player_key' else data['player_id'])
                record, = db.execute("SELECT * FROM "+table+clause, args)
                if (record['role_code'], record['minutes']) != (extra['role_code'],extra['minutes']):
                    raise ValueError('sheet_hold_source_changed')
                db.execute('INSERT OR IGNORE INTO en_sheet_audit VALUES(?,?,?,?,?)',
                           (club, mid, table, key(dict(record)), dump(dict(record))))
                db.execute('DELETE FROM '+table+clause, args)
        for r in kept:
            if (r['scope']=='managed' and r['role_code']=='UNKNOWN'
                    and r['source_role_code']=='NO_RECORD' and r['minutes'] is None):
                r.update(role_code=OUT, minutes=0, minutes_basis='SQUAD_ZERO',
                         appearance_basis='COMPLETE_TEAM_SHEET', reason_basis='UNSPECIFIED')
        db.execute('INSERT OR REPLACE INTO en_squad_evidence VALUES(?,?,?,?,?,?,?,?)',
                   (club, mid, key(data), data['size'], kept[0]['match_day'],
                    'OfficialClub', 'en_reviewed_sheet', data['urls'][0]))
    rows[:] = [r for r in rows if (r['club_id'],r['match_id'],r['player_key']) not in held]


def national_review(row, request):
    """Resolve an unobserved window slot only. Positive selections need their own proof."""
    if (row['role_code'] != 'UNKNOWN' or row['scope'] != 'review' or row['team_basis'] != 'WINDOW'
            or row['source_role_code'] != 'NO_RECORD' or row['observations'] or row['in_workload']
            or row['minutes'] is not None or row['source_minutes'] is not None
            or any(row[k] != request[k] for k in ('domain','home_team','away_team','represented_team',
                                                   'competition_name','kickoff'))):
        raise ValueError('national_review_changed')
    role = request.get('role', OUT)
    if role == 'STARTER':
        if request['code'] != role or len({urlsplit(u).hostname for u in request['urls']}) < 2:
            raise ValueError('national_start_proof')
        row.update(role_code=role, minutes=None, minutes_basis='UNKNOWN',
                   appearance_basis='REVIEWED_NATIONAL_SQUAD')
    elif role == OUT and request['code'] not in IN:
        row.update(role_code=OUT, minutes=0, minutes_basis='SQUAD_ZERO',
                   appearance_basis='REVIEWED_NATIONAL_SQUAD', reason_basis='UNSPECIFIED')
    else:
        raise ValueError('national_review_role')


def protect(old, rows):
    """Do not silently erase a confirmed omission when a sheet changes."""
    for row in rows:
        if row['domain']!='C' or row['role_code']!='UNKNOWN':
            continue
        prev = old.get(('C',row['match_id'],row['player_key']))
        if prev and prev['role_code']==OUT and prev['appearance_basis']=='COMPLETE_TEAM_SHEET':
            raise ValueError('changed_squad_requires_review:'+row['match_id'])


def candidate(db, plan):
    """Apply reviewed evidence to a disposable copy of an exact calendar version."""
    from .calendar_delivery import read_rows, insert, check
    from .calendar_status import project
    if list(db.execute('SELECT version,current_sha256 FROM inputs').fetchone()) != plan['input']:
        raise ValueError('review_parent')
    with db:
        db.execute('''CREATE TABLE IF NOT EXISTS en_reviewed_sheet(
            club_id INTEGER, match_id TEXT, decision TEXT, PRIMARY KEY(club_id,match_id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS en_sheet_audit(
            club_id INTEGER,match_id TEXT,source_table TEXT,proof TEXT,record TEXT,
            PRIMARY KEY(club_id,match_id,source_table,proof))''')
        rows = read_rows(db,'SELECT * FROM en_player_calendar')
        for item in plan['sheets']:
            if len({urlsplit(u).hostname for u in item['urls'] if u.startswith('https://')})<2:
                raise ValueError('sheet_sources')
            db.execute('INSERT INTO en_reviewed_sheet VALUES(?,?,?)',
                       (item['club_id'],item['match_id'],dump(item)))
        review_sheets(db,rows)
        for code, label in [('DEVELOPMENT_DUTY','Released for development team duty'),
                            ('FINAL_SQUAD_CUT','Named as the extra player outside the final squad')]:
            if any(r['code']==code for r in plan.get('reports', ())):
                db.execute("INSERT OR IGNORE INTO en_calendar_labels VALUES (?,?)", (code,label))
        labels = dict(db.execute('SELECT * FROM en_calendar_labels'))
        evidence = read_rows(db,'SELECT * FROM en_calendar_evidence ORDER BY evidence_id')
        index = {(r['match_id'],r['club_id'],r['player_key']):r for r in rows}
        counter = max(e['evidence_id'] for e in evidence)
        seen = set()
        requests = list(plan['reasons'])
        if any('evidence_type' in r for r in requests):
            raise ValueError('unexpected_evidence_type')
        if plan.get('reports') or plan.get('development') or plan.get('boundaries'):
            from .omissions import boundaries, expand
            tasks = queue(db)
            requests.extend(expand(tasks, plan.get('reports', ())))
            if plan.get('development') or plan.get('boundaries'):
                tasks = reviewed_targets(db, tasks)
            if plan.get('development'):
                requests.extend(parallel_reviews(tasks, plan['development']))
            for event in boundaries(tasks, plan.get('boundaries', ())):
                counter += 1
                evidence.append(dict(event, evidence_id=counter))
        for request in requests:
            token = request['match_id'],request['club_id'],request['player_key']
            row = index[token]
            if row['domain']=='N':
                national_review(row, request)
            elif row['role_code']!=OUT or request['code'] in IN | {OUT}:
                raise ValueError('review_requires_omission')
            if (token in seen or row['match_day']!=request['day']
                    or row['player_name']!=request['name'] or request['code'] not in labels
                    or request['code'] in {'UNKNOWN','INJURY_INFERRED'}
                    or not request['urls'] or not request['basis']):
                raise ValueError('review_target')
            seen.add(token)
            for u in sorted(set(request['urls'])):
                if not u.startswith('https://') or not urlsplit(u).hostname:
                    raise ValueError('review_source')
                counter += 1
                evidence.append(dict(evidence_id=counter,player_key=token[2],anchor_day=row['match_day'],
                                     code=request['code'],source=urlsplit(u).hostname,source_url=u,
                                     locator=request['basis'],match_id=token[0],club_id=token[1],
                                     evidence_type=('NATIONAL_SQUAD' if row['domain']=='N' else
                                                    'PARALLEL_SHEET' if request.get('evidence_type')=='PARALLEL_SHEET'
                                                    else 'MATCH_REPORT')))
        spans = project(rows,evidence,labels)
        if any(index[r['match_id'],r['club_id'],r['player_key']]['status_code']!=r['code']
               for r in requests):
            raise ValueError('review_disagreement')
        for table, batch in [('en_player_calendar', rows),('en_calendar_evidence',evidence),
                             ('en_injury_intervals',spans)]:
            db.execute('DELETE FROM '+table)
            insert(db,table,batch)
        from .calendar_keeper import apply_keepers
        from .calendar_roles import apply_roles, check_cuts
        from .calendar_half import apply_halves
        apply_keepers(db, plan.get('keeper_policy'))
        apply_halves(db, plan.get('half_policy'))
        check_cuts(db, plan.get('cuts', ()))
        apply_roles(db, plan.get('roles', ()))
        defer_omissions(db, plan.get('defer', ()))
        return check(db)


def main():
    """Reproduce a review offline. Refuse to overwrite an existing file."""
    import argparse
    from contextlib import closing
    import gzip
    from pathlib import Path
    from .calendar_delivery import opened, check, digest
    args = argparse.ArgumentParser(description=main.__doc__)
    for name in ('archive','decisions','output'):
        args.add_argument(name, type=Path)
    opt = args.parse_args()
    raw = opt.archive.read_bytes()
    plan = json.loads(opt.decisions.read_bytes())
    if digest(raw) != plan['archive_sha256']:
        raise ValueError('review_archive')
    with closing(opened(raw)) as db:
        before = report(db)
        counts = candidate(db, plan)
        db.execute('VACUUM')
        data = db.serialize()
        output = gzip.compress(data, compresslevel=6, mtime=0)
    with closing(opened(output)) as copy:
        if check(copy) != counts:
            raise ValueError('review_readback')
        result = dict(before=before, after=report(copy), status_counts=counts,
                      sqlite_sha256=digest(data), archive_sha256=digest(output))
    with opt.output.open('xb') as f:
        f.write(output)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
