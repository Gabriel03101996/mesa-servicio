"""Ticket write services (TKT-01, TKT-02, TKT-08; spec 7.3 rule 2).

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
from apps.core.permissions import ensure_can
from apps.staff.selectors import get_default_group
from apps.tickets.models import Channel, SavedFilter, Ticket, TicketStatus, TicketStatusChange
from apps.tickets.numbering import next_ticket_number
from apps.tickets.rules import CREATE_TICKET, SAVE_FILTERS
from apps.tickets.selectors import resolve_priority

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
