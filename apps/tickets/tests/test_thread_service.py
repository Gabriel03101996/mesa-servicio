"""TKT-04: public replies and internal notes (services, permissions, audit, TKT-11)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict
from apps.core.models import AuditAction, AuditEvent
from apps.tickets.models import MessageKind, TicketMessage, TicketStatus
from apps.tickets.services import add_internal_note, add_public_reply
from apps.tickets.tests.conftest import Thread

S = TicketStatus


def test_tkt04_staff_public_reply_is_saved_audited_and_queued(
    thread: Thread,
    mocked_reply_email: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    ticket = thread.ticket
    before = ticket.version
    with django_capture_on_commit_callbacks(execute=True):
        message = add_public_reply(ticket, thread.desk.agent, "  Ya revisamos.  ", 15)
    assert message.kind == MessageKind.PUBLIC
    assert message.body == "Ya revisamos."
    assert message.time_spent_minutes == 15
    assert message.email_message_id.startswith("<") and message.email_message_id.endswith(">")
    assert message.sent_at is None
    mocked_reply_email.delay.assert_called_once_with(message.pk)
    ticket.refresh_from_db()
    assert ticket.version == before + 1
    event = AuditEvent.objects.get(action=AuditAction.TICKET_PUBLIC_REPLY)
    assert event.detail == {"number": ticket.number, "message": message.pk}  # never the body


def test_tkt04_internal_note_sends_no_email(
    thread: Thread,
    mocked_reply_email: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        note = add_internal_note(thread.ticket, thread.desk.agent, "Revisar con N2", 10)
    assert note.kind == MessageKind.INTERNAL
    assert note.email_message_id == ""
    assert callbacks == []
    mocked_reply_email.delay.assert_not_called()
    assert AuditEvent.objects.filter(action=AuditAction.TICKET_INTERNAL_NOTE).count() == 1


def test_tkt04_requester_reply_is_not_emailed_back_to_them(
    thread: Thread,
    mocked_reply_email: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        message = add_public_reply(thread.ticket, thread.owner, "Sigue fallando")
    assert message.email_message_id == ""
    mocked_reply_email.delay.assert_not_called()


def test_tkt04_requester_cannot_add_internal_notes_nor_log_time(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    with pytest.raises(PermissionDenied):
        add_internal_note(thread.ticket, thread.owner, "Nota")
    with pytest.raises(BusinessRuleViolation) as error:
        add_public_reply(thread.ticket, thread.owner, "Hola", 30)
    assert error.value.code == "time_spent_staff"


def test_tkt04_consulta_and_other_requesters_cannot_reply(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    from apps.core.permissions import Role
    from apps.tickets.tests.factories import user_with_role

    other = user_with_role(Role.SOLICITANTE, entity=thread.owner.entity)
    for user in (thread.consulta, other):
        with pytest.raises(PermissionDenied):
            add_public_reply(thread.ticket, user, "Hola")
    with pytest.raises(PermissionDenied):
        add_internal_note(thread.ticket, thread.consulta, "Hola")


def test_tkt04_empty_body_and_non_positive_time_are_rejected(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    with pytest.raises(BusinessRuleViolation) as empty:
        add_public_reply(thread.ticket, thread.desk.agent, "   ")
    assert empty.value.code == "message_body_required"
    with pytest.raises(BusinessRuleViolation) as zero:
        add_internal_note(thread.ticket, thread.desk.agent, "Nota", 0)
    assert zero.value.code == "time_spent_positive"


def test_tkt04_no_messages_on_closed_or_cancelled_tickets(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    cancelled = thread.desk.world.move(thread.ticket, S.CANCELLED)
    with pytest.raises(PermissionDenied):
        add_public_reply(cancelled, thread.desk.coordinator, "Hola")
    with pytest.raises(PermissionDenied):
        add_internal_note(cancelled, thread.desk.coordinator, "Hola")


def test_tkt04_first_public_staff_reply_sets_first_response(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    ticket = thread.ticket
    with time_machine.travel(ticket.created_at, tick=False) as clock:
        add_internal_note(ticket, thread.desk.agent, "Nota")
        ticket.refresh_from_db()
        add_public_reply(ticket, thread.owner, "¿Novedades?")
        ticket.refresh_from_db()
        assert ticket.first_response_at is None  # notes and requester replies do not count

        clock.shift(600)
        add_public_reply(ticket, thread.desk.agent, "Estamos en ello")
        ticket.refresh_from_db()
        first = ticket.first_response_at
        assert first is not None

        clock.shift(600)
        add_public_reply(ticket, thread.desk.agent, "Otra respuesta")
        ticket.refresh_from_db()
        assert ticket.first_response_at == first


def test_tkt11_stale_version_rejected_for_messages(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    seen = thread.ticket.version
    add_internal_note(thread.ticket, thread.desk.agent, "Primera", expected_version=seen)
    for add in (add_public_reply, add_internal_note):
        with pytest.raises(ConcurrencyConflict):
            add(thread.ticket, thread.desk.peer, "Segunda", expected_version=seen)
    assert TicketMessage.objects.filter(ticket=thread.ticket).count() == 1


def test_tkt04_messages_are_insert_only(thread: Thread, mocked_reply_email: MagicMock) -> None:
    note = add_internal_note(thread.ticket, thread.desk.agent, "Nota")
    note.body = "Cambiada"
    with pytest.raises(PermissionDenied):
        note.save()
    with pytest.raises(PermissionDenied):
        note.delete()


def test_tkt04_internal_note_cannot_carry_message_id_in_database(thread: Thread) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        TicketMessage.objects.create(
            ticket=thread.ticket,
            author=thread.desk.agent,
            kind=MessageKind.INTERNAL,
            body="x",
            email_message_id="<a@b>",
        )
