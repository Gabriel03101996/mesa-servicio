"""Catalog read queries: business schedules, priority and SLA (spec 2.3, 2.4, 10.3)."""

from __future__ import annotations

import datetime as dt
from typing import NoReturn

from django.db.models import TextChoices
from django.utils.translation import gettext as _

from apps.catalog.models import (
    WEEKDAYS,
    BusinessCalendar,
    Impact,
    Priority,
    PriorityMatrix,
    SLAPolicy,
    SLATarget,
    Urgency,
)
from apps.core.business_time import WorkSchedule, add_business_minutes
from apps.core.exceptions import BusinessRuleViolation

CALENDAR_INACTIVE = "inactive"
CALENDAR_WITHOUT_HOURS = "without_hours"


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


def compute_sla_deadlines(
    start: dt.datetime, priority: str, policy: SLAPolicy | None = None
) -> tuple[dt.datetime, dt.datetime]:
    """``(response_due, resolution_due)`` from ``start`` (spec 10.3, rule 1). Two queries."""
    target = get_sla_target(priority, policy)
    schedule = get_schedule(target.calendar)
    return (
        add_business_minutes(start, target.response_minutes, schedule),
        add_business_minutes(start, target.resolution_minutes, schedule),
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
