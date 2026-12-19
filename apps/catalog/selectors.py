"""Catalog read queries: schedules, priority, SLA and ticket numbering (spec 2.1-2.4, 10.3)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import NoReturn

from django.apps import apps as django_apps
from django.db.models import TextChoices
from django.utils.translation import gettext as _

from apps.catalog.models import (
    BUSINESS_CALENDAR_NAME,
    DEFAULT_NUMBER_DIGITS,
    WEEKDAYS,
    BusinessCalendar,
    Category,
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
from apps.core.business_time import BOGOTA, WorkSchedule, add_business_minutes
from apps.core.exceptions import BusinessRuleViolation

CALENDAR_INACTIVE = "inactive"
CALENDAR_WITHOUT_HOURS = "without_hours"


def get_schedule(calendar: BusinessCalendar) -> WorkSchedule:
    """Build the pure ``WorkSchedule`` of a calendar; holidays load in one query, or none
    when they were prefetched (``prefetch_related("calendar__holidays")``)."""
    slots = tuple(
        tuple(
            sorted(
                (dt.time.fromisoformat(begin), dt.time.fromisoformat(end))
                for begin, end in calendar.work_hours.get(day, [])
            )
        )
        for day in WEEKDAYS
    )
    holidays = frozenset(holiday.date for holiday in calendar.holidays.all())
    return WorkSchedule(slots=slots, holidays=holidays, is_24x7=calendar.is_24x7)


def get_business_schedule() -> WorkSchedule:
    """``WorkSchedule`` of the "Horario hábil" calendar, with its holidays (spec 2.4).

    Measures the business days of spec 2.5 rule 2 (automatic closing). Raises
    ``BusinessRuleViolation`` when the calendar is missing, inactive or without hours.
    """
    calendar = (
        BusinessCalendar.objects.prefetch_related("holidays")
        .filter(name=BUSINESS_CALENDAR_NAME)
        .first()
    )
    if calendar is None or _calendar_problem(calendar) is not None:
        raise BusinessRuleViolation(
            _("El calendario «%(calendar)s» no existe, está inactivo o no tiene horario hábil.")
            % {"calendar": BUSINESS_CALENDAR_NAME},
            code="business_calendar_unusable",
        )
    return get_schedule(calendar)


def _label(choices: type[TextChoices], value: str) -> str:
    """Spanish label of a choice; the raw value if it is not one."""
    return str(choices(value).label) if value in choices.values else value


def _calendar_problem(calendar: BusinessCalendar) -> str | None:
    """Why a calendar cannot measure SLA time, or ``None`` if it can."""
    if not calendar.is_active:
        return CALENDAR_INACTIVE
    if not calendar.is_24x7 and not any(calendar.work_hours.get(day) for day in WEEKDAYS):
        return CALENDAR_WITHOUT_HOURS
    return None


def calculate_priority(impact: str, urgency: str) -> Priority:
    """Priority from the active impact x urgency matrix (spec 2.3). One query."""
    value = (
        PriorityMatrix.objects.filter(impact=impact, urgency=urgency, is_active=True)
        .values_list("priority", flat=True)
        .first()
    )
    if value is None:
        raise BusinessRuleViolation(
            _(
                "La matriz de prioridad no tiene una combinación activa para impacto "
                "«%(impact)s» y urgencia «%(urgency)s»."
            )
            % {"impact": _label(Impact, impact), "urgency": _label(Urgency, urgency)},
            code="priority_matrix_missing",
        )
    return Priority(value)


def get_sla_target(priority: str, policy: SLAPolicy | None = None) -> SLATarget:
    """Active target of ``priority`` in ``policy`` or, without one, the active default policy.

    One query when the target exists; the error path runs extra queries to say what is
    missing (spec 2.4, 12.1).
    """
    targets = SLATarget.objects.select_related("policy", "calendar").filter(
        priority=priority, is_active=True, policy__is_active=True
    )
    if policy is None:
        targets = targets.filter(policy__is_default=True)
    else:
        targets = targets.filter(policy=policy)
    target = targets.first()
    if target is None:
        _raise_missing_target(priority, policy)

    problem = _calendar_problem(target.calendar)
    if problem == CALENDAR_INACTIVE:
        raise BusinessRuleViolation(
            _("La meta %(priority)s de «%(policy)s» usa el calendario inactivo «%(calendar)s».")
            % _target_params(target),
            code="sla_calendar_inactive",
        )
    if problem == CALENDAR_WITHOUT_HOURS:
        raise BusinessRuleViolation(
            _(
                "La meta %(priority)s de «%(policy)s» usa el calendario «%(calendar)s», "
                "que no tiene horario hábil."
            )
            % _target_params(target),
            code="sla_calendar_without_hours",
        )
    return target


def _target_params(target: SLATarget) -> dict[str, str]:
    return {
        "priority": _label(Priority, target.priority),
        "policy": target.policy.name,
        "calendar": target.calendar.name,
    }


def _raise_missing_target(priority: str, policy: SLAPolicy | None) -> NoReturn:
    """Raise the ``BusinessRuleViolation`` that names what is missing."""
    if policy is None:
        policy = SLAPolicy.objects.filter(is_default=True, is_active=True).first()
        if policy is None:
            raise BusinessRuleViolation(
                _("No hay una política de SLA por defecto activa."),
                code="no_default_sla_policy",
            )
    elif not SLAPolicy.objects.filter(pk=policy.pk, is_active=True).exists():
        raise BusinessRuleViolation(
            _("La política de SLA «%(policy)s» está inactiva.") % {"policy": policy.name},
            code="sla_policy_inactive",
        )
    raise BusinessRuleViolation(
        _("La política de SLA «%(policy)s» no tiene una meta activa para %(priority)s.")
        % {"policy": policy.name, "priority": _label(Priority, priority)},
        code="sla_target_missing",
    )


def default_sla_targets() -> dict[str, SLATarget]:
    """Active targets of the active default policy by priority, with their calendars and
    holidays: two queries whatever the number of tickets (RNF-02, ticket lists).

    A target whose calendar cannot measure time is left out: ``get_sla_target`` then
    raises the error that names the problem.
    """
    targets = (
        SLATarget.objects.select_related("policy", "calendar")
        .prefetch_related("calendar__holidays")
        .filter(is_active=True, policy__is_active=True, policy__is_default=True)
    )
    return {
        target.priority: target for target in targets if _calendar_problem(target.calendar) is None
    }


def compute_sla_deadlines(
    start: dt.datetime,
    priority: str,
    policy: SLAPolicy | None = None,
    paused_minutes: int = 0,
) -> tuple[dt.datetime, dt.datetime]:
    """``(response_due, resolution_due)`` from ``start`` (spec 10.3, rules 1 and 4). Two queries.

    ``paused_minutes`` moves only the resolution deadline: the response clock never pauses
    (rule 3). With a pause, rule 4: creation + new target + paused time.
    """
    target = get_sla_target(priority, policy)
    schedule = get_schedule(target.calendar)
    return (
        add_business_minutes(start, target.response_minutes, schedule),
        add_business_minutes(start, target.resolution_minutes + paused_minutes, schedule),
    )


WARNING_PERCENT = 75  # spec 2.4: the agent is warned at 75 % of the target


def warn_minutes(total: int) -> int:
    """Business minutes after which a target of ``total`` minutes enters its warning.

    Rounded up, so the warning starts exactly when 25 % or less of the target is left
    (TKT-07): ceil(0.75 x 30) = 23 leaves 7 <= 7.5; one minute earlier 8 > 7.5.
    """
    return -(-total * WARNING_PERCENT // 100)


def compute_sla_warnings(
    start: dt.datetime, priority: str, paused_minutes: int = 0, policy: SLAPolicy | None = None
) -> tuple[dt.datetime, dt.datetime]:
    """``(response_warn_at, resolution_warn_at)``: 75 % of each target (spec 2.4). Two queries.

    Measured from ``start`` (the creation instant) like the deadlines (spec 10.3 rule 4);
    the paused time moves only the resolution warning, as the response clock never pauses.
    """
    target = get_sla_target(priority, policy)
    schedule = get_schedule(target.calendar)
    return (
        add_business_minutes(start, warn_minutes(target.response_minutes), schedule),
        add_business_minutes(
            start, warn_minutes(target.resolution_minutes) + paused_minutes, schedule
        ),
    )


def validate_itil_configuration() -> list[str]:
    """Readable problems that prevent computing priorities and SLA; empty if complete."""
    problems: list[str] = []

    present = set(PriorityMatrix.objects.filter(is_active=True).values_list("impact", "urgency"))
    for impact in Impact:
        for urgency in Urgency:
            if (impact.value, urgency.value) not in present:
                problems.append(
                    _("Falta en la matriz de prioridad: impacto %(impact)s y urgencia %(urgency)s.")
                    % {"impact": impact.label, "urgency": urgency.label}
                )

    default = SLAPolicy.objects.filter(is_default=True, is_active=True).first()
    if default is None:
        problems.append(_("No hay una política de SLA por defecto activa."))
    else:
        covered = set(default.targets.filter(is_active=True).values_list("priority", flat=True))
        problems.extend(
            _("La política por defecto «%(policy)s» no tiene meta activa para %(priority)s.")
            % {"policy": default.name, "priority": priority.label}
            for priority in Priority
            if priority.value not in covered
        )

    active_classes = set(
        TicketType.objects.filter(is_active=True).values_list("itil_class", flat=True)
    )
    problems.extend(
        _("No hay tipos de ticket activos de la clase «%(itil_class)s».")
        % {"itil_class": itil_class.label}
        for itil_class in ItilClass
        if itil_class.value not in active_classes
    )

    targets = (
        SLATarget.objects.filter(is_active=True, policy__is_active=True)
        .select_related("policy", "calendar")
        .order_by("policy__name", "priority")
    )
    for target in targets:
        problem = _calendar_problem(target.calendar)
        if problem == CALENDAR_INACTIVE:
            problems.append(
                _("La meta %(priority)s de «%(policy)s» usa el calendario inactivo «%(calendar)s».")
                % _target_params(target)
            )
        elif problem == CALENDAR_WITHOUT_HOURS:
            problems.append(
                _(
                    "La meta %(priority)s de «%(policy)s» usa el calendario «%(calendar)s», "
                    "que no tiene horario hábil."
                )
                % _target_params(target)
            )
    return problems


def itil_configuration_warnings() -> list[str]:
    """Readable catalog gaps that do not block bootstrap but stop tickets from being
    resolved or routed (spec 2.2); empty if none.

    A new installation has no catalog, so these are warnings and not problems of
    ``validate_itil_configuration`` (which makes bootstrap exit with 1). The categories
    counted are those that Resolver offers: active, of an active service. A category is
    routed when it or its parent has a ``staff.CategoryRouting`` (the inheritance of
    ``staff.selectors.get_default_group``); the reverse relation ``routing`` is used so
    that catalog does not import apps.staff (spec 7.3 rule 4).
    """
    active = Category.objects.filter(is_active=True, service__is_active=True)
    if not active.exists():
        return [_("No hay categorías activas en el catálogo de servicios.")]
    unrouted = (
        active.filter(routing__isnull=True, parent__routing__isnull=True)
        .select_related("service", "parent")
        .order_by("service__name", "level", "name")
    )
    return [
        _("La categoría «%(category)s» no tiene grupo de soporte por defecto.")
        % {"category": category}
        for category in unrouted
    ]


# --- Ticket numbering (TKT-01; spec 2.1) ---------------------------------------------------
@dataclass(frozen=True)
class EffectiveNumberingPolicy:
    """Numbering that applies to a year; ``source_year`` is None for the built-in default."""

    mode: NumberingMode
    digits: int
    source_year: int | None


def policy_is_locked(year: int) -> bool:
    """Whether the numbering policy of ``year`` can no longer change (spec 2.1).

    A policy is locked once the year has tickets: tickets created between 1 January of
    ``year`` and 1 January of the next year, both at 00:00 in America/Bogota, the same
    year that numbers them. The model is looked up by name so that catalog does not import
    apps.tickets (spec 7.3 rule 4).
    """
    ticket_model = django_apps.get_model("tickets", "Ticket")
    start = dt.datetime(year, 1, 1, tzinfo=BOGOTA)
    end = dt.datetime(year + 1, 1, 1, tzinfo=BOGOTA)
    return bool(ticket_model.objects.filter(created_at__gte=start, created_at__lt=end).exists())


def get_numbering_policy(year: int) -> EffectiveNumberingPolicy:
    """Active policy of ``year``, else the nearest earlier one, else by type with 6 digits.

    One query. Inactive policies are ignored, so they are not inherited either.
    """
    policy = (
        NumberingPolicy.objects.filter(year__lte=year, is_active=True).order_by("-year").first()
    )
    if policy is None:
        return EffectiveNumberingPolicy(
            mode=NumberingMode.BY_TYPE, digits=DEFAULT_NUMBER_DIGITS, source_year=None
        )
    return EffectiveNumberingPolicy(
        mode=NumberingMode(policy.mode), digits=policy.digits, source_year=policy.year
    )


def format_ticket_number(prefix: str, year: int, n: int, digits: int) -> str:
    """``PREFIX-YYYY-000N``; a sequence longer than ``digits`` is written in full.

    >>> format_ticket_number("SD", 2027, 10000, 4)
    'SD-2027-10000'
    """
    if n < 1:
        raise ValueError(f"Ticket sequence must be positive, got {n}")
    if digits < 1:
        raise ValueError(f"Digits must be positive, got {digits}")
    return f"{prefix}-{year}-{n:0{digits}d}"
