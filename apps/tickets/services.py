"""Ticket write services (TKT-01, TKT-02, TKT-03, TKT-08, USR-03; spec 7.3 rule 2).

``create_ticket`` is the only way a ticket is born: web form, phone and, later, mail intake.
Priority override (TKT-04) and attachments (TKT-05) arrive in later tasks.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from django.db import transaction
from django.http import Http404, HttpRequest
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import Contact, User
from apps.accounts.services import create_contact, get_or_create_own_contact
from apps.catalog.models import Category, Impact, TicketType, Urgency
from apps.catalog.selectors import compute_sla_deadlines, compute_sla_warnings
from apps.contracts.models import Entity
from apps.core.audit import record_event
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction
from apps.core.permissions import Role, ensure_can, has_role, is_active_superuser
from apps.staff.models import SupportGroup
from apps.staff.selectors import get_default_group
from apps.tickets.models import (
    OPEN_STATUSES,
    AssignmentKind,
    Channel,
    SavedFilter,
    Ticket,
    TicketAssignment,
    TicketStatus,
    TicketStatusChange,
)
from apps.tickets.numbering import next_ticket_number
from apps.tickets.rules import (
    ASSIGN_TICKET,
    CREATE_TICKET,
    ESCALATE_TICKET,
    SAVE_FILTERS,
    TAKE_TICKET,
)
from apps.tickets.selectors import is_assignable, is_higher_level, resolve_priority
from apps.tickets.workflow import AssignmentChange, change_assignment, lock_ticket

# Channels of a ticket typed in by a person; Correo is set only by mail intake (MAIL).
MANUAL_CHANNELS: tuple[str, ...] = (Channel.WEB, Channel.PHONE)


@dataclass(frozen=True)
class NewContact:
    """A requester to register in the same transaction as the ticket (TKT-01)."""

    email: str
    name: str
    entity: Entity


def _check_catalog(ticket_type: TicketType, category: Category | None) -> None:
    if not ticket_type.is_active:
        raise BusinessRuleViolation(
            _("El tipo de ticket «%(type)s» está inactivo.") % {"type": ticket_type.name},
            code="ticket_type_inactive",
        )
    if category is not None and not category.is_active:
        raise BusinessRuleViolation(
            _("La categoría «%(category)s» está inactiva.") % {"category": category.name},
            code="category_inactive",
        )


@transaction.atomic
def create_ticket(
    *,
    ticket_type: TicketType,
    subject: str,
    description: str,
    requester: Contact | NewContact,
    impact: str,
    urgency: str,
    channel: Channel | str,
    by: User | None,
    category: Category | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """Create a ticket in state Nuevo and return it (TKT-01, TKT-02).

    - Requester: an existing Contact, or a ``NewContact`` registered here.
    - Entity: the requester's (TKT-01).
    - Priority: ``resolve_priority`` (matrix for Incidente, category default for Solicitud).
    - Group: the category's routing with inheritance from the parent (spec 2.2), else none.
      The state stays Nuevo: Asignado also needs an agent (spec 2.5).
    - Deadlines: default SLA policy (spec 10.3 rule 1); contracts arrive with CON-02.
    - Warnings: 75 % of each target in business time (spec 2.4; TKT-07, TKT-08).
    - Number: yearly policy of T41a; initial ``TicketStatusChange``; audit event.

    Raises ``BusinessRuleViolation`` (inactive type or category, wrong channel, incomplete
    ITIL configuration) or ``ValidationError`` (duplicate contact).
    """
    if by is not None:
        ensure_can(by, CREATE_TICKET)
    if channel not in MANUAL_CHANNELS:
        raise BusinessRuleViolation(
            _("Un ticket creado por una persona entra por el portal web o por teléfono."),
            code="channel_not_manual",
        )
    _check_catalog(ticket_type, category)
    if isinstance(requester, NewContact):
        requester = create_contact(
            email=requester.email, name=requester.name, entity=requester.entity, by=by
        )

    now = timezone.now()
    priority = resolve_priority(ticket_type, impact, urgency, category)
    response_due, resolution_due = compute_sla_deadlines(now, priority)
    response_warn_at, resolution_warn_at = compute_sla_warnings(now, priority)
    ticket = Ticket.objects.create(
        number=next_ticket_number(ticket_type, now),
        ticket_type=ticket_type,
        subject=subject.strip(),
        description=description.strip(),
        requester=requester,
        entity_id=requester.entity_id,
        channel=channel,
        status=TicketStatus.NEW,
        impact=impact,
        urgency=urgency,
        priority=priority,
        category=category,
        group=get_default_group(category) if category is not None else None,
        response_due=response_due,
        resolution_due=resolution_due,
        response_warn_at=response_warn_at,
        resolution_warn_at=resolution_warn_at,
        created_by=by,
        updated_by=by,
    )
    TicketStatusChange.objects.create(
        ticket=ticket, from_status="", to_status=TicketStatus.NEW, changed_by=by, changed_at=now
    )
    record_event(
        AuditAction.TICKET_CREATED,
        actor=by,
        obj=ticket,
        request=request,
        detail={"number": ticket.number, "priority": priority, "channel": str(channel)},
    )
    return ticket


@transaction.atomic
def create_requester_ticket(
    *,
    user: User,
    ticket_type: TicketType,
    subject: str,
    description: str,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-01: a Solicitante opens a ticket for themself from the portal.

    The requester is their own Contact (created on the fly when missing); impact Medio,
    urgency Media and channel Web are fixed.
    """
    ensure_can(user, CREATE_TICKET)
    return create_ticket(
        ticket_type=ticket_type,
        subject=subject,
        description=description,
        requester=get_or_create_own_contact(user),
        impact=Impact.MEDIUM,
        urgency=Urgency.MEDIUM,
        channel=Channel.WEB,
        by=user,
        request=request,
    )


# --- Saved filters (TKT-08) -----------------------------------------------------------------

# URL parameters of the ticket list that a saved filter keeps (``page`` is left out).
FILTER_PARAMS: tuple[str, ...] = (
    "view",
    "q",
    "status",
    "priority",
    "type",
    "group",
    "entity",
    "assignee",
)
FILTER_NAME_MAX_LENGTH = 60


@transaction.atomic
def save_filter(*, user: User, name: str, query: Mapping[str, str]) -> SavedFilter:
    """Save the list's current filters under ``name``; the same name overwrites the user's
    previous one. Only the keys of ``FILTER_PARAMS`` are kept, as text.

    Raises ``BusinessRuleViolation`` for an empty or too long name.
    """
    ensure_can(user, SAVE_FILTERS)
    name = " ".join(name.split())
    if not name:
        raise BusinessRuleViolation(_("Escriba un nombre para el filtro."), code="filter_name")
    if len(name) > FILTER_NAME_MAX_LENGTH:
        raise BusinessRuleViolation(
            _("El nombre del filtro admite hasta %(max)d caracteres.")
            % {"max": FILTER_NAME_MAX_LENGTH},
            code="filter_name",
        )
    kept = {key: str(query[key]) for key in FILTER_PARAMS if query.get(key)}
    saved, _created = SavedFilter.objects.update_or_create(
        user=user,
        name=name,
        defaults={"query": kept, "updated_by": user},
        create_defaults={"query": kept, "created_by": user, "updated_by": user},
    )
    return saved


@transaction.atomic
def delete_filter(*, user: User, pk: int) -> None:
    """Delete one of the user's saved filters (a preference: the row is removed).

    Another user's filter answers like a missing one (``Http404``), so ids cannot be probed.
    """
    ensure_can(user, SAVE_FILTERS)
    deleted, _rows = SavedFilter.objects.filter(user=user, pk=pk).delete()
    if not deleted:
        raise Http404


# --- Take, assign, escalate and release (TKT-03, USR-03) -------------------------------------

_AUDIT_ACTIONS: dict[str, str] = {
    AssignmentKind.TAKE: AuditAction.TICKET_TAKEN,
    AssignmentKind.ASSIGN: AuditAction.TICKET_ASSIGNED,
    AssignmentKind.ESCALATE: AuditAction.TICKET_ESCALATED,
    AssignmentKind.RELEASE: AuditAction.TICKET_RELEASED,
}


def _record_assignment(
    change: AssignmentChange,
    kind: AssignmentKind,
    by: User | None,
    *,
    reason: str = "",
    request: HttpRequest | None = None,
) -> None:
    """The ``TicketAssignment`` row and the audit event of one change."""
    ticket = change.ticket
    TicketAssignment.objects.create(
        ticket=ticket,
        kind=kind,
        from_group_id=change.from_group_id,
        to_group_id=ticket.group_id,
        from_user_id=change.from_user_id,
        to_user_id=ticket.assignee_id,
        reason=reason,
        by=by,
        at=timezone.now(),
    )
    record_event(
        _AUDIT_ACTIONS[kind],
        actor=by,
        obj=ticket,
        request=request,
        detail={
            "number": ticket.number,
            "from_group": change.from_group_id,
            "to_group": ticket.group_id,
            "from_user": change.from_user_id,
            "to_user": ticket.assignee_id,
            "from_status": str(change.from_status),
            "to_status": ticket.status,
            "reason": reason,
        },
    )


def _check_group(group: SupportGroup) -> None:
    if not group.is_active:
        raise BusinessRuleViolation(
            _("El grupo «%(group)s» está inactivo.") % {"group": group.name},
            code="group_inactive",
        )


def _check_assignable(user: User, group: SupportGroup) -> None:
    """TKT-03: only active members of the group without a current absence (PER-02)."""
    if not is_assignable(user, group):
        raise BusinessRuleViolation(
            _(
                "%(user)s no se puede asignar: debe ser un usuario activo del grupo "
                "«%(group)s» y no tener una ausencia vigente hoy."
            )
            % {"user": user.full_name or user.email, "group": group.name},
            code="user_not_assignable",
        )


def _version(ticket: Ticket, expected_version: int | None) -> int:
    return ticket.version if expected_version is None else expected_version


@transaction.atomic
def take_ticket(
    ticket: Ticket,
    by: User,
    *,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-03 "Tomar": the user becomes the agent of an unassigned ticket of their group.

    ``expected_version`` is the version the user saw (TKT-11; the ticket's by default): of
    two simultaneous takes, the second gets ``ConcurrencyConflict``. The user must be
    available today (PER-02). Nuevo becomes Asignado through the workflow.
    """
    # Version first: of two simultaneous takes the second gets ConcurrencyConflict, not a
    # permission error; the permission is then checked against the current row.
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, TAKE_TICKET, locked)
    if locked.group is None or not is_assignable(by, locked.group):
        raise BusinessRuleViolation(
            _(
                "No puede tomar este ticket: debe pertenecer a su grupo y estar disponible "
                "hoy (sin ausencia vigente)."
            ),
            code="cannot_take",
        )
    change = change_assignment(locked, by, locked.version, group=locked.group, assignee=by)
    _record_assignment(change, AssignmentKind.TAKE, by, request=request)
    return change.ticket


@transaction.atomic
def assign_ticket(
    ticket: Ticket,
    group: SupportGroup,
    user: User | None = None,
    *,
    by: User,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-03: Coordinador and Administrador give the ticket to ``group`` and, optionally,
    to ``user`` (an available member of the group). Without user the ticket waits in the
    group's queue in Nuevo; with user, Nuevo becomes Asignado and other states are kept.
    """
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, ASSIGN_TICKET, locked)
    _check_group(group)
    if user is not None:
        _check_assignable(user, group)
    if locked.group_id == group.pk and locked.assignee_id == (user.pk if user else None):
        raise BusinessRuleViolation(
            _("El ticket ya tiene ese grupo y ese agente."), code="assignment_unchanged"
        )
    change = change_assignment(locked, by, locked.version, group=group, assignee=user)
    _record_assignment(change, AssignmentKind.ASSIGN, by, request=request)
    return change.ticket


@transaction.atomic
def escalate_ticket(
    ticket: Ticket,
    to_group: SupportGroup,
    reason: str,
    user: User | None = None,
    *,
    by: User,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-03, spec 2.5 rule 5: functional escalation to another group, with a reason.

    An Agente escalates only to a group of a higher level than the current one; Coordinador
    and Administrador to any other group. With ``user`` (an available member of
    ``to_group``) the state is kept (Nuevo becomes Asignado); without user the ticket goes
    back to Nuevo in the new group's queue. The SLA and its 75 % warnings never restart.
    """
    reason = reason.strip()
    if not reason:
        raise BusinessRuleViolation(
            _("Indique el motivo del escalamiento."), code="escalation_reason_required"
        )
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, ESCALATE_TICKET, locked)
    _check_group(to_group)
    if locked.group_id == to_group.pk:
        raise BusinessRuleViolation(
            _("El ticket ya está en el grupo «%(group)s».") % {"group": to_group.name},
            code="escalation_same_group",
        )
    is_agent = has_role(by, Role.AGENTE) and not is_active_superuser(by)
    if is_agent and not is_higher_level(to_group, locked.group):
        raise BusinessRuleViolation(
            _("Solo puede escalar a un grupo de nivel superior al actual."),
            code="escalation_level",
        )
    if user is not None:
        _check_assignable(user, to_group)
    change = change_assignment(
        locked, by, locked.version, group=to_group, assignee=user, reason=reason
    )
    _record_assignment(change, AssignmentKind.ESCALATE, by, reason=reason, request=request)
    return change.ticket


@transaction.atomic
def release_user_tickets(user: User, *, by: User | None = None) -> int:
    """USR-03: the open tickets of ``user`` go back, without agent, to their group's queue
    in Nuevo; from En espera the SLA pause is closed first (workflow). Returns how many.

    Triggered by the system when ``user`` is deactivated (event ``user_deactivated``), so it
    checks no permission; ``by`` is who deactivated them.
    """
    released = 0
    pks = Ticket.objects.filter(assignee=user, status__in=OPEN_STATUSES).order_by("pk")
    for pk in pks.values_list("pk", flat=True):
        # Locked before reading the version, so a concurrent edit waits instead of failing.
        current = Ticket.objects.select_for_update().get(pk=pk)
        change = change_assignment(
            current,
            by,
            current.version,
            group=current.group,
            assignee=None,
            reason=_("Usuario desactivado"),
        )
        _record_assignment(change, AssignmentKind.RELEASE, by, reason=_("Usuario desactivado"))
        released += 1
    return released


def on_user_deactivated(*, user_id: int, by_id: int | None = None, **_data: object) -> None:
    """Subscriber of ``user_deactivated`` (apps.core.events; USR-03)."""
    user = User.objects.get(pk=user_id)
    by = User.objects.filter(pk=by_id).first() if by_id is not None else None
    release_user_tickets(user, by=by)
