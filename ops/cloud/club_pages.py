"""Render public club screens from the bound English calendar, never from raw observations."""
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

from analysis.club_explorer import read_data, split_roles
from squad_pipeline.cloud.pages_contract import decode

WEB = Path(__file__).resolve().parents[2] / 'web' / 'explore'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def position_key(player):
    return digest(('futograma-position:' + player).encode())[:24]


def catalog(folder, pointer):
    meta = decode((folder / 'manifest.json').read_bytes())
    current = pointer['current']
    if (meta['path'] != 'database/Futograma.sqlite.gz'
            or meta['generation'] != pointer['generation']
            or meta['version'] != current['version']
            or meta['source_sha256'] != current['database']['sha256']):
        raise ValueError('CLUB_DATABASE_POINTER_MISMATCH')
    return meta


def display_data(data, tags):
    """Restrict the site payload to on-screen fields and earlier minute exposures."""
    players = {position_key(p): p for p in data['names']}
    if len(players) != len(data['names']) or not tags['keepers']:
        raise ValueError('INVALID_POSITION_INDEX')
    keepers = {players[k] for k in tags['keepers'] if k in players}
    positions = split_roles(data['games'], data['rows'], keepers)
    if set(positions) != set(data['clubs']) or any(not v['usable'] for v in positions.values()):
        raise ValueError('MISSING_CLUB_OR_GOALKEEPER_COVERAGE')
    examples = {}
    for key, pair in tags['examples'].items():
        club, _ = key.split('/')
        ids = [players.get(k) for k in pair['ids']]
        if len(ids) == len(set(ids)) == 2 and club in positions and set(ids) <= set(positions[club]['field']):
            examples[key] = dict(role=pair['role'], ids=ids)

    active = {p for _, p, _, _, _, _, _, managed in data['rows'] if managed and p not in keepers}
    games, rows, numbers = [], [], {}
    missing = set()
    for i, p, minutes, role, status, reason, load, managed in data['rows']:
        game = data['games'][i]
        if game[1] is None:
            if not load or p not in active:
                continue
            # Only the date and minutes enter the national pre-match window.
            game = [game[0], None, '', '', '', '', '']
            role = status = reason = ''
        else:
            if minutes is None:
                missing.add(i)
            if p in keepers:
                if role != 'STARTER':
                    continue
                status, reason, load, managed = '', '', 0, 0
            elif not managed:
                if not minutes and role != 'STARTER' and not (load and p in active):
                    continue
                status = reason = ''
        if i not in numbers:
            numbers[i] = len(games)
            games.append(game)
        rows.append([numbers[i], p, minutes, role, status, reason, load, managed])

    present = {r[1] for r in rows}
    for info in positions.values():
        info['usable'] = [numbers[i] for i in info['usable'] if i not in missing]
        info['starters'] = {numbers[i]: p for i, p in info['starters'].items() if i in numbers}
        for group in ('field', 'goal'):
            info[group] = [p for p in info[group] if p in present]
    return dict(generation=data['generation'], asOf=data['asOf'], clubs=data['clubs'],
                names={p: data['names'][p] for p in present - keepers},
                games=games, rows=rows, positions=positions, pairs=examples)


def project(folder, pointer):
    meta = catalog(folder, pointer)
    raw = (folder / 'Futograma.sqlite.gz').read_bytes()
    if digest(raw) != meta['archive_sha256']:
        raise ValueError('CLUB_ARCHIVE_MISMATCH')
    unpacked = gzip.decompress(raw)
    if digest(unpacked) != meta['sqlite_sha256']:
        raise ValueError('CLUB_SQLITE_MISMATCH')
    db = sqlite3.connect(':memory:')
    try:
        db.deserialize(unpacked)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        info = db.execute('SELECT generation,version,current_sha256,as_of FROM inputs').fetchall()
        expected = (str(meta['generation']), meta['version'], meta['source_sha256'], meta['as_of'])
        if info != [expected] or db.execute('SELECT count(*) FROM en_player_calendar').fetchone()[0] != meta['rows']:
            raise ValueError('CLUB_CALENDAR_MISMATCH')
        data = read_data(db, dict(schema='futograma-gk-v1', reviewed=meta['as_of'], players={}))
    finally:
        db.close()
    result = display_data(data, decode((WEB / 'positions.json').read_bytes()))
    # No-change days advance the check date even when the source archive is identical.
    result['checkedThrough'] = meta.get('checked_through', meta['as_of'])
    return result


def assets(data):
    # The JSON is inert. All executable code and styles come from the reviewed commit.
    css = (WEB / 'style.css').read_bytes()
    js = b'\n;\n'.join((WEB / (name + '.js')).read_bytes() for name in ('model','figures','plots','view'))
    payload = json.dumps(data, separators=(',', ':'), ensure_ascii=False, sort_keys=True, allow_nan=False)
    template = (WEB / 'index.html').read_text(encoding='utf8')
    if template.count('/*DATA*/') != 1 or template.count('<script>/*MODEL*/') != 1:
        raise ValueError('UNEXPECTED_CLUB_TEMPLATE')
    template = template.replace("script-src 'unsafe-inline'", "script-src 'self'").replace(
        "style-src 'unsafe-inline'", "style-src 'self' 'unsafe-inline'")
    template = template.replace('<style>/*STYLE*/</style>',
                                f'<link rel="stylesheet" href="style.css?v={digest(css)[:16]}">')
    page = template.split('<script>/*MODEL*/')[0] + f'<script src="app.js?v={digest(js)[:16]}"></script>\n</body></html>\n'
    page = page.replace('/*DATA*/', payload.replace('<', r'\u003c'))
    return {'index.html': page.encode(), 'app.js': js, 'style.css': css}


def render(folder, pointer):
    return assets(project(folder, pointer))
