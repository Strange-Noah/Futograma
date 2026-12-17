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


def psg_foundation_directory(directory, service, unit):
    from squad_pipeline.live_parse import psg_catalogue

    scope = directory['capture']
    season = f'{unit.season[:4]}-{unit.season[-2:]}'
    if scope['season'] != season:
        raise ValueError('OFFICIAL_CLUB_COMPETITION_SEASON_MISMATCH')
    page = retained_directory(scope, service, 'www.psg.fr')
    proof = {key: scope[key] for key in ('url', 'sha256')}
    for fixture in psg_catalogue(page, scope['url'], unit.club_id, season):
        if (fixture['competition']['competition_short_name'] != scope['competition_label']
                or not unit.start <= fixture['source_match_date'] < unit.end_exclusive):
            continue
        teams = fixture['teams']
        if fixture['source_status'] != 'Played' or any(t.get('Gender') != 'Male' for t in teams.values()):
            raise ValueError('OFFICIAL_CLUB_COMPETITION_FIXTURE_NOT_COMPLETE')
        side = int(str(teams['away']['id']) == fixture['provider_team_id'])
        score = f"{fixture['home_score']} - {fixture['away_score']}"
        yield fixture['provider_match_id'], fixture['kickoff'], score, side, proof


def fifa_score_directory(db, directory, service, unit):
    from ops.cloud.historical_club_fixtures import official_scores

    scope = directory['capture']
    year = str(int(unit.season[:4]) + 1)
    if urlsplit(scope['url']).hostname != f'fifaclubworldcup{year[-2:]}.hospitality.fifa.com':
        raise ValueError('OFFICIAL_FIFA_COMPETITION_SEASON_MISMATCH')
    aliases = {canon(key): canon(value) for key, value in directory.get('team_aliases', {}).items()}
    club, = db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",
                      (f'club:{unit.club_id}',)).fetchone()
    own = aliases.get(canon(club), canon(club))
    proof = {key: scope[key] for key in ('url', 'sha256')}
    for teams, kickoff, scores in official_scores(scope, service):
        if own in teams and unit.start <= kickoff[:10] < unit.end_exclusive:
            yield teams, kickoff, scores, proof


def check_replayed_squad(db, unit, row, players, capture, service):
    if capture.get('club_report'):
        from ops.cloud.historical_complete_bench import official_club_report_increment

        target = dict(club_id=unit.club_id, start=unit.start, end_exclusive=unit.end_exclusive)
        counts = official_club_report_increment(db, service, target, capture, verify_only=True)
        if counts['already_accepted'] != len(players):
            raise ValueError('FOUNDATION_EXACT_SQUAD_PLAYER_MISMATCH:' + row['match_id'])
        return capture['club_report']
    independent = capture.get('official_fixture')
    if independent:
        from squad_pipeline.international_fotmob import parse_public_club_match

        supplied = artifact(capture)
        request = supplied.request
        native = request.expected_ids['match']
        provider_fixture = db.execute("""SELECT 1 FROM canonical_fixture_sources
          WHERE domain='CLUB' AND match_id=? AND provider='FotMob' AND provider_match_id=?""",
                                      (row['match_id'], native)).fetchone()
        from ops.cloud.historical_official import provider_for,ADAPTERS
        official_provider=provider_for(independent)
        official_fixture = db.execute("""SELECT 1 FROM canonical_fixture_sources
          WHERE domain='CLUB' AND match_id=? AND provider=? AND json_extract(evidence_json,'$.sha256')=?
            AND json_extract(evidence_json,'$.url')=?""",
                                      (row['match_id'], official_provider, independent['sha256'], independent['url'])).fetchone()
        if request.provider != 'FotMob' or not provider_fixture or not official_fixture:
            raise ValueError('FOUNDATION_SQUAD_OFFICIAL_FIXTURE_BINDING_REQUIRED')
        retained_directory(independent, service, ADAPTERS[official_provider][0])
        context = request.context
        fixture = dict(provider_match_id=native, home=dict(id=context['home_id']),
                       away=dict(id=context['away_id']), kickoff=context['kickoff'],
                       competition_key=context['competition_id'],
                       official_mens_fixture=dict(scope='EXACT_OFFICIAL_MENS_CLUB_FIXTURE',
                          provider_match_id=native, match_source_sha256=supplied.content_sha256,
                          official_source_sha256=independent['sha256']))
        retained = dict(url=request.url, sha256=supplied.content_sha256)
        observed = parse_public_club_match(service.store.read(supplied).decode(), retained, fixture)
    else:
        request, observation, retained = replay(service, capture)
        observed = observation.native
    provider = request.provider
    if provider == 'FotMob':
        sides = [dict(id=s['provider_team_id'], name=s['name']) for s in observed['sheets']]
        own, = [s for s in observed['sheets'] if str(s['provider_team_id']) == str(unit.club_id)]
        competition = capture.get('canonical_competition') if independent else request.context['competition_id']
        bound = (all(match_side(db, row, side, team) for side, team in zip(('home','away'), sides, strict=True))
                 and int(competition) == row['competition_id']
                 and not observed['identity_issues']
                 and instant(request.context['kickoff']) == instant(row['kickoff'])
                 and score_fields(observed['score']) == score_fields(row['result']))
        source_roles = Counter((lookup(db, unit.club_id, dict(p, provider_key='fotmob:' + str(p['provider_player_id']))),
                                p['role']) for p in own['players'])
        expected_roles = Counter((p['player_id'], p['role']) for p in players)
    elif provider in {'PSG', 'Sky', 'Torlytics'}:
        fixture = observed['fixture']
        own, = [s for s in observed['sheets'] if s['configured_club_id'] == unit.club_id]
        if provider == 'PSG':
            side = 'home' if row['home_id'] == unit.club_id else 'away'
            bound = str(fixture['source_teams'][side]['id']) == own['provider_team_id']
            documented = {}
            for alias in capture.get('documented_aliases', []):
                from squad_pipeline.identity_sources import meta

                page = retained_directory(alias, service, 'www.psg.fr')
                metadata = meta(page)
                common, full = alias['common_name'], alias['full_name']
                if (not metadata.get('og:title', '').casefold().startswith(common.casefold())
                        or f'contrat professionnel de {full}'.casefold()
                        not in metadata.get('og:description', '').casefold()):
                    raise ValueError('FOUNDATION_DOCUMENTED_PLAYER_ALIAS_DIFFERS')
                person, = [p for p in players if canon(p['source_name']) == canon(common)]
                documented[canon(full)] = person['player_id']
            source_roles = Counter((lookup(db, unit.club_id, p) or documented.get(canon(p['name'])), p['role'])
                                   for p in own['players'])
            expected_roles = Counter((p['player_id'], p['role']) for p in players)
            if documented:
                retained['documented_aliases'] = capture['documented_aliases']
        else:
            mapping = observed['legacy_mapping_context']
            side = 'home' if row['home_id'] == unit.club_id else 'away'
            bound = (mapping[side + '_club_id'] == unit.club_id
                     and mapping['competition_id'] == row['competition_id']
                     and score_fields(fixture['score']) == score_fields(row['result']))
            source_roles = Counter()
            expected_roles = Counter((p['player_id'], p['role']) for p in players)
            for p in own['players']:
                same_name = {r['player_id'] for r in players
                             if (canon(r['source_name']), r['role']) == (canon(p['name']), p['role'])}
                attached = lookup(db, unit.club_id, p)
                if not same_name and attached is None and p['shirt']:
                    same_name = {r['player_id'] for r in players
                                 if (r['shirt_number'], r['role']) == (str(p['shirt']), p['role'])}
                    if not same_name and capture.get('reuse_unit_shirt_bindings'):
                        observed_ids = db.execute("""SELECT o.player_id,COUNT(DISTINCT o.match_id)
                            FROM squad_observations o JOIN matches USING(match_id)
                            WHERE o.club_id=? AND o.shirt_number=? AND matches.local_date>=?
                              AND matches.local_date<? AND o.match_id<>? GROUP BY o.player_id""",
                            (unit.club_id, str(p['shirt']), unit.start, unit.end_exclusive, row['match_id'])).fetchall()
                        if len(observed_ids) == 1 and observed_ids[0][1] >= 2:
                            player_id = observed_ids[0][0]
                            same_name = {r['player_id'] for r in players if r['player_id'] == player_id
                                         and r['role'] == p['role'] and not r['shirt_number']}
                if len(same_name) == 1:
                    person, = same_name
                    if attached is not None and attached != person:
                        raise ValueError('FOUNDATION_EXACT_SQUAD_IDENTITY_CONFLICT:' + row['match_id'])
                else:
                    person = attached
                if capture.get('exact_workload'):
                    by_id = [r for r in players if r['player_id']==person]
                    if len(by_id)!=1 or (not attached and canon(p['name'])!=canon(by_id[0]['source_name'])):
                        from ops.cloud.historical_squad_material import peer_identity
                        linked,proof=peer_identity(db,unit,row['match_id'],p,players)
                        if person is not None and person!=linked:raise ValueError('CONFLICTING_PEER_IDENTITY')
                        person=linked
                        by_id=[r for r in players if r['player_id']==person]
                        retained.setdefault('peer_identity',[]).append(proof)
                    from squad_pipeline.minute_policy import select
                    prior=by_id[0]
                    decision=select([dict(status=p.get('status'),minutes=p.get('derived_minutes'),provider=provider),
                        dict(status=prior['participation_status'],minutes=prior['minutes'],provider='RETAINED_ACCEPTED')])
                    if (not own.get('complete_events') or own.get('issues') or p.get('derived_minutes') is None
                            or p.get('status')!=prior['participation_status'] or not decision['accepted']
                            or decision['minutes']!=prior['minutes']):
                        raise ValueError('SQUAD_WORKLOAD_DIFFERENCE:'+str(person))
                    if p['derived_minutes']!=prior['minutes']:
                        retained.setdefault('minute_review',[]).append([person,decision])
                source_roles[(person, p['role'])] += 1
        refs = db.execute("""SELECT provider_match_id,json_extract(evidence_json,'$.url'),
                                    json_extract(evidence_json,'$.sha256')
                             FROM canonical_fixture_sources
                             WHERE domain='CLUB' AND match_id=? AND provider=?""",
                          (row['match_id'], provider)).fetchall()
        native = str(request.expected_ids.get('match'))
        admitted = any(native == str(match) or request.url == url for match, url, _ in refs)
        fingerprints = {p['sha256'] for p in players}
        fingerprints.update(sha256 for _, url, sha256 in refs if request.url == url)
        if capture.get('exact_workload') and provider=='Sky':
            from ops.cloud.historical_squad_material import ordered, SKY
            stored=any(url==request.url and token==retained['sha256'] for _,url,token in refs)
            if not SKY.fullmatch(request.url) or not (stored or ordered(db,row,fixture,mapping)):
                raise ValueError('SQUAD_ORDERED_TEAM_CONFLICT')
            # A newly recovered sheet needs the full tuple, not a pre-existing source row.
            if db.execute("""SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB'
                    AND provider='Sky' AND match_id<>? AND (provider_match_id=? OR
                    json_extract(evidence_json,'$.url')=?)""",(row['match_id'],native,request.url)).fetchone():
                raise ValueError('SQUAD_SOURCE_COLLISION')
            bound = bound and instant(fixture['kickoff']) == instant(row['kickoff'])
        else:
            bound = (bound and admitted and instant(fixture['kickoff']) == instant(row['kickoff'])
                     and retained['sha256'] in fingerprints)
    else:
        raise ValueError('FOUNDATION_SQUAD_PROVIDER_UNSUPPORTED')
    if capture.get('exact_workload') and provider=='FotMob':
        from ops.cloud.historical_complete_bench import complete_provider_played
        raw=service.store.read(artifact(capture)).decode()
        unused=complete_provider_played(raw,observed,own['side'])
        for person in own['players']:
            native=str(person['provider_player_id'])
            linked={r[0] for r in db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",(native,))}
            known=[r for r in players if r['player_id'] in linked]
            if len(linked)!=1 or len(known)!=1:
                raise ValueError('UNVERIFIED_NATIVE_PLAYER:'+native)
            status='STARTER' if person['role']=='starters' else 'UNUSED_SUBSTITUTE' if native in unused else 'SUBSTITUTE_USED'
            minutes=0 if native in unused else person['reported_minutes']
            if (status,minutes)!=(known[0]['participation_status'],known[0]['minutes']):
                raise ValueError('PROVIDER_WORKLOAD_MISMATCH:'+native)
    if capture.get('exact_workload') and provider not in ('Sky','Torlytics','FotMob'):
        raise ValueError('DIRECT_WORKLOAD_REPLAY_REQUIRED')
    if not bound or not own['complete_squad']:
        raise ValueError('FOUNDATION_EXACT_SQUAD_SOURCE_MISMATCH:' + row['match_id'])
    if source_roles != expected_roles:
        raise ValueError('FOUNDATION_EXACT_SQUAD_PLAYER_MISMATCH:' + row['match_id'])
    return retained


def certify(db, unit, supplied, service):
    own = str(unit.club_id)
    scope = db.execute("""
        SELECT m.*, f.home_key, f.away_key FROM matches m JOIN canonical_fixtures f USING(match_id)
        WHERE f.domain='CLUB' AND (f.home_key=? OR f.away_key=?)
          AND m.local_date>=? AND m.local_date<? ORDER BY m.local_date,m.match_id
        """, ('club:' + own, 'club:' + own, unit.start, unit.end_exclusive)).fetchall()
    matches = {row['match_id']: row for row in scope}
    by_competition = {}
    replayed_bindings={}
    if 'calendar' in supplied:
        from ops.cloud.historical_catalogue import replay_calendar
        replayed_bindings=replay_calendar(db,unit,supplied,service)
    for directory in supplied['directories']:
        competition = directory.get('competition')
        if competition is not None:
            competition = int(competition)
        if competition in by_competition:
            raise ValueError('DUPLICATE_FOUNDATION_COMPETITION_DIRECTORY')
        relevant = [row for row in scope if row['competition_id'] == competition]
        found = []
        if directory['provider'] == 'Mancity':
            from squad_pipeline.live_parse import mancity_catalogue

            if competition is not None or len(supplied['directories']) != 1:
                raise ValueError('FOUNDATION_CLUB_DIRECTORY_REQUIRES_COMPLETE_COMPETITION_SCOPE')
            proof = directory['capture']
            season = f'{unit.season[:4]}-{unit.season[-2:]}'
            page = retained_directory(proof, service, 'www.mancity.com')
            aliases = {canon(key): canon(value)
                       for key, value in directory.get('team_aliases', {}).items()}
            official = mancity_catalogue(page, proof['url'], unit.club_id)
            if {row['competition_id'] for row in scope} != set(directory['competition_ids']):
                raise ValueError('FOUNDATION_OFFICIAL_CLUB_COMPETITION_SCOPE_DIFFERS')
            for fixture in official:
                kickoff = instant(fixture['source_start'])
                if not unit.start <= kickoff[:10] < unit.end_exclusive:
                    continue
                names = [canon(fixture[side + '_name']) for side in ('home', 'away')]
                scores = score_fields(fixture['score'])
                bound = []
                for row in scope:
                    if instant(row['kickoff']) != kickoff or score_fields(row['result']) != scores:
                        continue
                    entities = [db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",
                                           (row[side + '_key'],)).fetchone()[0] for side in ('home', 'away')]
                    if [aliases.get(canon(n), canon(n)) for n in entities] == names:
                        bound.append(row['match_id'])
                if len(bound) != 1:
                    raise ValueError('FOUNDATION_OFFICIAL_CLUB_FIXTURE_NOT_BOUND:' + kickoff)
                found.append((bound[0], proof))
        elif directory['provider'] == 'FotMob':
            request, observation, proof = replay(service, directory['capture'])
            if (request.category != 'competition_history'
                    or str(request.expected_ids['competition']) != str(directory.get('identity',{}).get('native_id',competition))):
                raise ValueError('FOUNDATION_COMPETITION_SEASON_MISMATCH')
            from ops.cloud.historical_scope import describe
            key=(str(request.expected_ids['competition']),request.context.get('season'))
            if 'identity' in directory:
                meta=describe(key,unit.season,observation.native['matches'],dict(start=unit.start,end_exclusive=unit.end_exclusive))
                if meta['canonical_id']!=competition or directory['identity']!=meta:
                    raise ValueError('DIRECTORY_MAPPING_CONFLICT')
            elif key[1]!=unit.season[:4]+'-'+str(int(unit.season[:4])+1):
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
                if not bound and supplied.get('bindings') and 'calendar' in supplied:
                    same=[r for r in relevant if r['local_date']==kickoff[:10]]
                    if len(same)==1 and replayed_bindings.get(fixture['provider_match_id'])==same[0]['match_id']:
                        bound=same
                if len(bound) != 1:
                    raise ValueError('FOUNDATION_COMPETITION_FIXTURE_NOT_BOUND:' + fixture['provider_match_id'])
                found.append((bound[0]['match_id'], proof))
        elif directory['provider'] == 'FIFA':
            aliases = {canon(key): canon(value)
                       for key, value in directory.get('team_aliases', {}).items()}
            def canonical_team_name(entity_id):
                name, = db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",
                                   (entity_id,)).fetchone()
                return aliases.get(canon(name), canon(name))
            for names, kickoff, scores, proof in fifa_score_directory(db, directory, service, unit):
                bound = [row for row in relevant if instant(row['kickoff']) == kickoff
                         and score_fields(row['result']) == scores]
                bound = [row for row in bound if tuple(canonical_team_name(row[side + '_key'])
                         for side in ('home', 'away')) == names]
                if len(bound) != 1:
                    raise ValueError('FOUNDATION_OFFICIAL_SCORE_FIXTURE_NOT_BOUND:' + kickoff)
                found.append((bound[0]['match_id'], proof))
        elif directory['provider'] in {'DFB', 'BUNDESLIGA', 'LALIGA', 'UEFA', 'PSG'}:
            provider = directory['provider']
            if provider == 'PSG':
                dates = psg_foundation_directory(directory, service, unit)
            elif provider == 'LALIGA':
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
            SELECT o.player_id,o.role,o.source_name,o.shirt_number,p.participation_status,p.minutes,a.sha256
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
            retained = check_replayed_squad(db, unit, row, players, squad_captures[mid], service)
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
