"""Produce a private standalone exploration from one delivered Futograma archive."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3

VISUALS = Path(__file__).resolve().parents[1] / 'web' / 'explore'


def reviewed_tags(metadata, players):
    """Load the private, locally reviewed position map by canonical key only."""
    from urllib.parse import urlparse
    if metadata.get('schema') != 'futograma-gk-v1':
        raise ValueError('Unsupported position map')
    tags = metadata['players']
    for p, info in tags.items():
        url = urlparse(info['source'])
        if (info['position'] != 'GK' or url.scheme != 'https' or not url.hostname or
                url.username or url.password or not info.get('name')):
            raise ValueError('Invalid goalkeeper entry')
        if p in players and info['name'] != players[p]:
            raise ValueError('Recheck changed player identity')
    return {p: info['source'] for p, info in tags.items() if p in players}


def split_roles(games, rows, profiles):
    """Player position is fixed. Do not infer a substitution or fill missing minutes."""
    rosters, starting = {}, {}
    for i, p, _, role, *_ in rows:
        club = games[i][1]
        if club is None:
            continue
        rosters.setdefault(club, set()).add(p)
        starting.setdefault(club, {}).setdefault(i, set())
        if role == 'STARTER':
            starting[club][i].add(p)
    report = {}
    for club, players in rosters.items():
        goal = players.intersection(profiles)
        starters = {i: next(iter(xi & goal)) for i, xi in starting[club].items()
                    if len(xi) == 11 and len(xi & goal) == 1}
        report[club] = dict(starters=starters, goal=sorted(goal),
                            field=sorted(players-goal), usable=sorted(starters))
    return report


def read_data(db, metadata):
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    if db.execute("PRAGMA quick_check").fetchall() != [('ok',)]:
        raise ValueError('Invalid database')
    generation, as_of = db.execute("SELECT generation,as_of FROM inputs").fetchone()
    clubs = dict(db.execute("SELECT CAST(club_id AS TEXT),club_name FROM en_clubs"))
    players = dict(db.execute("SELECT CAST(player_key AS TEXT),player_name FROM en_players"))
    # Complete calendar includes subsequently reviewed substitutes. Some have
    # not yet appeared in the older identity table. Never drop these rows.
    calendar = 'en_complete_player_calendar' if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='en_complete_player_calendar'"
    ).fetchone() else 'en_player_calendar'
    if calendar == 'en_complete_player_calendar':
        for key, name in db.execute(
                "SELECT DISTINCT CAST(player_key AS TEXT),player_name FROM en_complete_player_calendar"):
            if not name or players.setdefault(key, name) != name:
                raise ValueError('Conflicting calendar identity')
    fixtures, rows, seen = [], [], set()
    keys = {}
    senior = {}
    for mid, club, player, day, scope in db.execute("""
        SELECT match_id, CAST(club_id AS TEXT), CAST(player_key AS TEXT),
               match_day, first_team_scope FROM en_first_team_calendar"""):
        key = (mid, club, player, day)
        if key in senior or scope not in ('FIRST_TEAM','MATCHDAY_ONLY'):
            raise ValueError('Invalid senior calendar')
        senior[key] = 2 if scope == 'MATCHDAY_ONLY' else 1
    # All observed recipients contribute to the team minute distribution.
    # Club opportunities use the dated managed senior subset only.
    for row in db.execute(f"""
        SELECT c.domain,c.match_id,c.match_day,c.competition_code,c.competition_name,
               c.home_team,c.away_team,f.score,CAST(c.club_id AS TEXT),CAST(c.player_key AS TEXT),
               c.minutes,c.role_code,c.status_code,c.reason_status,c.in_workload
          FROM {calendar} c
          LEFT JOIN en_fixtures f USING (domain,match_id)
         ORDER BY c.match_day,c.kickoff,c.match_id,c.player_key"""):
        domain, mid, date, code, name, home, away, score, cid, player, minutes, role, status, reason, load = row
        managed = senior.pop((mid,cid,player,date),0) if domain == 'C' else 0
        if domain == 'N':
            cid = None
        if player not in players or (domain == 'C' and cid not in clubs):
            raise ValueError('Unbound identities')
        if (domain, mid, player) in seen:
            raise ValueError('Duplicate player appearance')
        seen.add((domain, mid, player))
        if minutes is not None and not 0 <= minutes <= 150:
            raise ValueError('Invalid minutes')
        side = (domain, mid, cid)
        if side not in keys:
            keys[side] = len(fixtures)
            fixtures.append([date, cid, code, name, home, away, score])
        rows.append([keys[side],player,minutes,role,status,reason,load,managed])
    if senior:
        raise ValueError('Unmatched senior calendar keys')
    profiles = reviewed_tags(metadata, players)
    return dict(generation=generation, asOf=as_of, clubs=clubs, names=players, games=fixtures, rows=rows,
                profiles=profiles, reviewed=metadata['reviewed'],
                positions=split_roles(fixtures, rows, profiles))


def reviewed_pairs(records, data):
    """A pair is an editorial selection for one club-season, never a match fact."""
    from urllib.parse import urlparse
    out = {}
    for item in records:
        c, season, label = item['club'], item['season'], item['role']
        ref = urlparse(item['source'])
        if not isinstance(season, int) or c not in data['clubs'] or not label.strip():
            raise ValueError('Invalid position scope')
        key = f'{c}/{season}'
        players = item['players']
        ids = [p['id'] for p in players]
        if (ref.scheme != 'https' or not ref.netloc or key in out or
                len(ids) != 2 or len(set(ids)) != 2 or
                not set(ids).issubset(data['positions'][c]['field']) or
                any(data['names'][p['id']] != p['name'] for p in players)):
            raise ValueError('Invalid pair or identity mismatch')
        out[key] = {'role': label, 'ids': ids}
    return out


def build(source, target, expected=None, *, keepers, pairs=None):
    raw = Path(source).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected and expected != digest:
        raise ValueError('Archive digest mismatch')
    db = sqlite3.connect(':memory:')
    try:
        db.deserialize(gzip.decompress(raw))
        data = read_data(db, json.loads(Path(keepers).read_text(encoding="utf8")))
    finally:
        db.close()
    data.pop('profiles')  # Keep private source links in the local review file.
    if pairs is not None:
        data['pairs'] = reviewed_pairs(json.loads(Path(pairs).read_text(encoding='utf8')), data)
    data['digest'] = digest
    markup = (VISUALS/'index.html').read_text(encoding='utf8')
    markup = markup.replace('/*STYLE*/', (VISUALS/'style.css').read_text(encoding='utf8'))
    for name in ['model','figures','plots','view']:
        markup = markup.replace('/*' + name.upper() + '*/', (VISUALS/(name+'.js')).read_text(encoding='utf8'))
    payload = json.dumps(data, ensure_ascii=False, separators=(',',':'), allow_nan=False)
    if markup.count('/*DATA*/') != 1:
        raise ValueError('Template contract')
    markup = markup.replace('/*DATA*/', payload.replace('<', r'\u003c'))
    with Path(target).open('x', encoding='utf8') as f:
        f.write(markup)
    return {k:data[k] for k in ('generation','asOf','digest')}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive')
    p.add_argument('output')
    p.add_argument('--sha256')
    p.add_argument('--keepers', required=True, help='Reviewed private GK position tags')
    p.add_argument('--pairs', help='Private same-position examples by season and club')
    args = p.parse_args()
    print(json.dumps(build(args.archive,args.output,args.sha256,keepers=args.keepers,pairs=args.pairs)))
