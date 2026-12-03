"""Resolve an observed bench with official shirt scope and a complete exact event ledger."""

from collections import Counter
from datetime import datetime
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from ops.cloud.coldstart_acceptance import apply_appearance
from ops.cloud.foundation_acceptance import retained_directory, replay
from ops.cloud.historical_unit import artifact
from squad_pipeline.canonical_fixture import instant, score_fields
from squad_pipeline.identity_pipeline import Candidate, Record, persist_verified_alias, verify_identity
from squad_pipeline.identity_registry import forms, lookup
from squad_pipeline.identity_sources import fotmob
from squad_pipeline.international_discovery import payload
from squad_pipeline.international_fotmob import parse_public_club_match
from squad_pipeline.live_parse import Tree, canon


def lineup_numbers(page):
    groups = {}
    for heading, values in [('Lineup', 'starters'), ('Substitutes', 'bench')]:
        groups[values] = []
        for node in Tree(page).root.all(tag='p'):
            text = ' '.join(node.txt().split())
            if text.startswith(heading + ' '):
                shirts = re.findall(r'(?<!\S)(\d{1,2})(?=\s+[^\d])', text)
                if len(shirts) == len(set(shirts)):
                    groups[values].append(set(shirts))
    return groups


def asse_lineup(page, url, match):
    tree = Tree(page).root
    metadata = {m.attrs.get('property'): m.attrs.get('content', '') for m in tree.all(tag='meta')}
    local_time = datetime.fromisoformat(instant(match['kickoff'])).astimezone(ZoneInfo('Europe/Paris'))
    expected_time = local_time.strftime('%A %-d %B - %Hh%M')
    scores = [int(n.txt()) for n in tree.all('score', tag='td')
              if n.attrs['class'] == 'score' and n.txt().isdigit()]
    if (metadata.get('og:url') != url
            or not re.fullmatch(r'/en/lives/[^/]+-l[0-9]+/', urlsplit(url).path)
            or not any(n.txt().endswith(' | ' + expected_time) for n in tree.all('stade'))
            or f'/content/{local_time:%Y/%m}/' not in urlsplit(metadata.get('og:image', '')).path
            or len(scores) != 2
            or dict(zip(('home_score', 'away_score'), scores)) != score_fields(match['result'])):
        raise ValueError('ASSE_OFFICIAL_MATCH_IDENTITY_DIFFERS')
    groups = {'starters': [], 'bench': []}
    for side in tree.one('compos').all('joueurs'):
        role = None
        for node in side.children:
            if not hasattr(node, 'attrs'):
                continue
            classes = node.attrs.get('class', '').split()
            if 'ss_titre' in classes:
                heading = node.txt().split(' - ', 1)[0]
                role = {'Starting XI': 'starters', 'Substitutes': 'bench'}.get(heading)
                if role is None:
                    raise ValueError('ASSE_OFFICIAL_SQUAD_ROLE_UNKNOWN')
                groups[role].append([])
            if 'joueur' in classes:
                if role is None:
                    raise ValueError('ASSE_OFFICIAL_SQUAD_ROLE_UNKNOWN')
                shirt = node.one('numero').txt()
                surname = canon(node.one('nom').one('nom').txt())
                groups[role][-1].append((shirt, surname))
    if any(len(groups[r]) != 2 for r in groups):
        raise ValueError('ASSE_OFFICIAL_SQUADS_INCOMPLETE')
    for role, teams in groups.items():
        if any(len(team) != len(dict(team)) or not all(s.isdigit() and name for s, name in team)
               for team in teams):
            raise ValueError('ASSE_OFFICIAL_SHIRT_SET_INVALID')
        groups[role] = [dict(team) for team in teams]
    return groups


def corroborated_club_bench(page, url, match, detail, side):
    tree = Tree(page).root
    metadata = {m.attrs.get('property'): m.attrs.get('content') for m in tree.all(tag='meta')}
    date = datetime.fromisoformat(match['local_date'])
    months = ('janvier', 'février', 'mars', 'avril', 'mai', 'juin',
              'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre')
    date_label = f'{date.day} {months[date.month - 1]} {date.year}'
    title, = tree.all(tag='h1')
    fixture = re.match(r'^([^/]+)/([^()]+)\s+\((\d+)-(\d+)\)', title.txt())
    if (metadata.get('og:url') != url or not fixture
            or not any(date_label in n.txt() for n in tree.all('date', tag='div'))
            or score_fields('-'.join(fixture.groups()[2:])) != score_fields(match['result'])):
        raise ValueError('CORROBORATING_BENCH_MATCH_SCOPE_DIFFERS')
    own = 0 if side == 'home' else 1
    for index, name in enumerate(fixture.groups()[:2]):
        expected = {'psg'} if index == own else {canon(detail['sheets'][index]['name'])}
        if canon(name) not in expected:
            raise ValueError('CORROBORATING_BENCH_TEAM_SCOPE_DIFFERS')
    labels = set()
    for node in tree.all(tag='p'):
        match_text = re.search(r'Le banc du PSG\s*:\s*([^:]+?)(?:\s+La composition|$)',
                               ' '.join(node.txt().split()))
        if match_text:
            labels.add(tuple(canon(n) for n in match_text[1].strip(' .').split(',')))
    reported, = labels
    bench = [p for p in detail['sheets'][own]['players'] if p['role'] == 'bench']
    if len(reported) != len(set(reported)) or len(reported) != len(bench):
        raise ValueError('CORROBORATING_BENCH_SIZE_DIFFERS')
    resolved = set()
    for name in reported:
        players = []
        for player in bench:
            parts = re.split(r'[\s-]+', player['name'])
            exact_names = {canon(' '.join(parts[i:j])) for i in range(len(parts))
                           for j in range(i + 1, len(parts) + 1)}
            if len(parts) > 1:
                exact_names.add(canon(parts[0][0] + ' ' + ' '.join(parts[1:])))
            if name in exact_names:
                players.append(str(player['provider_player_id']))
        if len(players) != 1:
            raise ValueError('CORROBORATING_BENCH_IDENTITY_NOT_UNIQUE')
        resolved.add(players[0])
    if len(resolved) != len(bench):
        raise ValueError('CORROBORATING_BENCH_IDENTITIES_DIFFER')
    return resolved


def complete_provider_played(raw, parsed, side):
    data = payload(raw)
    details = data['content']
    facts = details['matchFacts']
    ledger = facts['events']
    home = side == 'home'
    if (str(facts['matchId']) != parsed['provider_match_id'] or ledger['ongoing'] is not False
            or 'Substitution' not in ledger['eventTypes'] or 'Half' not in ledger['eventTypes']):
        raise ValueError('COMPLETE_PROVIDER_EVENT_LEDGER_REQUIRED')
    sheet = parsed['sheets'][0 if home else 1]
    sources = {str(p['provider_player_id']): p for p in sheet['players']}
    active = {pid for pid,p in sources.items() if p['role'] == 'starters'}
    played = set(active)
    entered = [e for e in ledger['events'] if e['type'] == 'Substitution' and e['isHome'] is home]
    if not entered:
        raise ValueError('COMPLETE_PROVIDER_SUBSTITUTION_PAIRS_REQUIRED')
    for event in entered:
        if len(event['swap']) != 2:
            raise ValueError('COMPLETE_PROVIDER_SUBSTITUTION_PAIRS_REQUIRED')
        incoming, outgoing = (str(p['id']) for p in event['swap'])
        if incoming not in sources or incoming in played or outgoing not in active:
            raise ValueError('COMPLETE_PROVIDER_SUBSTITUTION_SEQUENCE_CONFLICT')
        active.remove(outgoing)
        active.add(incoming)
        played.add(incoming)
    numeric = {pid for pid,p in sources.items() if p['reported_minutes'] is not None and p['reported_minutes'] > 0}
    if played != numeric:
        raise ValueError('COMPLETE_PROVIDER_EVENTS_AND_PLAYED_STATS_DIFFER')
    return set(sources) - played


def admit_lega_b_identity(db, service, unit, spec):
    profile = artifact(spec['profile'])
    metadata = dict(profile.metadata, url=profile.request.url, sha256=profile.content_sha256)
    person, = fotmob(service.store.read(profile).decode(), metadata)
    native = person.provider_ids['FotMob']
    team = person.raw_fields['primary_team']
    if (urlsplit(profile.request.url).hostname != 'www.fotmob.com'
            or native != str(profile.request.expected_ids['player'])
            or str(unit['club_id']) not in person.raw_fields['career_clubs']):
        raise ValueError('BENCH_IDENTITY_PROFILE_CAREER_DIFFERS')
    official_capture = spec['official_roster']
    official_url = official_capture['url']
    if urlsplit(official_url).path != '/seriebkt/squadra/' + canon(team['teamName']):
        raise ValueError('BENCH_IDENTITY_OFFICIAL_CLUB_SCOPE_DIFFERS')
    page = retained_directory(official_capture, service, 'www.legab.it')
    cards = Tree(page).root.all('card-rosa')
    candidates = []
    for card in cards:
        name, = card.all(tag='h4')
        if any(forms(name.txt()) & forms(alias) for alias in person.names):
            dob, = re.findall(r'Nato il\s+(\d{2}/\d{2}/\d{4})', card.txt())
            candidates.append((name.txt(), datetime.strptime(dob, '%d/%m/%Y').date().isoformat()))
    (name, dob), = candidates
    official = Record(official_url, official_capture['sha256'], 'Lega B roster player card name and birth date',
                      'LegaB', [name], birth_date=dob, official_clubs=[str(team['teamId'])],
                      authority='OFFICIAL')
    official_request, squad, _ = replay(service, spec['retained_club_squad'])
    sheet, = squad.native['sheets']
    if sheet['configured_club_id'] != unit['club_id'] or not sheet['complete_squad']:
        raise ValueError('BENCH_IDENTITY_EXISTING_CLUB_SQUAD_SCOPE_DIFFERS')
    pid = spec['existing_player_id']
    registered, = [p for p in sheet['players'] if lookup(db, unit['club_id'], p) == pid]
    archived_names = [registered['name'], *registered['source_names']]
    if (not any(forms(n) & forms(name) for n in archived_names)
            or not db.execute("SELECT 1 FROM canonical_fixture_sources WHERE provider=? AND provider_match_id=?",
                              (official_request.provider, official_request.expected_ids['match'])).fetchone()):
        raise ValueError('BENCH_IDENTITY_CANONICAL_CLUB_SOURCE_DIFFERS')
    proof = verify_identity(person, Candidate(pid, archived_names + [name], [official]))
    if not proof['verified']:
        raise ValueError('BENCH_IDENTITY_INDEPENDENT_VERIFICATION_REQUIRED')
    for source in (person, official):
        persist_verified_alias(db, source, dict(identity_status='VERIFIED', player_id=pid,
                               identity_proof=proof['proof'], source_record=source.evidence()), person.observed_on)
    return pid


def add_retained_bench_rows(db, service, unit, item):
    request, observation, proof = replay(service, item['archived_bench'])
    mid = item['canonical_match']
    if request.provider not in {'Sky', 'Torlytics'}:
        raise ValueError('RETAINED_BENCH_EVENT_SOURCE_UNSUPPORTED')
    match = db.execute("SELECT * FROM matches WHERE match_id=?", (mid,)).fetchone()
    sheet, = [s for s in observation.native['sheets'] if s['configured_club_id'] == unit['club_id']]
    fixture = observation.native['fixture']
    side = 'home' if match['home_id'] == unit['club_id'] else 'away'
    scope = observation.native['legacy_mapping_context']
    exact = db.execute("""SELECT 1 FROM canonical_fixture_sources
        WHERE domain='CLUB' AND match_id=? AND provider=? AND json_extract(evidence_json,'$.url')=?
          AND json_extract(evidence_json,'$.sha256')=? LIMIT 1""",
                       (mid, request.provider, proof['url'], proof['sha256'])).fetchone()
    if (not exact or not unit['start'] <= match['local_date'] < unit['end_exclusive']
            or scope[side + '_club_id'] != unit['club_id']
            or scope['competition_id'] != match['competition_id']
            or instant(fixture['kickoff']) != instant(match['kickoff'])
            or score_fields(fixture['score']) != score_fields(match['result'])
            or not sheet['complete_squad'] or not sheet['complete_events']):
        raise ValueError('RETAINED_BENCH_EVENT_SOURCE_BINDING_DIFFERS')
    stored = {(canon(name), role) for name, role in db.execute(
        'SELECT source_name,role FROM squad_observations WHERE match_id=? AND club_id=?',
        (mid, unit['club_id']))}
    observed = {(canon(p['name']), p['role']) for p in sheet['players']}
    if not stored <= observed:
        raise ValueError('RETAINED_BENCH_EVENT_SOURCE_ROSTER_DIFFERS')
    count = 0
    for player in sheet['players']:
        if (canon(player['name']), player['role']) in stored:
            continue
        if (player['role'] != 'bench' or player['status'] != 'UNUSED_SUBSTITUTE'
                or player['derived_minutes'] != 0):
            raise ValueError('RETAINED_BENCH_EVENT_SOURCE_HAS_PLAYED_ROWS')
        pid = lookup(db, unit['club_id'], player)
        if pid is None:
            raise ValueError('RETAINED_BENCH_PLAYER_IDENTITY_UNBOUND')
        verified_provider_id, = [r[0] for r in db.execute("""SELECT provider_player_id
          FROM verified_identity_links WHERE provider='FotMob' AND player_id=?""", (pid,))]
        source = dict(provider=request.provider, **proof, path=artifact(item['archived_bench']).locator,
                      identity_source='verified_identity_links/FotMob')
        fact = dict(player, provider_player_id=verified_provider_id,
                    provider_key='fotmob:' + verified_provider_id, minutes=0,
                    participation_status='UNUSED_SUBSTITUTE',
                    minutes_precision='COMPLETE_MATCHDAY_SQUAD_AND_EVENT_REPLAY',
                    source_path='Exact retained lineup, complete events and independently verified player identity')
        result = apply_appearance(db, unit['club_id'], mid, fact, source, match['local_date'], 'BACKFILL',
                                  canonical_player_id=pid)
        if result['state'] != 'RECORDED' or result['quality']['decision'] != 'ACCEPT':
            raise ValueError('RETAINED_BENCH_ADMISSION_GATE_REJECTED')
        count += 1
    return count


def official_club_report_increment(db, service, unit, item, *, verify_only=False):
    from squad_pipeline.live_parse import mancity_report_squad
    from squad_pipeline.minute_policy import select

    mid = item['canonical_match']
    club = unit['club_id']
    proof = item['club_report']
    stored = db.execute("""SELECT m.*,s.evidence_json AS report_evidence
         FROM matches m JOIN canonical_fixture_sources s USING(match_id)
         WHERE m.match_id=? AND s.domain='CLUB' AND s.provider='Mancity'
           AND json_extract(s.evidence_json,'$.url')=?
           AND json_extract(s.evidence_json,'$.sha256')=?""", (mid, proof['url'], proof['sha256'])).fetchone()
    if not stored or club not in (stored['home_id'], stored['away_id']):
        raise ValueError('CLUB_REPORT_ADMITTED_FIXTURE_REQUIRED')
    fixture = json.loads(stored['report_evidence'])['fixture_evidence']
    if not unit['start'] <= stored['local_date'] < unit['end_exclusive']:
        raise ValueError('CLUB_REPORT_FIXTURE_OUT_OF_SCOPE')
    report = mancity_report_squad(retained_directory(proof, service, 'www.mancity.com'), proof['url'], club)
    request, observation, retained = replay(service, item['detail'])
    detail = observation.native
    sides = detail['sheets']
    scores = score_fields(stored['result'])
    side = 'home' if stored['home_id'] == club else 'away'
    if (not observation.completeness.get('squad') or detail['identity_issues']
            or str(stored['competition_id']) != detail['competition_key']
            or scores != score_fields(detail['score']) or scores != score_fields(fixture['score'])
            or instant(stored['kickoff']) != instant(detail['kickoff_utc'])
            or instant(stored['kickoff']) != instant(fixture['structured_kickoff'])
            or report['article_date'][:10] != stored['local_date']):
        raise ValueError('CLUB_REPORT_SCORED_FIXTURE_DIFFERS')
    for index, field in enumerate(('home_id', 'away_id')):
        known = stored[field]
        true_name = sides[index]['name']
        legacy_name = fixture['ordered_teams'][index]
        if known is not None and str(known) != str(sides[index]['provider_team_id']):
            raise ValueError('CLUB_REPORT_PROVIDER_TEAM_ID_DIFFERS')
        if canon(true_name) != canon(legacy_name):
            from squad_pipeline.identity_sources import meta

            alias_proof = item['official_league_fixture']
            official = retained_directory(alias_proof, service, 'www.premierleague.com')
            title = meta(official).get('og:title', '')
            expected = ' vs '.join(s['name'] for s in sides)
            alternate = item['official_league_report']
            report_raw = retained_directory(alternate, service, 'www.premierleague.com')
            report_root = Tree(report_raw).root
            date = datetime.fromisoformat(stored['local_date']).strftime('%d %B %Y')
            paragraphs = [p.txt().casefold() for p in report_root.all(tag='p')]
            if (not title.startswith(expected + ' Match ')
                    or not any(p.txt() == date for p in report_root.all(tag='time'))
                    or not any(all(n.casefold() in p for n in (true_name, sides[1 - index]['name'],
                                                               f"{scores['home_score']}-{scores['away_score']}"))
                               for p in paragraphs)
                    or not any(re.search(r'\b' + re.escape(legacy_name.casefold()) + r'\b', p)
                               for p in paragraphs)):
                raise ValueError('CLUB_REPORT_LATE_TEAM_ALIAS_NOT_CORROBORATED')
    supplied = artifact(item['detail'])
    unused = complete_provider_played(service.store.read(supplied).decode(), detail, side)
    own = sides[0 if side == 'home' else 1]
    if str(own['provider_team_id']) != str(club):
        raise ValueError('CLUB_REPORT_OWN_TEAM_DIFFERS')
    players = {}
    for athlete in own['players']:
        native = str(athlete['provider_player_id'])
        athlete = dict(athlete, provider_key='fotmob:' + native)
        pid = lookup(db, club, athlete)
        if pid is None:
            raise ValueError('CLUB_REPORT_PLAYER_IDENTITY_UNBOUND')
        aliases = [athlete['name'], *(r[0] for r in db.execute(
            'SELECT DISTINCT source_name FROM verified_name_aliases WHERE player_id=?', (pid,)))]
        names = set()
        for alias in aliases:
            words = alias.split()
            names.update(canon(' '.join(words[i:j])) for i in range(len(words)) for j in range(i + 1, len(words) + 1))
        players[native] = (pid, athlete, names)
    groups = [
        (report['starters'], {n for n, (_, p, _) in players.items() if p['role'] == 'starters'}),
        (report['listed_bench'], unused),
        ([re.sub(r"\s+\d+(?:\+\d+)?[’']?\.?$", '', name) for name in report['replacement_mentions']],
         {n for n, (_, p, _) in players.items() if p['role'] == 'bench'} - unused),
    ]
    for labels, ids in groups:
        matched = set()
        for label in labels:
            hits = {n for n in ids if canon(label) in players[n][2]}
            if len(hits) != 1:
                raise ValueError('CLUB_REPORT_SQUAD_LABEL_IS_AMBIGUOUS:' + label)
            matched.update(hits)
        if matched != ids or len(labels) != len(ids):
            raise ValueError('CLUB_REPORT_SQUAD_SCOPE_DIFFERS')
    counts = Counter(supplemented=0, already_accepted=0, new_rows=0)
    source = dict(provider='FotMob', **retained, path=supplied.locator, official_report=proof)
    if 'official_league_fixture' in item:
        source.update(official_league_fixture=item['official_league_fixture'],
                      official_league_report=item['official_league_report'])
    for native, (pid, player, _) in players.items():
        if native in unused:
            player.update(minutes=0, participation_status='UNUSED_SUBSTITUTE',
                          minutes_precision='OFFICIAL_CLUB_MATCHDAY_BENCH_AND_COMPLETE_EVENTS')
        if type(player['minutes']) is not int:
            raise ValueError('CLUB_REPORT_EXACT_MINUTES_REQUIRED')
        previous = db.execute("""SELECT participation_status,minutes FROM player_match_minutes
            WHERE club_id=? AND match_id=? AND player_id=?""", (club, mid, pid)).fetchone()
        if previous and previous['minutes'] is not None:
            if tuple(previous) != (player['participation_status'], player['minutes']):
                comparison = select([
                    dict(status=previous['participation_status'], minutes=previous['minutes'],
                         provider='RETAINED_ACCEPTED'),
                    dict(status=player['participation_status'], minutes=player['minutes'], provider='FotMob'),
                ])
                if (previous['participation_status'] != player['participation_status']
                        or not comparison['accepted']
                        or comparison['selected_source']['provider'] != 'RETAINED_ACCEPTED'):
                    raise ValueError('CLUB_REPORT_EXISTING_MINUTE_VALUE_DIFFERS')
            counts['already_accepted'] += 1
            continue
        if verify_only:
            raise ValueError('CLUB_REPORT_APPEARANCE_NOT_ADMITTED')
        result = apply_appearance(db, club, mid, player, source, stored['local_date'], 'BACKFILL',
                                  canonical_player_id=pid, supplement_unknown=True)
        if result['state'] == 'SUPPLEMENTED_UNKNOWN':
            counts['supplemented'] += 1
        elif previous is None and result['state'] == 'RECORDED' and result['quality']['decision'] == 'ACCEPT':
            counts['new_rows'] += 1
        else:
            raise ValueError('CLUB_REPORT_APPEARANCE_REPLAY_REJECTED')
    return counts


def apply_batch(db, records, service, unit):
    counts = Counter(supplemented=0, already_accepted=0, new_rows=0)
    for item in records:
        if 'club_report' in item:
            counts.update(official_club_report_increment(db, service, unit, item))
            continue
        if 'archived_bench' in item:
            counts['new_rows'] += add_retained_bench_rows(db, service, unit, item)
            continue
        capture = artifact(item['detail'])
        raw = service.store.read(capture).decode()
        mid = item['canonical_match']
        official_match = item.get('official_match')
        official_capture = artifact(official_match) if official_match else None
        provider, source_match = ('PSG', official_capture.request.expected_ids['match']) if official_match else (
            'FotMob', capture.request.expected_ids['match'])
        stored = db.execute("""
            SELECT m.* FROM matches m JOIN canonical_fixture_sources s USING(match_id)
            WHERE m.match_id=? AND s.domain='CLUB' AND s.provider=? AND s.provider_match_id=?
            """, (mid, provider, str(source_match))).fetchone()
        if not stored or not unit['start'] <= stored['local_date'] < unit['end_exclusive']:
            raise ValueError('BENCH_REPORT_REQUIRES_EXACT_ADMITTED_MATCH')
        club = unit['club_id']
        side = 'home' if stored['home_id'] == club else 'away'
        if stored[side + '_id'] != club or stored['competition_id'] != item['competition']:
            raise ValueError('BENCH_REPORT_CLUB_HANDOFF_MISMATCH')
        proof = item['official']
        source_host = urlsplit(proof['url']).hostname
        official_fingerprint = proof['sha256']
        if source_host == 'www.culturepsg.com':
            anchor = item['official_fixture']
            candidates = db.execute("""
                SELECT evidence_json FROM canonical_fixture_sources
                WHERE match_id=? AND domain='CLUB' AND provider=?
                """, (mid, anchor['provider']))
            provenance = [(r.get('url'), r.get('sha256'))
                          for row in candidates for r in (json.loads(row[0]),)]
            if (anchor['url'], anchor['sha256']) not in provenance:
                raise ValueError('CORROBORATING_BENCH_OFFICIAL_ANCHOR_REQUIRED')
            retained_directory(anchor, service, 'www.psg.fr')
            official_fingerprint = anchor['sha256']

        resource = capture.request
        context = resource.context
        fixture = dict(provider_match_id=resource.expected_ids['match'],
                       home=dict(id=context['home_id']),away=dict(id=context['away_id']),
                       kickoff=stored['kickoff'],competition_key=str(item.get('provider_competition', item['competition'])),
                       official_mens_fixture=dict(scope='EXACT_OFFICIAL_MENS_CLUB_FIXTURE',
                           provider_match_id=resource.expected_ids['match'],match_source_sha256=capture.content_sha256,
                           official_source_sha256=official_fingerprint))
        detail = parse_public_club_match(raw, dict(url=resource.url, sha256=capture.content_sha256), fixture)
        if (score_fields(detail['score']) != score_fields(stored['result']) or detail['identity_issues']
                or instant(detail['kickoff_utc']) != instant(stored['kickoff'])):
            raise ValueError('BENCH_REPORT_EXACT_DETAIL_DIFFERS')
        teams = detail['sheets']
        roster = teams[0 if side == 'home' else 1]
        unused = complete_provider_played(raw, detail, side)
        verified_shirts = None
        new_identities = set()
        if official_match:
            _, observed, retained_source = replay(service, official_match)
            fixture = observed.native['fixture']
            sheet, = observed.native['sheets']
            if (not observed.completeness.get('roster_structure') or not sheet['complete_squad']
                    or sheet['configured_club_id'] != club
                    or instant(fixture['kickoff']) != instant(stored['kickoff'])
                    or str(fixture['source_teams'][side]['id']) != sheet['provider_team_id']
                    or retained_source != proof):
                raise ValueError('PSG_OFFICIAL_MATCHDAY_SCOPE_DIFFERS')
            identities = {}
            for p in roster['players']:
                provider_id = str(p['provider_player_id'])
                if provider_id not in unused:
                    continue
                direct = lookup(db, club, dict(p, provider_key='fotmob:' + provider_id))
                matched = []
                for candidate in sheet['players']:
                    if candidate['role'] != 'bench':
                        continue
                    canonical_id = lookup(db, club, candidate)
                    names = {canon(n) for n in [candidate['name'], *candidate['source_names']]}
                    same_identity = (direct == canonical_id if direct is not None
                                     else canon(p['name']) in names)
                    if canonical_id is not None and same_identity:
                        matched.append((canonical_id, candidate['provider_key']))
                if len(matched) == 1:
                    identities[provider_id] = matched[0]
            source = dict(provider='PSG', **proof, path=official_capture.locator,
                          match_events_sha256=capture.content_sha256)
        else:
            if source_host == 'www.culturepsg.com':
                provider = 'CulturePSG'
                page = retained_directory(proof, service, source_host)
                corroborated = corroborated_club_bench(page, proof['url'], stored, detail, side)
                if not unused <= corroborated:
                    raise ValueError('CORROBORATING_UNUSED_BENCH_SCOPE_DIFFERS')
                new_identities = {admit_lega_b_identity(db, service, unit, spec)
                                  for spec in item.get('bench_identity_inputs', [])}
            elif source_host == 'www.asse.fr':
                provider = 'ASSE'
                page = retained_directory(proof, service, 'www.asse.fr')
                shirt_groups = asse_lineup(page, proof['url'], stored)
                own_side, = [index for index, sheet in enumerate(teams)
                             if canon(sheet['name']) in {'saintetienne', 'assaintetienne'}]
                for index, sheet in enumerate(teams):
                    official_index = 1 if index == own_side else 0
                    for role, groups in shirt_groups.items():
                        shirts = [str(p['shirt']) for p in sheet['players'] if p['role'] == role]
                        official_names = groups[official_index]
                        official_shirts = set(official_names)
                        if len(shirts) != len(set(shirts)) or len(shirts) != len(official_shirts):
                            raise ValueError('BENCH_REPORT_OFFICIAL_SQUAD_SIZE_DIFFERS')
                        if role == 'starters' or index == own_side:
                            if set(shirts) != official_shirts:
                                raise ValueError('BENCH_REPORT_OFFICIAL_SQUAD_BINDING_DIFFERS')
                        else:
                            verified_shirts = set()
                            for p in sheet['players']:
                                shirt = str(p['shirt'])
                                words = p['name'].split()
                                surnames = {canon(' '.join(words[i:])) for i in range(len(words))}
                                if p['role'] == role and official_names.get(shirt) in surnames:
                                    verified_shirts.add(shirt)
            else:
                provider = 'LFP'
                page = retained_directory(proof, service, 'ligue1.com')
                shirt_groups = lineup_numbers(page)
                for sheet in teams:
                    for role, groups in shirt_groups.items():
                        shirts = [str(p['shirt']) for p in sheet['players'] if p['role'] == role]
                        if len(shirts) != len(set(shirts)) or groups.count(set(shirts)) != 1:
                            raise ValueError('BENCH_REPORT_BOTH_OFFICIAL_SQUADS_DIFFER')
            identities = {}
            source = dict(provider=provider, **proof, path=f"bodies/{proof['sha256']}.response",
                          match_events_sha256=capture.content_sha256,
                          official_fixture_sha256=official_fingerprint)
        for player in roster['players']:
            if str(player['provider_player_id']) not in unused:
                continue
            if player['role'] != 'bench':
                raise ValueError('BENCH_REPORT_STARTER_NOT_IN_PLAYED_SET')
            if verified_shirts is not None and str(player['shirt']) not in verified_shirts:
                continue
            key = 'fotmob:' + str(player['provider_player_id'])
            if official_match:
                pid, key = identities.get(str(player['provider_player_id']), (None, None))
                if pid is None:
                    continue
                registered = db.execute("SELECT source_name FROM squad_observations "
                                        "WHERE club_id=? AND match_id=? AND player_id=? AND role='bench'",
                                        (club, mid, pid)).fetchone()
                if not registered:
                    continue
            else:
                pid = lookup(db, club, dict(player, provider_key=key))
                if pid is None and source['provider'] == 'CulturePSG':
                    continue
            existing = db.execute('SELECT minutes,participation_status FROM player_match_minutes '
                                  'WHERE club_id=? AND match_id=? AND player_id=?',(club,mid,pid)).fetchone()
            if not existing and pid not in new_identities:
                raise ValueError('BENCH_REPORT_VERIFIED_EXISTING_PERSON_REQUIRED')
            if existing and tuple(existing) == (0,'UNUSED_SUBSTITUTE'):
                counts['already_accepted'] += 1
                continue
            if existing and (existing[0] is not None or existing[1] != 'BENCH_PARTICIPATION_UNKNOWN'):
                raise ValueError('BENCH_REPORT_EXISTING_FACT_CONFLICT')
            fact = dict(player, provider_key=key, minutes=0, participation_status='UNUSED_SUBSTITUTE',
                        minutes_precision='OFFICIAL_MATCHDAY_SCOPE_COMPLETE_PAIRED_EVENT_REPLAY',
                        source_path='Official starting and substitutes sets; exact finished FotMob events and minute stats')
            result = apply_appearance(db, club, mid, fact, source, stored['local_date'], 'BACKFILL',
                                      canonical_player_id=pid, supplement_unknown=True)
            if not existing and result['state'] == 'RECORDED' and result['quality']['decision'] == 'ACCEPT':
                counts['new_rows'] += 1
            elif result['state'] == 'SUPPLEMENTED_UNKNOWN':
                counts['supplemented'] += 1
            else:
                raise ValueError('BENCH_REPORT_PARTICIPATION_GATE_REJECTED')
    return dict(counts)
