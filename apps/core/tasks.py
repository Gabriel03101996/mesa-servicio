"""Core Celery tasks."""

from __future__ import annotations

import logging
from smtplib import SMTPException

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from apps.core.models import Notification
from apps.core.notifications import build_email

logger = logging.getLogger(__name__)

MAX_RETRIES = 5  # spec 12.2: five retries with exponential backoff


@shared_task(name="apps.core.tasks.ping")
def ping() -> str:
    """Smoke-test task: proves that a worker consumes the default queue."""
    return "pong"


@shared_task(
    name="apps.core.tasks.send_notification_email",
    autoretry_for=(SMTPException, OSError),
    retry_backoff=True,
    max_retries=MAX_RETRIES,
)
def send_notification_email(notification_id: int) -> bool:
    """NOT-01, spec 10.4: email one notification to its recipient (queue ``mail``).

    Idempotent: the row is locked and ``email_sent_at`` is set in the same transaction, so a
    second run (retry or duplicate delivery) sends nothing. The recipient is read again: if
    they were deactivated or turned the emails off after the notice, nothing is sent.
    Returns whether an email was sent. Only ids and the event are logged, never addresses,
    titles or bodies (spec 12.4).
    """
    with transaction.atomic():
        notification = (
            Notification.objects.select_for_update(of=("self",))
            .select_related("recipient")
            .filter(pk=notification_id)
            .first()
        )
        if notification is None or notification.email_sent_at is not None:
            logger.info("notification_email_skipped notification_id=%s", notification_id)
            return False
        recipient = notification.recipient
        if not recipient.is_active or not getattr(recipient, "email_notifications", True):
            logger.info("notification_email_skipped notification_id=%s", notification_id)
            return False
        build_email(notification).send()
        notification.email_sent_at = timezone.now()
        notification.save(update_fields=["email_sent_at"])
    logger.info(
        "notification_email_sent notification_id=%s event=%s",
        notification_id,
        notification.event,
    )
    return True
