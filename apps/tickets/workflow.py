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

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.catalog.models import ClosureCode, ClosureScope, ClosureUsage
from apps.catalog.selectors import (
    compute_sla_deadlines,
    compute_sla_warnings,
    get_schedule,
    get_sla_target,
)
from apps.core.business_time import business_seconds_between
from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict, InvalidTransition
from apps.core.permissions import can
from apps.staff.models import SupportGroup
from apps.tickets.models import (
    FINAL_STATUSES,
    OPEN_STATUSES,
    PAUSED_STATUSES,
    RUNNING_STATUSES,
    SlaKind,
    Ticket,
    TicketStatus,
    TicketStatusChange,
)
from apps.tickets.rules import CHANGE_ANY_STATUS, CHANGE_OWN_STATUS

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


def require_cancel_reason(ticket: Ticket, reason: str) -> None:
    """Spec 2.5 rule 4: Cancelado exige motivo."""
    if not reason:
        raise BusinessRuleViolation(
            _("Indique el motivo de la cancelación."), code="cancel_reason_required"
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


_CANCEL = Transition(
    requirements=(require_cancel_code, require_cancel_reason), fields=("closure_code",)
)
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


def allowed_targets(status: str) -> list[TicketStatus]:
    """States reachable from ``status``, in table order."""
    return [target for source, target in TRANSITIONS if source == status]


# Transitions offered on the record (T46). Back to Nuevo and Nuevo -> Asignado belong to
# the assignment panel; Resuelto -> Cerrado happens on its own after 3 business days (2.5-2).
_CANCELLATIONS: frozenset[tuple[TicketStatus, TicketStatus]] = frozenset(
    (source, S.CANCELLED) for source in (S.NEW, S.ASSIGNED, S.IN_PROGRESS, S.ON_HOLD)
)
_WORK_TRANSITIONS: frozenset[tuple[TicketStatus, TicketStatus]] = frozenset(
    {
        (S.ASSIGNED, S.IN_PROGRESS),
        (S.IN_PROGRESS, S.ON_HOLD),
        (S.ON_HOLD, S.IN_PROGRESS),
        (S.IN_PROGRESS, S.RESOLVED),
        (S.RESOLVED, S.IN_PROGRESS),
    }
)


def allowed_manual_transitions(user: User, ticket: Ticket) -> list[TicketStatus]:
    """States ``user`` may move ``ticket`` to from its record, in table order (TKT-06).

    Coordinador and Administrador: the work transitions and cancelling. Agente: the work
    transitions of the tickets assigned to them. Anyone else: none.
    """
    if can(user, CHANGE_ANY_STATUS, ticket):
        allowed = _WORK_TRANSITIONS | _CANCELLATIONS
    elif can(user, CHANGE_OWN_STATUS, ticket):
        allowed = _WORK_TRANSITIONS
    else:
        return []
    return [
        target
        for source, target in TRANSITIONS
        if (source, target) in allowed and source == ticket.status
    ]


def ensure_manual_transition(user: User, ticket: Ticket, to_status: str) -> None:
    """Raise ``InvalidTransition`` for a move outside the table and ``PermissionDenied`` for
    one the user may not make from the record (TKT-06)."""
    source = TicketStatus(ticket.status)
    if to_status not in TicketStatus.values or (source, to_status) not in TRANSITIONS:
        raise _invalid(source, to_status)
    if to_status not in allowed_manual_transitions(user, ticket):
        raise PermissionDenied(_("No tiene permiso para realizar esta acción."))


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
def recompute_sla(ticket: Ticket) -> None:
    """Deadlines and 75 % warnings of ``ticket`` for its current priority (spec 10.3 rule 4).

    From the creation instant with the target plus the paused business time, through the
    same functions as the creation (T42), so several pauses give the same result as one and
    a priority change gives the same result as if the ticket had been born with it. The
    caller saves the ticket. While paused, ``_end_pause`` moves the resolution again on
    resume, already with the current priority.
    """
    paused_minutes = ticket.paused_seconds // 60
    ticket.response_due, ticket.resolution_due = compute_sla_deadlines(
        ticket.created_at, ticket.priority, paused_minutes=paused_minutes
    )
    ticket.response_warn_at, ticket.resolution_warn_at = compute_sla_warnings(
        ticket.created_at, ticket.priority, paused_minutes
    )


def _end_pause(ticket: Ticket, now: dt.datetime, *, resume: bool) -> None:
    """Add the paused business time; when the ticket goes back to work, move the deadlines
    with ``recompute_sla`` (spec 10.3 rules 3 and 5). The response deadline and its warning
    never move, as they do not depend on the paused time.
    """
    paused_at = ticket.sla_paused_at
    if paused_at is None:
        return
    target = get_sla_target(ticket.priority)
    schedule = get_schedule(target.calendar)
    ticket.paused_seconds += business_seconds_between(paused_at, now, schedule)
    ticket.sla_paused_at = None
    if resume:
        recompute_sla(ticket)


def apply_breaches(ticket: Ticket, now: dt.datetime) -> list[SlaKind]:
    """Mark the targets of ``ticket`` whose deadline has passed; return the newly breached.

    For a row locked by the caller, who saves it and notifies (SLA-01; spec 2.4, 10.3
    rules 4 and 6). The breach keeps the instant of the deadline, not of its detection,
    and a breached target is never unmarked, even if the deadline moves later.

    - Response: due before the first public reply of the staff or, without it, before
      ``now``. The response clock never pauses (rule 3).
    - Resolution: due before the start of the current pause (En espera, Resuelto) or, if
      the clock runs, before ``now``; a paused ticket does not breach while paused.
    Closed and cancelled tickets are left as they are.
    """
    if ticket.status in FINAL_STATUSES:
        return []
    breached: list[SlaKind] = []
    if not ticket.response_breached and ticket.response_due <= (ticket.first_response_at or now):
        ticket.response_breached = True
        ticket.response_breached_at = ticket.response_due
        breached.append("response")
    if not ticket.resolution_breached and ticket.resolution_due <= (ticket.sla_paused_at or now):
        ticket.resolution_breached = True
        ticket.resolution_breached_at = ticket.resolution_due
        breached.append("resolution")
    return breached


# Fields ``apply_breaches`` may set, for ``save(update_fields=...)``.
BREACH_FIELDS: tuple[str, ...] = (
    "response_breached",
    "response_breached_at",
    "resolution_breached",
    "resolution_breached_at",
)


def _apply_clock(ticket: Ticket, source: TicketStatus, target: TicketStatus) -> dt.datetime:
    now = timezone.now()
    if source in PAUSED_STATUSES:
        _end_pause(ticket, now, resume=target in RUNNING_STATUSES)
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
