"""Read-only comparison of one canonical team sheet against accepted workloads."""


def classify(existing, observed, *, registered):
    """Compare slots only after identity verification. Never infer minutes."""
    known = {p: (state, mins) for p, state, mins in existing}
    wanted = {p: (state, mins) for p, state, mins in observed}
    if len(known) != len(existing) or len(wanted) != len(observed):
        return 'CONFLICT'
    if not wanted or any(k is None or v[0] in (None, 'UNKNOWN') or v[1] is None
                         for k, v in wanted.items()):
        return 'INSUFFICIENT'
    if any(p not in wanted or wanted[p] != fact for p, fact in known.items()):
        return 'CONFLICT'
    if not known:
        return 'MISSING_SIDE' if registered else 'NEW_MATCH'
    return 'COMPLETE' if len(known) == len(wanted) else 'PARTIAL'


def check(db, mid, club, players):
    old = list(map(tuple, db.execute(
        'SELECT player_id,participation_status,minutes FROM player_match_minutes '
        'WHERE match_id=? AND club_id=?', (mid, club))))
    return classify(old, players, registered=mid is not None)
