"""MAIL-01 integration test against the GreenMail container of docker-compose (development).

Run with the container up::

    docker compose up -d greenmail
    docker compose run --rm web pytest -m greenmail --no-cov

GreenMail keeps its mail in memory between runs, so each run uses a unique Message-ID and
looks only at that message.
"""

from __future__ import annotations

import os
import smtplib
import time
import uuid
from email.message import EmailMessage

import pytest
from imap_tools import MailBoxUnencrypted
from pytest_django.fixtures import Settings

from apps.catalog.models import TicketType
from apps.mailintake.models import InboundEmail, InboundStatus, Mailbox
from apps.mailintake.services import poll_mailbox_once

pytestmark = [pytest.mark.greenmail, pytest.mark.django_db]

HOST = os.environ.get("GREENMAIL_HOST", "greenmail")
SMTP_PORT = 3025
IMAP_PORT = 3143
USER, PASSWORD, ADDRESS = "soporte", "soporte", "soporte@mesa.local"


def _send(message_id: str) -> None:
    message = EmailMessage()
    message["From"] = "ana@entidad.gov.co"
    message["To"] = ADDRESS
    message["Subject"] = "Prueba de integración"
    message["Message-ID"] = message_id
    message.set_content("Hola, no funciona la impresora.")
    with smtplib.SMTP(HOST, SMTP_PORT, timeout=10) as smtp:
        smtp.send_message(message)


def _flags_in(folder: str, message_id: str) -> tuple[str, ...] | None:
    with MailBoxUnencrypted(HOST, IMAP_PORT, timeout=10).login(USER, PASSWORD, folder) as box:
        for message in box.fetch(mark_seen=False, headers_only=True):
            if message.headers.get("message-id", ("",))[0].strip() == message_id:
                return message.flags
    return None


def test_mail01_reads_greenmail_mailbox(settings: Settings, ticket_type: TicketType) -> None:
    settings.DEBUG = True  # GreenMail speaks IMAP without TLS
    Mailbox.objects.create(
        address=ADDRESS,
        host=HOST,
        port=IMAP_PORT,
        username=USER,
        credentials=PASSWORD,
        use_tls=False,
        default_ticket_type=ticket_type,
    )
    message_id = f"<integracion-{uuid.uuid4().hex}@entidad.gov.co>"
    _send(message_id)
    for _attempt in range(20):  # delivery is asynchronous
        if _flags_in("INBOX", message_id) is not None:
            break
        time.sleep(0.25)

    result = poll_mailbox_once()

    assert result.ok, result.error
    inbound = InboundEmail.objects.get(message_id=message_id)
    assert inbound.status == InboundStatus.PENDING
    assert inbound.from_address == "ana@entidad.gov.co"
    with inbound.eml_file.open("rb") as stored:
        assert b"no funciona la impresora" in stored.read()
    assert _flags_in("INBOX", message_id) is None
    assert _flags_in("Procesados", message_id) == ()  # moved without marking it as read

    again = poll_mailbox_once()
    assert again.ok
    assert InboundEmail.objects.filter(message_id=message_id).count() == 1
