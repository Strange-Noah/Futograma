"""Independent match evidence. No unit or roster prerequisite."""
import json
import re
import sqlite3
from collections import defaultdict, Counter
from datetime import datetime
from ops.cloud import historical_national as nt
from ops.cloud.historical_squad_material import SKY
from squad_pipeline.cloud.quality import sha
from squad_pipeline.identity_sources import next_data
from squad_pipeline.international_parse import nominal, clock
from squad_pipeline.international_store import digest, evidence, put_appearance, encoded
from squad_pipeline.live_parse import Tree, uk_datetime, canon


def rows(db, table):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
        yield from (dict(x) for x in db.execute('SELECT * FROM '+table))


def require(ok, err):
    if not ok:
        raise ValueError(err)


def identity(label):
    return ' '.join(label.casefold().split())


def bind(label, names, side, opposed, counts):
    # A debut can be anchored by an independent affiliation, not a prior appearance.
    key = identity(label)
    options = set(names.get(key, ()))
    if len(label.split()) < 2 or counts[key] != 1:
        return None
    candidates = options & side
    if len(candidates) != 1 or candidates & opposed or len(options) != 1:
        return None
    return next(iter(candidates))


def decision(previous, own, role, minutes):
    if not previous:
        return 'ADD' if minutes is not None else 'PARTIAL'
    team, old, value = previous
    if team != own or (old != role and not (
            old == 'PLAYED_ROLE_UNKNOWN' and role in ('STARTER', 'SUBSTITUTE_USED'))):
        return 'CONFLICT'
    if value is None:
        return 'FILL' if minutes is not None else 'PARTIAL'
    return 'CONFLICT' if minutes is not None and value != minutes else 'EXISTING'


def promote(db, mid, pid, team, day, role, minutes, proof):
    old = db.execute('SELECT represented_team_key,participation_status,minutes FROM '
                     'international_appearances WHERE match_id=? AND player_id=?', (mid, pid)).fetchone()
    action = decision(old, team, role, minutes)
    if action not in ('ADD', 'FILL'):
        return action
    if minutes <= 0 or role not in ('STARTER', 'SUBSTITUTE_USED'):
        return 'PARTIAL'
    from squad_pipeline.minute_policy import select
    from squad_pipeline.quality_pipeline import verify_participation
    require(select([dict(status=role, minutes=minutes, provider='DERIVED_CLOCK')])['accepted'], 'CLOCK')
    scope = 'MATCH_REPORT'
    claim = dict(match_id=mid, player_id=pid, represented_team_key=team,
                 participation_status=role, minutes=minutes, derived_minutes=minutes,
                 verification_status='VERIFIED_PROVIDER_RECORD', evidence_scope=scope,
                 minutes_precision='DERIVED_CLOCK', revision=1,
                 metadata_json=encoded(dict(source=proof, policy='workload-v1')))
    native = 'sky-name:'+team+':'+canon(proof['label']).replace(' ', '')
    result = verify_participation(db, mid, dict(claim, provider_player_id=native), proof, day, 'BACKFILL')
    require(result['decision'] == 'ACCEPT', 'PARTICIPATION_REVIEW')
    eid = evidence(db, proof, scope, 'RAW_RESPONSE_VERIFIED')
    if action == 'ADD':
        require(put_appearance(db, claim), 'INSERT_CONFLICT')
    else:
        prior = dict(db.execute('SELECT * FROM international_appearances WHERE match_id=? AND player_id=?',
                                (mid, pid)).fetchone())
        require(prior.get('reported_minutes') in (None, minutes)
                and prior.get('derived_minutes') in (None, minutes), 'VALUE_CONFLICT')
        claim['revision'] = (prior['revision'] or 1)+1
        claim['metadata_json'] = encoded(dict(previous=prior, source=proof))
        require(db.execute('''UPDATE international_appearances SET minutes=:minutes, derived_minutes=:minutes,
            minutes_precision=:minutes_precision, revision=:revision, metadata_json=:metadata_json
            WHERE player_id=:player_id AND match_id=:match_id AND minutes IS NULL''', claim).rowcount == 1,
                'STALE_NULL')
    db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
               (mid, pid, eid, 'lineup_and_minutes', encoded(claim), claim['revision'], claim['verification_status']))
    return action


def atomic(db, fn):
    db.execute('SAVEPOINT one_fact')
    try:
        return fn()
    except Exception:
        db.execute('ROLLBACK TO one_fact')
        raise
    finally:
        db.execute('RELEASE one_fact')


def unpack_sky(raw):
    root = Tree(raw.decode()).root
    header = root.one('sdc-site-match-header')
    h = 'sdc-site-match-header__'
    teams = [n.txt() for n in header.all(h+'team-name-block-target')]
    start = uk_datetime(header.one(h+'detail-time').txt())
    score = '-'.join(n.txt().strip() for n in header.all(h+'team-score-block'))
    prefix = 'sdc-site-team-lineup__'
    people, issues = [], []
    for col in root.all(prefix+'col'):
        try:
            side = col.one(prefix+'team-name').txt()
        except Exception:
            issues.append('SIDE_LABEL')
            continue
        for group in col.all(prefix+'players'):
            start_xi = prefix+'players--subs' not in group.attrs.get('class', '')
            for n in group.all(prefix+'player-name'):
                try:
                    label = (n.one(prefix+'player-initial').attrs.get('title', '')+' '+
                             n.one(prefix+'player-surname').txt()).strip()
                    require(label, 'EMPTY_NAME')
                except Exception:
                    issues.append('NAME')
                    continue
                events = []
                for event in n.all(prefix+'event'):
                    try:
                        icon = event.one(prefix+'item-event-icon')
                        kind, = [v.split('icon--')[1] for v in icon.attrs['class'].split() if 'icon--' in v]
                        events.append([kind, clock(event.one(prefix+'event_time').txt())])
                    except Exception:
                        events.append(['?', None])
                people.append([side, label, start_xi, events])
    return dict(teams=teams, start=start, score=score, people=people, issues=issues,
                status=header.attrs.get('data-status'))


def played(xi, events, duration):
    incoming = [c for k, c in events if k == 'sub-on']
    outgoing = [c for k, c in events if k in ('sub-off', 'red', 'yellow-red', 'second-yellow',
                                               'red-card', 'yellow-red-card')]
    role = 'STARTER' if xi else 'SUBSTITUTE_USED' if incoming else 'LISTED'
    if (not duration or len(incoming) != int(not xi) or len(outgoing) > 1
            or any(k == '?' for k, c in events)):
        return role, None
    # Absence of an exit is not itself a full-match clock in a partial panel.
    lo = 0 if xi else nominal(incoming[0], duration)
    hi = nominal(outgoing[0], duration) if outgoing else None
    return role, hi-lo if None not in (lo, hi) and hi >= lo else None


def sky_rows(db, parsed, m, url, token, names, affiliation, record):
    labels = [m['home'], m['away']]
    require(list(map(canon, parsed['teams'])) == list(map(canon, labels)), 'WRONG_TEAMS')
    require(datetime.fromisoformat(parsed['start'].replace('Z', '+00:00')) ==
            datetime.fromisoformat(m['kickoff_utc'].replace('Z', '+00:00')), 'MOVED')
    if m['score'] and parsed['score'].strip('-'):
        require(parsed['score'] == re.sub(r'\s+', '', m['score']).replace(':', '-'), 'SCORE')
    counts = Counter(identity(p[1]) for p in parsed['people'])
    for side, label, xi, events in parsed['people']:
        which = [i for i, s in enumerate(labels) if canon(s) == canon(side)]
        team = [m['home_team_key'], m['away_team_key']]
        pid = None
        own = None
        if len(which) == 1:
            own = team[which[0]]
            pid = bind(label, names, affiliation[own], affiliation[team[1-which[0]]], counts)
        role, minutes = played(xi, events, m['duration_minutes'] if parsed['status'] in ('4','8') else None)
        proof = dict(provider='Sky', url=url, sha256=token, label=label, events=events,
                     location='lineup/'+side+'/'+label, provider_match_id=SKY.fullmatch(url)[1])
        outcome = 'TEAM_LABEL' if not own else 'UNRESOLVED_IDENTITY'
        if pid is not None:
            outcome = 'OBSERVED'
            if role != 'LISTED':
                try:
                    outcome = atomic(db, lambda: promote(db, m['match_id'], pid, own, m['madrid_date'],
                                                         role, minutes, proof))
                except (ValueError, KeyError, TypeError, sqlite3.IntegrityError) as exc:
                    outcome = 'REVIEW:'+str(exc)[:100]
        record.append(dict(match=m['match_id'], player=str(pid) if pid is not None else None,
                           candidates=sorted(map(str, names.get(identity(label), ()))),
                           team=own, side=side, name=label, role=role, minutes=minutes,
                           events=events, sha256=token, outcome=outcome))


def club_detail(raw, native):
    page = next_data(raw.decode())
    data = page.get('data') or page
    g = data['general']
    require(str(g['matchId']) == native, 'NATIVE_ID')
    content = data.get('content') or {}
    lineup = content.get('lineup') or {}
    people = []
    for side in ('homeTeam', 'awayTeam'):
        team = lineup.get(side) or {}
        for kind in ('starters', 'subs', 'bench'):
            for p in team.get(kind) or []:
                if not isinstance(p, dict):
                    continue
                val = (p.get('performance') or {}).get('minutesPlayed', p.get('minutesPlayed'))
                people.append(dict(side=side, native=str(p.get('id') or ''), name=p.get('name'),
                                   group=kind, minutes=val if type(val) is int and 0 <= val <= 120 else None,
                                   events=p.get('events')))
    return dict(native=native, general=g, players=people, fields=list(lineup))


def replay(db, baseline, refs, index, hints, zones, cache):
    paths, by_token = index
    routes = defaultdict(set)
    for token, links in by_token.items():
        for url in links:
            if SKY.fullmatch(url):
                routes[url].add(token)
    for url, ref in refs.items():
        if ref.get('sha256'):
            routes[url].add(ref['sha256'])
    for items in hints.values():
        for r in items:
            if SKY.fullmatch(r['url']):
                routes[r['url']].add(r['sha256'])
    fixtures, panels, observations, clubs = [], [], [], []
    def parse(kind, token, fn):
        key = kind+':'+token
        if key not in cache:
            path = paths.get(token)
            require(path is not None, 'NO_BODY')
            if sha(path) != token:
                raise RuntimeError('EVIDENCE_DIGEST_CHANGED')
            cache[key] = fn(path.read_bytes())
        return cache[key]
    seen = set()
    for directory in baseline['directories']:
        for item in directory.get('match_links', []):
            url = item['url']
            if item.get('provider') != '11v11':
                continue
            for token in sorted(routes[url]) or [None]:
                key = (digest(item), token)
                if key in seen:
                    continue
                seen.add(key)
                row = dict(url=url, sha256=token, directory=directory['url'], item=item)
                fixtures.append(row)
                try:
                    event = dict(parse('detail:'+key[0], token or '', lambda raw: nt.historical_detail(
                        raw, item, nt.fixture_zones(item, zones, (), directory=True))))
                    event['source'] = dict(url=url, sha256=token, directory=directory['url'],
                                           directory_sha256=refs.get(directory['url'], {}).get('sha256'),
                                           scope='FIXTURE_ONLY')
                    mid, teams = atomic(db, lambda: nt.fixture(db, event))
                    row.update(match=mid, teams=teams, status='BOUND', day=event['day'])
                except (ValueError, KeyError, TypeError, IndexError, sqlite3.IntegrityError) as exc:
                    row.update(status=str(exc)[:100])
    for item in baseline['club']:
        result = item['result']
        token = result.get('sha256')
        row = dict(url=item['url'], units=result.get('units') or [item['unit']], sha256=token)
        clubs.append(row)
        try:
            data = parse('club', token or '', lambda raw: club_detail(raw, item['url'].split('/')[-1]))
            row.update(data, status='OBSERVED' if data['players'] else 'NO_LINEUP')
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            row['status'] = str(exc)[:100]
    names, affiliation = defaultdict(set), defaultdict(set)
    for sql in ['SELECT player_id, display_name FROM players',
                'SELECT player_id, source_name FROM verified_name_aliases']:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (sql.split()[-1],)).fetchone():
            for p, label in db.execute(sql):
                if label:
                    names[identity(label)].add(p)
    for p, team in db.execute('''SELECT player_id,represented_team_key FROM international_appearances
        UNION SELECT player_id,team_key FROM national_affiliation_events WHERE evidence_id IS NOT NULL
        AND verification_status LIKE 'VERIFIED%' '''):
        affiliation[team].add(p)
    lookup = defaultdict(set)
    contexts = {}
    for r in db.execute('''SELECT m.*,h.display_name home,a.display_name away FROM international_matches m
        JOIN football_teams h ON m.home_team_key=h.team_key JOIN football_teams a ON m.away_team_key=a.team_key
        WHERE m.madrid_date>='2024-07-01' AND m.madrid_date<'2026-07-01' '''):
        contexts[r['match_id']] = dict(r)
        if r['kickoff_utc']:
            lookup[(canon(r['home']), canon(r['away']), nt.madrid(r['kickoff_utc']))].add(r['match_id'])
    ids = defaultdict(set)
    for mid, native, url, token in db.execute('''SELECT b.match_id,b.provider_match_id,p.source_url,p.body_sha256
        FROM international_match_provider_ids b LEFT JOIN persistent_source_evidence p USING(evidence_id)
        WHERE b.provider='Sky' '''):
        ids[str(native)].add(mid)
        if url and SKY.fullmatch(url):
            ids[SKY.fullmatch(url)[1]].add(mid)
            if token:
                routes[url].add(token)
    for url, tokens in sorted(routes.items()):
        match = SKY.fullmatch(url)
        if not match:
            continue
        for token in sorted(tokens):
            row = dict(url=url, sha256=token, bound=sorted(ids[match[1]]))
            panels.append(row)
            try:
                panel = parse('sky', token, unpack_sky)
                opts = lookup[(*map(canon, panel['teams']), nt.madrid(panel['start']))]
                require(len(opts) == 1, 'MATCH_NOT_UNIQUE')
                mid, = opts
                require(not row['bound'] or row['bound'] == [mid], 'PROVIDER_CONFLICT')
                row.update(match=mid, issues=panel['issues'])
                sky_rows(db, panel, contexts[mid], url, token, names, affiliation, observations)
                row['status'] = 'PARSED' if panel['people'] else 'NO_LINEUP'
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, UnicodeError) as exc:
                row['status'] = str(exc)[:100]
    return dict(fixtures=fixtures, panels=panels, observations=observations, clubs=clubs)
