"""Standard 5-field cron (minute hour day-of-month month day-of-week) in a time zone, for the
Automation Engine. `*`, lists, ranges, steps (`*/15`, `1-5`, `1,3,5`, `9-17/2`), month and weekday
names (jan…dec, sun…sat), Sunday as 0 or 7. As in cron, when both day fields are restricted a day
matches if either does. No seconds, no `@reboot`, no `L`/`W`/`#`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
    "nov": 11, "dec": 12, "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}  # fmt: skip
FIELDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
# A schedule that matches nothing in this long (e.g. February 30th) is refused.
HORIZON = timedelta(days=366 * 5)


class CronError(ValueError):
    pass


def _value(token: str, lo: int, hi: int) -> int:
    v = NAMES.get(token.lower()) if not token.isdigit() else int(token)
    if v is None or not lo <= v <= hi:
        raise CronError(f"value out of range: {token}")
    return v


def _field(spec: str, lo: int, hi: int) -> frozenset[int]:
    out: set[int] = set()
    for part in spec.split(","):
        base, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if step_s and (not step_s.isdigit() or step < 1):
            raise CronError(f"bad step: {part}")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            start, end = _value(a, lo, hi), _value(b, lo, hi)
            if start > end:
                raise CronError(f"bad range: {part}")
        else:
            start = _value(base, lo, hi)
            end = hi if step_s else start
        out.update(range(start, end + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_restricted: bool
    weekdays_restricted: bool

    def day_matches(self, d: datetime) -> bool:
        dom = d.day in self.days
        dow = (d.isoweekday() % 7) in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return dom or dow
        return dom and dow


def parse(expr: str) -> Cron:
    parts = expr.split()
    if len(parts) != 5:
        raise CronError("cron needs 5 fields: minute hour day month weekday")
    try:
        fields = [_field(p, lo, hi) for p, (lo, hi) in zip(parts, FIELDS, strict=True)]
    except ValueError as e:
        raise CronError(str(e)) from e
    weekdays = frozenset(0 if d == 7 else d for d in fields[4])
    return Cron(fields[0], fields[1], fields[2], fields[3], weekdays, parts[2] != "*", parts[4] != "*")


def next_after(expr: str, after: datetime, tz: str = "UTC") -> datetime:
    """The first time strictly after `after` that matches, in UTC. Days and hours that cannot match
    are skipped whole, so a yearly schedule takes a few hundred steps, not half a million."""
    cron = parse(expr)
    zone = ZoneInfo(tz)
    t = (after.astimezone(zone) + timedelta(minutes=1)).replace(second=0, microsecond=0)
    limit = t + HORIZON
    while t < limit:
        if t.month not in cron.months or not cron.day_matches(t):
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if t.hour not in cron.hours:
            t = (t + timedelta(hours=1)).replace(minute=0)
            continue
        if t.minute not in cron.minutes:
            t += timedelta(minutes=1)
            continue
        return t.astimezone(UTC)
    raise CronError("the schedule never matches")
