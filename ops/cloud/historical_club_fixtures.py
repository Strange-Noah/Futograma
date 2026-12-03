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


def apply_club_fixtures(db, payloads, service, unit):
    club_id = unit['club_id']
    scope = payloads['official']
    expected_competition = str(payloads['competition'])
    req, directory, source = replay(service, payloads['directory'])
    if (req.category != 'competition_history' or str(req.expected_ids['competition']) != expected_competition
            or req.context['season'] != payloads['competition_edition']):
        raise ValueError('CLUB_FIXTURE_EDITION_NOT_BOUND')
    fixtures = payload(service.store.read(artifact(payloads['directory'])).decode())['fixtures']['allMatches']
    originals = {str(row['id']): row for row in fixtures}
    discovered = {item['provider_match_id']: item for item in directory.native['matches']}
    official = list(official_scores(scope, service))
    descriptions = payloads.get('official_team_aliases', {})
    counts = Counter(new_matches=0, new_player_match_rows=0, numeric_rows=0)
    outcomes = []
    for record in payloads['details']:
        source_capture = artifact(record)
        native = str(source_capture.request.expected_ids['match'])
        hint = discovered[native]
        names = tuple(canon(descriptions.get(hint[s]['name'], hint[s]['name'])) for s in ('home', 'away'))
        kickoff = canonical.instant(hint['kickoff'])
        scores = canonical.score_fields(hint['score'])
        if (official.count((names, kickoff, scores)) != 1
                or not unit['start'] <= hint['kickoff'][:10] < unit['end_exclusive']):
            raise ValueError('CLUB_FIXTURE_OFFICIAL_SCORE_OR_SCOPE_NOT_BOUND:' + native)
        raw_row = dict(originals[native], tournament=dict(leagueId=expected_competition,
                       name=payloads['competition_label']))
        registry = {}
        for side in ('home', 'away'):
            team = hint[side]
            key = canonical.resolve_entity(db, 'TEAM', 'FotMob', provider_id=team['id'])
            if key is None:
                if int(team['id']) in CLUBS:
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
        detail = parse_completed_club(raw, proof, packet, club_id)
        if detail['parsed']['identity_issues']:
            raise ValueError('CLUB_FIXTURE_PROVIDER_IDENTITIES_INCOMPLETE:' + native)
        date = detail['parsed']['madrid_date']
        original = db.execute("SELECT match_id FROM canonical_fixture_sources WHERE domain='CLUB' "
                              "AND provider='FotMob' AND provider_match_id=?", (native,)).fetchone()
        result = process_fixture(db, detail['fixture'], detail['evidence'], date, mode='BACKFILL')
        if result['decision'] != 'ACCEPT':
            raise ValueError('CLUB_FIXTURE_CANONICAL_GATE_REJECTED:' + native + ':' + repr(result['contract']['obligations']))
        mid = result['match_id']
        packet['fixture'] = detail['fixture']
        packet['source'] = proof
        persist_fixture_row(db, packet, mid)
        counts['new_matches'] += original is None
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
        outcomes.append(dict(provider_id=native, canonical_match=mid, unresolved_provider_players=holds))
    return dict(counts), outcomes
