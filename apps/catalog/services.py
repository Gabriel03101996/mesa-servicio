"""Catalog write services (spec 7.3 rule 2)."""

from __future__ import annotations

import datetime

import holidays
from django.db import transaction
from django.utils.translation import gettext as _
from django_celery_beat.models import CrontabSchedule, PeriodicTask

from apps.catalog.models import (
    DEFAULT_NUMBER_DIGITS,
    BusinessCalendar,
    ClosureCode,
    ClosureUsage,
    Holiday,
    Impact,
    ItilClass,
    NumberingMode,
    NumberingPolicy,
    Priority,
    PriorityMatrix,
    SLAPolicy,
    SLATarget,
    TicketType,
    Urgency,
)
from apps.core.exceptions import BusinessRuleViolation
from apps.core.services import BootstrapResult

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


# --- Initial load (bootstrap command, CFG-02; spec 14.3) -----------------------------------
# Every function only creates what is missing: existing rows are never updated nor
# reactivated, because an administrator may have adjusted them.

# Spec 2.3.
DEFAULT_PRIORITY_MATRIX: tuple[tuple[Impact, Urgency, Priority], ...] = (
    (Impact.HIGH, Urgency.HIGH, Priority.P1),
    (Impact.HIGH, Urgency.MEDIUM, Priority.P2),
    (Impact.HIGH, Urgency.LOW, Priority.P3),
    (Impact.MEDIUM, Urgency.HIGH, Priority.P2),
    (Impact.MEDIUM, Urgency.MEDIUM, Priority.P3),
    (Impact.MEDIUM, Urgency.LOW, Priority.P4),
    (Impact.LOW, Urgency.HIGH, Priority.P3),
    (Impact.LOW, Urgency.MEDIUM, Priority.P4),
    (Impact.LOW, Urgency.LOW, Priority.P4),
)

DEFAULT_SLA_POLICY_NAME = "Política por defecto"
# Spec 2.4: (priority, response minutes, resolution minutes, uses the 24x7 calendar).
DEFAULT_SLA_TARGETS: tuple[tuple[Priority, int, int, bool], ...] = (
    (Priority.P1, 30, 240, True),
    (Priority.P2, 60, 480, False),
    (Priority.P3, 240, 1440, False),
    (Priority.P4, 480, 2400, False),
)

DEFAULT_CLOSURE_CODES: tuple[tuple[str, str, ClosureUsage], ...] = (
    ("RESUELTO", "Resuelto", ClosureUsage.RESOLVE),
    ("INSTRUCCIONES", "Instrucciones entregadas", ClosureUsage.RESOLVE),
    ("SOLUCION_TEMPORAL", "Solución temporal", ClosureUsage.RESOLVE),
    ("NO_REPRODUCIBLE", "No reproducible", ClosureUsage.RESOLVE),
    ("DUPLICADO", "Duplicado", ClosureUsage.CANCEL),
    ("IMPROCEDENTE", "Improcedente", ClosureUsage.CANCEL),
)

# Spec 2.1: (name, prefix, ITIL class).
DEFAULT_TICKET_TYPES: tuple[tuple[str, str, ItilClass], ...] = (
    ("Incidente", "INC", ItilClass.INCIDENT),
    ("Solicitud de servicio", "SS", ItilClass.SERVICE_REQUEST),
    ("Solicitud de desarrollo", "SD", ItilClass.SERVICE_REQUEST),
)

HOLIDAY_TASK_NAME = "Cargar festivos del año siguiente"
HOLIDAY_TASK = "apps.catalog.tasks.load_holidays_next_year"
# Spec 10.2: 1 December, 06:00 America/Bogota.
HOLIDAY_TASK_CRONTAB = {
    "minute": "0",
    "hour": "6",
    "day_of_month": "1",
    "month_of_year": "12",
    "day_of_week": "*",
    "timezone": "America/Bogota",
}


def _count(result: BootstrapResult, created: bool) -> None:
    if created:
        result.created += 1
    else:
        result.existing += 1


@transaction.atomic
def ensure_calendars_and_holidays(
    years: list[int],
) -> tuple[BootstrapResult, BootstrapResult]:
    """Default calendars, then Colombian holidays of ``years`` in "Horario hábil"."""
    calendars = BootstrapResult()
    names = (BUSINESS_CALENDAR_NAME, CALENDAR_24X7_NAME)
    calendars.existing = BusinessCalendar.objects.filter(name__in=names).count()
    business, _always = ensure_default_calendars()
    calendars.created = len(names) - calendars.existing

    holidays_result = BootstrapResult()
    for year in years:
        holidays_result.existing += Holiday.objects.filter(
            calendar=business, date__year=year
        ).count()
        holidays_result.created += load_colombian_holidays(business, year)
    return calendars, holidays_result


@transaction.atomic
def ensure_priority_matrix() -> BootstrapResult:
    """The 9 cells of spec 2.3; an existing cell is left as it is, even if inactive."""
    result = BootstrapResult()
    for impact, urgency, priority in DEFAULT_PRIORITY_MATRIX:
        _cell, created = PriorityMatrix.objects.get_or_create(
            impact=impact, urgency=urgency, defaults={"priority": priority}
        )
        _count(result, created)
    return result


@transaction.atomic
def ensure_default_sla_policy() -> tuple[BootstrapResult, BootstrapResult]:
    """ "Política por defecto" with the targets of spec 2.4, unless another default exists."""
    policies, targets = BootstrapResult(), BootstrapResult()
    policy = SLAPolicy.objects.filter(name=DEFAULT_SLA_POLICY_NAME).first()
    if policy is None:
        other = SLAPolicy.objects.filter(is_default=True).first()
        if other is not None:
            state = _("activa") if other.is_active else _("inactiva")
            policies.notes.append(
                _(
                    "Ya existe la política por defecto «%(name)s» (%(state)s); "
                    "no se creó «%(default)s»."
                )
                % {"name": other.name, "state": state, "default": DEFAULT_SLA_POLICY_NAME}
            )
            return policies, targets
        policy = SLAPolicy.objects.create(name=DEFAULT_SLA_POLICY_NAME, is_default=True)
        policies.created = 1
    else:
        policies.existing = 1

    business, always = ensure_default_calendars()
    for priority, response, resolution, is_24x7 in DEFAULT_SLA_TARGETS:
        _target, created = SLATarget.objects.get_or_create(
            policy=policy,
            priority=priority,
            defaults={
                "response_minutes": response,
                "resolution_minutes": resolution,
                "calendar": always if is_24x7 else business,
            },
        )
        _count(targets, created)
    return policies, targets


@transaction.atomic
def ensure_closure_codes() -> BootstrapResult:
    result = BootstrapResult()
    for code, name, usage in DEFAULT_CLOSURE_CODES:
        _closure, created = ClosureCode.objects.get_or_create(
            code=code, defaults={"name": name, "usage": usage}
        )
        _count(result, created)
    return result


@transaction.atomic
def ensure_ticket_types() -> BootstrapResult:
    """INC, SS and SD (spec 2.1). A type with the same prefix is left as it is."""
    result = BootstrapResult()
    for name, prefix, itil_class in DEFAULT_TICKET_TYPES:
        if TicketType.objects.filter(prefix=prefix).exists():
            result.existing += 1
            continue
        other = TicketType.objects.filter(name=name).first()
        if other is not None:
            result.notes.append(
                _("Ya existe el tipo «%(name)s» con la sigla %(other)s; no se creó %(prefix)s.")
                % {"name": name, "other": other.prefix, "prefix": prefix}
            )
            continue
        TicketType.objects.create(name=name, prefix=prefix, itil_class=itil_class)
        result.created += 1
    return result


@transaction.atomic
def ensure_numbering_policy(year: int) -> BootstrapResult:
    """Policy of ``year``, by type with 6 digits (spec 2.1); an existing one is kept."""
    result = BootstrapResult()
    _policy, created = NumberingPolicy.objects.get_or_create(
        year=year, defaults={"mode": NumberingMode.BY_TYPE, "digits": DEFAULT_NUMBER_DIGITS}
    )
    _count(result, created)
    return result


@transaction.atomic
def ensure_holiday_task() -> BootstrapResult:
    """Beat entry that loads next year's holidays every 1 December (spec 10.2)."""
    result = BootstrapResult()
    if PeriodicTask.objects.filter(name=HOLIDAY_TASK_NAME).exists():
        result.existing = 1
        return result
    crontab, _created = CrontabSchedule.objects.get_or_create(**HOLIDAY_TASK_CRONTAB)
    PeriodicTask.objects.create(name=HOLIDAY_TASK_NAME, task=HOLIDAY_TASK, crontab=crontab)
    result.created = 1
    return result
