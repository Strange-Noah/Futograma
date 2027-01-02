"""Waive the reason search for confirmed non-playing keepers, never invent a motive."""
from collections import defaultdict

from .calendar_status import compact, OUT


def coverage(side, tolerance):
    """Infer regulation or extra time independently from outfield minutes."""
    if sum(r['started'] == 1 for r in side) != 11:
        return None
    played = [r for r in side if r['played'] == 1]
    keepers = [r for r in played if r['keeper']]
    if (any(r['minutes'] is None or r['minutes'] <= 0 or r['source_minutes'] != r['minutes']
            or r['in_matchday_squad'] != 1 for r in keepers)
            or sum(r['started'] == 1 for r in keepers) != 1):
        return None
    field = [r['minutes'] for r in played if not r['keeper'] and r['minutes'] is not None]
    duration = max(field, default=0)
    total = sum(r['minutes'] for r in keepers)
    if duration not in (90, 120) or field.count(duration) < 2 or abs(total-duration) > tolerance:
        return None
    return duration, total, compact(sorted((r['player_key'], r['minutes']) for r in keepers))


def managed_policy(db):
    # Archives with only a tolerance were evaluated against first-team rows.
    return any(r[1] == 'scope' for r in db.execute('PRAGMA table_info(en_keeper_policy)'))


def waivers(db, tolerance):
    sides = defaultdict(list)
    for r in db.execute("""SELECT c.*, k.player_key IS NOT NULL AS keeper
            FROM en_complete_player_calendar c LEFT JOIN en_keeper_identity k USING(player_key,player_name)
            WHERE c.domain='C' AND c.in_matchday_squad=1"""):
        sides[r['club_id'], r['match_id'], r['match_day']].append(r)
    source = "en_player_calendar" if managed_policy(db) else "en_first_team_calendar"
    for r in db.execute(f"""SELECT c.* FROM {source} c
            JOIN en_keeper_identity k USING(player_key,player_name)
            WHERE c.domain='C' AND c.scope='managed' AND c.requires_scope_review=0
              AND c.in_matchday_squad=0 AND c.played=0 AND c.minutes=0
              AND (c.source_minutes IS NULL OR c.source_minutes=0)
              AND c.injury_period='NONE' AND c.reason_candidates='[]' AND c.reason_code='UNKNOWN'
              AND ((c.reason_status='UNSPECIFIED' AND c.reason_basis='UNSPECIFIED'
                    AND c.issues='REASON_UNSPECIFIED') OR
                   (c.reason_status='NOT_REQUIRED' AND c.reason_basis='KEEPER_MINUTES' AND c.issues=''))"""):
        team = r['club_id'], r['match_id'], r['match_day']
        proof = coverage(sides[team], tolerance)
        if proof and r['role_code'] == OUT:
            yield (*team, r['player_key'], *proof)


def configured(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='en_keeper_policy'").fetchone()


def install_policy(db, policy):
    """Preserve legacy CREATE text verbatim for archives pinned by their gzip digest."""
    n = policy['tolerance']
    scope = policy.get('scope', 'first_team')
    if scope not in ('first_team', 'managed'):
        raise ValueError('keeper_scope')
    if type(n) is not int or not 0 <= n <= 3:
        raise ValueError('keeper_tolerance')
    if configured(db):
        # Only a one-way scope expansion is valid on an existing review.
        if (managed_policy(db) or scope != 'managed'
                or db.execute('SELECT tolerance FROM en_keeper_policy').fetchone()[0] != n):
            raise ValueError('duplicate_keeper_policy')
    else:
        db.execute("""CREATE TABLE en_keeper_policy(
            tolerance INTEGER NOT NULL CHECK(tolerance BETWEEN 0 AND 3)) STRICT""")
        db.execute("INSERT INTO en_keeper_policy VALUES(?)", (n,))
        db.execute("""CREATE TABLE en_keeper_zero(
            club_id INTEGER,match_id TEXT,match_day TEXT,player_key TEXT,
            duration INTEGER,keeper_minutes REAL,witnesses TEXT,
            PRIMARY KEY(club_id,match_id,player_key)) STRICT""")
    if scope == 'managed':
        db.execute("""ALTER TABLE en_keeper_policy ADD COLUMN scope TEXT NOT NULL
                         DEFAULT 'managed' CHECK(scope='managed')""")


def apply_keepers(db, policy=None):
    """Run after the ordinary projection, including on each daily refresh."""
    if policy is not None:
        install_policy(db, policy)
    if not configured(db):
        return
    (tolerance,), = db.execute("SELECT tolerance FROM en_keeper_policy")
    db.execute("DELETE FROM en_keeper_zero")
    rows = list(waivers(db, tolerance))
    db.executemany("INSERT INTO en_keeper_zero VALUES(?,?,?,?,?,?,?)", rows)
    db.executemany("""UPDATE en_player_calendar SET reason_status='NOT_REQUIRED',
            reason_basis='KEEPER_MINUTES', issues='', absence_reason='Zero minutes covered by other goalkeepers'
            WHERE domain='C' AND club_id=? AND match_id=? AND match_day=? AND player_key=?""",
                   (r[:4] for r in rows))


def check_keepers(db):
    if not configured(db):
        return
    (tolerance,), = db.execute("SELECT tolerance FROM en_keeper_policy")
    expected = set(waivers(db, tolerance))
    actual = set(map(tuple, db.execute("SELECT * FROM en_keeper_zero")))
    marked = set(map(tuple, db.execute("""SELECT club_id,match_id,match_day,player_key
        FROM en_player_calendar WHERE (reason_status='NOT_REQUIRED' AND reason_basis IS NOT 'NO_HALF_APPEARANCE')
            OR reason_basis='KEEPER_MINUTES'""")))
    if actual != expected or {r[:4] for r in expected} != marked:
        raise ValueError('keeper_coverage')
