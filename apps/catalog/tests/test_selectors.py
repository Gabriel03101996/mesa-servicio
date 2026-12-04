"""FND-05: get_schedule builds a pure WorkSchedule from a calendar (spec 2.4, 10.3)."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog import selectors, services
from apps.catalog.models import BusinessCalendar, Holiday
from apps.core.business_time import add_business_minutes

pytestmark = pytest.mark.django_db

BOGOTA = ZoneInfo("America/Bogota")


@pytest.fixture
def business() -> BusinessCalendar:
    return services.ensure_default_calendars()[0]


def test_fnd05_get_schedule_maps_work_hours_and_holidays(business: BusinessCalendar) -> None:
    business.work_hours = {"mon": [["13:00", "17:00"], ["07:00", "12:00"]], "sat": []}
    business.save()
    Holiday.objects.create(calendar=business, date=dt.date(2026, 12, 8), name="Inmaculada")

    schedule = selectors.get_schedule(business)

    assert schedule.slots[0] == ((dt.time(7), dt.time(12)), (dt.time(13), dt.time(17)))
    assert schedule.slots[1:] == ((),) * 6
    assert schedule.holidays == frozenset({dt.date(2026, 12, 8)})
    assert schedule.is_24x7 is False
    assert schedule.timezone == BOGOTA


def test_fnd05_get_schedule_default_calendar_is_monday_to_friday(
    business: BusinessCalendar,
) -> None:
    schedule = selectors.get_schedule(business)
    start = dt.datetime(2026, 12, 4, 16, 0, tzinfo=BOGOTA)  # Friday
    assert add_business_minutes(start, 120, schedule) == dt.datetime(
        2026, 12, 7, 8, 0, tzinfo=BOGOTA
    )


def test_fnd05_get_schedule_24x7_calendar() -> None:
    always = services.ensure_default_calendars()[1]
    assert selectors.get_schedule(always).is_24x7 is True


def test_fnd05_get_schedule_loads_holidays_in_a_single_query(business: BusinessCalendar) -> None:
    for day in (8, 25):
        Holiday.objects.create(calendar=business, date=dt.date(2026, 12, day), name=f"H{day}")

    with CaptureQueriesContext(connection) as queries:
        schedule = selectors.get_schedule(business)

    assert len(queries) == 1
    assert len(schedule.holidays) == 2
