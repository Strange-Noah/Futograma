"""Local plan dates are distinct from UTC creation dates and runner times."""
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

PLAN = json.loads((Path(__file__).resolve().parents[1] / "ops/cloud/runtime.json").read_text())
ZONE = ZoneInfo(PLAN["timezone"])


def plan_on(day):
    if day >= date.fromisoformat(PLAN["effective_from"]):
        return PLAN
    return next(p for p in PLAN["schedule_history"] if day <= date.fromisoformat(p["through"]))


def slots_on(day, pages=False):
    plan = plan_on(day)
    if 'iso_weekdays' in plan and day.isoweekday() not in plan['iso_weekdays']:
        return []
    return _times(plan, day, pages)


def _times(plan, day, pages):
    hours = plan["pages_hours"] if pages else [plan["daily_hour"]]
    minute = plan["pages_minute"] if pages else plan["daily_minute"]
    return [datetime.combine(day, time(hour, minute), ZONE).astimezone(timezone.utc)
            for hour in hours]


def cron(pages=False, day=None):
    day = day or date.fromisoformat(PLAN["effective_from"])
    plan = plan_on(day)
    slots = _times(plan, day, pages)
    weekdays = plan.get('iso_weekdays')
    # These Shanghai slots fall on the same UTC date.
    if weekdays and any(slot.date() != day for slot in slots):
        raise ValueError('weekday_requires_utc_conversion')
    days = ','.join(str(d % 7) for d in weekdays) if weekdays else '*'
    hours = ",".join(str(slot.hour) for slot in slots)
    return f"{slots[0].minute} {hours} * * {days}"


def preceding(created, pages=False, expression=None):
    # A late run around a cutover may still carry the previous workflow's cron.
    # A cron with multiple hours never proves which slot GitHub emitted.
    day = created.astimezone(ZONE).date()
    for offset in range(8):
        candidate = day - timedelta(days=offset)
        if expression and expression != cron(pages, candidate):
            continue
        for slot in reversed(slots_on(candidate, pages)):
            if slot <= created:
                return slot
    return None
