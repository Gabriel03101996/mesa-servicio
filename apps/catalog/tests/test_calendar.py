"""FND-05: business calendar and holidays (spec 2.4, 8.2, 10.2)."""

from __future__ import annotations

import datetime
from io import StringIO
from typing import Any

import pytest
import time_machine
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction

from apps.catalog import services
from apps.catalog.models import BusinessCalendar, Holiday, validate_work_hours
from apps.catalog.tasks import load_holidays_next_year
from apps.core.exceptions import BusinessRuleViolation

pytestmark = pytest.mark.django_db


@pytest.fixture
def business() -> BusinessCalendar:
    return services.ensure_default_calendars()[0]


# --- validación de franjas ---------------------------------------------------------------


def test_fnd05_valid_work_hours_are_accepted() -> None:
    validate_work_hours({"mon": [["07:00", "12:00"], ["12:00", "17:00"]], "sat": []})
    validate_work_hours({})


@pytest.mark.parametrize(
    "value",
    [
        {"mon": [["7:00", "17:00"]]},  # formato
        {"mon": [["07:00", "25:00"]]},  # hora inexistente
        {"mon": [["07:60", "17:00"]]},  # minuto inexistente
        {"mon": [["17:00", "07:00"]]},  # inicio > fin
        {"mon": [["07:00", "07:00"]]},  # inicio = fin
        {"mon": [["07:00", "12:00"], ["11:00", "17:00"]]},  # solapadas
        {"mon": [["13:00", "17:00"], ["07:00", "14:00"]]},  # solapadas desordenadas
        {"lun": [["07:00", "17:00"]]},  # día desconocido
        {"mon": ["07:00", "17:00"]},  # estructura
        {"mon": [["07:00"]]},  # franja incompleta
        {"mon": [[7, 17]]},  # no son cadenas
        ["mon"],  # no es objeto
    ],
)
def test_fnd05_invalid_work_hours_are_rejected(value: Any) -> None:
    with pytest.raises(ValidationError):
        validate_work_hours(value)


def test_fnd05_model_full_clean_runs_the_validator() -> None:
    calendar = BusinessCalendar(name="Malo", work_hours={"mon": [["09:00", "08:00"]]})
    with pytest.raises(ValidationError):
        calendar.full_clean()


def test_fnd05_calendar_name_and_holiday_date_are_unique(business: BusinessCalendar) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        BusinessCalendar.objects.create(name=business.name)
    Holiday.objects.create(calendar=business, date=datetime.date(2026, 1, 1), name="A")
    with pytest.raises(IntegrityError), transaction.atomic():
        Holiday.objects.create(calendar=business, date=datetime.date(2026, 1, 1), name="B")


# --- carga de festivos -------------------------------------------------------------------


def test_fnd05_loads_the_19_holidays_of_2026(business: BusinessCalendar) -> None:
    assert services.load_colombian_holidays(business, 2026) == 19
    dates = set(business.holidays.values_list("date", flat=True))
    assert len(dates) == 19
    assert datetime.date(2026, 11, 16) in dates
    assert datetime.date(2026, 12, 8) in dates


def test_fnd05_second_load_creates_none(business: BusinessCalendar) -> None:
    services.load_colombian_holidays(business, 2026)
    assert services.load_colombian_holidays(business, 2026) == 0
    assert business.holidays.count() == 19


def test_fnd05_manual_correction_is_not_overwritten(business: BusinessCalendar) -> None:
    services.load_colombian_holidays(business, 2026)
    holiday = Holiday.objects.get(calendar=business, date=datetime.date(2026, 11, 16))
    holiday.name = "Corregido por el administrador"
    holiday.save()
    created_at = holiday.created_at

    assert services.load_colombian_holidays(business, 2026) == 0
    holiday.refresh_from_db()
    assert holiday.name == "Corregido por el administrador"
    assert holiday.created_at == created_at


def test_fnd05_only_missing_holidays_are_created(business: BusinessCalendar) -> None:
    services.load_colombian_holidays(business, 2026)
    Holiday.objects.filter(calendar=business, date=datetime.date(2026, 12, 25)).delete()
    assert services.load_colombian_holidays(business, 2026) == 1


def test_fnd05_24x7_calendar_has_no_holidays_and_rejects_loading() -> None:
    _business, always = services.ensure_default_calendars()
    assert always.is_24x7 is True
    assert always.holidays.count() == 0
    with pytest.raises(BusinessRuleViolation):
        services.load_colombian_holidays(always, 2026)
    assert always.holidays.count() == 0


def test_fnd05_default_calendars_are_idempotent_and_respect_edits() -> None:
    business, _always = services.ensure_default_calendars()
    assert business.work_hours["mon"] == [["07:00", "17:00"]]
    assert "sat" not in business.work_hours and "sun" not in business.work_hours
    business.work_hours = {"mon": [["08:00", "16:00"]]}
    business.save()

    again, _ = services.ensure_default_calendars()
    assert again.pk == business.pk
    assert again.work_hours == {"mon": [["08:00", "16:00"]]}
    assert BusinessCalendar.objects.count() == 2


# --- comando y tarea ---------------------------------------------------------------------


def test_fnd05_command_loads_repeated_years_and_is_idempotent() -> None:
    out = StringIO()
    call_command("load_holidays", "--year", "2026", "--year", "2027", stdout=out)
    business = BusinessCalendar.objects.get(name="Horario hábil")
    assert business.holidays.filter(date__year=2026).count() == 19
    assert business.holidays.filter(date__year=2027).exists()
    assert BusinessCalendar.objects.get(name="24x7").holidays.count() == 0

    total = Holiday.objects.count()
    out = StringIO()
    call_command("load_holidays", "--year", "2026", stdout=out)
    assert "2026: 0 festivos creados" in out.getvalue()
    assert Holiday.objects.count() == total


@time_machine.travel(datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC))
def test_fnd05_command_defaults_to_current_and_next_year() -> None:
    call_command("load_holidays", stdout=StringIO())
    years = {d.year for d in Holiday.objects.values_list("date", flat=True)}
    assert years == {2026, 2027}


@time_machine.travel(datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC))
def test_fnd05_task_loads_next_year_and_is_idempotent() -> None:
    assert load_holidays_next_year() > 0
    years = {d.year for d in Holiday.objects.values_list("date", flat=True)}
    assert years == {2027}
    assert load_holidays_next_year() == 0
