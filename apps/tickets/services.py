"""Ticket write services (TKT-01; spec 7.3 rule 2).

T41 only needs the core of the creation: number, priority, entity and initial SLA. The
form, automatic assignment, priority override and attachments arrive in T42.
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Contact, User
from apps.catalog.models import Category, TicketType
from apps.catalog.selectors import calculate_priority, compute_sla_deadlines
from apps.tickets.models import Channel, Ticket, TicketStatus, TicketStatusChange
from apps.tickets.numbering import next_ticket_number


@transaction.atomic
def create_ticket(
    *,
    ticket_type: TicketType,
    subject: str,
    description: str,
    requester: Contact,
    impact: str,
    urgency: str,
    channel: Channel | str,
    by: User | None,
    category: Category | None = None,
) -> Ticket:
    """Create a ticket in state Nuevo with its number and SLA deadlines.

    The entity comes from the requester (TKT-01); the priority from the matrix (TKT-02);
    the deadlines from the default SLA policy until contracts arrive (CON-02; 10.3 rule 1).
    """
    now = timezone.now()
    priority = calculate_priority(impact, urgency)
    response_due, resolution_due = compute_sla_deadlines(now, priority)
    ticket = Ticket.objects.create(
        number=next_ticket_number(ticket_type, now),
        ticket_type=ticket_type,
        subject=subject,
        description=description,
        requester=requester,
        entity_id=requester.entity_id,
        channel=channel,
        status=TicketStatus.NEW,
        impact=impact,
        urgency=urgency,
        priority=priority,
        category=category,
        response_due=response_due,
        resolution_due=resolution_due,
        created_by=by,
        updated_by=by,
    )
    TicketStatusChange.objects.create(
        ticket=ticket, from_status="", to_status=TicketStatus.NEW, changed_by=by, changed_at=now
    )
    return ticket
