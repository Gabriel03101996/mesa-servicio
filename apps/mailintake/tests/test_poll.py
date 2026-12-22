"""MAIL-01, MAIL-06, MAIL-09: reading the mailbox with the IMAP double (spec 9.1, 9.2)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from unittest.mock import patch

import pytest

from apps.mailintake.models import InboundEmail, InboundStatus, Mailbox
from apps.mailintake.services import (
    POLL_BATCH_SIZE,
    POLL_MAX_PER_RUN,
    missing_message_id,
    poll_mailbox_once,
)
from apps.mailintake.tests.fakes import INTERNAL_DATE, FakeImapServer, make_raw

pytestmark = pytest.mark.django_db


def test_mail01_saves_eml_and_row_before_moving(mailbox: Mailbox, server: FakeImapServer) -> None:
    raw = make_raw("<orden@entidad.gov.co>")
    uid = server.deliver(raw)
    seen_at_move: list[tuple[int, bytes]] = []

    def check_database(uids: Sequence[int]) -> None:
        inbound = InboundEmail.objects.get(message_id="<orden@entidad.gov.co>")
        with inbound.eml_file.open("rb") as stored:
            seen_at_move.append((inbound.uid, stored.read()))

    server.on_move = check_database
    result = poll_mailbox_once()

    assert result.ok and result.created == 1 and result.moved == 1
    assert seen_at_move == [(uid, raw)]  # the row and the exact .eml existed before moving
    assert server.uids_in("INBOX") == [] and server.uids_in("Procesados") == [uid]


def test_mail01_crash_between_save_and_move_does_not_duplicate(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    uid = server.deliver(make_raw("<caida@entidad.gov.co>"))
    server.fail("move", ConnectionResetError("conexión perdida"))

    first = poll_mailbox_once()
    assert first.error and first.created == 1 and first.moved == 0
    assert server.uids_in("INBOX") == [uid]  # still in the inbox: nothing is lost

    second = poll_mailbox_once()
    assert second.ok and second.created == 0 and second.duplicates == 1 and second.moved == 1
    assert InboundEmail.objects.filter(message_id="<caida@entidad.gov.co>").count() == 1
    assert server.uids_in("Procesados") == [uid]


def test_mail06_repeated_message_id_is_only_moved(mailbox: Mailbox, server: FakeImapServer) -> None:
    first = server.deliver(make_raw("<repetido@entidad.gov.co>", subject="Primero"))
    second = server.deliver(make_raw("<repetido@entidad.gov.co>", subject="Segundo"))

    result = poll_mailbox_once()

    assert result.created == 1 and result.duplicates == 1 and result.moved == 2
    inbound = InboundEmail.objects.get()
    assert inbound.subject == "Primero"
    assert server.uids_in("Procesados") == [first, second]


def test_mail06_message_already_registered_is_only_moved(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    server.deliver(make_raw("<ya@entidad.gov.co>"))
    poll_mailbox_once()
    uid = server.deliver(make_raw("<ya@entidad.gov.co>"))  # delivered again (e.g. a resend)

    result = poll_mailbox_once()

    assert result.duplicates == 1 and result.created == 0
    assert InboundEmail.objects.count() == 1
    assert uid in server.uids_in("Procesados")


def test_mail01_seen_message_in_inbox_is_processed(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    """Spec 9.1: every message of the folder, read or not; reading never changes its flags."""
    uid = server.deliver(make_raw("<leido@entidad.gov.co>"), flags=["\\Seen"])
    unread = server.deliver(make_raw("<noleido@entidad.gov.co>"))

    result = poll_mailbox_once()

    assert result.created == 2
    assert set(InboundEmail.objects.values_list("message_id", flat=True)) == {
        "<leido@entidad.gov.co>",
        "<noleido@entidad.gov.co>",
    }
    assert server.folders["Procesados"][uid].flags == {"\\Seen"}
    assert server.folders["Procesados"][unread].flags == set()


def test_mail01_reads_in_batches_up_to_the_run_limit(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    for n in range(POLL_MAX_PER_RUN + 10):
        server.deliver(make_raw(f"<lote{n}@entidad.gov.co>"))

    result = poll_mailbox_once()

    assert result.created == POLL_MAX_PER_RUN
    assert all(len(batch) <= POLL_BATCH_SIZE for batch in server.fetch_calls)
    assert len(server.fetch_calls) == POLL_MAX_PER_RUN // POLL_BATCH_SIZE
    assert len(server.uids_in("INBOX")) == 10  # the next run reads them

    assert poll_mailbox_once().created == 10


def test_mail01_registers_headers_as_pending(mailbox: Mailbox, server: FakeImapServer) -> None:
    raw = make_raw(
        "<respuesta@entidad.gov.co>",
        subject="Re: [SD-2027-000001] Impresora",
        sender="Ana Pérez <Ana@Entidad.gov.co>",
        headers={
            "In-Reply-To": "<sd-1@mesa.local>",
            "References": "<sd-0@mesa.local> <sd-1@mesa.local>",
        },
    )
    uid = server.deliver(raw)

    poll_mailbox_once()

    inbound = InboundEmail.objects.get()
    assert inbound.mailbox == mailbox
    assert inbound.status == InboundStatus.PENDING
    assert inbound.from_address == "ana@entidad.gov.co"
    assert inbound.subject == "Re: [SD-2027-000001] Impresora"
    assert inbound.in_reply_to == "<sd-1@mesa.local>"
    assert inbound.references == "<sd-0@mesa.local> <sd-1@mesa.local>"
    assert inbound.received_at == INTERNAL_DATE
    assert (inbound.uid, inbound.uidvalidity) == (uid, server.uidvalidity)
    stored_name = str(inbound.eml_file.name)
    assert stored_name.startswith("eml/") and stored_name.endswith(".eml")
    assert inbound.ticket is None


def test_mail01_missing_message_id_gets_deterministic_id(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    raw = make_raw(None)
    server.deliver(raw)
    server.fail("move", ConnectionResetError())
    poll_mailbox_once()
    poll_mailbox_once()  # read again after the failed move

    inbound = InboundEmail.objects.get()
    assert inbound.message_id == missing_message_id(raw)
    assert server.uids_in("INBOX") == []


def test_mail01_creates_processed_folder_when_missing(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    poll_mailbox_once()
    assert "create:Procesados" in server.events
    poll_mailbox_once()
    assert server.events.count("create:Procesados") == 1


def test_mail01_storage_failure_keeps_message_in_inbox(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    saved = server.deliver(make_raw("<bien@entidad.gov.co>"))
    failed = server.deliver(make_raw("<mal@entidad.gov.co>"))
    storage = InboundEmail._meta.get_field("eml_file").storage
    real_save = storage.save
    calls = {"n": 0}

    def flaky_save(*args: Any, **kwargs: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disco lleno")
        return str(real_save(*args, **kwargs))

    with patch.object(storage, "save", side_effect=flaky_save):
        result = poll_mailbox_once()

    assert result.error == "No se pudo guardar el correo en el almacenamiento."
    assert server.uids_in("Procesados") == [saved]
    assert server.uids_in("INBOX") == [failed]
    assert list(InboundEmail.objects.values_list("message_id", flat=True)) == [
        "<bien@entidad.gov.co>"
    ]


def test_mail01_without_active_mailbox_does_nothing(
    mailbox: Mailbox, server: FakeImapServer
) -> None:
    Mailbox.objects.update(is_active=False)
    server.deliver(make_raw())

    result = poll_mailbox_once()

    assert result.skipped == "no_active_mailbox"
    assert server.configs == [] and InboundEmail.objects.count() == 0


def test_mail01_uses_the_stored_configuration(mailbox: Mailbox, server: FakeImapServer) -> None:
    poll_mailbox_once()
    (config,) = server.configs
    assert (config.host, config.port, config.username) == ("imap.mesa.local", 993, "soporte")
    assert config.use_tls and config.folder == "INBOX" and config.processed_folder == "Procesados"
    assert config.password == mailbox.credentials
    assert mailbox.credentials not in repr(config)
