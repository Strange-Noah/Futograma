"""Resolve bench participation from an official complete matchday sheet and minute table."""

from collections import Counter
import re
from zoneinfo import ZoneInfo

from ops.cloud.coldstart_acceptance import apply_appearance
from ops.cloud.foundation_acceptance import replay
from squad_pipeline.canonical_fixture import instant, score_fields
from squad_pipeline.identity_registry import lookup
from squad_pipeline.source_interface import sha


def shirts(text):
    rows = re.findall(r'^([0-9]+) (?:GK|DF|MF|FW) .+', text, re.M)
    if len(rows) != len(set(rows)):
        raise ValueError('FIFA_MATCHDAY_SHIRT_COLLISION')
    return set(rows)


def bench_facts(text, name, own, kickoff, score, ordered_labels):
    pages = {int(n): page for n, page in re.findall(
        r'\fPAGE (\d+)\n(.*?)(?=\fPAGE \d+\n|\Z)', text.replace('\x00',''), re.S)}
    first = pages[1].splitlines()
    fourth = pages[4].splitlines()
    if first[2:4] != fourth[2:4] or not re.search(r'\bv\.\s', first[2]):
        raise ValueError('FIFA_MATCHDAY_REPORT_HEADERS_DIFFER')
    result = re.fullmatch(r'(.+?) v\. (.+?) (\d+-\d+) \(.*\)', first[2])
    if (not result or [result[1], result[2]] != ordered_labels
            or score_fields(result[3]) != score_fields(score)):
        raise ValueError('FIFA_MATCHDAY_REPORT_SCORE_DIFFERS')
    if kickoff.strftime('%-d %B %Y') not in first[3]:
        raise ValueError('FIFA_MATCHDAY_REPORT_DATE_DIFFERS')
    section = r'^' + re.escape(name) + r'\s*$'
    roster = re.split(section, pages[1], flags=re.I | re.M)[1].split('HEAD COACH')[0]
    minutes = re.split(section, pages[4], flags=re.I | re.M)[1].split('TOTAL')[0]
    if 'SUBSTITUTES' not in roster or 'MIN GS GC' not in minutes:
        raise ValueError('FIFA_COMPLETE_BENCH_AND_MINUTE_TABLE_REQUIRED')
    roster_shirts = shirts(roster)
    active_shirts = shirts(minutes)
    bench = shirts(roster.split('SUBSTITUTES',1)[1])
    provider_roster = {str(p['shirt']) for p in own['players']}
    provider_played = {str(p['shirt']) for p in own['players']
                       if p['participation_status'] in {'STARTER','SUBSTITUTE_USED'}}
    if len(provider_roster) != len(own['players']) or roster_shirts != provider_roster or active_shirts != provider_played:
        raise ValueError('FIFA_AND_PROVIDER_COMPLETE_PARTICIPATION_SETS_DIFFER')
    return bench - active_shirts


def apply_bench_batch(db, records, service, unit):
    from datetime import datetime

    results = Counter(supplemented=0, already_accepted=0, unbound=0)
    for item in records:
        request, obs, _ = replay(service, item['detail'])
        mid = item['canonical_match']
        canonical = db.execute('SELECT home_id,away_id,kickoff,local_date,result,competition_id FROM matches '
                               'WHERE match_id=?', (mid,)).fetchone()
        if not canonical or not unit['start'] <= canonical['local_date'] < unit['end_exclusive']:
            raise ValueError('FIFA_BENCH_SCOPE_MISMATCH')
        club_id = str(unit['club_id'])
        native = obs.native
        own, = [s for s in native['sheets'] if str(s['provider_team_id']) == club_id]
        side = 'home_id' if native['sheets'][0] is own else 'away_id'
        if (not obs.completeness.get('squad') or str(canonical[side]) != club_id
                or instant(canonical['kickoff']) != instant(native['kickoff_utc'])
                or score_fields(canonical['result']) != score_fields(native['score'])
                or str(canonical['competition_id']) != native['competition_key']):
            raise ValueError('FIFA_BENCH_CANONICAL_FIXTURE_MISMATCH')
        stable = db.execute("SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=? "
                            "AND provider='FotMob' AND provider_match_id=?",
                            (mid, str(request.expected_ids['match']))).fetchone()
        if not stable:
            raise ValueError('FIFA_BENCH_PROVIDER_FIXTURE_NOT_BOUND')
        pdf = item['official']
        channels = (('pdf', pdf['sha256']), ('txt', pdf['text_sha256']))
        bodies = {}
        for extension, digest in channels:
            if not re.fullmatch(r'[a-f0-9]{64}', digest):
                raise ValueError('FIFA_REPORT_DIGEST_INVALID')
            path = service.store.root / 'bodies' / f'{digest}.{extension}'
            data = path.read_bytes()
            if sha(data) != digest:
                raise ValueError('FIFA_REPORT_DIGEST_MISMATCH')
            bodies[extension] = data
        if not bodies['pdf'].startswith(b'%PDF-') or not pdf['url'].startswith('https://fdp.fifa.org/assetspublic/'):
            raise ValueError('OFFICIAL_FIFA_PDF_REQUIRED')
        unused = bench_facts(bodies['txt'].decode(), pdf['team_heading'], own,
                             datetime.fromisoformat(native['kickoff_utc']).astimezone(
                                 ZoneInfo(pdf['venue_timezone'])), native['score'], pdf['ordered_labels'])
        source = dict(provider='FIFA', url=pdf['url'], sha256=pdf['sha256'],
                      path=f"bodies/{pdf['sha256']}.pdf", text_sha256=pdf['text_sha256'],
                      crosschecked_fotmob_capture=item['detail']['artifact']['content_sha256'])
        for player in own['players']:
            if str(player['shirt']) not in unused:
                continue
            if player['role'] != 'bench' or player['participation_status'] not in {'BENCH_PARTICIPATION_UNKNOWN','UNUSED_SUBSTITUTE'}:
                raise ValueError('FIFA_BENCH_START_OR_APPEARANCE_CONFLICT')
            key = 'fotmob:' + str(player['provider_player_id'])
            pid = lookup(db, unit['club_id'], dict(player, provider_key=key))
            if pid is None:
                results['unbound'] += 1
                continue
            existed = db.execute('SELECT participation_status, minutes FROM player_match_minutes '
                                 'WHERE club_id=? AND match_id=? AND player_id=?',
                                 (unit['club_id'], mid, pid)).fetchone()
            if existed and tuple(existed) == ('UNUSED_SUBSTITUTE', 0):
                results['already_accepted'] += 1
                continue
            if not existed or existed['minutes'] is not None:
                raise ValueError('FIFA_BENCH_REQUIRES_EXISTING_UNKNOWN')
            confirmed = dict(player, provider_key=key, minutes=0, participation_status='UNUSED_SUBSTITUTE',
                             minutes_precision='OFFICIAL_COMPLETE_PLAYED_SET_WITH_MATCHDAY_BENCH',
                             source_path='FIFA Full Time Match Report roster and minutes tables')
            status = apply_appearance(db, unit['club_id'], mid, confirmed, source, canonical['local_date'],
                                      'BACKFILL', canonical_player_id=pid, supplement_unknown=True)
            if status['state'] != 'SUPPLEMENTED_UNKNOWN':
                raise ValueError('FIFA_BENCH_APPEARANCE_GATE_REJECTED')
            results['supplemented'] += 1
    return dict(results)
