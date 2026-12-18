"""TKT-06 from the record: transitions allowed by role and their requirements (spec 2.5)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
from django.core.exceptions import PermissionDenied

from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict, InvalidTransition
from apps.core.models import AuditAction, AuditEvent
from apps.tickets.models import EventField, MessageKind, TicketEvent, TicketMessage, TicketStatus
from apps.tickets.services import change_status
from apps.tickets.tests.conftest import Thread
from apps.tickets.tests.factories import Desk
from apps.tickets.workflow import allowed_manual_transitions

S = TicketStatus


@pytest.mark.parametrize(
    ("status", "agent", "manager"),
    [
        (S.NEW, [], [S.CANCELLED]),
        (S.ASSIGNED, [S.IN_PROGRESS], [S.IN_PROGRESS, S.CANCELLED]),
        (S.IN_PROGRESS, [S.ON_HOLD, S.RESOLVED], [S.ON_HOLD, S.RESOLVED, S.CANCELLED]),
        (S.ON_HOLD, [S.IN_PROGRESS], [S.IN_PROGRESS, S.CANCELLED]),
        (S.RESOLVED, [S.IN_PROGRESS], [S.IN_PROGRESS]),
        (S.CLOSED, [], []),
        (S.CANCELLED, [], []),
    ],
)
def test_tkt06_allowed_transitions_by_role(
    desk: Desk, status: S, agent: list[S], manager: list[S]
) -> None:
    ticket = desk.ticket_in(status)
    from apps.core.permissions import Role
    from apps.tickets.tests.factories import user_with_role

    if status == S.NEW:
        assert allowed_manual_transitions(desk.agent, ticket) == []  # not assigned to them
    else:
        assert allowed_manual_transitions(desk.agent, ticket) == agent
    assert allowed_manual_transitions(desk.peer, ticket) == []  # same group, not assigned
    assert allowed_manual_transitions(desk.coordinator, ticket) == manager
    assert allowed_manual_transitions(desk.admin, ticket) == manager
    for role in (Role.SOLICITANTE, Role.CONSULTA):
        assert allowed_manual_transitions(user_with_role(role), ticket) == []


def test_tkt06_resolve_without_code_or_note_fails(
    desk: Desk, mocked_reply_email: MagicMock
) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    world = desk.world
    with pytest.raises(BusinessRuleViolation) as no_code:
        change_status(ticket, S.RESOLVED, desk.agent, resolution_note="Listo")
    assert no_code.value.code == "closure_code_required"
    with pytest.raises(BusinessRuleViolation) as no_note:
        change_status(ticket, S.RESOLVED, desk.agent, closure_code=world.resolve_code)
    assert no_note.value.code == "resolution_note_required"
    with pytest.raises(BusinessRuleViolation) as cancel_code:
        change_status(
            ticket,
            S.RESOLVED,
            desk.agent,
            closure_code=world.cancel_code,
            resolution_note="Listo",
        )
    assert cancel_code.value.code == "closure_code_wrong_usage"
    ticket.refresh_from_db()
    assert ticket.status == S.IN_PROGRESS
    assert not TicketMessage.objects.filter(ticket=ticket).exists()


def test_tkt06_resolve_posts_the_solution_note_as_public_reply(
    thread: Thread,
    mocked_reply_email: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    world = thread.desk.world
    ticket = thread.ticket
    with django_capture_on_commit_callbacks(execute=True):
        resolved = change_status(
            ticket,
            S.RESOLVED,
            thread.desk.agent,
            category=world.category,
            closure_code=world.resolve_code,
            resolution_note="Se reinició el servicio.",
        )
    assert resolved.status == S.RESOLVED
    assert resolved.version == ticket.version + 1  # one version for the whole action
    assert resolved.first_response_at is not None
    message = TicketMessage.objects.get(ticket=ticket)
    assert (message.kind, message.body) == (MessageKind.PUBLIC, "Se reinició el servicio.")
    mocked_reply_email.delay.assert_called_once_with(message.pk)
    fields = set(TicketEvent.objects.filter(ticket=ticket).values_list("field", flat=True))
    assert fields == {EventField.CATEGORY, EventField.CLOSURE_CODE}
    audit = AuditEvent.objects.get(action=AuditAction.TICKET_STATUS_CHANGED)
    assert audit.detail == {"number": ticket.number, "from": S.IN_PROGRESS, "to": S.RESOLVED}


def test_tkt06_cancel_requires_cancel_code_and_reason(desk: Desk) -> None:
    ticket = desk.ticket_in(S.ASSIGNED)
    world = desk.world
    with pytest.raises(BusinessRuleViolation) as no_reason:
        change_status(ticket, S.CANCELLED, desk.coordinator, closure_code=world.cancel_code)
    assert no_reason.value.code == "cancel_reason_required"
    with pytest.raises(BusinessRuleViolation) as no_code:
        change_status(ticket, S.CANCELLED, desk.coordinator, reason="Duplicado")
    assert no_code.value.code == "closure_code_required"
    cancelled = change_status(
        ticket, S.CANCELLED, desk.coordinator, closure_code=world.cancel_code, reason="Duplicado"
    )
    assert cancelled.status == S.CANCELLED
    assert cancelled.status_changes.last().reason == "Duplicado"  # type: ignore[union-attr]


def test_tkt06_agent_cannot_cancel_nor_move_others_tickets(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(PermissionDenied):
        change_status(
            ticket, S.CANCELLED, desk.agent, closure_code=desk.world.cancel_code, reason="x"
        )
    with pytest.raises(PermissionDenied):
        change_status(ticket, S.ON_HOLD, desk.peer, reason="Esperando")


def test_tkt06_on_hold_requires_reason_and_pauses_sla(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as error:
        change_status(ticket, S.ON_HOLD, desk.agent)
    assert error.value.code == "reason_required"
    waiting = change_status(ticket, S.ON_HOLD, desk.agent, reason="Esperando al usuario")
    assert waiting.sla_paused_at is not None


def test_tkt06_transition_outside_the_table_is_invalid(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(InvalidTransition):
        change_status(ticket, S.CLOSED, desk.coordinator)
    with pytest.raises(InvalidTransition):
        change_status(ticket, "bogus", desk.coordinator)


def test_tkt11_stale_version_rejected_for_status(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    seen = ticket.version
    change_status(ticket, S.ON_HOLD, desk.agent, reason="Esperando", expected_version=seen)
    with pytest.raises(ConcurrencyConflict):
        change_status(ticket, S.RESOLVED, desk.coordinator, expected_version=seen)
