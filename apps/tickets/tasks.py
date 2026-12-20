"""Celery tasks of the tickets app (spec 10.1, 10.2): public replies by email (queue
``mail``, spec 9.3), the SLA control and automatic closing (queue ``default``, SLA-01), and
the antivirus scan of attachments (queue ``default``, TKT-05)."""

from __future__ import annotations

import logging
from smtplib import SMTPException

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.tickets.models import MessageKind, TicketMessage

logger = logging.getLogger(__name__)

MAX_RETRIES = 5  # spec 12.2: five retries with exponential backoff
EMAIL_TEMPLATE = "tickets/email/public_reply"


def reply_subject(number: str, subject: str) -> str:
    """Spec 9.3: "[SD-2026-000123] Asunto original", on one line (no header injection)."""
    return " ".join(f"[{number}] {subject}".split())


def thread_message_ids(message: TicketMessage) -> list[str]:
    """Message-IDs of the public messages emailed before ``message``, oldest first."""
    return list(
        TicketMessage.objects.filter(
            ticket_id=message.ticket_id, kind=MessageKind.PUBLIC, pk__lt=message.pk
        )
        .exclude(email_message_id="")
        .order_by("created_at", "id")
        .values_list("email_message_id", flat=True)
    )


@shared_task(
    name="apps.tickets.tasks.send_public_reply_email",
    autoretry_for=(SMTPException, OSError),
    retry_backoff=True,
    max_retries=MAX_RETRIES,
)
def send_public_reply_email(message_id: int) -> bool:
    """TKT-04: email a public reply to the requester (HTML and plain text).

    Idempotent: the row is locked and ``sent_at`` is set in the same transaction, so a
    second run (retry or duplicate delivery) sends nothing. Internal notes and replies
    without Message-ID (written by the requester) are never sent. In-Reply-To points to the
    previous emailed message of the thread and References carries the chain (spec 9.3).
    Returns whether an email was sent. Only ids are logged, never addresses or bodies.
    """
    with transaction.atomic():
        message = (
            TicketMessage.objects.select_for_update(of=("self",))
            .select_related("ticket__requester", "author")
            .filter(pk=message_id)
            .first()
        )
        if (
            message is None
            or message.kind != MessageKind.PUBLIC
            or not message.email_message_id
            or message.sent_at is not None
        ):
            logger.info("public_reply_email_skipped message_id=%s", message_id)
            return False
        ticket = message.ticket
        previous = thread_message_ids(message)
        headers = {"Message-ID": message.email_message_id}
        if previous:
            headers["In-Reply-To"] = previous[-1]
            headers["References"] = " ".join(previous)
        context = {
            "ticket": ticket,
            "message": message,
            "requester": ticket.requester,
            "ticket_url": f"{settings.SITE_URL}{reverse('tickets:detail', args=[ticket.number])}",
        }
        email = EmailMultiAlternatives(
            subject=reply_subject(ticket.number, ticket.subject),
            body=render_to_string(f"{EMAIL_TEMPLATE}.txt", context),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[ticket.requester.email],
            headers=headers,
        )
        email.attach_alternative(render_to_string(f"{EMAIL_TEMPLATE}.html", context), "text/html")
        email.send()
        message.sent_at = timezone.now()
        message.save(update_fields=["sent_at"])
    logger.info("public_reply_email_sent message_id=%s ticket_id=%s", message_id, ticket.pk)
    return True


@shared_task(name="apps.tickets.tasks.check_sla")
def check_sla() -> dict[str, int] | None:
    """SLA-01, spec 10.2: every 60 s, 75 % warnings and breaches. Overlapping runs are
    skipped (Redis lock); ``None`` when skipped."""
    from apps.tickets.services import run_check_sla  # services imports this module

    result = run_check_sla()
    if result is None:
        return None
    return {"warnings": result.warnings, "breaches": result.breaches}


@shared_task(name="apps.tickets.tasks.auto_close_resolved")
def auto_close_resolved() -> int | None:
    """SLA-01, spec 10.2: every hour, Resuelto tickets with 3 business days without an
    answer become Cerrado. ``None`` when skipped because another run holds the lock."""
    from apps.tickets.services import run_auto_close_resolved

    return run_auto_close_resolved()


@shared_task(name="apps.tickets.tasks.scan_attachment")
def scan_attachment(attachment_id: int) -> str | None:
    """TKT-05: scan one attachment with ClamAV, queued when its message commits.
    Idempotent; returns the new status or ``None`` when nothing was done."""
    from apps.tickets.services import scan_attachment_now

    return scan_attachment_now(attachment_id)


@shared_task(name="apps.tickets.tasks.rescan_attachments")
def rescan_attachments() -> int | None:
    """TKT-05, spec 12.2: every 5 min, queue again the quarantined and stuck pending files.
    ``None`` when skipped because another run holds the lock."""
    from apps.tickets.services import run_rescan_attachments

    return run_rescan_attachments()
