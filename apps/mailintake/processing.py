"""From a pending ``InboundEmail`` to a ticket (MAIL-02, MAIL-04; spec 9.2 steps 2 to 8).

Each attempt has two transactions:

1. *Claim*: the attempt is counted and the next one scheduled BEFORE reading the message, so
   an email that kills its worker also runs out of attempts, and a second delivery of the
   same task finds the next attempt in the future and does nothing.
2. *Process*: the ticket is created and linked to the email together. The row stays locked,
   and the trigger of migration 0003 rejects a second ticket for the same email.

A failure is recorded on the email (never raised) with a safe text: neither the text of an
unexpected exception nor anything of the message is stored or logged (spec 12.4).

The files go through the validation and antivirus of TKT-05. A rejected one never stops the
ticket: it is not stored and one internal note lists them all (MAIL-08).

Not here: answers to a ticket are only marked, for MAIL-03; the acknowledgement, which tells
the sender about the rejected files, comes with MAIL-05 and the rejection filters with MAIL-07.
"""

from __future__ import annotations

import datetime as dt
import logging
import re

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.services import get_or_create_mail_contact
from apps.catalog.models import Impact, Urgency
from apps.core.exceptions import DomainError
from apps.core.locks import redis_lock
from apps.mailintake.models import InboundEmail, InboundStatus
from apps.mailintake.parsing import MalformedEmail, parse_email
from apps.mailintake.tasks import process_inbound_email
from apps.tickets.attachments import ValidatedUpload, screen_uploads
from apps.tickets.models import Channel, Ticket, TicketMessage
from apps.tickets.services import add_rejected_files_note, create_ticket, discard_uploads

logger = logging.getLogger(__name__)

# Spec 9.2: five retries after the first attempt, from 30 s to 8 min.
RETRY_DELAYS: tuple[int, ...] = (30, 60, 120, 240, 480)
MAX_ATTEMPTS = 1 + len(RETRY_DELAYS)
# Spec 9.2: an email says nothing about impact nor urgency; the triage adjusts them.
DEFAULT_IMPACT = Impact.MEDIUM
DEFAULT_URGENCY = Urgency.MEDIUM

SWEEP_LOCK_NAME = "process_pending_inbound"
SWEEP_BATCH_SIZE = 200
# A new email is left to the task queued on its commit; after this it is considered lost.
SWEEP_GRACE = dt.timedelta(minutes=2)

# "[INC-2026-000001]": the prefix depends on the ticket type (spec 2.1, 9.3).
_TAG_RE = re.compile(r"\[\s*([A-Z]{2,5}-\d{4}-\d{3,})\s*\]", re.IGNORECASE)
_MESSAGE_ID_RE = re.compile(r"<[^<>\s]+>")
MAX_REFERENCES = 100


# --- Answers to a ticket (spec 9.2 step 4) ----------------------------------------------------


def is_thread_reply(inbound: InboundEmail) -> bool:
    """Whether the email answers an existing ticket: by the tag in its subject, or because
    In-Reply-To or References name a message of a ticket. MAIL-03 decides what to do."""
    tags = [tag.upper() for tag in _TAG_RE.findall(inbound.subject)]
    if tags and Ticket.objects.filter(number__in=tags).exists():
        return True
    ids = _MESSAGE_ID_RE.findall(f"{inbound.references} {inbound.in_reply_to}")[-MAX_REFERENCES:]
    if not ids:
        return False
    if TicketMessage.objects.filter(email_message_id__in=ids).exists():
        return True
    return (
        InboundEmail.objects.filter(message_id__in=ids)
        .filter(Q(ticket__isnull=False) | Q(is_reply=True))
        .exclude(pk=inbound.pk)
        .exists()
    )


# --- One email --------------------------------------------------------------------------------


def _claim(inbound_id: int) -> int | None:
    """Start an attempt and return its number, or ``None`` if there is nothing to do now."""
    now = timezone.now()
    with transaction.atomic():
        inbound = InboundEmail.objects.select_for_update().filter(pk=inbound_id).first()
        if (
            inbound is None
            or inbound.status != InboundStatus.PENDING
            or inbound.is_reply
            or (inbound.next_attempt_at is not None and inbound.next_attempt_at > now)
        ):
            return None
        if inbound.attempts >= MAX_ATTEMPTS:
            # The last attempt never finished: its worker died.
            _mark_error(inbound_id, _("El procesamiento se interrumpió en todos los intentos."))
            return None
        inbound.attempts += 1
        delay = RETRY_DELAYS[min(inbound.attempts, len(RETRY_DELAYS)) - 1]
        inbound.next_attempt_at = now + dt.timedelta(seconds=delay)
        inbound.save(update_fields=["attempts", "next_attempt_at", "updated_at"])
        return inbound.attempts


def _mark_error(inbound_id: int, reason: str) -> None:
    InboundEmail.objects.filter(pk=inbound_id, status=InboundStatus.PENDING).update(
        status=InboundStatus.ERROR,
        reason=reason,
        next_attempt_at=None,
        updated_at=timezone.now(),
    )


def _mark_reply(inbound: InboundEmail) -> None:
    """Pending for MAIL-03, with its attempts untouched."""
    inbound.is_reply = True
    inbound.attempts = 0
    inbound.next_attempt_at = None
    inbound.reason = ""
    inbound.save(update_fields=["is_reply", "attempts", "next_attempt_at", "reason", "updated_at"])


@transaction.atomic
def _process(inbound_id: int, stored: list[ValidatedUpload]) -> Ticket | None:
    """Create the ticket of a claimed email with its files and link both, or mark the email as
    an answer. The files about to be written are added to ``stored``: a rollback does not
    remove them from the storage, so the caller does if this fails."""
    inbound = (
        InboundEmail.objects.select_for_update(of=("self",))
        .select_related("mailbox__default_ticket_type")
        .get(pk=inbound_id)
    )
    if inbound.status != InboundStatus.PENDING or inbound.is_reply:
        return None  # another run finished it in between
    if is_thread_reply(inbound):
        _mark_reply(inbound)
        logger.info("inbound_email_is_reply inbound_id=%s", inbound_id)
        return None
    with inbound.eml_file.open("rb") as eml:
        parsed = parse_email(eml.read())
    screened = screen_uploads(parsed.files)
    stored.extend(screened.accepted)
    ticket = create_ticket(
        ticket_type=inbound.mailbox.default_ticket_type,
        subject=parsed.subject,
        description=parsed.body,
        requester=get_or_create_mail_contact(email=parsed.from_address, name=parsed.from_name),
        impact=DEFAULT_IMPACT,
        urgency=DEFAULT_URGENCY,
        channel=Channel.EMAIL,
        by=None,
        uploads=screened.accepted,
    )
    if screened.rejected:
        add_rejected_files_note(ticket, screened.rejected)
        logger.info(
            "inbound_files_rejected inbound_id=%s ticket_id=%s codes=%s",
            inbound_id,
            ticket.pk,
            ",".join(item.code for item in screened.rejected),
        )
    inbound.ticket = ticket
    inbound.status = InboundStatus.PROCESSED
    inbound.reason = ""
    inbound.next_attempt_at = None
    inbound.save(update_fields=["ticket", "status", "reason", "next_attempt_at", "updated_at"])
    return ticket


def _safe_reason(exc: Exception) -> str:
    """Text for the mailbox page: business messages as they are; of any other exception only
    its type, because its text may carry part of the message."""
    if isinstance(exc, DomainError):
        return exc.user_message
    return _("Error inesperado al procesar el correo (%(kind)s).") % {"kind": type(exc).__name__}


def _record_failure(inbound_id: int, attempt: int, exc: Exception) -> None:
    final = isinstance(exc, MalformedEmail) or attempt >= MAX_ATTEMPTS
    code = exc.code if isinstance(exc, DomainError) else "unexpected"
    logger.log(
        logging.ERROR if final else logging.WARNING,
        "inbound_email_failed inbound_id=%s attempt=%s final=%s error=%s kind=%s",
        inbound_id,
        attempt,
        final,
        code,
        type(exc).__name__,
    )
    if final:
        _mark_error(inbound_id, _safe_reason(exc))
        return
    delay = RETRY_DELAYS[attempt - 1]
    with transaction.atomic():
        # The delay counts from the failure, not from the claim.
        InboundEmail.objects.filter(pk=inbound_id, status=InboundStatus.PENDING).update(
            next_attempt_at=timezone.now() + dt.timedelta(seconds=delay),
            updated_at=timezone.now(),
        )
        # One second later than the claim allows. ``robust``: without broker, the sweep.
        transaction.on_commit(
            lambda: process_inbound_email.apply_async(args=[inbound_id], countdown=delay + 1),
            robust=True,
        )


def process_inbound(inbound_id: int) -> Ticket | None:
    """MAIL-02, MAIL-04: one attempt to turn a pending email into a ticket. Returns the new
    ticket, or ``None`` if none was created (nothing to do, an answer, or a failure)."""
    attempt = _claim(inbound_id)
    if attempt is None:
        logger.info("inbound_email_skipped inbound_id=%s", inbound_id)
        return None
    stored: list[ValidatedUpload] = []
    try:
        ticket = _process(inbound_id, stored)
    except Exception as exc:
        discard_uploads(stored)
        _record_failure(inbound_id, attempt, exc)
        return None
    if ticket is not None:
        logger.info("inbound_email_processed inbound_id=%s ticket_id=%s", inbound_id, ticket.pk)
    return ticket


# --- Sweep of pending emails ------------------------------------------------------------------


def run_process_pending() -> int | None:
    """MAIL-02: queue the pending emails whose retry is due or whose task was lost. ``None``
    when another sweep holds the lock. Answers wait for MAIL-03 and are left out."""
    with redis_lock(SWEEP_LOCK_NAME, timeout=settings.CELERY_TASK_TIME_LIMIT) as acquired:
        if not acquired:
            logger.info("inbound_sweep_skipped reason=locked")
            return None
        now = timezone.now()
        due = Q(next_attempt_at__lte=now) | Q(
            next_attempt_at__isnull=True, created_at__lte=now - SWEEP_GRACE
        )
        ids = list(
            InboundEmail.objects.filter(due, status=InboundStatus.PENDING, is_reply=False)
            .order_by("created_at", "id")
            .values_list("pk", flat=True)[:SWEEP_BATCH_SIZE]
        )
        for pk in ids:
            process_inbound_email.delay(pk)
        logger.info("inbound_sweep_done queued=%s", len(ids))
        return len(ids)
