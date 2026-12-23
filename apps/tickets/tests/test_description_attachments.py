"""MAIL-02, TKT-05: files of the ticket's description (without message)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role
from apps.tickets.attachments import IncomingFile, screen_uploads
from apps.tickets.models import Attachment, AttachmentScanStatus
from apps.tickets.services import _store_attachments, add_internal_note, discard_uploads
from apps.tickets.tests.conftest import PDF_BYTES, PNG_BYTES, Thread, pdf, stored_files
from apps.tickets.tests.factories import user_with_role


@pytest.fixture
def files(thread: Thread) -> list[Attachment]:
    """A clean document and a clean embedded image."""
    screened = screen_uploads(
        [IncomingFile("logo.png", PNG_BYTES, is_inline=True), IncomingFile("acta.pdf", PDF_BYTES)]
    )
    ids = _store_attachments(thread.ticket, None, screened.accepted, None, timezone.now())
    Attachment.objects.filter(pk__in=ids).update(
        scan_status=AttachmentScanStatus.CLEAN, scanned_at=timezone.now()
    )
    return list(Attachment.objects.filter(pk__in=ids).order_by("id"))


@pytest.mark.parametrize("who", ["owner", "consulta", "agent"])
def test_mail02_whoever_sees_the_ticket_sees_and_downloads(
    client: Client, thread: Thread, files: list[Attachment], who: str
) -> None:
    user = thread.desk.agent if who == "agent" else getattr(thread, who)
    login_verified(client, user)
    page = client.get(thread.ticket.get_absolute_url()).content.decode()
    assert "data-description-attachments" in page
    assert page.index("acta.pdf") < page.index("logo.png")
    assert page.count("Incrustada") == 1
    url = reverse("tickets:attachment_download", args=[thread.ticket.number, files[0].pk])
    response = client.get(url)
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == PDF_BYTES  # type: ignore[attr-defined]


def test_mail02_stranger_gets_404(client: Client, thread: Thread, files: list[Attachment]) -> None:
    login_verified(client, user_with_role(Role.SOLICITANTE))
    url = reverse("tickets:attachment_download", args=[thread.ticket.number, files[0].pk])
    assert client.get(url).status_code == 404


def test_tkt05_files_of_messages_are_not_of_the_description(client: Client, thread: Thread) -> None:
    add_internal_note(thread.ticket, thread.desk.agent, "Nota", attachments=[pdf()])
    login_verified(client, thread.desk.agent)
    page = client.get(thread.ticket.get_absolute_url()).content.decode()
    assert "informe.pdf" in page and "data-description-attachments" not in page


def test_tkt05_file_of_a_message_requires_uploader_in_database(thread: Thread) -> None:
    note = add_internal_note(thread.ticket, thread.desk.agent, "Nota", attachments=[pdf()])
    with pytest.raises(IntegrityError), transaction.atomic():
        note.attachments.update(uploaded_by=None)


def test_tkt05_broker_down_after_commit_keeps_the_files(
    thread: Thread,
    mocked_scan_task: MagicMock,
    private_attachments: Path,
    django_capture_on_commit_callbacks: Callable[..., object],
) -> None:
    """The message is saved: its content stays and ``rescan_attachments`` scans it later."""
    mocked_scan_task.delay.side_effect = OSError("broker")
    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[attr-defined]
        add_internal_note(thread.ticket, thread.desk.agent, "Nota", attachments=[pdf()])
    mocked_scan_task.delay.assert_called_once()
    assert len(stored_files(private_attachments)) == 1


def test_tkt05_discard_keeps_files_with_row(thread: Thread, private_attachments: Path) -> None:
    (saved,) = screen_uploads([IncomingFile("a.pdf", PDF_BYTES)]).accepted
    _store_attachments(thread.ticket, None, [saved], None, timezone.now())
    discard_uploads([saved])
    assert len(stored_files(private_attachments)) == 1
    Attachment.objects.filter(pk__isnull=False)._raw_delete("default")
    discard_uploads([saved])
    assert stored_files(private_attachments) == []
