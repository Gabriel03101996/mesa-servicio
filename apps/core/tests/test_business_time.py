"""FND-05: business-time arithmetic (spec 2.4, 10.3). Exhaustive cases of 13.2 live in T18."""

from __future__ import annotations

import dataclasses
import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.core.business_time import (
    WorkSchedule,
    add_business_minutes,
    business_minutes_between,
    business_seconds_between,
)

BOGOTA = ZoneInfo("America/Bogota")
UTC = dt.UTC

_T = dt.time
_WEEKDAYS = (((_T(7), _T(17)),),) * 5 + ((), ())  # Mon-Fri 07:00-17:00
_LUNCH = ((_T(7), _T(12)), (_T(13), _T(17)))
_MONDAY_HOLIDAY = frozenset({dt.date(2026, 12, 7)})

STANDARD = WorkSchedule(slots=_WEEKDAYS)
WITH_HOLIDAY = WorkSchedule(slots=_WEEKDAYS, holidays=_MONDAY_HOLIDAY)
WITH_LUNCH = WorkSchedule(slots=(_LUNCH,) * 5 + ((), ()))
ALWAYS = WorkSchedule(is_24x7=True, holidays=_MONDAY_HOLIDAY)

# 2026-12-03 is a Thursday.
THU, FRI, SAT, MON, TUE = 3, 4, 5, 7, 8


def local(day: int, hour: int, minute: int = 0, second: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, second, tzinfo=BOGOTA)


# --- add_business_minutes ----------------------------------------------------------------


def test_fnd05_add_within_working_hours() -> None:
    assert add_business_minutes(local(THU, 9), 60, STANDARD) == local(THU, 10)


def test_fnd05_add_crosses_the_night() -> None:
    assert add_business_minutes(local(THU, 16), 120, STANDARD) == local(FRI, 8)


def test_fnd05_add_skips_the_weekend() -> None:
    assert add_business_minutes(local(FRI, 16), 120, STANDARD) == local(MON, 8)


def test_fnd05_add_skips_holidays() -> None:
    assert add_business_minutes(local(FRI, 16), 120, WITH_HOLIDAY) == local(TUE, 8)


def test_fnd05_holiday_uses_the_local_bogota_date_not_utc() -> None:
    # 2026-12-08 01:00 UTC is Monday 7 20:00 in Bogota (holiday); Tuesday only in UTC.
    start = dt.datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    assert add_business_minutes(start, 60, WITH_HOLIDAY) == local(TUE, 8)
    # 2026-12-07 14:00 UTC is Monday 09:00 in Bogota: still the holiday.
    start = dt.datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    assert add_business_minutes(start, 60, WITH_HOLIDAY) == local(TUE, 8)


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (local(THU, 5), local(THU, 7, 30)),  # before opening
        (local(THU, 18), local(FRI, 7, 30)),  # after closing
        (local(SAT, 10), local(MON, 7, 30)),  # weekend
    ],
)
def test_fnd05_add_from_outside_hours_starts_at_next_slot(
    start: dt.datetime, expected: dt.datetime
) -> None:
    assert add_business_minutes(start, 30, STANDARD) == expected


def test_fnd05_add_24x7_is_plain_arithmetic_without_holidays() -> None:
    start = local(FRI, 16)
    assert add_business_minutes(start, 3000, ALWAYS) == start + dt.timedelta(minutes=3000)


def test_fnd05_add_respects_lunch_break() -> None:
    assert add_business_minutes(local(THU, 11), 120, WITH_LUNCH) == local(THU, 14)
    assert add_business_minutes(local(THU, 12, 30), 30, WITH_LUNCH) == local(THU, 13, 30)


def test_fnd05_add_zero_minutes_returns_start_unchanged() -> None:
    start = local(SAT, 3)
    assert add_business_minutes(start, 0, STANDARD) is start


def test_fnd05_add_returns_aware_datetime_in_schedule_zone() -> None:
    result = add_business_minutes(dt.datetime(2026, 12, 3, 15, 0, tzinfo=UTC), 60, STANDARD)
    assert result.tzinfo is not None
    assert result.utcoffset() == dt.timedelta(hours=-5)


# --- business_seconds_between / business_minutes_between ---------------------------------


def test_fnd05_between_basic_cases() -> None:
    assert business_minutes_between(local(THU, 9), local(THU, 10), STANDARD) == 60
    assert business_minutes_between(local(THU, 16), local(FRI, 8), STANDARD) == 120
    assert business_minutes_between(local(FRI, 16), local(MON, 8), STANDARD) == 120
    assert business_minutes_between(local(FRI, 16), local(TUE, 8), WITH_HOLIDAY) == 120
    assert business_minutes_between(local(THU, 11), local(THU, 14), WITH_LUNCH) == 120


def test_fnd05_between_outside_hours_counts_nothing() -> None:
    assert business_seconds_between(local(THU, 18), local(FRI, 6), STANDARD) == 0
    assert business_seconds_between(local(SAT, 8), local(SAT, 20), STANDARD) == 0
    assert business_seconds_between(local(MON, 8), local(MON, 16), WITH_HOLIDAY) == 0


def test_fnd05_between_24x7_counts_every_second() -> None:
    assert business_seconds_between(local(FRI, 16), local(MON, 16), ALWAYS) == 3 * 86400


def test_fnd05_between_works_in_seconds_and_minutes_truncate() -> None:
    start, end = local(THU, 9), local(THU, 9, 1, 59)
    assert business_seconds_between(start, end, STANDARD) == 119
    assert business_minutes_between(start, end, STANDARD) == 1
    assert business_seconds_between(start, start, STANDARD) == 0


# --- errors ------------------------------------------------------------------------------


def test_fnd05_naive_datetimes_raise_value_error() -> None:
    naive = dt.datetime(2026, 12, 3, 9, 0)  # noqa: DTZ001
    with pytest.raises(ValueError, match="start"):
        add_business_minutes(naive, 10, STANDARD)
    with pytest.raises(ValueError, match="start"):
        business_seconds_between(naive, local(THU, 10), STANDARD)
    with pytest.raises(ValueError, match="end"):
        business_seconds_between(local(THU, 9), naive, STANDARD)
    with pytest.raises(ValueError, match="end"):
        business_minutes_between(local(THU, 9), naive, ALWAYS)


def test_fnd05_end_before_start_raises_value_error() -> None:
    with pytest.raises(ValueError, match="before"):
        business_seconds_between(local(THU, 10), local(THU, 9), STANDARD)
    with pytest.raises(ValueError, match="before"):
        business_minutes_between(local(THU, 10), local(THU, 9), ALWAYS)


def test_fnd05_negative_minutes_raise_value_error() -> None:
    with pytest.raises(ValueError, match="negative"):
        add_business_minutes(local(THU, 9), -1, STANDARD)


def test_fnd05_schedule_without_working_time_raises_value_error() -> None:
    with pytest.raises(ValueError, match="no working time"):
        add_business_minutes(local(THU, 9), 10, WorkSchedule())


def test_fnd05_schedule_needs_seven_days() -> None:
    with pytest.raises(ValueError, match="7"):
        WorkSchedule(slots=((),) * 3)


def test_fnd05_work_schedule_is_immutable_and_hashable() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        STANDARD.is_24x7 = True  # type: ignore[misc]
    assert hash(STANDARD) == hash(WorkSchedule(slots=_WEEKDAYS))


# --- property ----------------------------------------------------------------------------

_SCHEDULES = [STANDARD, WITH_HOLIDAY, WITH_LUNCH, ALWAYS]


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    start=st.datetimes(
        min_value=dt.datetime(2025, 1, 1),  # noqa: DTZ001
        max_value=dt.datetime(2027, 12, 31),  # noqa: DTZ001
        timezones=st.sampled_from([UTC, BOGOTA]),
    ),
    minutes=st.integers(min_value=0, max_value=5000),
    schedule=st.sampled_from(_SCHEDULES),
)
def test_fnd05_property_between_inverts_add(
    start: dt.datetime, minutes: int, schedule: WorkSchedule
) -> None:
    end = add_business_minutes(start, minutes, schedule)
    assert business_minutes_between(start, end, schedule) == minutes
