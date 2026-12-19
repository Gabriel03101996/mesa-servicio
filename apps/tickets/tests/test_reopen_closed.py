"""SLA-01, spec 2.5 rules 2 and 3: the requester's answer reopens a Resuelto ticket; a
Cerrado ticket accepts no answer. Every check runs inside ``time_machine``."""

from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.contrib.messages import get_messages
from django.test import Client

from apps.accounts.tests.mfa import login_verified
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent, Notification, NotificationEvent
from apps.tickets.models import Ticket, TicketMessage, TicketStatus
from apps.tickets.services import add_public_reply
from apps.tickets.tests.conftest import Thread

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
HOUR = 3600


def bogota(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2027, 3, day, hour, minute, tzinfo=BOGOTA)


def resolve(thread: Thread) -> Ticket:
    return thread.desk.world.move(Ticket.objects.get(pk=thread.ticket.pk), S.RESOLVED)


def test_sla01_requester_reply_reopens_a_resolved_ticket(
    sla_thread: Thread, mocked_reply_email: MagicMock
) -> None:
    """Resolved Thursday 10:00, answered 15:00: En progreso, 5 business hours of pause
    added to the resolution clock (spec 10.3 rule 5) and the agent is told."""
    with time_machine.travel(bogota(4, 10, 0), tick=False) as clock:
        ticket = resolve(sla_thread)
        paused_before = ticket.paused_seconds
        due_before = ticket.resolution_due

        clock.move_to(bogota(4, 15, 0))
        add_public_reply(ticket, sla_thread.owner, "El error volvió a aparecer.")

        reopened = Ticket.objects.get(pk=ticket.pk)
        assert reopened.status == S.IN_PROGRESS
        assert reopened.resolved_at is None
        assert reopened.paused_seconds == paused_before + 5 * HOUR
        assert reopened.resolution_due > due_before

        change = reopened.status_changes.order_by("changed_at", "id").last()
        assert change is not None
        assert (change.from_status, change.to_status, change.changed_by) == (
            S.RESOLVED,
            S.IN_PROGRESS,
            sla_thread.owner,
        )
        assert AuditEvent.objects.filter(
            action=AuditAction.TICKET_STATUS_CHANGED, actor=sla_thread.owner
        ).exists()
        notice = Notification.objects.get(event=NotificationEvent.TICKET_REQUESTER_REPLY)
        assert notice.recipient == sla_thread.desk.agent


def test_sla01_agent_reply_does_not_reopen(
    sla_thread: Thread, mocked_reply_email: MagicMock
) -> None:
    with time_machine.travel(bogota(4, 10, 0), tick=False) as clock:
        ticket = resolve(sla_thread)
        clock.move_to(bogota(4, 11, 0))
        add_public_reply(ticket, sla_thread.desk.agent, "Quedamos atentos.")
        assert Ticket.objects.get(pk=ticket.pk).status == S.RESOLVED


def test_sla01_closed_ticket_rejects_the_reply(
    sla_thread: Thread, mocked_reply_email: MagicMock
) -> None:
    with time_machine.travel(bogota(4, 10, 0), tick=False) as clock:
        ticket = sla_thread.desk.world.move(resolve(sla_thread), S.CLOSED)
        clock.move_to(bogota(5, 10, 0))
        messages_before = TicketMessage.objects.count()
        with pytest.raises(BusinessRuleViolation) as error:
            add_public_reply(ticket, sla_thread.owner, "¿Me ayudan otra vez?")
        assert error.value.code == "ticket_closed"
        assert str(error.value.user_message) == "Este ticket está cerrado. Crea uno nuevo."
        assert TicketMessage.objects.count() == messages_before
        assert Ticket.objects.get(pk=ticket.pk).status == S.CLOSED


def test_sla01_closed_ticket_record_shows_notice_with_create_link(
    sla_thread: Thread, client: Client
) -> None:
    with time_machine.travel(bogota(4, 10, 0), tick=False):
        ticket = sla_thread.desk.world.move(resolve(sla_thread), S.CLOSED)
        login_verified(client, sla_thread.owner)
        page = client.get(f"/tickets/{ticket.number}/").content.decode()
        assert "data-closed-notice" in page
        assert "Este ticket está cerrado." in page
        assert 'href="/tickets/nuevo/"' in page
        assert "Crea uno nuevo." in page
        assert 'data-form="message"' not in page


def test_sla01_closed_ticket_post_shows_the_message(
    sla_thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    with time_machine.travel(bogota(4, 10, 0), tick=False):
        ticket = sla_thread.desk.world.move(resolve(sla_thread), S.CLOSED)
        login_verified(client, sla_thread.owner)
        response = client.post(
            f"/tickets/{ticket.number}/mensajes/",
            {"kind": "public", "body": "Hola", "version": ticket.version},
        )
        assert response.status_code == 302
        texts = [str(message) for message in get_messages(response.wsgi_request)]
        assert "Este ticket está cerrado. Crea uno nuevo." in texts
