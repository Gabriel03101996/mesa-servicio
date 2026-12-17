"""Ticket state machine: the only place where a ticket changes state (spec 2.5, 7.3 rule 3).

``TRANSITIONS`` is the single table of allowed moves with their requirements; views,
mail intake and tasks call ``transition()``. ``change_assignment()`` decides the state that
a change of group or agent implies (TKT-03, spec 2.5 rule 5). The effects on the SLA clock
follow spec 10.3 rules 3 and 5: the resolution clock stops in En espera and in Resuelto,
and on leaving those states the paused business time is added to ``paused_seconds``.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.catalog.models import ClosureCode, ClosureScope, ClosureUsage
from apps.catalog.selectors import get_schedule, get_sla_target, warn_minutes
from apps.core.business_time import add_business_minutes, business_seconds_between
from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict, InvalidTransition
from apps.staff.models import SupportGroup
from apps.tickets.models import (
    FINAL_STATUSES,
    OPEN_STATUSES,
    PAUSED_STATUSES,
    Ticket,
    TicketStatus,
    TicketStatusChange,
)

S = TicketStatus
Requirement = Callable[[Ticket, str], None]


# --- Requirements: each raises BusinessRuleViolation when the ticket does not meet it -------
def require_group_and_assignee(ticket: Ticket, reason: str) -> None:
    if ticket.group_id is None or ticket.assignee_id is None:
        raise BusinessRuleViolation(
            _("Para asignar el ticket indique el grupo y el agente."),
            code="assignment_incomplete",
        )


def require_no_assignee(ticket: Ticket, reason: str) -> None:
    """Back to the queue (spec 2.5 rule 5): a Nuevo ticket waits without an agent."""
    if ticket.assignee_id is not None:
        raise BusinessRuleViolation(
            _("Para devolver el ticket a la cola quite el agente."), code="queue_has_assignee"
        )


def require_reason(ticket: Ticket, reason: str) -> None:
    if not reason:
        raise BusinessRuleViolation(
            _("Indique el motivo por el que el ticket queda en espera."), code="reason_required"
        )


def require_category(ticket: Ticket, reason: str) -> None:
    if ticket.category_id is None:
        raise BusinessRuleViolation(
            _("Asigne una categoría antes de resolver el ticket."), code="category_required"
        )


def require_resolution_note(ticket: Ticket, reason: str) -> None:
    if not ticket.resolution_note.strip():
        raise BusinessRuleViolation(
            _("Escriba la nota de solución que verá el solicitante."),
            code="resolution_note_required",
        )


def _closure_code_requirement(usage: ClosureUsage) -> Requirement:
    """A closure code is required, active, of ``usage`` and valid for the ticket's class."""

    def requirement(ticket: Ticket, reason: str) -> None:
        code: ClosureCode | None = ticket.closure_code
        if code is None:
            raise BusinessRuleViolation(
                _("Seleccione el código de cierre."), code="closure_code_required"
            )
        if not code.is_active:
            raise BusinessRuleViolation(
                _("El código de cierre «%(code)s» está inactivo.") % {"code": code.code},
                code="closure_code_inactive",
            )
        if code.usage != usage:
            message = (
                _("El código «%(code)s» no sirve para resolver; es de cancelación.")
                if usage == ClosureUsage.RESOLVE
                else _("El código «%(code)s» no sirve para cancelar; es de resolución.")
            )
            raise BusinessRuleViolation(
                message % {"code": code.code}, code="closure_code_wrong_usage"
            )
        itil_class = ticket.ticket_type.itil_class
        if code.applies_to not in (ClosureScope.BOTH, itil_class):
            raise BusinessRuleViolation(
                _("El código «%(code)s» no aplica a tickets de tipo %(type)s.")
                % {"code": code.code, "type": ticket.ticket_type.get_itil_class_display()},
                code="closure_code_wrong_class",
            )

    return requirement


require_resolve_code = _closure_code_requirement(ClosureUsage.RESOLVE)
require_cancel_code = _closure_code_requirement(ClosureUsage.CANCEL)


# --- The table ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Transition:
    """An allowed move. ``fields`` are the ticket fields it may set from ``data``."""

    requirements: tuple[Requirement, ...] = ()
    fields: tuple[str, ...] = field(default=())


_CANCEL = Transition(requirements=(require_cancel_code,), fields=("closure_code",))
# Back to the group's queue (spec 2.5 rule 5): used only by change_assignment().
_TO_QUEUE = Transition(requirements=(require_no_assignee,), fields=("group", "assignee"))

TRANSITIONS: dict[tuple[TicketStatus, TicketStatus], Transition] = {
    (S.NEW, S.ASSIGNED): Transition(
        requirements=(require_group_and_assignee,), fields=("group", "assignee")
    ),
    (S.ASSIGNED, S.IN_PROGRESS): Transition(),
    (S.IN_PROGRESS, S.ON_HOLD): Transition(requirements=(require_reason,)),
    (S.ON_HOLD, S.IN_PROGRESS): Transition(),
    (S.IN_PROGRESS, S.RESOLVED): Transition(
        requirements=(require_category, require_resolve_code, require_resolution_note),
        fields=("category", "closure_code", "resolution_note"),
    ),
    (S.RESOLVED, S.IN_PROGRESS): Transition(),  # reopening (spec 2.5 rule 2)
    (S.RESOLVED, S.CLOSED): Transition(),
    (S.NEW, S.CANCELLED): _CANCEL,
    (S.ASSIGNED, S.CANCELLED): _CANCEL,
    (S.IN_PROGRESS, S.CANCELLED): _CANCEL,
    (S.ON_HOLD, S.CANCELLED): _CANCEL,
    (S.ASSIGNED, S.NEW): _TO_QUEUE,
    (S.IN_PROGRESS, S.NEW): _TO_QUEUE,
    (S.ON_HOLD, S.NEW): _TO_QUEUE,
}
# States where the resolution clock runs; leaving a pause towards them resumes it.
_RUNNING_STATUSES: tuple[TicketStatus, ...] = (S.NEW, S.ASSIGNED, S.IN_PROGRESS)


def allowed_targets(status: str) -> list[TicketStatus]:
    """States reachable from ``status``, in table order."""
    return [target for source, target in TRANSITIONS if source == status]


def _invalid(from_status: str, to_status: str) -> InvalidTransition:
    params = {
        "from": TicketStatus(from_status).label,
        "to": TicketStatus(to_status).label if to_status in TicketStatus.values else to_status,
    }
    message = _("No se puede pasar de %(from)s a %(to)s.") % params
    if from_status == S.CLOSED:
        message = f"{message} {_('Cree un ticket nuevo.')}"
    return InvalidTransition(message)


# --- SLA clock (spec 10.3 rules 3 and 5) ----------------------------------------------------
def _end_pause(ticket: Ticket, now: dt.datetime, *, resume: bool) -> None:
    """Add the paused business time; when the ticket goes back to work, move resolution_due
    and resolution_warn_at (75 % of the target, spec 2.4).

    Both use the formula of rule 4, from the creation instant with the target plus all the
    paused time, so several pauses give the same result as one. The response deadline and
    its warning never move (rule 3).
    """
    paused_at = ticket.sla_paused_at
    if paused_at is None:
        return
    target = get_sla_target(ticket.priority)
    schedule = get_schedule(target.calendar)
    ticket.paused_seconds += business_seconds_between(paused_at, now, schedule)
    ticket.sla_paused_at = None
    if resume:
        paused_minutes = ticket.paused_seconds // 60
        ticket.resolution_due = add_business_minutes(
            ticket.created_at, target.resolution_minutes + paused_minutes, schedule
        )
        ticket.resolution_warn_at = add_business_minutes(
            ticket.created_at, warn_minutes(target.resolution_minutes) + paused_minutes, schedule
        )


def _apply_clock(ticket: Ticket, source: TicketStatus, target: TicketStatus) -> dt.datetime:
    now = timezone.now()
    if source in PAUSED_STATUSES:
        _end_pause(ticket, now, resume=target in _RUNNING_STATUSES)
    if target in PAUSED_STATUSES:
        ticket.sla_paused_at = now
    if target == S.RESOLVED:
        ticket.resolved_at = now
    elif source == S.RESOLVED and target == S.IN_PROGRESS:
        ticket.resolved_at = None
    if target in FINAL_STATUSES:
        ticket.closed_at = now
    return now


# --- Entry points ---------------------------------------------------------------------------
def lock_ticket(ticket: Ticket, expected_version: int) -> Ticket:
    """The ticket's row locked until the end of the transaction (TKT-11).

    Raises ``ConcurrencyConflict`` when someone saved it after the user loaded it. Call it
    inside ``transaction.atomic``.
    """
    locked = Ticket.objects.select_for_update().select_related("ticket_type").get(pk=ticket.pk)
    if locked.version != expected_version:
        raise ConcurrencyConflict()
    return locked


@transaction.atomic
def transition(
    ticket: Ticket, to_status: str, by: User | None, expected_version: int, **data: Any
) -> Ticket:
    """Move ``ticket`` to ``to_status`` and return the updated row.

    ``expected_version`` is the version the user saw (TKT-11). ``data`` carries the fields
    the transition sets (``group``, ``assignee``, ``category``, ``closure_code``,
    ``resolution_note``) and an optional ``reason``. On any error nothing is saved and the
    caller's ``ticket`` object is left untouched.

    Raises ``ConcurrencyConflict``, ``InvalidTransition`` or ``BusinessRuleViolation``.
    """
    locked = lock_ticket(ticket, expected_version)

    source = TicketStatus(locked.status)
    if to_status not in TicketStatus.values:
        raise _invalid(source, to_status)
    target = TicketStatus(to_status)
    rule = TRANSITIONS.get((source, target))
    if rule is None:
        raise _invalid(source, target)

    reason = str(data.pop("reason", "") or "").strip()
    unexpected = set(data) - set(rule.fields)
    if unexpected:
        raise TypeError(f"Unexpected data for {source} -> {target}: {sorted(unexpected)}")
    for name, value in data.items():
        setattr(locked, name, value.strip() if isinstance(value, str) else value)
    for requirement in rule.requirements:
        requirement(locked, reason)

    now = _apply_clock(locked, source, target)
    locked.status = target
    locked.version += 1
    locked.updated_by = by
    locked.save()
    TicketStatusChange.objects.create(
        ticket=locked,
        from_status=source,
        to_status=target,
        changed_by=by,
        changed_at=now,
        reason=reason,
    )
    return locked


@dataclass(frozen=True)
class AssignmentChange:
    """Result of ``change_assignment``: the saved ticket and what it had before."""

    ticket: Ticket
    from_group_id: int | None
    from_user_id: int | None
    from_status: TicketStatus


@transaction.atomic
def change_assignment(
    ticket: Ticket,
    by: User | None,
    expected_version: int,
    *,
    group: SupportGroup | None,
    assignee: User | None,
    reason: str = "",
) -> AssignmentChange:
    """Give ``ticket`` to ``group`` and ``assignee`` and apply the state of spec 2.5 rule 5.

    - Without agent: an open ticket that is not Nuevo goes back to Nuevo, the group's queue
      (from En espera the SLA pause is closed first, spec 10.3 rule 3).
    - With agent: a Nuevo ticket becomes Asignado; any other open state is kept.

    The SLA deadlines and their 75 % warnings are never recalculated here: escalating does
    not restart the clock. Raises ``ConcurrencyConflict``, ``InvalidTransition`` (final or
    Resuelto ticket) or ``BusinessRuleViolation``.
    """
    locked = lock_ticket(ticket, expected_version)
    source = TicketStatus(locked.status)
    if source not in OPEN_STATUSES:
        raise InvalidTransition(
            _("Un ticket en estado %(status)s no se puede reasignar.") % {"status": source.label}
        )
    before = (locked.group_id, locked.assignee_id)
    data = {"group": group, "assignee": assignee, "reason": reason}
    if assignee is None and source != S.NEW:
        locked = transition(locked, S.NEW, by, locked.version, **data)
    elif assignee is not None and source == S.NEW:
        locked = transition(locked, S.ASSIGNED, by, locked.version, **data)
    else:
        locked.group = group
        locked.assignee = assignee
        locked.version += 1
        locked.updated_by = by
        locked.save()
    return AssignmentChange(locked, before[0], before[1], source)
