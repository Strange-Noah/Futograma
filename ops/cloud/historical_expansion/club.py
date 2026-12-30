"""Build only the additive historical slice in its own SQLite file."""
import collections
import json
import sqlite3
from .intake import require, read, data, previous
from ops.cloud.historical_workload.facts import club_detail
import re
from ops.cloud.historical_workload import facts
from ops.cloud.historical_complete_bench import complete_provider_played
from ops.cloud.coldstart_acceptance import apply_appearance, canonical_duplicates
from squad_pipeline import quality_pipeline as pipeline, canonical_fixture as canonical
from squad_pipeline.international_discovery import payload
from squad_pipeline.international_fotmob import parse_public_club_match
from ops.cloud.historical_discovery import clock_relation
from ops.cloud.historical_batch import unit_window
from squad_pipeline.cloud.quality import REQUIRED

def create(db, job):
    old = job.db()
    for k in sorted(REQUIRED | {'raw_artifacts','verified_identity_links','club_management_events'}):
        db.execute(old.execute('select sql from sqlite_master where name=?', (k,)).fetchone()[0])
    old.close()
    pipeline.migrate(db)
    db.executescript('\n CREATE TABLE intake_units(unit TEXT PRIMARY KEY, club_id INTEGER, start TEXT, end_exclusive TEXT, status TEXT);\n CREATE TABLE intake_sources(native TEXT PRIMARY KEY, match_id TEXT UNIQUE, detail_sha TEXT, locator TEXT, directories TEXT, verification TEXT);\n CREATE TABLE intake_sides(unit TEXT, native TEXT, club_id INTEGER, match_id TEXT, players INTEGER, starters INTEGER, unused INTEGER, unknown INTEGER, minutes INTEGER, review TEXT, PRIMARY KEY(unit,match_id));\n CREATE TABLE intake_obligations(unit TEXT,native TEXT,expected TEXT,PRIMARY KEY(unit,native));\n CREATE TABLE intake_holds(native TEXT PRIMARY KEY,reason TEXT);\n ')
    for cid, t in job.teams.items():
        db.execute('INSERT INTO clubs VALUES(?,?,?,NULL)', (int(cid), t['slug'], t['name']))
        for season in job.scope['seasons']:
            for half in ['H1', 'H2']:
                period = season + '-' + half
                w = unit_window(dict(club_id=int(cid), unit=period))
                db.execute('insert into intake_units values(?,?,?,?,?)', (cid + ':' + period, int(cid), w['start'], w['end_exclusive'], 'CONSTRUCTION'))

def parse(m, g, raw, proof, retained=None):
    f = g['event']
    p = retained or club_detail(raw, m)
    general = p['general']
    status = p['header']['status']
    require(str(general.get('matchId')) == m == f['provider_match_id'] and (not status.get('awarded')), 'ID_OR_AWARD')
    require(general.get('gender') in (None, 'male') and status['finished'] and (not status.get('cancelled')), 'SCOPE')
    require(all((str(general[k + 'Team']['id']) == f[k]['id'] for k in ('home', 'away'))), 'SIDES')
    require(str(general.get('parentLeagueId') or general['leagueId']) == f['competition_key'], 'COMPETITION')
    require(clock_relation(general['matchTimeUTCDate'], f['kickoff']) == 'COMPATIBLE', 'KICKOFF')
    require(len(p['header']['teams']) == 2 and [str(z['id']) for z in p['header']['teams']] == [f[k]['id'] for k in ('home', 'away')], 'HEADER')
    score = [int(z['score']) for z in p['header']['teams']]
    require(re.sub('\\s', '', f['score']) == '-'.join(map(str, score)), 'SCORE')
    require(len(g['sources']) > 0 and all((len(s[1]) == 64 for s in g['sources'])), 'NO_DIRECTORY')
    if raw is not None:
        import hashlib
        require(hashlib.sha256(raw).hexdigest() == proof['sha256'], 'RAW_DIGEST')
        o = payload(raw.decode())
        require(str(o['content']['lineup']['matchId']) == m, 'LINEUP_MATCH')
        for s in ['home', 'away']:
            line = o['content']['lineup'][s + 'Team']
            require(str(line['id']) == f[s]['id'] and len(line['starters']) == 11 and isinstance(line.get('subs'), list), 'XI_OR_BENCH')
    for i, k in enumerate(['home', 'away']):
        people = [r for r in p['players'] if r['side'] == k + 'Team']
        require(sum((r['group'] == 'starters' for r in people)) == 11 and len(people) > 11, 'INCOMPLETE_TEAM')
        require(all((str(r['club']) == f[k]['id'] for r in people)), 'CLUB_ID')
    parsed = dict(provider_match_id=m, sheets=[dict(players=[dict(provider_player_id=a['native'], role=a['group'], reported_minutes=a['minutes']) for a in p['players'] if a['side'] == s + 'Team']) for s in ['home', 'away']])
    strict = 'FROZEN_PARSE' if not raw else 'HISTORICAL_MATCH_EVIDENCE'
    if raw and general.get('gender') == 'male':
        try:
            other = parse_public_club_match(raw.decode(), proof, f)
            amounts = {z['provider_player_id']: z['reported_minutes'] for line in other['sheets'] for z in line['players']}
            require(all((amounts.get(z['native']) == z['minutes'] for z in p['players'])), 'MINUTE_PARSER_DIFFERENCE')
            strict = 'STRICT_AND_HISTORICAL'
        except ValueError as e:
            if str(e) not in ['MATCH_KICKOFF_MISMATCH']:
                raise
    p.update(day=facts.nt.madrid(general['matchTimeUTCDate']), units=list(g['units'].values()), expected_competition=f['competition_key'], directories=sorted({v[1] for v in g['sources']}))
    return (p, parsed, strict)

def side_evidence(proof, mid, rows, counts, ledger_checked):
    # Only the side actually checked may claim a complete bench.
    valid = (ledger_checked and len(rows)>11 and sum(r['group']=='starters' for r in rows)==11
             and all(r['native'].isdigit() and int(r['native'])>0 and counts[r['native']]==1
                     and r['name'] and not r['state'].startswith(('REVIEW','IDENTITY_REVIEW')) for r in rows))
    return dict(proof,provider_match_id=mid,source_identity_verified=bool(valid),complete_squad=bool(valid))


def ingest(db, job, m, g, raw, proof, retained=None):
    f = g['event']
    p, parsed, strict = parse(m, g, raw, proof, retained)
    canonical.entity(db, 'COMPETITION', f['competition_key'], f['competition_label'])
    mid = facts.match_evidence(db, p, proof)
    require(mid is not None, 'NO_MATCH')
    db.execute('INSERT INTO intake_sources VALUES(?,?,?,?,?,?)', (m, mid, proof['sha256'], proof['url'], json.dumps(g['sources']), strict))
    counts = collections.Counter((z['native'] for z in p['players']))
    for side in ['home', 'away']:
        cid = f[side]['id']
        if cid not in g['units']:
            continue
        day = facts.nt.madrid(f['kickoff'])
        require(day == p['day'] and p['day'] == db.execute('select local_date from matches where match_id=?', (mid,)).fetchone()[0], 'DATE_BOUNDARY')
        unused = set()
        review = []
        if raw:
            try:
                unused = complete_provider_played(raw.decode(), parsed, side)
            except (ValueError, KeyError, TypeError) as e:
                review.append(str(e)[:140])
        else:
            review.append('RETAINED_SUBSTITUTIONS_DUE')
        selected = [z for z in p['players'] if z['side']==side+'Team']
        binding = side_evidence(proof,m,selected,counts,raw is not None and not review)
        for z in selected:
            pid = z['native']
            if not (pid.isdigit() and int(pid) > 0 and (counts[pid] == 1) and z.get('name')) or z['state'].startswith(('REVIEW', 'IDENTITY_REVIEW')):
                review.append('INDIVIDUAL_ID_OR_STAT')
                continue
            r = z['role']
            n = z['minutes']
            if pid in unused:
                require(n in [None, 0] and r == 'LISTED', 'UNUSED_CONFLICT')
                r = 'UNUSED_SUBSTITUTE'
                n = 0
            elif r == 'LISTED':
                r = 'BENCH_PARTICIPATION_UNKNOWN'
                n = None
            player = dict(provider_player_id=pid, provider_key='fotmob:' + pid, name=z['name'], minutes=n, reported_minutes=z['minutes'], role='starters' if z['group'] == 'starters' else 'bench', participation_status=r, source_path=z['path'] + ('|matchFacts.events:complete_provider_played' if pid in unused else ''))
            decision = apply_appearance(db, int(cid), mid, player, binding, day, 'BACKFILL')
            if decision['state'] != 'RECORDED':
                review.append(decision['state'])
        row = db.execute("select count(*),sum(participation_status='STARTER'),sum(participation_status='UNUSED_SUBSTITUTE'),sum(minutes is null),sum(minutes) from player_match_minutes where match_id=? and club_id=?", (mid, int(cid))).fetchone()
        db.execute('insert into intake_sides values(?,?,?,?,?,?,?,?,?,?)', (g['units'][cid], m, int(cid), mid, *row, json.dumps(review)))

def stage(job):
    D = job.work
    out = D / 'candidate.sqlite'
    catalog = job.build()
    old = json.loads((D / 'retained.json').read_bytes())
    allrs = previous(D)
    blocked = {r[0] for r in read(D / 'catalog-review.json')}
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('pragma foreign_keys=ON')
    db.execute('pragma temp_store=memory')
    create(db, job)
    for m, g in catalog.items():
        for u in g['units'].values():
            db.execute('insert into intake_obligations values(?,?,?)', (u, m, json.dumps(g, ensure_ascii=False)))
        if m in blocked:
            db.execute('insert into intake_holds values(?,?)', (m, 'CATALOGUE_CONFLICT'))
            continue
        ev = g['event']
        r = allrs.get(ev['url'])
        if not r and m not in old:
            continue
        src = dict(provider='FotMob', match_timezone='Europe/Madrid', url=ev['url'], sha256=r['sha256'] if r else old[m]['token'], path=r['path'] if r else 'registered-parse/' + old[m]['key'], size=r['size'] if r else None, response_timestamp=r['response_timestamp'] if r else None)
        db.execute('savepoint ing')
        try:
            ingest(db, job, m, g, data(r, D) if r else None, src, None if r else old[m]['panel'])
        except (ValueError, TypeError, KeyError, sqlite3.IntegrityError) as e:
            db.execute('rollback to ing')
            db.execute('insert into intake_holds values(?,?)', (m, str(e)[:200]))
        db.execute('release ing')
    db.commit()
    require(not canonical_duplicates(db) and (not db.execute('pragma foreign_key_check').fetchall()) and (db.execute('pragma integrity_check').fetchone()[0] == 'ok'), 'DB_GATE')
    print('held', list(map(tuple, db.execute('select reason,count(*) from intake_holds group by reason')))[:12])
    print('sides', list(db.execute('select count(*),sum(players),sum(minutes),sum(unknown),sum(unused),count(distinct match_id) from intake_sides').fetchone()))
    print('reviews', list(map(tuple, db.execute('select review,count(*) from intake_sides group by review')))[:8])
    from .verification import verify
    from .players import derive
    verify(db, job, catalog)
    derive(db, job)
    db.commit()
    if (job.work/'fifa-calendar.json').is_file():
        from .review import examine
        examine(db,job)
        db.commit()
    require(not db.execute('pragma foreign_key_check').fetchall() and db.execute('pragma integrity_check').fetchone()[0] == 'ok', 'DERIVED_GATE')
    tmp = out.with_suffix('.part')
    with tmp.open('wb') as file:
        file.write(db.serialize())
    tmp.replace(out)
    db.close()
