"""TKT-05, spec 12.2: antivirus scan of attachments, quarantine and periodic rescan."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from unittest.mock import MagicMock

import time_machine
from django.core.files.uploadedfile import UploadedFile
from django.utils import timezone
from django_celery_beat.models import IntervalSchedule, PeriodicTask

from apps.core.locks import redis_lock
from apps.core.models import AuditAction, AuditEvent
from apps.core.tests.test_locks import FakeRedis
from apps.tickets import tasks
from apps.tickets.models import Attachment, AttachmentScanStatus, MessageKind, TicketMessage
from apps.tickets.services import (
    RESCAN_TASK_NAME,
    add_internal_note,
    ensure_attachment_periodic_tasks,
    rescan_attachments,
    run_rescan_attachments,
    scan_attachment_now,
)
from apps.tickets.tests.conftest import (
    EICAR,
    EICAR_SIGNATURE,
    PDF_BYTES,
    FakeScanner,
    Thread,
    pdf,
    upload,
)

St = AttachmentScanStatus


def _attach(thread: Thread, *files: UploadedFile) -> list[Attachment]:
    thread.ticket.refresh_from_db()  # each message moves the version (TKT-11)
    note = add_internal_note(thread.ticket, thread.desk.agent, "Anexos", attachments=list(files))
    return list(note.attachments.order_by("id"))


def test_tkt05_clean_file_becomes_downloadable(thread: Thread, fake_scanner: FakeScanner) -> None:
    (attachment,) = _attach(thread, pdf())
    assert scan_attachment_now(attachment.pk) == St.CLEAN
    attachment.refresh_from_db()
    assert attachment.scan_status == St.CLEAN
    assert attachment.scanned_at is not None
    assert attachment.is_downloadable
    assert fake_scanner.scanned == [PDF_BYTES]  # the stored content went to the antivirus


def test_tkt05_eicar_is_infected_content_deleted_note_and_audit(
    thread: Thread, fake_scanner: FakeScanner, private_attachments: Path
) -> None:
    """Spec 13.2: the EICAR test file is blocked."""
    (attachment,) = _attach(thread, upload("prueba eicar.txt", EICAR))
    version = thread.ticket.__class__.objects.get(pk=thread.ticket.pk).version

    assert scan_attachment_now(attachment.pk) == St.INFECTED

    attachment.refresh_from_db()
    assert attachment.scan_status == St.INFECTED
    assert attachment.scanned_at is not None
    assert not attachment.is_downloadable
    assert not (private_attachments / attachment.storage_path).exists()  # content deleted
    assert Attachment.objects.filter(pk=attachment.pk).exists()  # the record stays
    note = TicketMessage.objects.get(ticket=thread.ticket, author__isnull=True)
    assert note.kind == MessageKind.INTERNAL
    assert note.is_system
    assert "«prueba eicar.txt»" in note.body
    assert "bloqueado por el antivirus" in note.body
    event = AuditEvent.objects.get(action=AuditAction.ATTACHMENT_INFECTED)
    assert event.actor is None
    assert event.object_type == "tickets.attachment"
    assert event.object_id == str(attachment.pk)
    assert event.detail["signature"] == EICAR_SIGNATURE
    assert event.detail["number"] == thread.ticket.number
    # A system note does not change the ticket's version (no conflict for whoever edits it).
    assert thread.ticket.__class__.objects.get(pk=thread.ticket.pk).version == version


def test_tkt05_scan_is_idempotent(thread: Thread, fake_scanner: FakeScanner) -> None:
    (infected,) = _attach(thread, upload("eicar.txt", EICAR))
    assert scan_attachment_now(infected.pk) == St.INFECTED
    assert scan_attachment_now(infected.pk) is None
    assert TicketMessage.objects.filter(author__isnull=True).count() == 1
    assert AuditEvent.objects.filter(action=AuditAction.ATTACHMENT_INFECTED).count() == 1
    assert scan_attachment_now(999_999) is None  # unknown id


def test_tkt05_clamav_down_quarantines_and_rescan_cleans_it_when_back(
    thread: Thread,
    fake_scanner: FakeScanner,
    private_attachments: Path,
    mocked_scan_task: MagicMock,
    fake_redis: FakeRedis,
) -> None:
    """Spec 12.2, 13.2: fail closed, never clean by default; the retry clears it."""
    (attachment,) = _attach(thread, pdf())
    fake_scanner.available = False

    assert scan_attachment_now(attachment.pk) == St.QUARANTINED
    attachment.refresh_from_db()
    assert attachment.scan_status == St.QUARANTINED
    assert attachment.scanned_at is None
    assert not attachment.is_downloadable
    assert (private_attachments / attachment.storage_path).exists()  # content kept

    fake_scanner.available = True
    mocked_scan_task.reset_mock()
    assert run_rescan_attachments() == 1
    mocked_scan_task.delay.assert_called_once_with(attachment.pk)
    assert scan_attachment_now(attachment.pk) == St.CLEAN  # what the queued task runs


def test_tkt05_missing_content_is_quarantined(
    thread: Thread, fake_scanner: FakeScanner, private_attachments: Path
) -> None:
    (attachment,) = _attach(thread, pdf())
    (private_attachments / attachment.storage_path).unlink()
    assert scan_attachment_now(attachment.pk) == St.QUARANTINED
    assert fake_scanner.scanned == []


def test_tkt05_rescan_picks_quarantined_and_stuck_pending_only(
    thread: Thread, mocked_scan_task: MagicMock
) -> None:
    now = timezone.now()
    with time_machine.travel(now - dt.timedelta(minutes=10), tick=False):
        old_pending, old_clean = _attach(thread, pdf("viejo.pdf"), pdf("limpio.pdf"))
    quarantined, fresh = _attach(thread, pdf("cuarentena.pdf"), pdf("nuevo.pdf"))
    Attachment.objects.filter(pk=old_clean.pk).update(scan_status=St.CLEAN, scanned_at=now)
    Attachment.objects.filter(pk=quarantined.pk).update(scan_status=St.QUARANTINED)
    mocked_scan_task.reset_mock()

    with time_machine.travel(now, tick=False):
        assert rescan_attachments() == 2

    queued = {call.args[0] for call in mocked_scan_task.delay.call_args_list}
    assert queued == {old_pending.pk, quarantined.pk}
    assert fresh.pk not in queued  # its own scan is still queued on commit


def test_tkt05_rescan_skips_while_another_run_holds_the_lock(
    db: None, fake_redis: FakeRedis
) -> None:
    with redis_lock("rescan_attachments", timeout=60) as acquired:
        assert acquired
        assert run_rescan_attachments() is None


def test_tkt05_bootstrap_registers_the_rescan_every_5_minutes_once(db: None) -> None:
    first = ensure_attachment_periodic_tasks()
    second = ensure_attachment_periodic_tasks()
    assert (first.created, second.created, second.existing) == (1, 0, 1)
    task = PeriodicTask.objects.get(name=RESCAN_TASK_NAME)
    assert task.task == "apps.tickets.tasks.rescan_attachments"
    assert task.interval is not None
    assert (task.interval.every, task.interval.period) == (5, IntervalSchedule.MINUTES)


def test_tkt05_celery_tasks_receive_ids(
    thread: Thread, fake_scanner: FakeScanner, fake_redis: FakeRedis
) -> None:
    (attachment,) = _attach(thread, pdf())
    assert tasks.scan_attachment(attachment.pk) == St.CLEAN
    assert tasks.rescan_attachments() == 0
