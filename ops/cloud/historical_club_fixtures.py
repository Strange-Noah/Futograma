"""Replay verified club fixtures from an official scorecard and retained provider lineups."""

from collections import Counter
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from ops.cloud.coldstart_acceptance import apply_appearance, persist_fixture_row
from ops.cloud.foundation_acceptance import retained_directory, replay
from ops.cloud.historical_unit import artifact
from squad_pipeline import canonical_fixture as canonical
from squad_pipeline.coldstart_fixture_sources import directory_fixture, parse_completed_club
from squad_pipeline.identity_registry import lookup
from squad_pipeline.international_discovery import payload
from squad_pipeline.live_parse import Tree, canon
from squad_pipeline.quality_pipeline import process_fixture
from squad_pipeline.six_club_validation import CLUBS


def official_scores(scope, service):
    source_url = urlsplit(scope['url'])
    host = 'fifaclubworldcup25.hospitality.fifa.com'
    if source_url.path != '/scores/':
        raise ValueError('OFFICIAL_FIFA_SCORES_PAGE_REQUIRED')
    page = Tree(retained_directory(scope, service, host)).root
    for row in page.all('scores-full'):
        entries = [team for team in row.all('scores-team') if 'nomob' in team.attrs.get('class', '').split()]
        if len(entries) != 2 or not row.one('scores-final').txt():
            continue
        info = row.one('scores-match-info').txt().split(', ', maxsplit=2)
        if len(info) != 3 or info[2] not in scope['venue_timezones']:
            continue
        d, time, venue = info
        clock = datetime.strptime(f'{d} {time}', '%d %B %Y %H:%M').replace(
            tzinfo=ZoneInfo(scope['venue_timezones'][venue]))
        yield (tuple(canon(t.txt()) for t in entries), canonical.instant(clock.isoformat()),
               canonical.score_fields(row.one('scores-final').txt()))



def official_psg_scores(scope, service, club_id):
    from squad_pipeline.live_parse import psg_catalogue

    body = retained_directory(scope, service, 'www.psg.fr')
    for fixture in psg_catalogue(body, scope['url'], club_id, scope['season']):
        if (fixture['competition']['competition_short_name'].casefold() != scope['competition_label'].casefold()
                or any(fixture['teams'][side]['Gender'] != 'Male' for side in ('home', 'away'))):
            continue
        yield (tuple(canon(fixture['teams'][side]['Name_official']) for side in ('home', 'away')),
               canonical.instant(fixture['kickoff']),
               dict(home_score=int(fixture['home_score']), away_score=int(fixture['away_score'])))


def existing_fixture_sides(db, club_id, competition, kickoff, scores, hint):
    club = f'club:{club_id}'
    candidates = db.execute("""
        SELECT f.match_id,f.home_key,f.away_key,h.name,a.name FROM canonical_fixtures f
        JOIN canonical_field_values k ON f.match_id=k.match_id AND k.field='kickoff'
        JOIN canonical_entities h ON h.kind='TEAM' AND h.entity_id=f.home_key
        JOIN canonical_entities a ON a.kind='TEAM' AND a.entity_id=f.away_key
        WHERE f.domain='CLUB' AND f.competition_key=? AND json_extract(k.value_json,'$')=?
          AND (f.home_key=? OR f.away_key=?)
    """, (competition, kickoff, club, club)).fetchall()
    if not candidates:
        return {}
    if len(candidates) != 1:
        raise ValueError('CLUB_FIXTURE_CANONICAL_SIDE_BRIDGE_NOT_UNIQUE')
    mid, *info = candidates[0]
    keys, labels = info[:2], info[2:]
    if [canon(label) for label in labels] != [canon(hint[side]['name']) for side in ('home','away')]:
        raise ValueError('CLUB_FIXTURE_CANONICAL_SIDE_LABEL_CONFLICT')
    for field, score in scores.items():
        accepted = canonical.value(db, mid, field)[0]
        if accepted is not None and accepted != score:
            raise ValueError('CLUB_FIXTURE_CANONICAL_SCORE_CONFLICT')
    return dict(zip(('home','away'), keys))

def apply_club_fixtures(db, payloads, service, unit, *, verified=None):
    club_id = unit['club_id']
    scope = payloads['official']
    expected_competition = str(payloads['competition'])
    if payloads.get('head_to_head'):
        a = artifact(payloads['directory'])
        if a.request.provider != 'FotMob' or urlsplit(a.request.url).hostname != 'www.fotmob.com':
            raise ValueError('CLUB_FIXTURE_HEAD_TO_HEAD_SCOPE_INVALID')
        source = dict(url=a.request.url, sha256=a.content_sha256)
        records = payload(service.store.read(a).decode())['content']['h2h']['matches']
        discovered = {}
        originals = {}
        for entry in records:
            if str(entry['league']['id']) != expected_competition or not entry['status']['finished']:
                continue
            path, suffix, native = entry['matchUrl'].rpartition('#')
            if not suffix or not native.isdigit() or not path.startswith('/matches/') or native in originals:
                raise ValueError('CLUB_FIXTURE_HEAD_TO_HEAD_REFERENCE_INVALID')
            originals[native] = dict(entry, id=native)
            discovered[native] = dict(home=entry['home'], away=entry['away'],
                                      kickoff=entry['status']['utcTime'], score=entry['status']['scoreStr'])
    else:
        req, directory, source = replay(service, payloads['directory'])
        if (req.category != 'competition_history' or str(req.expected_ids['competition']) != expected_competition
                or req.context['season'] != payloads['competition_edition']):
            raise ValueError('CLUB_FIXTURE_EDITION_NOT_BOUND')
        fixtures = payload(service.store.read(artifact(payloads['directory'])).decode())['fixtures']['allMatches']
        originals = {str(row['id']): row for row in fixtures}
        discovered = {item['provider_match_id']: item for item in directory.native['matches']}
    from ops.cloud.historical_official import ADAPTERS,official_rows
    club_scope=scope.get('provider') in ADAPTERS
    if scope.get('provider')=='OfficialReport':
        from ops.cloud.historical_reviewed_sources import result_pair
        if len(payloads['details'])!=1:raise ValueError('ONE_OFFICIAL_RESULT_REQUIRED')
        detail=artifact(payloads['details'][0])
        hint=discovered[str(detail.request.expected_ids['match'])]
        ordered,stamp,scores=result_pair(hint,scope['refs'],lambda token:service.store.root/'bodies'/(token+'.response'))
        official=[(tuple(map(canon,ordered)),stamp,scores)]
        club_scope=True
    elif club_scope:
        rows=official_rows(scope,service.store.root/'bodies'/(scope['sha256']+'.response'),club_id,scope['season'])
        official=[(tuple(map(canon,x['names'])),x['time'],x['score']) for x in rows if x['label']==scope['competition_label']]
    else:official=list(official_scores(scope, service))
    canonical_competition = str(payloads.get('canonical_competition', expected_competition))
    descriptions = payloads.get('official_team_aliases', {})
    counts = Counter(new_matches=0, new_player_match_rows=0, numeric_rows=0)
    outcomes = []
    for record in payloads['details']:
        source_capture = artifact(record)
        native = str(source_capture.request.expected_ids['match'])
        hint = discovered[native]
        if source_capture.request.url != f'https://www.fotmob.com/match/{native}':
            raise ValueError('CLUB_FIXTURE_DIRECT_DETAIL_REQUIRED')
        names = tuple(canon(descriptions.get(hint[s]['name'], hint[s]['name'])) for s in ('home', 'away'))
        kickoff = canonical.instant(hint['kickoff'])
        scores = canonical.score_fields(hint['score'])
        if (official.count((names, kickoff, scores)) != 1
                or not unit['start'] <= hint['kickoff'][:10] < unit['end_exclusive']):
            raise ValueError('CLUB_FIXTURE_OFFICIAL_SCORE_OR_SCOPE_NOT_BOUND:' + native)
        raw_row = dict(originals[native], tournament=dict(leagueId=expected_competition,
                       name=payloads['competition_label']))
        registry = {}
        bound_sides = existing_fixture_sides(db, club_id, canonical_competition, kickoff, scores, hint)
        for side in ('home', 'away'):
            team = hint[side]
            key = canonical.resolve_entity(db, 'TEAM', 'FotMob', provider_id=team['id'])
            if side in bound_sides and key not in (None, bound_sides[side]):
                raise ValueError('CLUB_FIXTURE_EXISTING_PROVIDER_SIDE_CONFLICT')
            if key is None:
                if side in bound_sides:
                    key = bound_sides[side]
                elif int(team['id']) in CLUBS:
                    key = canonical.legacy_team(db, team['name'], int(team['id']), source)
                else:
                    key = f"fotmob-club:{team['id']}"
                    canonical.entity(db, 'TEAM', key, team['name'])
                canonical.assert_alias(db, 'TEAM', 'FotMob', team['name'], key, source, provider_id=team['id'])
            registry[str(team['id'])] = key
        packet = directory_fixture(raw_row, source, unit['unit'][:-3], club_id,
                                   team_key=lambda native_team: registry[str(native_team)])
        proof = dict(provider='FotMob', url=source_capture.request.url, sha256=source_capture.content_sha256,
                     path=source_capture.locator, official_scope_sha256=scope['sha256'])
        raw = service.store.read(source_capture)
        packet['fixture']['competition_key'] = canonical_competition
        if club_scope:
            packet['provider_fixture']['official_mens_fixture'] = dict(scope='EXACT_OFFICIAL_MENS_CLUB_FIXTURE',
                provider_match_id=native, match_source_sha256=proof['sha256'], official_source_sha256=scope['sha256'])
        detail = parse_completed_club(raw, proof, packet, club_id)
        if detail['parsed']['identity_issues']:
            raise ValueError('CLUB_FIXTURE_PROVIDER_IDENTITIES_INCOMPLETE:' + native)
        date = detail['parsed']['madrid_date']
        result = process_fixture(db, detail['fixture'], detail['evidence'], date, mode='BACKFILL')
        if result['decision'] != 'ACCEPT':
            raise ValueError('CLUB_FIXTURE_CANONICAL_GATE_REJECTED:' + native + ':' + repr({k: item.get('reason') for k, item in result['quality'].get('obligations', {}).items()}))
        mid = result['match_id']
        packet['fixture'] = detail['fixture']
        packet['source'] = proof
        previous_match = db.execute('SELECT 1 FROM matches WHERE match_id=?', (mid,)).fetchone()
        persist_fixture_row(db, packet, mid)
        counts['new_matches'] += previous_match is None
        holds = []
        for player in detail['appearances']:
            player = dict(player, provider_key='fotmob:' + str(player['provider_player_id']))
            try:
                pid = lookup(db, club_id, player)
            except ValueError:
                pid = None
            if pid is None:
                holds.append(player['provider_player_id'])
                continue
            prior = db.execute('SELECT 1 FROM player_match_minutes WHERE club_id=? AND match_id=? AND player_id=?',
                               (club_id, mid, pid)).fetchone()
            result = apply_appearance(db, club_id, mid, player, proof, date, 'BACKFILL', canonical_player_id=pid)
            if result['state'] not in {'RECORDED', 'RETAINED_ACCEPTED_WITHIN_TOLERANCE'}:
                raise ValueError('CLUB_APPEARANCE_REPLAY_CONFLICT:' + native)
            if prior is None:
                counts['new_player_match_rows'] += 1
                counts['numeric_rows'] += player['minutes'] is not None
        if verified is not None:
            verified.append((mid,proof,raw,detail['parsed']))
        outcomes.append(dict(provider_id=native, canonical_match=mid, unresolved_provider_players=holds))
    return dict(counts), outcomes
