"""Production Pages interface. Changes to temporal or workload semantics require a new schema."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from collections import defaultdict
import hashlib
import json
import re

VERSION = 3
# Old v3 snapshots predate club_catalog. Their exact scope remains immutable.
LEGACY_ZONES = {'8456':'Europe/London','9825':'Europe/London','8634':'Europe/Madrid',
                '9823':'Europe/Berlin','9847':'Europe/Paris','8636':'Europe/Rome'}
CLUB_IDS = frozenset(LEGACY_ZONES)
SCOPE = 'RECORDED_CLUB_AND_NATIONAL_MATCHES;SEE_PLAYER_COVERAGE'


def require(ok, why):
    if not ok:
        raise ValueError('BROWSER_CONTRACT:' + why)


def label(x):
    return isinstance(x, str) and bool(x.strip())


def number(x):
    return type(x) in (int, float) and 0 <= x <= 120 and int(x) == x


def unique(pairs):
    obj = {}
    for k, v in pairs:
        require(k not in obj, 'duplicate key')
        obj[k] = v
    return obj


def decode(raw):
    return json.loads(raw.decode('utf8'), object_pairs_hook=unique,
                      parse_constant=lambda _: require(False, 'nonfinite'))


def workload(row):
    status, minutes, state = (row[k] for k in ('participation_status', 'minutes', 'minute_state'))
    require(row['pending'] is False and row['record_kind'] == 'APPEARANCE_FACT', 'pending fact')
    absent = status in ('UNUSED_SUBSTITUTE', 'NOT_IN_MATCHDAY_SQUAD')
    require(absent or status in ('STARTER', 'SUBSTITUTE_USED', 'APPEARED', 'UNKNOWN', 'UNVERIFIED'), 'participation')
    if minutes is None:
        require(state == 'UNKNOWN' and not absent, 'unknown minutes')
    else:
        require(number(minutes) and status not in ('UNKNOWN', 'UNVERIFIED'), 'minutes')
        require(state == ('CONFIRMED_ZERO' if minutes == 0 else 'RECORDED_MINUTES'), 'minute state')
        require(not absent or minutes == 0, 'nonparticipant minutes')
        require(status != 'STARTER' or minutes > 0, 'starter zero')
    duration = row.get('duration_minutes')
    if duration is not None:
        require(type(duration) is int and duration in (90, 120)
                and (minutes is None or minutes <= duration), 'duration')
    choices = row.get('minute_source_decisions', [])
    require(type(choices) is list, 'minute decisions')
    for item in choices:
        require(type(item) is dict and type(item['accepted']) is bool, 'decision')
        if item['accepted']:
            require(number(item['minutes']) and item['minutes'] == minutes and
                    label(item['selected_source']['provider']), 'selected source')


def validate(data, manifest, *, catalog=None):
    require(type(data['schema_version']) is int and data['schema_version'] == VERSION, 'schema')
    require(manifest['endpoint'] == 'browser.json' and manifest['club_only'] is False and
            data['scope'] == manifest['scope'] == SCOPE, 'scope')
    require(type(data['acceptance_dataset']) is bool and
            data['acceptance_dataset'] is manifest['acceptance_dataset'], 'environment')
    require(date.fromisoformat(data['as_of']).isoformat() == manifest['as_of'] == data['as_of']
            and data['generated_at'] == manifest['exported_at']
            and datetime.fromisoformat(data['generated_at']).tzinfo is not None, 'snapshot date')
    players, clubs, records = (data[k] for k in ('players', 'clubs', 'records'))
    zones = LEGACY_ZONES
    if catalog is not None:
        require(type(catalog) is dict and catalog, 'club catalog')
        zones = {}
        for cid, item in catalog.items():
            require(re.fullmatch('[1-9][0-9]*', cid) and label(item['name'])
                    and label(item['timezone']), 'club metadata')
            try:
                zones[cid] = ZoneInfo(item['timezone']).key
            except (KeyError, ValueError, OSError):
                raise ValueError('BROWSER_CONTRACT:club timezone') from None
    require(type(players) is dict and type(records) is dict and type(clubs) is list
            and len(clubs) == len(zones) and {c['club_id'] for c in clubs} == set(zones), 'club scope')
    for pid, player in players.items():
        require(re.fullmatch(r'-?[1-9][0-9]*', pid) and player['player_id'] == pid
                and label(player['name']), 'player')
    members = {}
    names = {}
    for c in clubs:
        cid = c['club_id']
        if catalog is not None:
            require(catalog[cid]['name'] == c['name'], 'club name')
        names[cid] = c['name']
        require(label(c['name']) and type(c['players']) is list and c['players'], 'roster')
        seen = members[cid] = set()
        counts = defaultdict(int)
        for item in c['players']:
            pid, m = item['player_id'], item['management']
            require(pid in players and pid not in seen, 'membership')
            seen.add(pid)
            state = m['state']
            require(state in ('INCLUDED', 'EXCLUDED', 'YOUTH', 'UNKNOWN')
                    and m['included'] is (state == 'INCLUDED'), 'management')
            counts[state] += 1
        for field, state in [('managed_count','INCLUDED'), ('unknown_count','UNKNOWN'), ('youth_count','YOUTH')]:
            require(type(c[field]) is int and counts[state] == c[field], 'count')
    require(len(set(names.values())) == len(zones) and set(players) == set.union(*members.values())
            and records and records.keys() <= players.keys(), 'player index')
    require(type(data['source_issues']) is list, 'issues')
    for issue in data['source_issues']:
        require(type(issue) is dict and label(issue['state']), 'issue')
        for key in ('failure_classification', 'canonical_match_id', 'scope', 'url', 'source_url'):
            require(issue.get(key) is None or label(issue[key]), 'issue field')
    fixtures = {}
    club_rows = 0
    daily = defaultdict(lambda: [0, 0])
    for pid, rows in records.items():
        require(type(rows) is list, 'timeline')
        seen = set()
        for row in rows:
            workload(row)
            for k in ('match_id','competition','opponent','represented_team','team_level','verification_status'):
                require(label(row[k]), k)
            require(row.get('source_url') is None or label(row['source_url']), 'source')
            mid, cid, kind = row['match_id'], row['club_id'], row['match_type']
            require(mid not in seen and kind in ('CLUB','NATIONAL'), 'duplicate or invalid match')
            seen.add(mid)
            meta = row['canonical_metadata']
            teams = (meta['home_team_id'], meta['away_team_id'])
            require(meta['match_id'] == mid and all(map(label, teams)) and teams[0] != teams[1]
                    and row['competition'] == meta['competition'], 'match link')
            if kind == 'CLUB':
                require(cid in members and pid in members[cid] and 'club:'+cid in teams
                        and names[cid] == row['club'] == row['represented_team']
                        and row['management_relation'] == 'CLUB_MATCH_RECORD', 'side')
                club_rows += 1
            else:
                require(cid is None and label(row['evidence_scope']) and
                        row['management_relation'] == 'REPRESENTATIVE_APPEARANCE_DOES_NOT_CHANGE_CLUB_MANAGEMENT',
                        'national relation')
            kickoff = datetime.fromisoformat(row['kickoff_utc'])
            zone = zones[cid] if kind == 'CLUB' and 'workload' in data else 'Europe/Madrid'
            local = kickoff.astimezone(ZoneInfo(zone)).date().isoformat()
            require(kickoff.tzinfo is not None and kickoff == datetime.fromisoformat(meta['fields']['kickoff']['value'])
                    and local == row['date'], 'applicable date')
            require(row['match_status'] in ('COMPLETED','FINISHED') and
                    row['score_state'] in ('VERIFIED','UNKNOWN','RETAINED_ACCEPTED'), 'fixture status')
            for k in ('home_score','away_score','duration_minutes','match_status'):
                v = row.get(k)
                require(v == meta['fields'].get(k, {}).get('value') and
                        meta['fields'].get(k, {}).get('state') != 'SOURCE_CONFLICT', 'fixture fields')
                if k.endswith('_score'):
                    require((v is None and row['score_state']=='UNKNOWN') or (type(v) is int and v >= 0), 'score')
            link = (kind, teams, kickoff, row['competition'], row['home_score'], row['away_score'])
            require(fixtures.setdefault(mid, link) == link, 'inconsistent fixture')
            for group in (['Total',cid] if kind == 'CLUB' else ['Total']):
                entry = daily[pid, group, row['date']]
                entry[0] += int(row['minutes'] or 0)
                entry[1] += int(row['minutes'] is None)
    # Inclusive applicable calendar windows. Preserve missing observations separately from confirmed zeros.
    windows = []
    end = date.fromisoformat(data['as_of'])
    for pid, group in sorted({k[:2] for k in daily}):
        for width in (7,14,28):
            days = [daily.get((pid, group, (end-timedelta(days=i)).isoformat()), (0,0)) for i in range(width)]
            windows.append((pid, group, width, sum(x for x,_ in days), sum(y for _,y in days)))
    require(not any('rolling' in k or 'window' in k for k in data), 'unversioned totals')
    return dict(schema_version=VERSION, club_rows=club_rows, windows=len(windows),
                window_sha256=hashlib.sha256(json.dumps(windows).encode()).hexdigest())
