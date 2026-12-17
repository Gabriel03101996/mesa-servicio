"""TKT-06: database constraints of the ticket (spec 8.1: rules also in the database)."""

from __future__ import annotations

from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.tickets.models import Ticket, TicketSequence, TicketStatus, TicketStatusChange
from apps.tickets.tests.factories import TicketWorld

S = TicketStatus


def rejected(ticket: Ticket, constraint: str, **changes: Any) -> None:
    with pytest.raises(IntegrityError, match=constraint), transaction.atomic():
        Ticket.objects.filter(pk=ticket.pk).update(**changes)


@pytest.mark.parametrize(
    ("status", "changes", "constraint"),
    [
        (S.NEW, {"status": "archived"}, "tickets_ticket_status_valid"),
        (S.NEW, {"channel": "fax"}, "tickets_ticket_channel_valid"),
        (S.NEW, {"priority": "P9"}, "tickets_ticket_itil_values_valid"),
        (S.NEW, {"status": S.ASSIGNED}, "tickets_ticket_assigned_requires_group_assignee"),
        (S.ASSIGNED, {"assignee": None}, "tickets_ticket_assigned_requires_group_assignee"),
        (S.RESOLVED, {"closure_code": None}, "tickets_ticket_resolved_requirements"),
        (S.RESOLVED, {"resolution_note": ""}, "tickets_ticket_resolved_requirements"),
        (S.RESOLVED, {"category": None}, "tickets_ticket_resolved_requirements"),
        (S.RESOLVED, {"resolved_at": None}, "tickets_ticket_resolved_requirements"),
        (S.CLOSED, {"resolution_note": ""}, "tickets_ticket_resolved_requirements"),
        (S.CANCELLED, {"closure_code": None}, "tickets_ticket_cancelled_requires_closure_code"),
        (S.CLOSED, {"closed_at": None}, "tickets_ticket_final_iff_closed_at"),
        (S.CANCELLED, {"closed_at": None}, "tickets_ticket_final_iff_closed_at"),
        (S.IN_PROGRESS, {"closed_at": timezone.now()}, "tickets_ticket_final_iff_closed_at"),
        (S.ON_HOLD, {"sla_paused_at": None}, "tickets_ticket_paused_iff_waiting"),
        (S.RESOLVED, {"sla_paused_at": None}, "tickets_ticket_paused_iff_waiting"),
        (S.IN_PROGRESS, {"sla_paused_at": timezone.now()}, "tickets_ticket_paused_iff_waiting"),
        (S.NEW, {"version": 0}, "tickets_ticket_version_positive"),
        (S.NEW, {"paused_seconds": -1}, "paused_seconds"),
    ],
)
def test_tkt06_database_rejects_inconsistent_state(
    world: TicketWorld, status: S, changes: dict[str, Any], constraint: str
) -> None:
    rejected(world.ticket_in(status), constraint, **changes)


def test_tkt06_ticket_number_is_unique(world: TicketWorld) -> None:
    first, second = world.new_ticket(), world.new_ticket()
    rejected(second, "tickets_ticket_number_uniq", number=first.number)


def test_tkt06_status_change_is_insert_only(world: TicketWorld) -> None:
    change = world.new_ticket().status_changes.get()
    change.reason = "editado"
    with pytest.raises(PermissionDenied):
        change.save()
    with pytest.raises(PermissionDenied):
        change.delete()
    with (
        pytest.raises(IntegrityError, match="tickets_statuschange_values_valid"),
        transaction.atomic(),
    ):
        TicketStatusChange.objects.filter(pk=change.pk).update(to_status="archived")


def test_tkt01_sequence_is_unique_per_scope_and_year(db: None) -> None:
    TicketSequence.objects.create(scope="INC", year=2027)
    TicketSequence.objects.create(scope="INC", year=2028)
    with (
        pytest.raises(IntegrityError, match="tickets_sequence_scope_year_uniq"),
        transaction.atomic(),
    ):
        TicketSequence.objects.create(scope="INC", year=2027)
