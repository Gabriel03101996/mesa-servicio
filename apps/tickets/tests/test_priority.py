"""TKT-02: forced priority and impact/urgency edits recalculate the SLA (spec 10.3 rule 4).

Calendar "Horario hábil": Monday to Friday 07:00-17:00, no holidays loaded. Tickets are
created Wednesday 2027-03-03 09:00 with impact Bajo and urgency Media (P4: 8 h / 40 h).
P2 is 1 h to respond and 8 business hours to resolve; warnings at 75 % (45 min, 6 h).
"""

from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.exceptions import PermissionDenied

from apps.catalog.models import Impact, Priority, Urgency
from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict
from apps.core.models import AuditAction, AuditEvent
from apps.tickets.models import EventField, EventKind, TicketEvent, TicketStatus
from apps.tickets.services import force_priority, update_classification
from apps.tickets.tests.factories import Desk

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")


def bogota(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2027, 3, day, hour, minute, tzinfo=BOGOTA)


def test_tkt02_force_priority_without_justification_fails(desk: Desk) -> None:
    ticket = desk.new_ticket()
    with pytest.raises(BusinessRuleViolation) as error:
        force_priority(ticket, Priority.P1, "   ", desk.coordinator)
    assert error.value.code == "priority_justification_required"
    ticket.refresh_from_db()
    assert (ticket.priority, ticket.priority_overridden) == (Priority.P4, False)


def test_tkt02_force_priority_by_agent_is_denied(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(PermissionDenied):
        force_priority(ticket, Priority.P1, "Afecta a toda la entidad", desk.agent)


def test_tkt02_force_priority_recalculates_deadlines_from_creation_minus_pauses(
    desk: Desk, mocked_reply_email: MagicMock
) -> None:
    with time_machine.travel(bogota(3, 9), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(bogota(3, 10))
        ticket = desk.world.move(ticket, S.ON_HOLD)
        clock.move_to(bogota(3, 11))
        ticket = desk.world.move(ticket, S.IN_PROGRESS)  # 1 business hour paused

        clock.move_to(bogota(3, 12))
        forced = force_priority(ticket, Priority.P2, "Afecta la nómina de hoy", desk.admin)

    assert forced.priority == Priority.P2
    assert forced.priority_overridden
    assert forced.response_due == bogota(3, 10)  # response never pauses
    assert forced.response_warn_at == bogota(3, 9, 45)
    assert forced.resolution_due == bogota(4, 8)  # 8 h + 1 h paused
    assert forced.resolution_warn_at == bogota(3, 16)  # 6 h + 1 h paused
    event = TicketEvent.objects.get(ticket=ticket)
    assert (event.kind, event.field, event.old_value, event.new_value) == (
        EventKind.PRIORITY_FORCED,
        EventField.PRIORITY,
        Priority.P4,
        Priority.P2,
    )
    assert event.reason == "Afecta la nómina de hoy"
    assert AuditEvent.objects.filter(action=AuditAction.TICKET_PRIORITY_FORCED).count() == 1


def test_tkt02_forced_priority_is_kept_when_resuming_a_pause(desk: Desk) -> None:
    """Forced while paused: on resume the deadlines use the forced priority."""
    with time_machine.travel(bogota(3, 9), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(bogota(3, 10))
        ticket = desk.world.move(ticket, S.ON_HOLD)
        clock.move_to(bogota(3, 10, 30))
        ticket = force_priority(ticket, Priority.P2, "Escaló el impacto", desk.coordinator)
        clock.move_to(bogota(3, 11))
        ticket = desk.world.move(ticket, S.IN_PROGRESS)
    assert ticket.priority == Priority.P2
    assert ticket.resolution_due == bogota(4, 8)


def test_tkt02_matrix_no_longer_changes_a_forced_priority(desk: Desk) -> None:
    with time_machine.travel(bogota(3, 9), tick=False):
        ticket = desk.ticket_in(S.IN_PROGRESS)
        ticket = force_priority(ticket, Priority.P2, "Pedido del coordinador", desk.coordinator)
        due = ticket.resolution_due
        updated = update_classification(ticket, Impact.HIGH, Urgency.HIGH, desk.agent)
    assert (updated.impact, updated.urgency) == (Impact.HIGH, Urgency.HIGH)
    assert updated.priority == Priority.P2
    assert updated.resolution_due == due
    fields = set(TicketEvent.objects.filter(ticket=ticket).values_list("field", "kind"))
    assert fields == {
        (EventField.PRIORITY, EventKind.PRIORITY_FORCED),
        (EventField.IMPACT, EventKind.FIELD_CHANGED),
        (EventField.URGENCY, EventKind.FIELD_CHANGED),
    }


def test_tkt02_edit_impact_recalculates_priority_and_deadlines(desk: Desk) -> None:
    with time_machine.travel(bogota(3, 9), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        assert ticket.priority == Priority.P4
        clock.move_to(bogota(3, 9, 30))
        updated = update_classification(ticket, Impact.HIGH, Urgency.MEDIUM, desk.agent)
    assert updated.priority == Priority.P2
    assert not updated.priority_overridden
    assert updated.response_due == bogota(3, 10)
    assert updated.resolution_due == bogota(3, 17)
    assert updated.resolution_warn_at == bogota(3, 15)
    changes = list(
        TicketEvent.objects.filter(ticket=ticket)
        .order_by("id")
        .values_list("field", "old_value", "new_value")
    )
    assert changes == [
        (EventField.IMPACT, Impact.LOW, Impact.HIGH),
        (EventField.PRIORITY, Priority.P4, Priority.P2),
    ]


def test_tkt02_edit_without_priority_change_keeps_deadlines(desk: Desk) -> None:
    """Bajo x Media and Bajo x Baja are both P4 (spec 2.3): the SLA does not move (2.1)."""
    ticket = desk.ticket_in(S.IN_PROGRESS)
    updated = update_classification(ticket, Impact.LOW, Urgency.LOW, desk.agent)
    assert updated.priority == Priority.P4
    assert updated.resolution_due == ticket.resolution_due
    assert not TicketEvent.objects.filter(ticket=ticket, field=EventField.PRIORITY).exists()


def test_tkt02_classification_rules(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as unchanged:
        update_classification(ticket, ticket.impact, ticket.urgency, desk.agent)
    assert unchanged.value.code == "classification_unchanged"
    from apps.core.permissions import Role
    from apps.tickets.tests.factories import user_with_role

    with pytest.raises(PermissionDenied):
        update_classification(ticket, Impact.HIGH, Urgency.HIGH, user_with_role(Role.CONSULTA))
    with pytest.raises(ConcurrencyConflict):
        update_classification(
            ticket, Impact.HIGH, Urgency.HIGH, desk.agent, expected_version=ticket.version - 1
        )
