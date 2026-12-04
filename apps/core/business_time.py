"""Business-time arithmetic: pure functions, no database access (spec 10.3).

``WorkSchedule`` is a plain value object. ``apps.catalog.selectors.get_schedule`` builds
it from a ``BusinessCalendar`` so that ``core`` never imports from ``catalog`` (7.3-4).
Internal precision is seconds. Holidays are checked against the *local* date in the
schedule's time zone (America/Bogota by default), never the UTC date.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

BOGOTA = ZoneInfo("America/Bogota")
# Upper bound on the days scanned looking for working time (guards against schedules
# whose every day is a holiday).
_MAX_SCAN_DAYS = 3660

Slot = tuple[dt.time, dt.time]


@dataclass(frozen=True)
class WorkSchedule:
    """Working slots per weekday (0 = Monday), holidays and time zone."""

    slots: tuple[tuple[Slot, ...], ...] = ((),) * 7
    holidays: frozenset[dt.date] = frozenset()
    is_24x7: bool = False
    timezone: ZoneInfo = field(default=BOGOTA)

    def __post_init__(self) -> None:
        if len(self.slots) != 7:
            raise ValueError("slots must have exactly 7 entries (Monday to Sunday)")

    def day_slots(self, day: dt.date) -> list[tuple[dt.datetime, dt.datetime]]:
        """Aware ``(start, end)`` working intervals of a local date; empty on holidays."""
        if day in self.holidays:
            return []
        tz = self.timezone
        return [
            (dt.datetime.combine(day, begin, tzinfo=tz), dt.datetime.combine(day, end, tzinfo=tz))
            for begin, end in self.slots[day.weekday()]
        ]


def _require_aware(value: dt.datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _require_working_time(schedule: WorkSchedule) -> None:
    if not schedule.is_24x7 and not any(schedule.slots):
        raise ValueError("schedule has no working time")


def add_business_minutes(start: dt.datetime, minutes: int, schedule: WorkSchedule) -> dt.datetime:
    """Instant at which ``minutes`` business minutes have elapsed since ``start``.

    If ``start`` is outside working hours, counting begins at the next working slot.
    ``minutes == 0`` returns ``start`` unchanged.
    """
    _require_aware(start, "start")
    if minutes < 0:
        raise ValueError("minutes must not be negative")
    if minutes == 0:
        return start
    if schedule.is_24x7:
        return start + dt.timedelta(minutes=minutes)
    _require_working_time(schedule)

    cursor = start.astimezone(schedule.timezone)
    remaining = dt.timedelta(minutes=minutes)
    day = cursor.date()
    for _ in range(_MAX_SCAN_DAYS):
        for slot_start, slot_end in schedule.day_slots(day):
            if slot_end <= cursor:
                continue
            begin = max(slot_start, cursor)
            available = slot_end - begin
            if remaining <= available:
                return begin + remaining
            remaining -= available
        day += dt.timedelta(days=1)
    raise ValueError("no working time found within the search horizon")


def business_seconds_between(start: dt.datetime, end: dt.datetime, schedule: WorkSchedule) -> int:
    """Whole business seconds in ``[start, end]``."""
    _require_aware(start, "start")
    _require_aware(end, "end")
    if end < start:
        raise ValueError("end must not be before start")
    if schedule.is_24x7:
        return int((end - start).total_seconds())

    tz = schedule.timezone
    local_start, local_end = start.astimezone(tz), end.astimezone(tz)
    total = dt.timedelta()
    day = local_start.date()
    last_day = local_end.date()
    while day <= last_day:
        for slot_start, slot_end in schedule.day_slots(day):
            overlap = min(slot_end, local_end) - max(slot_start, local_start)
            if overlap > dt.timedelta():
                total += overlap
        day += dt.timedelta(days=1)
    return int(total.total_seconds())


def business_minutes_between(start: dt.datetime, end: dt.datetime, schedule: WorkSchedule) -> int:
    """Whole business minutes in ``[start, end]`` (derived from seconds)."""
    return business_seconds_between(start, end, schedule) // 60
