"""FND-05 / T18: exhaustive business-time cases (spec 10.3, 13.2).

Expected values are an independently computed oracle: never adjust them to match the code.
Schedules use the real Colombian holidays of 2026 and 2027 from the ``holidays`` package.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import holidays
import pytest

from apps.core.business_time import (
    WorkSchedule,
    add_business_minutes,
    business_minutes_between,
    business_seconds_between,
)

BOGOTA = ZoneInfo("America/Bogota")
UTC = dt.UTC

_T = dt.time
CO_HOLIDAYS = frozenset(holidays.country_holidays("CO", years=(2026, 2027)).keys())

_DAY = ((_T(7), _T(17)),)
_LUNCH = ((_T(7), _T(12)), (_T(13), _T(17)))
_WEEKEND: tuple[tuple[tuple[dt.time, dt.time], ...], ...] = ((), ())

STANDARD = WorkSchedule(slots=(_DAY,) * 5 + _WEEKEND, holidays=CO_HOLIDAYS)
WITH_LUNCH = WorkSchedule(slots=(_LUNCH,) * 5 + _WEEKEND, holidays=CO_HOLIDAYS)
# Holidays included on purpose: case 12 shows a 24x7 schedule ignores them.
ALWAYS = WorkSchedule(is_24x7=True, holidays=CO_HOLIDAYS)


def bog(
    year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0
) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, second, tzinfo=BOGOTA)


def utc(year: int, month: int, day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "minutes", "schedule", "expected"),
    [
        pytest.param(
            bog(2026, 11, 20, 16, 30), 1440, STANDARD, bog(2026, 11, 25, 10, 30),
            id="01-viernes-tarde-mas-1440-cruza-fin-de-semana",
        ),
        pytest.param(
            bog(2026, 12, 8, 9), 120, STANDARD, bog(2026, 12, 9, 9),
            id="02-inicio-en-festivo-8-dic",
        ),
        pytest.param(
            bog(2026, 11, 13, 16), 240, STANDARD, bog(2026, 11, 17, 10),
            id="03-lunes-festivo-16-nov",
        ),
        pytest.param(
            bog(2026, 4, 1, 15), 600, STANDARD, bog(2026, 4, 6, 15),
            id="04-semana-santa",
        ),
        pytest.param(
            bog(2026, 12, 31, 16), 180, STANDARD, bog(2027, 1, 4, 9),
            id="05-fin-de-anio-y-1-ene",
        ),
        pytest.param(
            bog(2026, 11, 23, 17), 30, STANDARD, bog(2026, 11, 24, 7, 30),
            id="06-inicio-al-cierre",
        ),
        pytest.param(
            bog(2026, 11, 23, 16, 59), 1, STANDARD, bog(2026, 11, 23, 17),
            id="07-termina-exacto-al-cierre",
        ),
        pytest.param(
            bog(2026, 11, 22, 10), 60, STANDARD, bog(2026, 11, 23, 8),
            id="08-inicio-domingo",
        ),
        pytest.param(
            bog(2026, 11, 23, 5), 60, STANDARD, bog(2026, 11, 23, 8),
            id="09-antes-de-abrir",
        ),
        pytest.param(
            bog(2026, 11, 23, 11, 30), 60, WITH_LUNCH, bog(2026, 11, 23, 13, 30),
            id="10-cruza-almuerzo",
        ),
        pytest.param(
            bog(2026, 12, 4, 22), 240, ALWAYS, bog(2026, 12, 5, 2),
            id="11-24x7-cruza-medianoche",
        ),
        pytest.param(
            bog(2026, 12, 8, 10), 240, ALWAYS, bog(2026, 12, 8, 14),
            id="12-24x7-ignora-festivo",
        ),
        pytest.param(
            bog(2026, 11, 23, 7), 2400, STANDARD, bog(2026, 11, 26, 17),
            id="13-cuatro-dias-completos",
        ),
        pytest.param(
            utc(2026, 11, 20, 21, 30), 1440, STANDARD, utc(2026, 11, 25, 15, 30),
            id="14-entrada-y-salida-utc",
        ),
    ],
)  # fmt: skip
def test_fnd05_add_business_minutes_cases(
    start: dt.datetime, minutes: int, schedule: WorkSchedule, expected: dt.datetime
) -> None:
    result = add_business_minutes(start, minutes, schedule)
    assert result == expected
    assert result.astimezone(expected.tzinfo) == expected


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        pytest.param(
            bog(2026, 11, 20, 16), bog(2026, 11, 23, 9), 180,
            id="15-viernes-tarde-a-lunes-manana",
        ),
        pytest.param(
            bog(2026, 12, 8, 8), bog(2026, 12, 8, 16), 0,
            id="16-festivo-8-dic-no-cuenta",
        ),
    ],
)  # fmt: skip
def test_fnd05_business_minutes_between_cases(
    start: dt.datetime, end: dt.datetime, expected: int
) -> None:
    assert business_minutes_between(start, end, STANDARD) == expected


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        pytest.param(
            bog(2026, 11, 23, 16, 59, 30), bog(2026, 11, 24, 7, 0, 45), 75,
            id="17-segundos-cruzando-la-noche",
        ),
    ],
)  # fmt: skip
def test_fnd05_business_seconds_between_cases(
    start: dt.datetime, end: dt.datetime, expected: int
) -> None:
    assert business_seconds_between(start, end, STANDARD) == expected
