"""Match status and retrospective intervals in the private delivery, independent of minutes."""
from collections import defaultdict
import json

IN = {"STARTER", "SUBSTITUTE_USED", "UNUSED_SUBSTITUTE", "APPEARED", "PLAYED_ROLE_UNKNOWN"}
OUT = "NOT_IN_MATCHDAY_SQUAD"
UNSPECIFIED = {"UNKNOWN", "UNAVAILABLE", "NOT_APPLICABLE", "UNOBSERVED", None}


def compact(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def identity(row):
    return row["domain"], row["match_id"], row["player_key"]


def project(rows, evidence, labels):
    """Preserve adjudications. A new positive selection ends the interval even across units."""
    direct, confirmations, timelines = defaultdict(list), defaultdict(list), defaultdict(list)
    for event in evidence:
        if event["match_id"]:
            direct[event["match_id"], event["player_key"]].append(event)
    for row in rows:
        key = row["player_key"]
        if row.get("reason_basis") in ("KEEPER_MINUTES", "NO_HALF_APPEARANCE"):
            row["reason_basis"] = "UNSPECIFIED"
        role = row["role_code"]
        timelines[key].append(row)
        items = direct[row["match_id"], key]
        row.update(injury_period="NONE", injury_start_anchor=None, return_exclusive=None,
                   return_match=None, evidence_ids=[q["evidence_id"] for q in items])
        if role in IN:
            row.update(reason_code="NOT_APPLICABLE", reason_basis="IN_SQUAD",reason_candidates="[]")
        elif role == OUT:
            codes = {q["code"] for q in items} - UNSPECIFIED - IN - {OUT}
            if row["reason_code"] not in UNSPECIFIED:
                codes.add(row["reason_code"])
            row["reason_candidates"] = compact(sorted(codes))
            if len(codes) == 1:
                code, = codes
                if row["reason_code"] != code:
                    row.update(reason_code=code, reason_basis=next(
                        q["evidence_type"] for q in items if q["code"] == code))
            elif len(codes) > 1 and row["reason_basis"] != "ADJUDICATED":
                row.update(reason_code="UNKNOWN", reason_basis="CONFLICT")
        else:
            row.update(reason_code="UNKNOWN", reason_basis="PENDING_SHEET")
    index = {(r["player_key"], r["match_id"]): r for r in rows}
    if len(index) != len(rows):
        raise ValueError("ambiguous_player_match")
    for item in evidence:
        if item["code"] != "INJURY":
            continue
        if item["match_id"]:
            row = index.get((item["player_key"], item["match_id"]))
            if not row or row["role_code"] != OUT or (
                    row["reason_code"] != "INJURY" and item["evidence_type"] != "ADJUDICATION"):
                continue
        confirmations[item["player_key"]].append(item)

    outside = defaultdict(list)
    for item in evidence:
        if item["evidence_type"] == "EXTERNAL_SELECTION":
            if item.get("match_id") or item["code"] not in IN:
                raise ValueError("invalid_external_selection")
            outside[item["player_key"]].append(dict(match_day=item["anchor_day"],
                domain="EXTERNAL", match_id=None, role_code=item["code"]))

    intervals = []
    for key, events in sorted(confirmations.items()):
        seq = sorted(timelines[key], key=lambda r: (r["match_day"], r["kickoff"] or "", r["match_id"]))
        returns = [r for r in seq if r["role_code"] in IN]
        # A verified reserve selection is a return, even when the senior club
        # did not call the player up. Never reuse a senior match ID for it.
        returns.extend(dict(match_day=r["match_day"], domain="DEVELOPMENT",
                            match_id=None, role_code=r["reason_code"]) for r in seq
                       if r["reason_code"] == "DEVELOPMENT_SQUAD" and r["reason_basis"] == "PARALLEL_SHEET")
        returns.extend(outside[key])
        returns.sort(key=lambda r: r["match_day"])
        spans = {}
        for event in sorted(events, key=lambda v: v["anchor_day"]):
            day = event["anchor_day"]
            back = next((r for r in returns if r["match_day"] > day), {})
            end = back.get("match_day")
            boundary = ("RIGHT_CENSORED" if not end else "NEXT_SQUAD"
                        if back["domain"] in ("N","C") else back["domain"] + "_SQUAD")
            span = spans.setdefault(end, dict(
                player_key=key, start_anchor=day, end_exclusive=end,
                return_domain=back.get("domain"), return_match=back.get("match_id"),
                return_role=back.get("role_code"), boundary=boundary,
                evidence_ids=[], projected_games=0))
            span["last_confirmation"] = day
            span["evidence_ids"].append(event["evidence_id"])
        for end, span in spans.items():
            for row in seq:
                day = row["match_day"]
                if (day < span["start_anchor"] or (end and day >= end)
                        or row["scope"] != "managed" or row["domain"] != "C"
                        or row["role_code"] != OUT or row["reason_basis"] == "CONFLICT"
                        or row["reason_code"] not in {"UNKNOWN", "INJURY"}):
                    continue
                model = ("DIRECT" if row["reason_code"] == "INJURY" else
                         "UNTIL_RETURN" if end else "BETWEEN_REPORTS" if day <= span["last_confirmation"]
                         else "OPEN")
                span["projected_games"] += int(model in ("UNTIL_RETURN", "BETWEEN_REPORTS"))
                row.update(injury_start_anchor=span["start_anchor"], return_exclusive=end,
                           return_match=span["return_match"], injury_period=model)
                row["evidence_ids"].extend(span["evidence_ids"])
            span["evidence_ids"] = compact(span["evidence_ids"])
            intervals.append(span)

    for r in rows:
        role, code, model = r["role_code"], r["reason_code"], r["injury_period"]
        inferred = model in ("UNTIL_RETURN", "BETWEEN_REPORTS")
        status = ("INJURY_INFERRED" if inferred else code if role == OUT and code not in UNSPECIFIED else role)
        reason = ("NOT_APPLICABLE" if role in IN else "PENDING" if role != OUT else
                  "INFERRED" if inferred else "DIRECT" if code not in UNSPECIFIED else
                  "OPEN" if model == "OPEN" else "UNSPECIFIED")
        issues = []
        if reason in ("OPEN", "UNSPECIFIED"):
            issues.append("REASON_" + reason)
        if role in ("APPEARED", "PLAYED_ROLE_UNKNOWN"):
            issues.append("START_OR_SUB_UNKNOWN")
        if r["reason_basis"] == "CONFLICT":
            issues.append("REASON_CONFLICT")
        if role == "UNKNOWN":
            issues.append("PENDING_SHEET")
        if r["minutes"] is None:
            issues.append("MISSING_MINUTES")
        if r["scope"] == "pending":
            issues.append("MANAGEMENT_PENDING")
        if r.get("external_roster_status") == "not_at_club":
            issues.append("EXTERNAL_SCOPE_DIFFERENCE")
        unknown = role == "UNKNOWN"
        r.update(appearance_status=role, status_code=status, status="Participation unknown" if unknown else labels[status],
                 role="Participation unknown" if unknown else labels[role],
                 reason_status=reason, evidence_ids=compact(sorted(set(r["evidence_ids"]))),
                 in_matchday_squad=None if unknown else int(role in IN),
                 started=None if unknown or role in ("APPEARED", "PLAYED_ROLE_UNKNOWN") else int(role == "STARTER"),
                 played=None if unknown else int(role in IN and role != "UNUSED_SUBSTITUTE"),
                 unused_substitute=None if unknown else int(role == "UNUSED_SUBSTITUTE"),
                 absence_reason=None if role in IN else labels["INJURY_INFERRED" if inferred else code],
                 suspended=int(status == "SUSPENSION"), inferred_injury=int(inferred),
                 requires_scope_review=int(r["scope"] == "pending" or "EXTERNAL_SCOPE_DIFFERENCE" in issues),
                 issues=",".join(issues))
    return intervals
