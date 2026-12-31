"""Keep dated absences separate from appearances and from the raw workload."""
from collections import defaultdict
import json
import re

from . import instant, key
from .calendar_status import OUT

# Only codes observed in the verified provider vocabulary. Unknown codes stay unassigned.
INJURY = frozenset(map(int, (
    "2 6 8 9 10 12 13 14 15 16 17 20 21 22 23 25 29 30 31 32 33 34 35 36 37 38 39 "
    "40 41 42 43 45 47 52 53 61 69 70 71 73 74 75 76 77 78 79 80 82 83 84 85 86 87 "
    "89 93 94 99 101 102 104 105 106 107 108 109 110 111 112 113 115 116 117 118 "
    "119 122 123 124 125 126 128 131"
).split()))
REASONS = {**dict.fromkeys(INJURY, "INJURY"),
           **dict.fromkeys((5, 7, 90, 92, 95, 96, 100, 132, 135), "ILLNESS"),
           **dict.fromkeys((1, 11, 44, 51, 81, 98, 114, 120, 121, 127, 129, 130, 133), "MEDICAL"),
           91: "PERSONAL", 97: "INTERNATIONAL_DUTY", 103: "INTERNATIONAL_DUTY",
           136: "REST", 137: "FITNESS"}
LABEL = "AVAILABILITY_PANEL"


def extract(side):
    """A list of explicitly unavailable players is never part of the bench."""
    rows = side.get("unavailable")
    if not isinstance(rows, list):
        return []
    result = []
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        native = str(entry.get("id") or "")
        detail = entry.get("unavailability")
        if not isinstance(detail, dict) or not re.fullmatch(r"[1-9][0-9]*", native):
            continue
        kind = detail.get("type")
        reason = str(detail.get("injuryId"))
        code = None
        if kind == "injury" and re.fullmatch(r"[0-9]{1,3}", reason):
            code = REASONS.get(int(reason))
        elif kind == "internationalDuty":
            code = "INTERNATIONAL_DUTY"
        elif kind == "suspension":
            code = "SUSPENSION"
        if code:
            result.append([native, code, kind, reason])
    return result


def bound(db):
    """Link each panel to the exact original lineup and the current fixture."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wl_claim'").fetchone():
        return
    if not db.execute("SELECT 1 FROM wl_claim WHERE locator GLOB 'unavailability/*' LIMIT 1").fetchone():
        return
    sql = """SELECT b.mid,b.native,r.url,r.digest,c.payload,a.payload FROM wl_claim a
        JOIN wl_claim c ON c.id=substr(a.locator,length('unavailability/')+1)
        AND a.response=c.response AND c.locator='content.lineup'
        JOIN wl_binding b ON b.claim=c.id AND b.source='FotMob' AND b.domain='CLUB'
        JOIN wl_response r ON r.id=c.response
        WHERE a.locator GLOB 'unavailability/*'
        AND NOT EXISTS (SELECT 1 FROM wl_superseded s WHERE s.old=c.id)
        AND NOT EXISTS (SELECT 1 FROM wl_binding other WHERE other.claim=c.id
                        AND (other.mid!=b.mid OR other.domain!='CLUB' OR other.native!=b.native))
        ORDER BY b.mid,r.digest,a.id"""
    yield from db.execute(sql)


def effective_inputs(db):
    """A dated evidence change must reach the delivery gate even on a zero-minute delta.

    Ignore transport IDs, repeated pages, player ordering and unrelated page edits.
    Only the delivery projection can turn these inputs into an absence reason.
    """
    panels = list(bound(db))
    if not panels:
        return []
    links = defaultdict(set)
    for native, pid in db.execute("""SELECT provider_player_id,player_id
            FROM verified_identity_links WHERE provider='FotMob'"""):
        links[str(native)].add(pid)
    result = set()
    for mid, native, _, _, raw, detail in panels:
        f = json.loads(raw)
        if f.get("native") != native or not f.get("final") or f.get("national"):
            continue
        active = {str(p["native"]) for side in f["sides"] for p in side}
        for i, records in enumerate(json.loads(detail)["panel"]):
            if not records:
                continue
            xi = sorted(str(p["native"]) for p in f["sides"][i] if p["role"] == "starters")
            if len(set(xi)) != 11 or len(xi) != 11 or any(len(links[p]) != 1 for p in xi):
                continue
            team = [(p, sorted(links[p])) for p in xi]
            for pid, code, _, _ in records:
                if pid not in active and len(links[pid]) == 1:
                    result.add(key(mid, native, f["ids"], i, f["kickoff"], f.get("score"),
                                   team, pid, sorted(links[pid]), code))
    return sorted(result)


def verified(db, rows, fixtures, clubs, sheets):
    """Require a live canonical binding and the same side, score, XI and person."""
    panels = list(bound(db))
    if not panels:
        return
    ids = defaultdict(set)
    for native, key in db.execute("""SELECT v.provider_player_id,p.player_key
        FROM verified_identity_links v JOIN en_players p USING(player_id)
        WHERE v.provider='FotMob'"""):
        ids[str(native)].add(key)
    index = {}
    xi = defaultdict(set)
    for row in rows:
        if row["domain"] != "C":
            continue
        key = row["match_id"], row["club_id"]
        index[key + (row["player_key"],)] = row
        if row["role_code"] == "STARTER":
            xi[key].add(row["player_key"])
    for mid, native, url, digest, raw, detail in panels:
        f = json.loads(raw)
        fixture = fixtures.get(("C", mid))
        if (not fixture or f.get("native") != native or not f.get("final") or f.get("national")
                or not f.get("score") or not fixture["score"] or not f.get("kickoff") or not fixture["kickoff"]
                or instant(f["kickoff"]) != instant(fixture["kickoff"])
                or re.sub(r"\s", "", f["score"]) != re.sub(r"\s", "", fixture["score"])
                or not re.fullmatch("[a-f0-9]{64}", digest or "")):
            continue
        for i, panel in enumerate(json.loads(detail)["panel"]):
            if not panel or not str(f["ids"][i]).isdigit():
                continue
            club = int(f["ids"][i])
            if (mid, club) not in xi or (club, mid) not in sheets:
                continue
            if clubs.get(club) != fixture[("home_team", "away_team")[i]]:
                continue
            players = [str(x["native"]) for x in f["sides"][i] if x["role"] == "starters"]
            if (len(players) != 11 or len(xi[mid, club]) != 11 or any(len(ids[p]) != 1 for p in players)
                    or {next(iter(ids[p])) for p in players} != xi[mid, club]):
                continue
            active = {str(x["native"]) for side in f["sides"] for x in side}
            for external, code, kind, ident in panel:
                if external in active or len(ids[external]) != 1:
                    continue
                p = next(iter(ids[external]))
                row = index.get((mid, club, p))
                if not row or row["role_code"] != OUT or row["match_day"] != fixture["match_day"]:
                    continue
                yield dict(player_key=p, anchor_day=row["match_day"], code=code,
                           source="FotMob", source_url=url, digest=digest, club_id=club,
                           match_id=mid, evidence_type=LABEL, external_player_id=external,
                           locator=f"lineup/{club}/unavailable/{external}/{kind}/{ident}")


def update(db, rows, fixtures, clubs, sheets, evidence):
    """Rebuild this one evidence channel, retaining stable IDs for unchanged proof."""
    def marker(e):
        return e["match_id"], e["player_key"], e["code"], e["digest"]
    counter = max((e["evidence_id"] for e in evidence), default=0)
    previous = {marker(e): e for e in evidence if e["evidence_type"] == LABEL}
    if previous:
        evidence[:] = [e for e in evidence if e["evidence_type"] != LABEL]
        for row in rows:
            if row["reason_basis"] == LABEL:
                row.update(reason_code="UNKNOWN", reason_basis="UNSPECIFIED")
    seen = {marker(e) for e in evidence}
    for item in verified(db, rows, fixtures, clubs, sheets):
        key = marker(item)
        if key in seen:
            continue
        seen.add(key)
        if key in previous:
            item = previous[key]
        else:
            counter += 1
            item["evidence_id"] = counter
        evidence.append(item)
