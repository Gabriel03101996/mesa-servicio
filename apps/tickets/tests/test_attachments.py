"""TKT-05: validation of attachments on upload and their storage with the message."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction

from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict
from apps.core.models import AuditAction, AuditEvent
from apps.tickets.attachments import (
    ALLOWED_EXTENSIONS,
    MAX_FILE_SIZE,
    extension_of,
    sanitize_filename,
    validate_uploads,
)
from apps.tickets.models import Attachment, AttachmentScanStatus, TicketMessage
from apps.tickets.services import add_internal_note, add_public_reply
from apps.tickets.tests.conftest import (
    EICAR,
    EXE_BYTES,
    PDF_BYTES,
    PNG_BYTES,
    Thread,
    pdf,
    stored_files,
    upload,
)

# --- Pure validation ----------------------------------------------------------------------------


def test_tkt05_whitelist_is_the_one_of_the_specification() -> None:
    assert set(ALLOWED_EXTENSIONS) == {
        "pdf", "docx", "xlsx", "pptx", "odt", "ods", "png", "jpg",
        "gif", "txt", "csv", "zip", "eml", "msg",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("informe.pdf", "informe.pdf"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\ana\\Escritorio\\acta final.pdf", "acta final.pdf"),
        ("ma\u0301s.pdf", "más.pdf"),  # NFC
        ("ro\x00ta\x1b\n.pdf", "ro ta .pdf"),
        ('<script>"a"|b?.txt', "script a b .txt"),
        ("...", "archivo"),
        ("", "archivo"),
        (None, "archivo"),
    ],
)
def test_tkt05_original_name_is_sanitized(raw: str | None, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_tkt05_long_name_keeps_its_extension() -> None:
    name = sanitize_filename("a" * 400 + ".pdf")
    assert len(name) == 255
    assert name.endswith(".pdf")


def test_tkt05_extension_is_the_last_suffix_in_lower_case() -> None:
    assert extension_of("ACTA.PDF") == "pdf"
    assert extension_of("factura.pdf.exe") == "exe"
    assert extension_of(".pdf") == ""
    assert extension_of("sin_extension") == ""


def test_tkt05_valid_files_get_type_hash_and_stored_name() -> None:
    validated = validate_uploads(
        [pdf("Informe técnico.pdf"), upload("captura.png", PNG_BYTES), upload("log.txt", b"ok\n")]
    )
    assert [v.detected_mime for v in validated] == ["application/pdf", "image/png", "text/plain"]
    assert validated[0].original_name == "Informe técnico.pdf"
    assert validated[0].size == len(PDF_BYTES)
    assert len(validated[0].sha256) == 64
    assert len({v.stored_name for v in validated}) == 3


def test_tkt05_more_than_ten_files_are_rejected() -> None:
    with pytest.raises(BusinessRuleViolation) as exc:
        validate_uploads([pdf(f"{n}.pdf") for n in range(11)])
    assert exc.value.code == "attachment_too_many"
    assert "hasta 10 archivos" in exc.value.user_message
    assert len(validate_uploads([pdf(f"{n}.pdf") for n in range(10)])) == 10


def test_tkt05_file_over_25_mb_is_rejected() -> None:
    big = SimpleUploadedFile("grande.pdf", PDF_BYTES + b"0" * (MAX_FILE_SIZE - len(PDF_BYTES) + 1))
    with pytest.raises(BusinessRuleViolation) as exc:
        validate_uploads([big])
    assert exc.value.code == "attachment_too_large"
    assert "«grande.pdf» supera el tamaño máximo de 25 MB" in exc.value.user_message


def test_tkt05_message_over_25_mb_in_total_is_rejected() -> None:
    half = MAX_FILE_SIZE // 2 + 1
    files = [SimpleUploadedFile(f"{n}.pdf", PDF_BYTES + b"0" * half) for n in range(2)]
    with pytest.raises(BusinessRuleViolation) as exc:
        validate_uploads(files)
    assert exc.value.code == "attachment_total_too_large"


def test_tkt05_empty_file_is_rejected() -> None:
    with pytest.raises(BusinessRuleViolation) as exc:
        validate_uploads([upload("vacio.txt", b"")])
    assert exc.value.code == "attachment_empty"


@pytest.mark.parametrize("name", ["programa.exe", "script.js", "factura.pdf.exe", "foto.jpeg", "x"])
def test_tkt05_extension_not_allowed_is_rejected(name: str) -> None:
    with pytest.raises(BusinessRuleViolation) as exc:
        validate_uploads([upload(name, b"contenido")])
    assert exc.value.code == "attachment_extension"
    assert "extensión no permitida" in exc.value.user_message
    assert "pdf, docx" in exc.value.user_message


def test_tkt05_executable_renamed_to_pdf_is_rejected_by_its_content() -> None:
    """Spec 13.2: a .exe renamed to .pdf is rejected by its real type."""
    with pytest.raises(BusinessRuleViolation) as exc:
        validate_uploads([upload("factura.pdf", EXE_BYTES, content_type="application/pdf")])
    assert exc.value.code == "attachment_type_mismatch"
    assert exc.value.user_message == (
        "El contenido de «factura.pdf» no corresponde a un archivo .pdf."
    )


def test_tkt05_browser_content_type_is_ignored() -> None:
    """A text file declared as PDF by the browser is still a text file."""
    with pytest.raises(BusinessRuleViolation):
        validate_uploads([upload("nota.pdf", b"solo texto\n", content_type="application/pdf")])


# --- Storage with the message (service) -----------------------------------------------------------


def test_tkt05_reply_stores_attachments_pending_and_queues_scan_on_commit(
    thread: Thread,
    mocked_reply_email: MagicMock,
    mocked_scan_task: MagicMock,
    private_attachments: Path,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        message = add_public_reply(
            thread.ticket,
            thread.desk.agent,
            "Adjunto el informe.",
            attachments=[pdf("Informe técnico.pdf"), upload("log.txt", b"linea\n")],
        )
        mocked_scan_task.delay.assert_not_called()  # nothing before the commit
    for callback in callbacks:
        callback()
    attachments = list(message.attachments.order_by("id"))
    assert [a.original_name for a in attachments] == ["Informe técnico.pdf", "log.txt"]
    assert {a.scan_status for a in attachments} == {AttachmentScanStatus.PENDING}
    assert all(a.ticket_id == thread.ticket.pk for a in attachments)
    assert all(a.uploaded_by_id == thread.desk.agent.pk for a in attachments)
    assert all(a.scanned_at is None for a in attachments)
    assert sorted(c.args[0] for c in mocked_scan_task.delay.call_args_list) == [
        a.pk for a in attachments
    ]
    files = stored_files(private_attachments)
    assert sorted(p.name for p in files) == sorted(a.stored_name.hex for a in attachments)
    assert (private_attachments / attachments[0].storage_path).read_bytes() == PDF_BYTES
    event = AuditEvent.objects.get(action=AuditAction.TICKET_PUBLIC_REPLY)
    assert event.detail["attachments"] == [a.pk for a in attachments]


def test_tkt05_internal_note_accepts_attachments(thread: Thread, private_attachments: Path) -> None:
    note = add_internal_note(
        thread.ticket, thread.desk.agent, "Captura del error", attachments=[pdf()]
    )
    assert note.attachments.count() == 1


def test_tkt05_rejection_saves_nothing(
    thread: Thread, mocked_reply_email: MagicMock, private_attachments: Path
) -> None:
    before = thread.ticket.version
    with pytest.raises(BusinessRuleViolation):
        add_public_reply(
            thread.ticket,
            thread.desk.agent,
            "Adjunto",
            attachments=[pdf(), upload("virus.pdf", EXE_BYTES)],
        )
    assert not TicketMessage.objects.exists()
    assert not Attachment.objects.exists()
    assert stored_files(private_attachments) == []
    thread.ticket.refresh_from_db()
    assert thread.ticket.version == before


def test_tkt05_failure_after_storing_removes_the_files(
    thread: Thread, mocked_reply_email: MagicMock, private_attachments: Path
) -> None:
    with (
        patch("apps.tickets.services._touch", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError),
    ):
        add_internal_note(thread.ticket, thread.desk.agent, "Nota", attachments=[pdf(), pdf()])
    assert not Attachment.objects.exists()
    assert stored_files(private_attachments) == []


def test_tkt05_stale_version_stores_nothing(thread: Thread, private_attachments: Path) -> None:
    with pytest.raises(ConcurrencyConflict):
        add_internal_note(
            thread.ticket,
            thread.desk.agent,
            "Nota",
            attachments=[pdf()],
            expected_version=thread.ticket.version + 5,
        )
    assert stored_files(private_attachments) == []


def test_tkt05_eicar_in_an_allowed_type_passes_validation(thread: Thread) -> None:
    """The antivirus, not the validation, blocks it (see test_attachment_scan)."""
    note = add_internal_note(
        thread.ticket, thread.desk.agent, "Prueba", attachments=[upload("eicar.txt", EICAR)]
    )
    assert note.attachments.get().scan_status == AttachmentScanStatus.PENDING


# --- Database constraints -------------------------------------------------------------------------


def test_tkt05_database_rejects_inconsistent_attachments(thread: Thread) -> None:
    note = add_internal_note(thread.ticket, thread.desk.agent, "Nota", attachments=[pdf()])
    attachment = note.attachments.get()
    cases: list[dict[str, Any]] = [
        {"scan_status": AttachmentScanStatus.CLEAN},  # clean without scanned_at
        {"scan_status": "unknown"},
        {"size": 0},
        {"size": MAX_FILE_SIZE + 1},
        {"sha256": "XYZ"},
        {"original_name": ""},
    ]
    for values in cases:
        with pytest.raises(IntegrityError), transaction.atomic():
            Attachment.objects.filter(pk=attachment.pk).update(**values)


def test_tkt05_only_internal_notes_may_lack_an_author(thread: Thread) -> None:
    TicketMessage.objects.create(ticket=thread.ticket, author=None, kind="internal", body="ok")
    with pytest.raises(IntegrityError), transaction.atomic():
        TicketMessage.objects.create(ticket=thread.ticket, author=None, kind="public", body="x")


def test_tkt05_private_storage_never_gives_a_url(thread: Thread) -> None:
    from apps.tickets.services import attachment_storage

    note = add_internal_note(thread.ticket, thread.desk.agent, "Nota", attachments=[pdf()])
    with pytest.raises(NotImplementedError):
        attachment_storage().url(note.attachments.get().storage_path)
