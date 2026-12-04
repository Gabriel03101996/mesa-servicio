"""Catalog read queries."""

from __future__ import annotations

import datetime as dt

from apps.catalog.models import WEEKDAYS, BusinessCalendar
from apps.core.business_time import WorkSchedule


def get_schedule(calendar: BusinessCalendar) -> WorkSchedule:
    """Build the pure ``WorkSchedule`` of a calendar; holidays load in one query."""
    slots = tuple(
        tuple(
            sorted(
                (dt.time.fromisoformat(begin), dt.time.fromisoformat(end))
                for begin, end in calendar.work_hours.get(day, [])
            )
        )
        for day in WEEKDAYS
    )
    holidays = frozenset(calendar.holidays.values_list("date", flat=True))
    return WorkSchedule(slots=slots, holidays=holidays, is_24x7=calendar.is_24x7)
