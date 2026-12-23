"""MAIL-02, MAIL-08: files of the emails that create tickets (spec 9.2 step 7, 12.2, 13.2)."""

from __future__ import annotations

import base64
import datetime as dt
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import magic
import pytest

from apps.catalog.models import TicketType
from apps.contracts.services import ensure_placeholder_entity
from apps.core.models import AuditAction, AuditEvent
from apps.mailintake.imap import FetchedMessage
from apps.mailintake.models import InboundEmail, InboundStatus, Mailbox
from apps.mailintake.parsing import parse_email
from apps.mailintake.processing import process_inbound
from apps.mailintake.services import register_inbound_email
from apps.mailintake.tests.test_parsing import load
from apps.tickets.attachments import MAX_FILE_SIZE, IncomingFile, RejectedUpload, screen_uploads
from apps.tickets.models import (
    Attachment,
    AttachmentScanStatus,
    MessageKind,
    Ticket,
    TicketMessage,
)
from apps.tickets.services import MESSAGE_MAX_LENGTH, add_rejected_files_note, scan_attachment_now
from apps.tickets.tests.conftest import EICAR, PDF_BYTES, PNG_BYTES, FakeScanner, stored_files
from apps.tickets.tests.factories import load_itil_defaults

START = dt.datetime(2027, 3, 3, 14, 0, tzinfo=dt.UTC)
Receive = Callable[[bytes], Ticket]


@pytest.fixture
def mailbox(db: None) -> Mailbox:
    load_itil_defaults()
    ensure_placeholder_entity()
    return Mailbox.objects.create(
        address="soporte@mesa.local",
        host="imap.mesa.local",
        username="soporte",
        credentials="clave",
        default_ticket_type=TicketType.objects.get(prefix="INC"),
    )


@pytest.fixture(autouse=True)
def scan_task() -> Iterator[MagicMock]:
    with patch("apps.tickets.services.scan_attachment") as task:
        yield task


@pytest.fixture(autouse=True)
def process_task() -> Iterator[MagicMock]:
    with (
        patch("apps.mailintake.processing.process_inbound_email") as task,
        patch("apps.mailintake.services.process_inbound_email", task),
    ):
        yield task


@pytest.fixture
def scanner() -> Iterator[FakeScanner]:
    fake = FakeScanner()
    with patch("apps.tickets.services.get_scanner", return_value=fake):
        yield fake


def store(mailbox: Mailbox, raw: bytes) -> InboundEmail:
    assert register_inbound_email(mailbox.pk, 7, FetchedMessage(1, raw, START))
    return InboundEmail.objects.latest("pk")


@pytest.fixture
def receive(mailbox: Mailbox, django_capture_on_commit_callbacks: Callable[..., object]) -> Receive:
    """Process the email twice: one ticket, and nothing repeated the second time."""

    def counts() -> tuple[int, int, int]:
        return Ticket.objects.count(), Attachment.objects.count(), TicketMessage.objects.count()

    def _receive(raw: bytes) -> Ticket:
        inbound = store(mailbox, raw)
        with django_capture_on_commit_callbacks(execute=True):  # type: ignore[attr-defined]
            ticket = process_inbound(inbound.pk)
        assert ticket is not None
        before = counts()
        assert before[0] == 1
        assert process_inbound(inbound.pk) is None
        assert counts() == before
        return ticket

    return _receive


def names(ticket: Ticket) -> list[str]:
    return list(ticket.attachments.order_by("id").values_list("original_name", flat=True))


def rejection_note(ticket: Ticket) -> TicketMessage:
    note = ticket.messages.get()  # only one
    assert note.is_system and note.kind == MessageKind.INTERNAL
    return note


def attachment_files(root: Path) -> list[Path]:
    """What the storage holds besides the .eml."""
    return [path for path in stored_files(root) if path.suffix != ".eml"]


def test_mail02_valid_pdf_is_attached_to_the_description(
    receive: Receive, scan_task: MagicMock, private_storage: Path
) -> None:
    ticket = receive(load("att_pdf"))
    attachment = ticket.attachments.get()
    assert attachment.original_name == "acta.pdf"
    assert attachment.message is None and attachment.uploaded_by is None
    assert attachment.scan_status == AttachmentScanStatus.PENDING and not attachment.is_inline
    assert attachment.detected_mime == "application/pdf" and len(attachment.sha256) == 64
    assert (private_storage / attachment.storage_path).read_bytes() == PDF_BYTES
    scan_task.delay.assert_called_once_with(attachment.pk)
    assert ticket.description == "Adjunto los archivos."
    assert not ticket.messages.exists()  # the body is not repeated as a message
    event = AuditEvent.objects.get(action=AuditAction.TICKET_CREATED)
    assert event.detail["attachments"] == [attachment.pk]


def test_mail08_renamed_executable_is_rejected_with_a_note(
    receive: Receive, private_storage: Path, scan_task: MagicMock
) -> None:
    ticket = receive(load("att_renamed_exe"))
    assert names(ticket) == [] and attachment_files(private_storage) == []
    assert "«factura.pdf» no corresponde a un archivo .pdf" in rejection_note(ticket).body
    assert ticket.version == Ticket.objects.get(pk=ticket.pk).version
    scan_task.delay.assert_not_called()


def test_mail08_one_note_lists_every_rejected_file(receive: Receive) -> None:
    ticket = receive(load("att_several_rejected"))
    assert names(ticket) == ["bueno.pdf"]
    lines = rejection_note(ticket).body.splitlines()
    assert len(lines) == 4
    assert "«programa.exe» tiene una extensión no permitida" in lines[1]  # no path
    assert "«falso.pdf»" in lines[2]
    assert "«vacio.txt» está vacío" in lines[3]


def test_mail02_eicar_is_blocked_by_the_scan(
    receive: Receive, scanner: FakeScanner, private_storage: Path
) -> None:
    ticket = receive(load("att_eicar").replace(b"@EICAR@", base64.b64encode(EICAR)))
    attachment = ticket.attachments.get()
    assert scan_attachment_now(attachment.pk) == AttachmentScanStatus.INFECTED
    assert attachment_files(private_storage) == []
    note = ticket.messages.get()
    assert note.is_system and "«prueba.txt» fue bloqueado por el antivirus" in note.body
    event = AuditEvent.objects.get(action=AuditAction.ATTACHMENT_INFECTED)
    assert event.detail["message"] is None and event.detail["number"] == ticket.number


def test_mail02_clamav_down_quarantines(receive: Receive, scanner: FakeScanner) -> None:
    scanner.available = False
    attachment = receive(load("att_pdf")).attachments.get()
    assert scan_attachment_now(attachment.pk) == AttachmentScanStatus.QUARANTINED


def test_mail02_embedded_image_is_marked(receive: Receive) -> None:
    """The HTML body, which has its own Content-ID, is not a file."""
    ticket = receive(load("att_inline"))
    attachment = ticket.attachments.get()
    assert attachment.original_name == "logo.png" and attachment.is_inline
    assert ticket.description == "Firma"


def test_mail02_attachment_with_content_id_is_not_embedded() -> None:
    raw = load("att_gmail_content_id")
    (file,) = parse_email(raw).files
    assert file == IncomingFile("captura.png", PNG_BYTES, is_inline=False)
    # Marked as attachment, but shown by the HTML.
    raw = load("att_inline").replace(b"Disposition: inline", b"Disposition: attachment")
    assert parse_email(raw).files[0].is_inline


def test_mail02_encoded_names(receive: Receive) -> None:
    """RFC 2231 in two sections and RFC 2047."""
    ticket = receive(load("att_encoded_names"))
    assert names(ticket) == ["Petición señor Muñoz.pdf", "Resolución año 2027.pdf"]


def test_mail02_file_without_name_gets_one_of_its_real_type(receive: Receive) -> None:
    ticket = receive(load("att_no_name"))
    assert names(ticket) == ["anexo-1.pdf"]
    assert "«anexo-2» tiene una extensión no permitida" in rejection_note(ticket).body


@pytest.mark.parametrize(
    "value",
    [b'filename=".."', b"filename*=x-inventado''%FF%FE", b'filename="\xf3\x00.pdf"', b"filename*="],
)
def test_mail02_unreadable_name_never_fails(value: bytes) -> None:
    raw = load("att_pdf").replace(b'filename="acta.pdf"', value)
    screened = screen_uploads(parse_email(raw).files)
    assert len(screened.accepted) + len(screened.rejected) == 1


def test_mail02_eleven_files_leave_out_the_embedded_logo(receive: Receive) -> None:
    """The logo comes first in the email, but documents have priority."""
    ticket = receive(load("att_eleven"))
    assert names(ticket) == [f"doc{n:02}.txt" for n in range(1, 11)]
    assert "«logo.png» supera el límite de 10 archivos" in rejection_note(ticket).body


def test_mail08_rejected_files_do_not_use_the_quota() -> None:
    bad = [IncomingFile(f"{n}.exe", b"x") for n in range(10)]
    good = [IncomingFile(f"{n}.pdf", PDF_BYTES) for n in range(10)]
    screened = screen_uploads([*bad, *good])
    assert (len(screened.accepted), len(screened.rejected)) == (10, 10)


def test_mail08_size_limits_per_file_and_per_message() -> None:
    big = PDF_BYTES + b"0" * (MAX_FILE_SIZE // 2)
    screened = screen_uploads(
        [
            IncomingFile("enorme.pdf", PDF_BYTES + b"0" * MAX_FILE_SIZE),
            IncomingFile("a.pdf", big),
            IncomingFile("b.pdf", big),
            IncomingFile("c.pdf", PDF_BYTES),
        ]
    )
    assert [upload.original_name for upload in screened.accepted] == ["a.pdf", "c.pdf"]
    assert [item.code for item in screened.rejected] == [
        "attachment_too_large",
        "attachment_total_too_large",
    ]


def test_mail08_libmagic_failure_rejects_only_the_file() -> None:
    with patch("apps.tickets.attachments.magic.from_buffer", side_effect=magic.MagicException("x")):
        screened = screen_uploads([IncomingFile("a.pdf", PDF_BYTES), IncomingFile("", PDF_BYTES)])
    assert screened.accepted == []
    assert [item.name for item in screened.rejected] == ["a.pdf", "anexo-2"]


def test_mail02_attached_email_is_one_file(receive: Receive) -> None:
    ticket = receive(load("att_forwarded"))
    assert names(ticket) == ["Falla original.eml"]  # not "interno.pdf"


def test_mail08_long_note_is_cut(receive: Receive) -> None:
    ticket = receive(load("att_pdf"))
    rejected = [RejectedUpload("x", "motivo " * 30, "x") for _ in range(200)]
    body = add_rejected_files_note(ticket, rejected).body
    assert len(body) <= MESSAGE_MAX_LENGTH
    shown = body.count("- motivo")
    assert body.endswith(f"… y {200 - shown} más.")


def test_mail02_failure_leaves_no_files_and_the_retry_works(
    mailbox: Mailbox, private_storage: Path
) -> None:
    inbound = store(mailbox, load("att_several_rejected"))
    with patch(
        "apps.mailintake.processing.add_rejected_files_note", side_effect=RuntimeError
    ) as note:
        assert process_inbound(inbound.pk) is None
    note.assert_called_once()  # the file was already written
    assert attachment_files(private_storage) == []
    assert Ticket.objects.count() == Attachment.objects.count() == 0
    InboundEmail.objects.filter(pk=inbound.pk).update(next_attempt_at=None)
    ticket = process_inbound(inbound.pk)
    assert ticket is not None and names(ticket) == ["bueno.pdf"]
    inbound.refresh_from_db()
    assert inbound.status == InboundStatus.PROCESSED
