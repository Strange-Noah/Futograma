"""Reviewed squad roles are hypotheses. Keep the factual queue available to discovery."""
from collections import defaultdict
from datetime import date
import json
from urllib.parse import urlsplit

from . import dump, key
from .calendar_status import OUT


def scope(row):
    unit = row['unit']
    return (row['club_id'], row['player_key'], unit.split(':')[1][:7] if unit else 'current')


def validate(review):
    ahead = review['ahead']
    if (not review['basis'].strip() or not review['urls']
            or any(urlsplit(u).scheme != 'https' or not urlsplit(u).hostname for u in review['urls'])
            or date.fromisoformat(review['start']) > date.fromisoformat(review['end'])
            or not review['name'].strip() or not review['player_key']):
        raise ValueError('role_evidence')
    if review['kind'] == 'KEEPER_DEPTH':
        if (len(ahead) < 2 or len(set(ahead)) != len(ahead) or review['player_key'] in ahead
                or not all(ahead) or not review['competitions']):
            raise ValueError('role_depth')
    elif (review['kind'] != 'DEVELOPMENT_ROLE' or ahead
          or not review['competition'] or not 11 < review['capacity'] <= 30):
        raise ValueError('role_context')


def sheet(rows, proof):
    selected = [r for r in rows if r['in_matchday_squad'] == 1]
    if (not proof or not proof['proof'] or len(selected) != proof['count']
            or sum(r['role_code'] == 'STARTER' for r in selected) != 11
            or len({r['player_key'] for r in selected}) != len(selected)
            or any(r['match_day'] != proof['day'] for r in rows)):
        return None
    return {r['player_key']: r['role_code'] for r in selected}


def nearby(line, pos, step, mask_run=False):
    """Look away from the target, even when testing on masked known reasons."""
    day = date.fromisoformat(line[pos]['match_day'])
    for i in range(pos + step, len(line) if step > 0 else -1, step):
        r = line[i]
        age = abs((date.fromisoformat(r['match_day']) - day).days)
        if mask_run and r['role_code'] == OUT:
            continue
        if r['in_matchday_squad'] or r['status_code'] == 'DEVELOPMENT_SQUAD':
            return ('AVAILABLE', age, r['match_id'])
        if r['reason_status'] != 'UNSPECIFIED' or r['role_code'] != OUT:
            return ('HOLD', age, r['match_id'])
    return ('NONE', None, None)


def assess(review, row, side, keepers, left, right, starts):
    """Exclude the target reason and status. Factual precedence is enforced separately."""
    if side is None or row['player_key'] in side:
        return 'SHEET'
    if row['requires_scope_review'] or row['external_squad_status'] == 'not_at_club':
        return 'SCOPE'
    if left[0] == 'HOLD' or (right[0] == 'HOLD' and right[1] <= 14):
        return 'NEARBY_CONFLICT'
    if review['kind'] == 'KEEPER_DEPTH':
        if row['competition_code'] not in review['competitions']:
            return 'COMPETITION'
        named = {p: role for p, role in side.items() if p in keepers}
        if (row['player_key'] not in keepers or not set(review['ahead']) <= named.keys()
                or sum(role == 'STARTER' for role in named.values()) != 1
                or not any(named[p] == 'STARTER' for p in review['ahead'])):
            return 'OTHER_PAIR'
    else:
        if (row['player_key'] in keepers or row['competition_code'] != review['competition']
                or len(side) != review['capacity'] or starts):
            return 'COMPETITION'
    if not all(a[0] == 'AVAILABLE' and 0 < a[1] <= 14 for a in (left, right)):
        return 'CONTEXT_ONLY' if review['kind'] == 'KEEPER_DEPTH' else 'NO_BRACKET'
    return 'INFERRED'


def evaluate(db, reviews, *, mask_run=False):
    """Produce decision traces for open cases and leave-one-out controls."""
    from .calendar_review import queue
    pending = queue(db)
    teams, lines, rules = defaultdict(list), defaultdict(list), {}
    known = dict(db.execute('SELECT player_key,player_name FROM en_keeper_identity'))
    proofs = {(r['club_id'],r['match_id']):r for r in db.execute('SELECT * FROM en_squad_evidence')}
    external = {(c,m,p):s for c,m,p,s in db.execute(
        'SELECT club_id, match_id, player_key, source_status FROM en_historical_squad_check')}
    for review in reviews:
        validate(review)
        group = review['club_id'],review['player_key'],review['season']
        if group in rules:
            raise ValueError('overlapping_role')
        rules[group] = review
    for r in db.execute("SELECT * FROM en_player_calendar WHERE domain='C'"):
        teams[r['club_id'],r['match_id']].append(r)
    for r in db.execute("""SELECT * FROM en_first_team_calendar
                           ORDER BY match_day,kickoff,match_id"""):
        if scope(r) in rules:
            lines[scope(r)].append(r)
    for group, review in rules.items():
        line = lines[group]
        if (not line or any(r['player_name'] != review['name'] for r in line)
                or review['kind']=='KEEPER_DEPTH' and known.get(group[1]) != review['name']):
            raise ValueError('role_identity')
        starts = sum(r['started']==1 for r in line if r['competition_code']==review.get('competition'))
        for i, r in enumerate(line):
            if r['role_code'] != OUT or not review['start'] <= r['match_day'] <= review['end']:
                continue
            team = r['club_id'],r['match_id']
            ident = team + (r['player_key'],)
            proof = proofs.get(team)
            side = sheet(teams[team], proof)
            left, right = (nearby(line, i, step, mask_run) for step in (-1,1))
            row = dict(r, external_squad_status=external.get(ident))
            decision = assess(review, row, side, known, left, right, starts)
            if ident in pending and (r['reason_status']!='UNSPECIFIED' or r['reason_basis']!='UNSPECIFIED'
                                     or r['injury_period']!='NONE' or r['reason_candidates']!='[]'):
                decision = 'CONFLICT'
            fingerprint = key(team, r['match_day'], r['kickoff'], r['competition_code'],
                              r['home_team'], r['away_team'], side, proof['proof'] if proof else None)
            trace = dict(day=r['match_day'], left=left, right=right, size=len(side or {}),
                         selected_keepers=sorted(set(side or {}) & known.keys()), sheet=fingerprint)
            yield ident, review, decision, trace, None if ident in pending else r['status_code']


def apply_roles(db, additions=()):
    """Freeze reviewed fixture identities. Recompute on refresh, never annotate new dates."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='en_role_reviews'").fetchone()
    if not (exists or additions):
        return
    if not exists:
        db.execute("""CREATE TABLE en_role_reviews(
            review_id TEXT PRIMARY KEY, review TEXT NOT NULL, fixtures TEXT NOT NULL) STRICT""")
        db.execute("""CREATE TABLE en_role_assessments(
            club_id INTEGER, match_id TEXT, player_key TEXT, review_id TEXT REFERENCES en_role_reviews,
            hypothesis TEXT NOT NULL, decision TEXT NOT NULL, trace TEXT NOT NULL,
            PRIMARY KEY(club_id,match_id,player_key)) STRICT""")
        db.execute("""CREATE VIEW en_absence_assessment AS
            SELECT q.*,a.decision AS role_decision,
            CASE WHEN a.decision='INFERRED' THEN a.hypothesis END AS inferred_role,
            CASE WHEN a.decision IN ('CONTEXT_ONLY','INFERRED') THEN a.hypothesis END AS role_context,
            a.trace,r.review FROM en_absence_queue q LEFT JOIN en_role_assessments a
            USING(club_id,match_id,player_key) LEFT JOIN en_role_reviews r USING(review_id)""")
    frozen, reviews = {}, []
    for rid, raw, matches in db.execute("SELECT * FROM en_role_reviews ORDER BY review_id"):
        if rid != key(json.loads(raw)):
            raise ValueError('role_digest')
        frozen[rid] = json.loads(matches)
        reviews.append(json.loads(raw))
    fresh = {key(r):{} for r in additions}
    if set(frozen) & set(fresh):
        raise ValueError('duplicate_role_review')
    db.execute('DELETE FROM en_role_assessments')
    records = []
    for ident, review, decision, trace, known in evaluate(db, reviews + list(additions)):
        if known is not None:
            continue
        rid, mid = key(review), ident[1]
        if rid in fresh:
            fresh[rid][mid] = trace['sheet']
        elif mid not in frozen[rid]:
            continue
        elif frozen[rid][mid] != trace['sheet']:
            decision = 'CHANGED_SHEET'
        records.append((*ident,rid,review['kind'],decision,dump(trace)))
    for review in additions:
        rid = key(review)
        if not fresh[rid]:
            raise ValueError('role_without_targets')
        db.execute('INSERT INTO en_role_reviews VALUES(?,?,?)',(rid,dump(review),dump(fresh[rid])))
    db.executemany('INSERT INTO en_role_assessments VALUES(?,?,?,?,?,?,?)', sorted(records))


def verify_cut(review, final, proof):
    """The extra player must be the only difference between two complete lists."""
    roster = review['reviewed_squad']
    if (not final or not proof or review['sheet_proof'] != proof['proof']
            or review['day'] != proof['day'] or len(final) != proof['count']
            or sorted(final) != review['final_squad']
            or review['player_key'] in final
            or sorted([*final,review['player_key']]) != roster):
        raise ValueError('changed_squad_cut')


def check_cuts(db, additions=()):
    """Replay set differences on refresh without treating travel as positive senior selection."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='en_squad_cut_review'").fetchone()
    if not exists and not additions:
        return
    if not exists:
        db.execute("""CREATE TABLE en_squad_cut_review(
            club_id INTEGER,match_id TEXT,review TEXT NOT NULL,PRIMARY KEY(club_id,match_id)) STRICT""")
    for item in additions:
        db.execute('INSERT INTO en_squad_cut_review VALUES(?,?,?)',
                   (item['club_id'],item['match_id'],dump(item)))
    for club, mid, payload in db.execute("SELECT * FROM en_squad_cut_review"):
        item = json.loads(payload)
        args = club,mid
        proof = db.execute('SELECT * FROM en_squad_evidence WHERE club_id=? AND match_id=?',args).fetchone()
        team = list(db.execute("""SELECT * FROM en_player_calendar
                                  WHERE domain='C' AND club_id=? AND match_id=?""",args))
        verify_cut(item, sheet(team,proof), proof)
        targets = [r for r in team if r['player_key']==item['player_key']]
        links = {r[0] for r in db.execute("""SELECT source_url FROM en_calendar_evidence
            WHERE club_id=? AND match_id=? AND player_key=? AND code='FINAL_SQUAD_CUT'""",
                                          (*args,item['player_key']))}
        if ((item['club_id'],item['match_id']) != args or not item['urls'] or set(item['urls']) != links
                or len(targets)!=1 or targets[0]['player_name']!=item['name']
                or targets[0]['role_code']!=OUT or targets[0]['status_code']!='FINAL_SQUAD_CUT'):
            raise ValueError('squad_cut_binding')
