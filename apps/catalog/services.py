"""Catalog write services (spec 7.3 rule 2)."""

from __future__ import annotations

import datetime

import holidays
from django.db import transaction
from django.utils.translation import gettext as _

from apps.catalog.models import BusinessCalendar, Holiday
from apps.core.exceptions import BusinessRuleViolation

BUSINESS_CALENDAR_NAME = "Horario hábil"
CALENDAR_24X7_NAME = "24x7"

# Spec 2.4: Monday to Friday, 7:00 to 17:00.
DEFAULT_WORK_HOURS: dict[str, list[list[str]]] = {
    day: [["07:00", "17:00"]] for day in ("mon", "tue", "wed", "thu", "fri")
}


@transaction.atomic
def ensure_default_calendars() -> tuple[BusinessCalendar, BusinessCalendar]:
    """Return the "Horario hábil" and "24x7" calendars, creating the missing ones.

    Existing calendars are never modified: an administrator may have changed them.
    """
    business, _created = BusinessCalendar.objects.get_or_create(
        name=BUSINESS_CALENDAR_NAME,
        defaults={"is_24x7": False, "work_hours": DEFAULT_WORK_HOURS},
    )
    always, _created = BusinessCalendar.objects.get_or_create(
        name=CALENDAR_24X7_NAME,
        defaults={"is_24x7": True, "work_hours": {}},
    )
    return business, always


@transaction.atomic
def load_colombian_holidays(calendar: BusinessCalendar, year: int) -> int:
    """Create the Colombian holidays of ``year`` that are missing; return how many.

    Idempotent. Existing holidays are never updated or recreated (an administrator may
    have corrected them; spec 2.4).
    """
    if calendar.is_24x7:
        raise BusinessRuleViolation(
            _("El calendario 24x7 no admite festivos."), code="holidays_on_24x7_calendar"
        )
    source = holidays.country_holidays("CO", years=year, language="es")
    existing: set[datetime.date] = set(
        Holiday.objects.filter(calendar=calendar, date__year=year).values_list("date", flat=True)
    )
    created = 0
    for date, name in sorted(source.items()):
        if date in existing:
            continue
        _holiday, was_created = Holiday.objects.get_or_create(
            calendar=calendar, date=date, defaults={"name": name}
        )
        created += was_created
    return created
