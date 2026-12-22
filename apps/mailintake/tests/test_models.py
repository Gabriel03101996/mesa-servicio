"""MAIL-01, MAIL-06: database constraints of the mailbox and inbound emails (spec 8.1, 8.2)."""

from __future__ import annotations

import pytest
from django.core.files.base import ContentFile
from django.db import IntegrityError, connection, transaction

from apps.catalog.models import TicketType
from apps.mailintake.models import InboundEmail, Mailbox
from apps.mailintake.tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db


def _inbound(mailbox: Mailbox, message_id: str) -> InboundEmail:
    inbound = InboundEmail(
        mailbox=mailbox,
        message_id=message_id,
        received_at="2027-03-03T09:00:00-05:00",
        uid=1,
        uidvalidity=1,
    )
    inbound.eml_file.save("x.eml", ContentFile(b"x"), save=False)
    return inbound


def test_mail06_message_id_unique_in_db(mailbox: Mailbox) -> None:
    _inbound(mailbox, "<uno@entidad.gov.co>").save()
    with pytest.raises(IntegrityError), transaction.atomic():
        _inbound(mailbox, "<uno@entidad.gov.co>").save()


def test_mail01_credentials_encrypted_at_rest(mailbox: Mailbox) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT credentials FROM mailintake_mailbox WHERE id = %s", [mailbox.pk])
        (stored,) = cursor.fetchone()
    assert PASSWORD not in stored and stored.startswith("gAAAA")
    mailbox.refresh_from_db()
    assert mailbox.credentials == PASSWORD


def test_mail01_single_active_mailbox(mailbox: Mailbox, ticket_type: TicketType) -> None:
    second = Mailbox(
        address="otro@mesa.local",
        host="h",
        username="u",
        credentials="c",
        default_ticket_type=ticket_type,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        second.save()
    second.is_active = False
    second.save()


def test_mail01_mailbox_constraints(mailbox: Mailbox, ticket_type: TicketType) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Mailbox.objects.filter(pk=mailbox.pk).update(processed_folder="INBOX")
    with pytest.raises(IntegrityError), transaction.atomic():
        Mailbox.objects.filter(pk=mailbox.pk).update(port=70000)
    with pytest.raises(IntegrityError), transaction.atomic():
        Mailbox.objects.create(
            address="SOPORTE@mesa.local",
            host="h",
            username="u",
            credentials="c",
            default_ticket_type=ticket_type,
            is_active=False,
        )
