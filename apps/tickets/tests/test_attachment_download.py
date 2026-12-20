"""TKT-05: download of attachments (permissions, antivirus status, headers, audit), the file
picker of the reply box and the attachments of the timeline."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.tests.mfa import login_verified
from apps.core.models import AuditAction, AuditEvent
from apps.tickets.models import Attachment, AttachmentScanStatus, TicketMessage
from apps.tickets.services import add_internal_note, add_public_reply, scan_attachment_now
from apps.tickets.tests.conftest import (
    EICAR,
    EXE_BYTES,
    PDF_BYTES,
    FakeScanner,
    Thread,
    make_thread,
    pdf,
    upload,
)

St = AttachmentScanStatus


def _url(attachment: Attachment) -> str:
    return f"/tickets/{attachment.ticket.number}/anexos/{attachment.pk}/"


def _clean(attachment: Attachment) -> Attachment:
    Attachment.objects.filter(pk=attachment.pk).update(
        scan_status=St.CLEAN, scanned_at=timezone.now()
    )
    attachment.refresh_from_db()
    return attachment


@pytest.fixture
def files(thread: Thread, mocked_reply_email: MagicMock) -> dict[str, Attachment]:
    """A clean file of a public reply and one of an internal note, both on ``thread``."""
    public = add_public_reply(
        thread.ticket, thread.desk.agent, "Informe", attachments=[pdf("Informe técnico.pdf")]
    )
    thread.ticket.refresh_from_db()  # the reply moved the version (TKT-11)
    note = add_internal_note(thread.ticket, thread.desk.agent, "Interno", attachments=[pdf()])
    return {
        "public": _clean(public.attachments.get()),
        "internal": _clean(note.attachments.get()),
    }


def _get(client: Client, user: Any, attachment: Attachment) -> Any:
    login_verified(client, user)
    return client.get(_url(attachment))


def test_tkt05_clean_download_has_safe_headers_content_and_audit(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    attachment = files["public"]
    response = _get(client, thread.owner, attachment)
    assert response.status_code == 200
    assert response["Content-Disposition"].startswith("attachment;")
    assert "filename*=utf-8''Informe%20t%C3%A9cnico.pdf" in response["Content-Disposition"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Type"] == "application/pdf"
    assert response["Cache-Control"] == "private, no-store"
    assert b"".join(response.streaming_content) == PDF_BYTES  # consuming it closes the file
    event = AuditEvent.objects.get(action=AuditAction.ATTACHMENT_DOWNLOADED)
    assert event.actor == thread.owner
    assert event.object_id == str(attachment.pk)
    assert event.detail == {
        "number": thread.ticket.number,
        "attachment": attachment.pk,
        "message": attachment.message_id,
    }


def test_tkt05_staff_download_internal_note_files(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    for user in (thread.desk.agent, thread.desk.peer, thread.desk.coordinator):
        response = _get(client, user, files["internal"])
        assert response.status_code == 200, user
        assert b"".join(response.streaming_content) == PDF_BYTES


def test_tkt05_requester_and_consulta_get_404_for_internal_note_files(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    for user in (thread.owner, thread.consulta):
        assert _get(client, user, files["internal"]).status_code == 404
        response = _get(client, user, files["public"])  # the public one they do get
        assert response.status_code == 200
        assert b"".join(response.streaming_content) == PDF_BYTES
    assert not AuditEvent.objects.filter(
        action=AuditAction.ATTACHMENT_DOWNLOADED, object_id=str(files["internal"].pk)
    ).exists()


def test_tkt05_agent_of_another_group_gets_404(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    """Spec 13.2: an Agente does not download files of other groups by direct URL."""
    assert _get(client, thread.desk.outsider, files["public"]).status_code == 404
    assert _get(client, thread.desk.outsider, files["internal"]).status_code == 404


def test_tkt05_file_of_another_ticket_gets_404(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    other = make_thread(thread.desk)
    login_verified(client, thread.desk.coordinator)
    response = client.get(f"/tickets/{other.ticket.number}/anexos/{files['public'].pk}/")
    assert response.status_code == 404


@pytest.mark.parametrize("status", [St.PENDING, St.QUARANTINED, St.INFECTED])
def test_tkt05_file_not_clean_is_not_downloadable(
    thread: Thread, files: dict[str, Attachment], client: Client, status: str
) -> None:
    attachment = files["public"]
    scanned_at = timezone.now() if status == St.INFECTED else None
    Attachment.objects.filter(pk=attachment.pk).update(scan_status=status, scanned_at=scanned_at)
    assert _get(client, thread.desk.coordinator, attachment).status_code == 404


def test_tkt05_eicar_is_never_downloadable(
    thread: Thread, fake_scanner: FakeScanner, client: Client
) -> None:
    note = add_internal_note(
        thread.ticket, thread.desk.agent, "x", attachments=[upload("eicar.txt", EICAR)]
    )
    attachment = note.attachments.get()
    scan_attachment_now(attachment.pk)
    assert _get(client, thread.desk.coordinator, attachment).status_code == 404


def test_tkt05_anonymous_is_sent_to_login(files: dict[str, Attachment], client: Client) -> None:
    response = client.get(_url(files["public"]))
    assert response.status_code == 302
    assert response["Location"].startswith("/ingresar/")


# --- Screen --------------------------------------------------------------------------------------


def test_tkt05_timeline_shows_each_status_and_the_system_note(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    message = add_internal_note(
        thread.ticket,
        thread.desk.agent,
        "Varios",
        attachments=[
            pdf("limpio.pdf"),
            pdf("revision.pdf"),
            pdf("cuarentena.pdf"),
            pdf("virus.pdf"),
        ],
    )
    clean, pending, quarantined, infected = message.attachments.order_by("id")
    _clean(clean)
    Attachment.objects.filter(pk=quarantined.pk).update(scan_status=St.QUARANTINED)
    Attachment.objects.filter(pk=infected.pk).update(
        scan_status=St.INFECTED, scanned_at=timezone.now()
    )
    TicketMessage.objects.create(
        ticket=thread.ticket, author=None, kind="internal", body="El anexo fue bloqueado."
    )
    login_verified(client, thread.desk.agent)
    page = client.get(f"/tickets/{thread.ticket.number}/").content.decode()

    assert f'href="{_url(clean)}"' in page
    for other in (pending, quarantined, infected):
        assert f'href="{_url(other)}"' not in page
    assert "En revisión" in page
    assert "En cuarentena" in page
    assert "Bloqueado por antivirus" in page
    assert "Sistema" in page
    assert 'enctype="multipart/form-data"' in page
    assert 'type="file"' in page and "multiple" in page
    assert ".pdf,.docx" in page  # accept attribute


def test_tkt05_requester_does_not_see_internal_note_files(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    login_verified(client, thread.owner)
    page = client.get(f"/tickets/{thread.ticket.number}/").content.decode()
    assert _url(files["public"]) in page
    assert _url(files["internal"]) not in page


def test_tkt05_record_queries_do_not_grow_with_attachments(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    """RNF-02: the attachments of the timeline are prefetched."""
    login_verified(client, thread.desk.agent)
    add_internal_note(thread.ticket, thread.desk.agent, "Uno", attachments=[pdf()])
    with CaptureQueriesContext(connection) as few:
        client.get(f"/tickets/{thread.ticket.number}/")
    for n in range(3):
        thread.ticket.refresh_from_db()
        add_internal_note(thread.ticket, thread.desk.agent, f"N{n}", attachments=[pdf(), pdf()])
    with CaptureQueriesContext(connection) as many:
        client.get(f"/tickets/{thread.ticket.number}/")
    assert len(many) == len(few)  # one prefetch query for every attachment of the timeline


# --- Form ----------------------------------------------------------------------------------------


def test_tkt05_reply_box_uploads_several_files(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.desk.agent)
    big = SimpleUploadedFile("grande.pdf", PDF_BYTES + b"0" * 3_000_000)  # a temporary file
    response = client.post(
        f"/tickets/{thread.ticket.number}/mensajes/",
        {
            "kind": "internal",
            "body": "Adjunto evidencias",
            "version": thread.ticket.version,
            "attachments": [pdf("acta.pdf"), big],
        },
    )
    assert response.status_code == 302
    note = TicketMessage.objects.get(body="Adjunto evidencias")
    assert sorted(a.original_name for a in note.attachments.all()) == ["acta.pdf", "grande.pdf"]
    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert any("antivirus" in text for text in texts)


def test_tkt05_rejected_upload_shows_the_reason_and_saves_nothing(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.owner)
    response = client.post(
        f"/tickets/{thread.ticket.number}/mensajes/",
        {
            "kind": "public",
            "body": "Mire el archivo",
            "version": thread.ticket.version,
            "attachments": [upload("factura.pdf", EXE_BYTES)],
        },
    )
    assert response.status_code == 302
    assert not TicketMessage.objects.filter(body="Mire el archivo").exists()
    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert "El contenido de «factura.pdf» no corresponde a un archivo .pdf." in texts
    assert any("seleccione de nuevo los archivos" in text for text in texts)


# --- Status polling (htmx) ---------------------------------------------------------------------


def _status_url(attachment: Attachment) -> str:
    return f"{_url(attachment)}estado/"


def _status(client: Client, user: Any, attachment: Attachment) -> Any:
    login_verified(client, user)
    return client.get(_status_url(attachment), headers={"HX-Request": "true"})


def _set_status(attachment: Attachment, status: str) -> None:
    scanned_at = timezone.now() if status in (St.CLEAN, St.INFECTED) else None
    Attachment.objects.filter(pk=attachment.pk).update(scan_status=status, scanned_at=scanned_at)


def test_tkt05_pending_status_keeps_polling(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    attachment = files["public"]
    _set_status(attachment, St.PENDING)
    response = _status(client, thread.owner, attachment)
    assert response.status_code == 200
    body = response.content.decode()
    assert body.lstrip().startswith("<li")
    assert f'hx-get="{_status_url(attachment)}"' in body
    assert 'hx-trigger="every 3s"' in body
    assert 'hx-swap="outerHTML"' in body
    assert "En revisión" in body
    assert response["Cache-Control"] == "private, no-store"
    assert not AuditEvent.objects.filter(action=AuditAction.ATTACHMENT_DOWNLOADED).exists()


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (St.CLEAN, "Informe técnico.pdf</a>"),
        (St.INFECTED, "Bloqueado por antivirus"),
        (St.QUARANTINED, "En cuarentena"),
    ],
)
def test_tkt05_final_status_answers_286_and_stops_polling(
    thread: Thread, files: dict[str, Attachment], client: Client, status: str, text: str
) -> None:
    """htmx stops polling on 286; quarantine stops too (it is rescanned every 5 min)."""
    attachment = files["public"]
    _set_status(attachment, status)
    response = _status(client, thread.desk.agent, attachment)
    assert response.status_code == 286
    body = response.content.decode()
    assert text in body
    assert "hx-get" not in body
    assert "hx-trigger" not in body
    link = f'href="{_url(attachment)}"'
    assert (link in body) is (status == St.CLEAN)


def test_tkt05_status_has_the_download_permissions(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    """Same rule as the download, whatever the antivirus status: someone else's file is 404."""
    for attachment in files.values():
        _set_status(attachment, St.PENDING)
    for user in (thread.owner, thread.consulta):
        assert _status(client, user, files["internal"]).status_code == 404
        assert _status(client, user, files["public"]).status_code == 200
    assert _status(client, thread.desk.outsider, files["public"]).status_code == 404
    other = make_thread(thread.desk)
    login_verified(client, thread.desk.coordinator)
    response = client.get(f"/tickets/{other.ticket.number}/anexos/{files['public'].pk}/estado/")
    assert response.status_code == 404
    client.logout()
    response = client.get(_status_url(files["public"]))
    assert response.status_code == 302
    assert response["Location"].startswith("/ingresar/")


def test_tkt05_only_pending_attachments_poll_in_the_record(
    thread: Thread, files: dict[str, Attachment], client: Client
) -> None:
    _set_status(files["internal"], St.PENDING)  # "public" stays clean
    login_verified(client, thread.desk.agent)
    page = client.get(f"/tickets/{thread.ticket.number}/").content.decode()
    assert f'hx-get="{_status_url(files["internal"])}"' in page
    assert _status_url(files["public"]) not in page
    assert page.count('hx-trigger="every 3s"') == 1
    assert 'aria-live="polite"' in page
