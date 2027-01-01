"""Completed club halves with no appearance waive a search, never infer a cause."""
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache

from .calendar_status import OUT

BASIS = 'NO_HALF_APPEARANCE'
LABEL = 'Absent (no appearances in the completed half-season)'


@lru_cache(maxsize=4096)
def period(day):
    stamp = date.fromisoformat(day)
    if stamp.month <= 6:
        return date(stamp.year, 1, 1).isoformat(), date(stamp.year, 7, 1).isoformat()
    return date(stamp.year, 7, 1).isoformat(), date(stamp.year + 1, 1, 1).isoformat()


def configured(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='en_half_absence'").fetchone()


def waivers(db):
    (cutoff,), = db.execute('SELECT as_of FROM inputs')
    cutoff = date.fromisoformat(cutoff).isoformat()
    fixtures, incomplete = defaultdict(set), set()
    for club, match, day, proof in db.execute('SELECT club_id,match_id,day,proof FROM en_squad_evidence'):
        side = club, period(day)
        fixtures[side].add((match, day))
        if not proof:
            incomplete.add(side)
    starters, benches, blocked = Counter(), Counter(), set()
    for club, match, day, player, role, played, started, minutes, source in db.execute("""
            SELECT club_id,match_id,match_day,player_key,role_code,played,started,minutes,source_minutes
            FROM en_complete_player_calendar WHERE domain='C'"""):
        side = club, period(day)
        if (match, day) not in fixtures[side]:
            incomplete.add(side)
        starters[club, match, day] += int(started == 1)
        if played != 0 or minutes != 0 or source not in (None, 0) or role not in (OUT, 'UNUSED_SUBSTITUTE'):
            blocked.add((side, player))
        elif role == 'UNUSED_SUBSTITUTE':
            benches[side, player] += 1
    for side, games in fixtures.items():
        if any(starters[side[0], match, day] != 11 for match, day in games):
            incomplete.add(side)
    # Raw appearances veto a waiver even outside management or with rounded zero minutes.
    for club, day, player in db.execute("""SELECT club_id,match_day,player_key FROM en_appearances
            WHERE domain='C' AND (role_code IS NULL OR minutes>0 OR role_code NOT IN
                ('NOT_IN_MATCHDAY_SQUAD','ABSENT_COMPLETE_SQUAD','UNUSED_SUBSTITUTE'))"""):
        blocked.add(((club, period(day)), player))
    for club, match, day, player in db.execute("""SELECT club_id,match_id,match_day,player_key
            FROM en_player_calendar WHERE domain='C' AND scope='managed' AND requires_scope_review=0
              AND role_code=? AND in_matchday_squad=0 AND played=0 AND minutes=0
              AND reason_code='UNKNOWN' AND reason_candidates='[]' AND injury_period IN ('NONE','OPEN')
              AND ((reason_basis='UNSPECIFIED' AND reason_status=CASE injury_period
                       WHEN 'OPEN' THEN 'OPEN' ELSE 'UNSPECIFIED' END AND issues='REASON_'||reason_status)
                OR (reason_status='NOT_REQUIRED' AND reason_basis=? AND issues='' AND absence_reason=?))
            ORDER BY club_id,match_id,player_key""", (OUT, BASIS, LABEL)):
        side = club, period(day)
        if (side[1][1] <= cutoff and side not in incomplete and (match, day) in fixtures[side]
                and (side, player) not in blocked):
            yield club, match, player, *side[1], len(fixtures[side]), benches[side, player]


def apply_halves(db, policy=None):
    """Only after projection and keeper coverage. Rebuild the proof on every refresh."""
    if policy is not None:
        if policy != 'completed_club_halves' or configured(db):
            raise ValueError('half_policy')
        db.execute("""CREATE TABLE en_half_absence(
            club_id INTEGER, match_id TEXT, player_key TEXT, period_start TEXT,
            period_end_exclusive TEXT, team_games INTEGER, bench_selections INTEGER,
            PRIMARY KEY(club_id,match_id,player_key)) STRICT""")
    if not configured(db):
        return
    rows = list(waivers(db))
    db.execute('DELETE FROM en_half_absence')
    db.executemany('INSERT INTO en_half_absence VALUES(?,?,?,?,?,?,?)', rows)
    db.executemany("""UPDATE en_player_calendar SET reason_status='NOT_REQUIRED',reason_basis=?,
            issues='',absence_reason=? WHERE domain='C' AND club_id=? AND match_id=? AND player_key=?""",
                   ((BASIS, LABEL, *r[:3]) for r in rows))


def check_halves(db):
    marked = set(map(tuple, db.execute("""SELECT domain,club_id,match_id,player_key,reason_status
            FROM en_player_calendar WHERE reason_basis=?""", (BASIS,))))
    if configured(db):
        expected = set(waivers(db))
        if expected != set(map(tuple, db.execute('SELECT * FROM en_half_absence'))):
            raise ValueError('half_proof')
    else:
        expected = set()
    if marked != {('C', *r[:3], 'NOT_REQUIRED') for r in expected}:
        raise ValueError('half_absence')
