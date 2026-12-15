"""Bind a retained senior national fixture to independent federation and provider evidence."""

import json
import re
from urllib.parse import urlsplit

from squad_pipeline.canonical_fixture import instant, score_fields
from squad_pipeline.international_discovery import payload
from squad_pipeline.international_fotmob import parse_public_match
from squad_pipeline.live_parse import Tree
from squad_pipeline.source_interface import sha


def bind_uefa_match(official, directory, detail, target):
    """Return a typed fixture only after replaying the official identity, clock and score."""
    url = urlsplit(target['official_url'])
    native = re.fullmatch(r'/uefanationsleague/match/(\d+)--[^/]+/', url.path)
    if url.scheme != 'https' or url.hostname != 'www.uefa.com' or not native:
        raise ValueError('OFFICIAL_NATIONAL_MATCH_URL_REQUIRED')
    docs = Tree(official.decode()).root
    if not any(n.attrs.get('rel') == 'canonical' and n.attrs.get('href') == url.geturl()
               for n in docs.all(tag='link')):
        raise ValueError('OFFICIAL_NATIONAL_MATCH_CANONICAL_URL_MISMATCH')
    options = [json.loads(n.attrs['data-options']) for n in docs.all(tag='div')
               if n.attrs.get('data-options', '').startswith('{"matchOptions":')]
    official_match, = [o['matchOptions']['match'] for o in options
                       if o.get('isFemaleCompetition') is False
                       and o['matchOptions']['match']['id'] == native[1]
                       and o['matchOptions']['match']['status'] == 'Finished'
                       and o['matchOptions']['match'].get('competition', {}).get('id') == '2014']
    links = [a for a in Tree(directory.decode()).root.all(tag='a')
             if a.attrs.get('href') == url.geturl()]
    team_score = {' '.join(a.txt().split()) for a in links}
    if team_score != {target['official_result']}:
        raise ValueError('OFFICIAL_NATIONAL_RESULT_NOT_BOUND')
    context = target['provider']
    fixture = dict(provider_match_id=context['match_id'], level='SENIOR',
                   kickoff=official_match['kickOffTime']['dateTime'],
                   competition_key=context['competition_id'],
                   home=dict(id=context['home_id']), away=dict(id=context['away_id']),
                   official_mens_fixture=dict(scope='EXACT_OFFICIAL_MENS_COMPETITION_FIXTURE',
                     provider_match_id=context['match_id'], match_source_sha256=sha(detail),
                     official_source_sha256=sha(official)))
    source = dict(url=f"https://www.fotmob.com/match/{context['match_id']}", sha256=sha(detail))
    observation = parse_public_match(detail.decode(), source, fixture)
    native_names = [sheet['name'] for sheet in observation['sheets']]
    teams = [target['provider_names'][side] for side in ('home', 'away')]
    official_score = re.fullmatch(r'(.+?) (\d+)-(\d+) (.+)', target['official_result'])
    if (not official_score or native_names != teams
            or score_fields(observation['score']) != score_fields(f'{official_score[2]}-{official_score[3]}')
            or observation['identity_issues']):
        raise ValueError('OFFICIAL_NATIONAL_SQUAD_OR_SCORE_CONFLICT')
    return dict(fixture, url=source['url']), observation


def previous_team_bridge(db, raw, context, home, away):
    """Verify an explicit same-competition prior fixture before binding a team ID."""
    candidates = [row for row in payload(raw.decode())['content']['h2h']['matches']
                  if row.get('matchUrl', '').split('#')[-1] == context['corroborating_match_id']]
    if len(candidates) != 1:
        raise ValueError('NATIONAL_TEAM_BRIDGE_PRIOR_FIXTURE_NOT_UNIQUE')
    prior = candidates[0]
    check = db.execute("""
        SELECT m.*, h.level home_level, a.level away_level
        FROM international_matches m JOIN football_teams h ON m.home_team_key=h.team_key
        JOIN football_teams a ON m.away_team_key=a.team_key WHERE m.match_id=?
        """, (context['canonical_match_id'],)).fetchone()
    if (not check or check['home_level'] != 'SENIOR' or check['away_level'] != 'SENIOR'
            or check['competition_key'] != 'OFFICIAL_COMPETITION:UEFA_NATIONS_LEAGUE'
            or prior['league']['id'] != context['competition_id']
            or tuple(str(prior[side]['id']) for side in ('home', 'away')) != (home, away)
            or not prior['status']['finished'] or prior['status'].get('awarded')
            or instant(prior['status']['utcTime']) != instant(check['kickoff_utc'])
            or score_fields(prior['status']['scoreStr']) != score_fields(check['score'])):
        raise ValueError('NATIONAL_TEAM_BRIDGE_PRIOR_FIXTURE_MISMATCH')
    known = db.execute("SELECT team_key FROM football_team_provider_ids WHERE provider='FotMob' "
                       "AND provider_team_id=? AND evidence_id IS NOT NULL", (away,)).fetchone()
    if not known or known[0] != check['away_team_key']:
        raise ValueError('NATIONAL_TEAM_BRIDGE_KNOWN_SIDE_MISMATCH')
    return check['home_team_key']


def apply_fixture(db, packet, evidence_root, unit, *, registered_scope=None):
    """Apply a retained, independently bound match using the normal selected-player writer."""
    from squad_pipeline.coldstart_national import offlineapply
    from squad_pipeline.international_store import evidence, team
    from squad_pipeline.roster_policy import roster_decision

    def retained(item):
        fingerprint = item['content_sha256']
        if not re.fullmatch(r'[a-f0-9]{64}', fingerprint):
            raise ValueError('RETAINED_NATIONAL_SOURCE_DIGEST_REQUIRED')
        locator = evidence_root / 'bodies' / (fingerprint + '.response')
        raw = locator.read_bytes()
        if sha(raw) != fingerprint:
            raise ValueError('RETAINED_NATIONAL_SOURCE_DIGEST_MISMATCH')
        return raw, locator

    if packet.get('kind') == 'NAMED_FRIENDLY':
        from ops.cloud.historical_friendly import admit
        if not registered_scope:
            raise ValueError('VERIFIED_REGISTRATION_REQUIRED')
        return admit(db, packet, unit, retained, *registered_scope)
    if packet.get('kind') == 'DFB_SENIOR':
        from ops.cloud.historical_dfb import admit
        if not registered_scope:
            raise ValueError('VERIFIED_REGISTRATION_REQUIRED')
        return admit(db, packet, unit, retained, *registered_scope)
    if packet.get('kind') == 'VERIFIED_KNOCKOUT':
        from ops.cloud.historical_knockout import admit
        if not registered_scope:
            raise ValueError('KNOCKOUT_REQUIRES_VERIFIED_REGISTRATION')
        return admit(db, packet, unit, retained, *registered_scope)
    official, _ = retained(packet['official'])
    directory, _ = retained(packet['directory'])
    detail, path = retained(packet['provider'])
    target = packet['target']
    fixture, match = bind_uefa_match(official, directory, detail, target)
    date = match['madrid_date']
    if not unit['start'] <= date < unit['end_exclusive']:
        raise ValueError('NATIONAL_MATCH_OUTSIDE_UNIT')
    home, away = (str(fixture[side]['id']) for side in ('home', 'away'))
    bridge = packet.get('bridge')
    def registered(native):
        return db.execute("""
            SELECT t.display_name FROM football_team_provider_ids i JOIN football_teams t USING(team_key)
            WHERE i.provider='FotMob' AND i.provider_team_id=? AND i.evidence_id IS NOT NULL AND t.level='SENIOR'
            """, (native,)).fetchone()
    known = registered(home)
    if bridge:
        away_key = previous_team_bridge(db, detail, bridge, away, home)
        official_away = db.execute('SELECT display_name FROM football_teams WHERE team_key=?', (away_key,)).fetchone()
    else:
        official_away = registered(away)
    result = re.fullmatch(r'(.+?) (\d+)-(\d+) (.+)', target['official_result'])
    if (not known or not official_away
            or [known[0].casefold(), official_away[0].casefold()] != [result[1].casefold(), result[4].casefold()]):
        raise ValueError('NATIONAL_MATCH_OFFICIAL_ORDERED_SIDES_MISMATCH')
    selected = {}
    for pid in packet['player_ids']:
        links = db.execute("SELECT provider_player_id FROM verified_identity_links WHERE provider='FotMob' AND player_id=?",
                           (pid,)).fetchall()
        if len(links) != 1 or not roster_decision(db, unit['club_id'], pid, date)['included']:
            raise ValueError('NATIONAL_MATCH_PLAYER_NOT_APPLICABLE')
        selected[str(links[0][0])] = pid
    purl = packet['provider']['request']['url']
    if bridge:
        eid = evidence(db, dict(provider='FotMob', url=purl, sha256=sha(detail), path=str(path),
                           corroboration=dict(prior=bridge, official_fixture_sha256=sha(official),
                                              official_directory_sha256=sha(directory))),
                       'EXACT_PRIOR_ORDERED_MATCH_AND_VERIFIED_OPPONENT', 'RAW_RESPONSE_VERIFIED')
        team(db, target['provider_names']['away'], 'SENIOR', eid, 'FotMob', away, verified_key=away_key)
    capture = dict(url=purl, sha256=sha(detail), status='SUCCESS',
                   provider_match_id=fixture['provider_match_id'], path=str(path), body=detail)
    metrics = offlineapply(db, dict(managing_club_id=unit['club_id'],
                                   fixtures={fixture['provider_match_id']: fixture}), [capture], selected, date)
    if metrics['source_failures']:
        raise ValueError('RETAINED_NATIONAL_NEW_FIXTURE_FAILED:' + repr(metrics['source_failures']))
    return metrics
