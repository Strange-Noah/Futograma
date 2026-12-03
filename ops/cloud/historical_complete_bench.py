"""Resolve an observed bench with official shirt scope and a complete exact event ledger."""

from collections import Counter
import re

from ops.cloud.coldstart_acceptance import apply_appearance
from ops.cloud.foundation_acceptance import retained_directory
from ops.cloud.historical_unit import artifact
from squad_pipeline.canonical_fixture import instant, score_fields
from squad_pipeline.identity_registry import lookup
from squad_pipeline.international_discovery import payload
from squad_pipeline.international_fotmob import parse_public_club_match
from squad_pipeline.live_parse import Tree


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


def apply_batch(db, records, service, unit):
    counts = Counter(supplemented=0, already_accepted=0)
    for item in records:
        capture = artifact(item['detail'])
        raw = service.store.read(capture).decode()
        mid = item['canonical_match']
        stored = db.execute("""
            SELECT m.* FROM matches m JOIN canonical_fixture_sources s USING(match_id)
            WHERE m.match_id=? AND s.domain='CLUB' AND s.provider='FotMob' AND s.provider_match_id=?
            """, (mid, str(capture.request.expected_ids['match']))).fetchone()
        if not stored or not unit['start'] <= stored['local_date'] < unit['end_exclusive']:
            raise ValueError('BENCH_REPORT_REQUIRES_EXACT_ADMITTED_MATCH')
        club = unit['club_id']
        side = 'home' if stored['home_id'] == club else 'away'
        if stored[side + '_id'] != club or stored['competition_id'] != item['competition']:
            raise ValueError('BENCH_REPORT_CLUB_HANDOFF_MISMATCH')
        proof = item['official']
        page = retained_directory(proof, service, 'ligue1.com')
        resource = capture.request
        context = resource.context
        fixture = dict(provider_match_id=resource.expected_ids['match'],
                       home=dict(id=context['home_id']),away=dict(id=context['away_id']),
                       kickoff=stored['kickoff'],competition_key=str(item['competition']),
                       official_mens_fixture=dict(scope='EXACT_OFFICIAL_MENS_CLUB_FIXTURE',
                           provider_match_id=resource.expected_ids['match'],match_source_sha256=capture.content_sha256,
                           official_source_sha256=proof['sha256']))
        detail = parse_public_club_match(raw, dict(url=resource.url, sha256=capture.content_sha256), fixture)
        if (score_fields(detail['score']) != score_fields(stored['result']) or detail['identity_issues']
                or instant(detail['kickoff_utc']) != instant(stored['kickoff'])):
            raise ValueError('BENCH_REPORT_EXACT_DETAIL_DIFFERS')
        teams = detail['sheets']
        shirt_groups = lineup_numbers(page)
        scoped_sheets = []
        for index, sheet in enumerate(teams):
            full = True
            for role, groups in shirt_groups.items():
                shirts = [str(p['shirt']) for p in sheet['players'] if p['role'] == role]
                full &= len(shirts) == len(set(shirts)) and groups.count(set(shirts)) == 1
            if full:
                scoped_sheets.append(index)
        if scoped_sheets != [0,1]:
            raise ValueError('BENCH_REPORT_BOTH_OFFICIAL_SQUADS_DIFFER')
        roster = teams[0 if side == 'home' else 1]
        unused = complete_provider_played(raw, detail, side)
        source = dict(provider='LFP', url=proof['url'], sha256=proof['sha256'],
                      path=f"bodies/{proof['sha256']}.response", match_events_sha256=capture.content_sha256)
        for player in roster['players']:
            if str(player['provider_player_id']) not in unused:
                continue
            if player['role'] != 'bench':
                raise ValueError('BENCH_REPORT_STARTER_NOT_IN_PLAYED_SET')
            key = 'fotmob:' + str(player['provider_player_id'])
            pid = lookup(db, club, dict(player, provider_key=key))
            existing = db.execute('SELECT minutes,participation_status FROM player_match_minutes '
                                  'WHERE club_id=? AND match_id=? AND player_id=?',(club,mid,pid)).fetchone()
            if not existing:
                raise ValueError('BENCH_REPORT_VERIFIED_EXISTING_PERSON_REQUIRED')
            if tuple(existing) == (0,'UNUSED_SUBSTITUTE'):
                counts['already_accepted'] += 1
                continue
            if existing[0] is not None or existing[1] != 'BENCH_PARTICIPATION_UNKNOWN':
                raise ValueError('BENCH_REPORT_EXISTING_FACT_CONFLICT')
            fact = dict(player, provider_key=key, minutes=0, participation_status='UNUSED_SUBSTITUTE',
                        minutes_precision='OFFICIAL_MATCHDAY_SCOPE_COMPLETE_PAIRED_EVENT_REPLAY',
                        source_path='Official starting and substitutes sets; exact finished FotMob events and minute stats')
            result = apply_appearance(db, club, mid, fact, source, stored['local_date'], 'BACKFILL',
                                      canonical_player_id=pid, supplement_unknown=True)
            if result['state'] != 'SUPPLEMENTED_UNKNOWN':
                raise ValueError('BENCH_REPORT_PARTICIPATION_GATE_REJECTED')
            counts['supplemented'] += 1
    return dict(counts)
