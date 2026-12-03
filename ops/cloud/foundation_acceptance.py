"""Certify historical SOURCE-READY from complete retained competition and squad inputs."""

from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import re
import sqlite3
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from ops.cloud.historical_batch import unit_window
from ops.cloud.historical_unit import artifact
from squad_pipeline.canonical_fixture import instant, score_fields
from squad_pipeline.cloud.quality import sha
from squad_pipeline.identity_registry import lookup
from squad_pipeline.live_parse import Tree, canon
from squad_pipeline.roster_initialization import PeriodUnit, initialize


def replay(service, record):
    supplied = artifact(record)
    acquired, observation = service.observe(supplied.request, supplied)
    if acquired.outcome != 'FOUND' or not observation or not observation.completeness.get('source_identity'):
        raise ValueError('FOUNDATION_SOURCE_REPLAY_FAILED')
    source = dict(url=supplied.request.url, sha256=supplied.content_sha256)
    return supplied.request, observation, source


def retained_directory(directory, service, host):
    url, fingerprint = directory['url'], directory['sha256']
    if urlsplit(url).hostname != host or not re.fullmatch(r'[a-f0-9]{64}', fingerprint):
        raise ValueError('INVALID_OFFICIAL_COMPETITION_SOURCE')
    path = service.store.root / 'bodies' / (fingerprint + '.response')
    if sha(path) != fingerprint:
        raise ValueError('OFFICIAL_COMPETITION_SOURCE_HASH_MISMATCH')
    return path.read_text()


def dfb_directory(directory, service):
    page = retained_directory(directory, service, 'datencenter.dfb.de')
    for node in Tree(page).root.all('c-MatchTable-row'):
        teams = [node.one('c-MatchTable-team--' + side).all(tag='a') for side in ('home', 'away')]
        slugs = [urlsplit(side[0].attrs['href']).path.rsplit('/', 1)[-1] if len(side) == 1
                 else None for side in teams]
        if directory['team_slug'] not in slugs:
            continue
        native = node.one('c-MatchTable-info--home').attrs['id'].removeprefix('match_')
        clock = datetime.strptime(' '.join(node.one('c-MatchTable-description').txt().split()[1:3]),
                                  '%d.%m.%Y %H:%M').replace(tzinfo=ZoneInfo('Europe/Berlin'))
        yield native, clock.isoformat(), node.one('c-MatchTable-score').txt(), slugs.index(directory['team_slug'])



def bundesliga_directory(directory, service):
    page = retained_directory(directory, service, 'www.bundesliga.com')
    state, = re.findall(r'<script id="ng-state" type="application/json">(.+?)</script>', page, re.S)
    data = json.loads(state)
    prefix = f"_getDataFromFirebase-/all/{directory['native_competition']}/seasons/{directory['native_season']}"
    team = directory['native_team']
    fixtures = {}
    for index, side in enumerate(('home', 'away')):
        for row in data[f'{prefix}/matchesteams/{side}/dflDatalibraryClubId{team}99']:
            native = row['dflDatalibraryMatchId']
            if (row['dflDatalibrarySeasonId'] != directory['native_season']
                    or row['dflDatalibraryCompetitionId'] != directory['native_competition']
                    or row['teams'][side]['dflDatalibraryClubId'] != team
                    or native in fixtures):
                raise ValueError('OFFICIAL_BUNDESLIGA_DIRECTORY_BINDING_MISMATCH')
            fixtures[native] = row
            fulltime = [row['score'][key]['fulltime'] for key in ('home', 'away')]
            yield native, row['plannedKickOff'], ' - '.join(map(str, fulltime)), index
    if {r['matchday'] for r in fixtures.values()} != set(range(1, 35)) or len(fixtures) != 34:
        raise ValueError('OFFICIAL_BUNDESLIGA_SEASON_INCOMPLETE')


def laliga_directory(directory, service, unit):
    edition = unit.season.replace('/', '-')
    weeks = set()
    ids = set()
    for source in directory['pages']:
        page = retained_directory(source, service, 'www.laliga.com')
        state, = re.findall(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
        context = json.loads(state)
        query = context['query']
        data = context['props']['pageProps']
        week = int(data['gameweek']['week'])
        path = urlsplit(source['url']).path
        if (query['season'] != edition or int(data['season']) != int(unit.season[:4])
                or not path.endswith(f'/results/{edition}/gameweek-{week}') or week in weeks):
            raise ValueError('OFFICIAL_LALIGA_EDITION_OR_WEEK_MISMATCH')
        weeks.add(week)
        for fixture in data['matches']:
            team_ids = [str(fixture[side + '_team']['id']) for side in ('home', 'away')]
            if str(directory['native_team']) not in team_ids:
                continue
            native = str(fixture['id'])
            if native in ids:
                raise ValueError('OFFICIAL_LALIGA_DUPLICATE_FIXTURE')
            ids.add(native)
            if not unit.start <= fixture['date'][:10] < unit.end_exclusive:
                continue
            if fixture['status'] != 'FINISHED' and fixture['status'] != 'FullTime':
                raise ValueError('OFFICIAL_LALIGA_UNFINISHED_SCOPED_FIXTURE')
            score = ' - '.join(str(fixture[side + '_score']) for side in ('home', 'away'))
            yield native, fixture['date'], score, team_ids.index(str(directory['native_team'])), source
    if weeks != set(range(1, 39)) or len(ids) != 38:
        raise ValueError('OFFICIAL_LALIGA_SEASON_INCOMPLETE')


def uefa_league_phase(directory, service, unit):
    page = retained_directory(directory, service, 'www.uefa.com')
    tree = Tree(page).root
    if unit.half != 'H1' or not any(unit.season in n.txt() for n in tree.all(tag='title')):
        raise ValueError('UEFA_LEAGUE_PHASE_EDITION_NOT_BOUND')
    name = directory['team_label']
    options = []
    for row in tree.all(tag='p'):
        links = []
        for link in row.all(tag='a'):
            url = urlsplit(link.attrs.get('href', ''))
            native = re.fullmatch(r'/uefachampionsleague/match/([0-9]+)--[^/]+/?', url.path)
            score = re.fullmatch(r'(.+?) (\d+)-(\d+) (.+)', ' '.join(link.txt().split()))
            if not native or not score or url.hostname != 'www.uefa.com':
                continue
            home, hs, away_score, away = score.groups()
            if name in (home, away):
                links.append((native[1], hs + ' - ' + away_score, int(away == name)))
        if len(links) == 8:
            options.append((links, re.findall(r'\b(\d{2})/(\d{2})\s*:', row.txt())))
    if len(options) != 1 or len(options[0][1]) != 8:
        raise ValueError('UEFA_LEAGUE_PHASE_SCOPE_NOT_UNIQUE')
    links, dates = options[0]
    start = int(unit.season[:4])
    for (native, score, side), (day, month) in zip(links, dates):
        year = start if int(month) >= 7 else start + 1
        yield native, f'{year}-{month}-{day}', score, side


def match_side(db, row, side, native):
    key = row[side + '_key']
    if key.startswith('club:'):
        return key == 'club:' + str(native['id'])
    if row[side + '_id'] is not None:
        return str(row[side + '_id']) == str(native['id'])
    for value, in db.execute("SELECT evidence_json FROM canonical_fixture_sources "
                             "WHERE domain='CLUB' AND match_id=?", (row['match_id'],)):
        evidence = json.loads(value)
        field = evidence.get('field_evidence', {}).get(side, {})
        retained = field.get('value', {})
        if (field.get('state') == 'VERIFIED' and retained.get('id') == key
                and retained.get('name') and canon(retained['name']) == canon(native['name'])):
            return True
        correspondence = evidence.get('fixture_correspondence', {})
        ordered = correspondence.get('ordered_teams', ())
        if (len(ordered) == 2 and instant(correspondence.get('explicit_utc')) == instant(row['kickoff'])
                and canon(ordered[0 if side == 'home' else 1]) == canon(native['name'])):
            return True
    return False

def certificate(candidate, row, supplied, service):
    unit = PeriodUnit(season=row['unit'][:-3], half=row['unit'][-2:], **unit_window(row))
    with closing(sqlite3.connect(candidate.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        return certify(db, unit, supplied, service)


def certify(db, unit, supplied, service):
    own = str(unit.club_id)
    scope = db.execute("""
        SELECT m.*, f.home_key, f.away_key FROM matches m JOIN canonical_fixtures f USING(match_id)
        WHERE f.domain='CLUB' AND (f.home_key=? OR f.away_key=?)
          AND m.local_date>=? AND m.local_date<? ORDER BY m.local_date,m.match_id
        """, ('club:' + own, 'club:' + own, unit.start, unit.end_exclusive)).fetchall()
    matches = {row['match_id']: row for row in scope}
    by_competition = {}
    for directory in supplied['directories']:
        competition = int(directory['competition'])
        if competition in by_competition:
            raise ValueError('DUPLICATE_FOUNDATION_COMPETITION_DIRECTORY')
        relevant = [row for row in scope if row['competition_id'] == competition]
        found = []
        if directory['provider'] == 'FotMob':
            request, observation, proof = replay(service, directory['capture'])
            if (request.category != 'competition_history'
                    or str(request.expected_ids['competition']) != str(competition)
                    or request.context.get('season') != unit.season[:4] + '-' + str(int(unit.season[:4]) + 1)):
                raise ValueError('FOUNDATION_COMPETITION_SEASON_MISMATCH')
            for fixture in observation.native['matches']:
                sides = tuple(str(fixture[side]['id']) for side in ('home', 'away'))
                kickoff = fixture['kickoff']
                if own not in sides or not unit.start <= kickoff[:10] < unit.end_exclusive:
                    continue
                bound = [row for row in relevant
                             if all(match_side(db, row, side, fixture[side]) for side in ('home', 'away'))
                             and instant(kickoff) in {instant(row['kickoff']), instant(row['scheduled_kickoff'])}
                             and score_fields(fixture['score']) == score_fields(row['result'])]
                if len(bound) != 1:
                    raise ValueError('FOUNDATION_COMPETITION_FIXTURE_NOT_BOUND:' + fixture['provider_match_id'])
                found.append((bound[0]['match_id'], proof))
        elif directory['provider'] in {'DFB', 'BUNDESLIGA', 'LALIGA', 'UEFA'}:
            provider = directory['provider']
            if provider == 'LALIGA':
                dates = laliga_directory(directory, service, unit)
            elif provider == 'UEFA':
                proof = {key: directory[key] for key in ('url', 'sha256')}
                dates = ((*entry, proof) for entry in uefa_league_phase(directory, service, unit))
            else:
                proof = {key: directory[key] for key in ('url', 'sha256')}
                path = urlsplit(proof['url']).path.split('/')
                start = int(unit.season[:4])
                edition = unit.season.replace('/', '-') if provider == 'DFB' else f'{start}-{start + 1}'
                if edition not in path:
                    raise ValueError('OFFICIAL_COMPETITION_SEASON_MISMATCH')
                parser = dfb_directory if provider == 'DFB' else bundesliga_directory
                dates = ((*entry, proof) for entry in parser(directory, service))
            for native, kickoff, score, side, proof in dates:
                if not unit.start <= kickoff[:10] < unit.end_exclusive:
                    continue
                bindings = db.execute("SELECT match_id FROM canonical_fixture_sources WHERE domain='CLUB' "
                                      "AND provider=? AND provider_match_id=?", (provider, native)).fetchall()
                bound = [matches[x[0]] for x in bindings if x[0] in matches and matches[x[0]] in relevant]
                bound = [row for row in bound
                             if row[('home_key', 'away_key')[side]] == 'club:' + own
                             and (kickoff == row['local_date'] if provider == 'UEFA' else
                                  instant(kickoff) in {instant(row['kickoff']), instant(row['scheduled_kickoff'])})
                             and score_fields(score) == score_fields(row['result'])]
                if len(bound) != 1:
                    raise ValueError('FOUNDATION_COMPETITION_FIXTURE_NOT_BOUND:' + native)
                found.append((bound[0]['match_id'], proof))
        else:
            raise ValueError('UNSUPPORTED_FOUNDATION_DIRECTORY')
        by_competition[competition] = found
    proof_rows = [entry for found in by_competition.values() for entry in found]
    if not matches or Counter(mid for mid, _ in proof_rows) != Counter(matches.keys()):
        raise ValueError('FOUNDATION_COMPETITION_COVERAGE_MISMATCH')
    catalogue, sheets = [], []
    squad_captures = supplied.get('squad_captures', {})
    for mid, proof in sorted(proof_rows):
        row = matches[mid]
        on = row['local_date']
        catalogue.append(dict(match_id=mid, on=on, state='COMPLETED', source=proof))
        players = db.execute("""
            SELECT o.player_id,o.role,p.participation_status,p.minutes,a.sha256
            FROM squad_observations o LEFT JOIN player_match_minutes p USING(club_id,match_id,player_id)
            LEFT JOIN raw_artifacts a ON a.artifact_id=o.artifact_id
            WHERE o.club_id=? AND o.match_id=? ORDER BY o.player_id
            """, (unit.club_id, mid)).fetchall()
        roles = Counter(player['role'] for player in players)
        total = db.execute('SELECT count(*) FROM player_match_minutes WHERE club_id=? AND match_id=?',
                           (unit.club_id, mid)).fetchone()[0]
        if (not row['kickoff'] or row['match_state'] != 'COMPLETED'
                or roles['starters'] != 11 or not roles['bench'] or set(roles) != {'starters', 'bench'}
                or total != len(players) or any(
                    p['minutes'] is None or not p['sha256'] or p['participation_status'] not in
                    ({'STARTER'} if p['role'] == 'starters' else {'SUBSTITUTE_USED', 'UNUSED_SUBSTITUTE'})
                    for p in players)):
            raise ValueError('FOUNDATION_SQUAD_OR_MINUTES_INCOMPLETE:' + mid)
        if mid in squad_captures:
            request, observation, retained = replay(service, squad_captures[mid])
            observed = observation.native
            sides = [str(s['provider_team_id']) for s in observed['sheets']]
            own_sheet = [s for s in observed['sheets'] if str(s['provider_team_id']) == own and s['complete_squad']]
            if (sides != [str(row['home_id']), str(row['away_id'])] or len(own_sheet) != 1
                    or instant(request.context['kickoff']) != instant(row['kickoff'])
                    or int(request.context['competition_id']) != row['competition_id']
                    or score_fields(observed['score']) != score_fields(row['result'])):
                raise ValueError('FOUNDATION_EXACT_SQUAD_SOURCE_MISMATCH:' + mid)
            source_roles = Counter((lookup(db, unit.club_id, dict(p, provider_key='fotmob:' + str(p['provider_player_id']))),
                                    p['role']) for p in own_sheet[0]['players'])
            if source_roles != Counter((p['player_id'], p['role']) for p in players):
                raise ValueError('FOUNDATION_EXACT_SQUAD_PLAYER_MISMATCH:' + mid)
        else:
            refs = [dict(ref) for ref in db.execute("""
                SELECT json_extract(evidence_json,'$.url') url,json_extract(evidence_json,'$.sha256') sha256
                FROM canonical_fixture_sources WHERE match_id=? AND domain='CLUB'
                AND json_extract(evidence_json,'$.complete_squad')=1 ORDER BY provider,provider_match_id
                """, (mid,)) if ref['sha256'] in {p['sha256'] for p in players}]
            if not refs:
                raise ValueError('FOUNDATION_ADMITTED_SQUAD_SOURCE_REQUIRED:' + mid)
            retained = refs[0]
        sheets.append(dict(match_id=mid, on=on, club_id=unit.club_id, source=retained,
                           complete_squad=True, admission='EXISTING_VERIFIED_FIXTURE_AND_SOURCE',
                           players=[dict(canonical_player_id=p['player_id'], role=p['role'],
                                         provider_key='canonical:' + str(p['player_id'])) for p in players]))
    population = initialize('HISTORICAL_SQUAD_UNION', unit, catalogue=catalogue, squads=sheets,
                            catalogue_complete=True)
    if not population['observed_population_accepted']:
        raise ValueError('FOUNDATION_ROSTER_FREEZE_NOT_ACCEPTED')
    return dict(fixtures=catalogue, population=population,
                competitions=dict(Counter(row['competition_id'] for row in scope)),
                club_player_rows=sum(len(sheet['players']) for sheet in sheets))
