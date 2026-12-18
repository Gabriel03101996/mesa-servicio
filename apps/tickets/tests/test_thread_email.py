"""TKT-04, spec 9.3: the email of a public reply (subject, threading, idempotence)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from django.core import mail
from django.core.mail import EmailMultiAlternatives

from apps.accounts.models import User
from apps.tickets.models import TicketMessage
from apps.tickets.services import add_internal_note, add_public_reply
from apps.tickets.tasks import send_public_reply_email
from apps.tickets.tests.conftest import Thread


def post(add: Any, thread: Thread, author: User, body: str) -> TicketMessage:
    """Post on the current version of the thread's ticket."""
    thread.ticket.refresh_from_db()
    message: TicketMessage = add(thread.ticket, author, body)
    return message


def test_tkt04_public_reply_sends_one_email_even_if_task_runs_twice(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    ticket = thread.ticket
    message = add_public_reply(ticket, thread.desk.agent, "Línea 1\nLínea 2")

    assert send_public_reply_email(message.pk) is True
    assert send_public_reply_email(message.pk) is False

    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == [ticket.requester.email]
    assert email.subject == f"[{ticket.number}] {ticket.subject}"
    assert email.extra_headers["Message-ID"] == message.email_message_id
    assert "In-Reply-To" not in email.extra_headers  # first message of the thread
    assert "Línea 1\nLínea 2" in email.body
    message.refresh_from_db()
    assert message.sent_at is not None


def test_tkt04_reply_threads_to_previous_emailed_message(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    first = post(add_public_reply, thread, thread.desk.agent, "Primera")
    post(add_internal_note, thread, thread.desk.agent, "Interna")
    post(add_public_reply, thread, thread.owner, "Respuesta del solicitante")
    second = post(add_public_reply, thread, thread.desk.agent, "Segunda")
    third = post(add_public_reply, thread, thread.desk.agent, "Tercera")

    send_public_reply_email(third.pk)
    headers = mail.outbox[0].extra_headers
    assert headers["In-Reply-To"] == second.email_message_id
    assert headers["References"] == f"{first.email_message_id} {second.email_message_id}"


def test_tkt04_internal_note_or_own_reply_is_never_sent_by_the_task(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    note = post(add_internal_note, thread, thread.desk.agent, "Interna")
    own = post(add_public_reply, thread, thread.owner, "Del solicitante")
    assert send_public_reply_email(note.pk) is False
    assert send_public_reply_email(own.pk) is False
    assert send_public_reply_email(999_999) is False
    assert mail.outbox == []
    assert not TicketMessage.objects.filter(sent_at__isnull=False).exists()


def test_tkt04_email_escapes_html_in_the_html_part(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    message = add_public_reply(thread.ticket, thread.desk.agent, "<script>alert(1)</script>")
    send_public_reply_email(message.pk)
    email = mail.outbox[0]
    assert isinstance(email, EmailMultiAlternatives)
    html = str(email.alternatives[0][0])
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
