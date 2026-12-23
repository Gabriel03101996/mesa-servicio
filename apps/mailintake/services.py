"""Write services of the support mailbox (MAIL-01, MAIL-06, MAIL-09; spec 9.1, 9.2, 10.2).

``poll_mailbox_once`` is step 1 of spec 9.2: it only downloads and registers. For each
message it FIRST stores the ``.eml`` and the ``InboundEmail`` row (committed), and ONLY THEN
moves it to the processed folder. If the run dies between both steps the message stays in
the inbox, and the next run finds its Message-ID already registered and only moves it: the
unique ``message_id`` makes every step safe to repeat (MAIL-06).

Logs carry ids, counters and error codes only: never subjects, senders, bodies, Message-IDs
nor credentials (spec 12.4).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from email import policy
from email.parser import BytesHeaderParser
from email.utils import parseaddr
from typing import Any

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from apps.accounts.models import User
from apps.core.audit import record_event
from apps.core.locks import redis_lock
from apps.core.models import AuditAction, NotificationEvent
from apps.core.services import notify
from apps.mailintake.imap import (
    EmlStorageError,
    FetchedMessage,
    ImapClient,
    ImapConfig,
    error_code,
    open_client,
    safe_error_message,
)
from apps.mailintake.models import HEADER_MAX_LENGTH, InboundEmail, Mailbox
from apps.mailintake.selectors import (
    FAILURES_BEFORE_ALERT,
    get_active_mailbox,
    mailbox_alert_recipients,
)
from apps.mailintake.tasks import process_inbound_email

logger = logging.getLogger(__name__)

ClientFactory = Callable[[ImapConfig], ImapClient]

POLL_BATCH_SIZE = 25
POLL_MAX_PER_RUN = 200
POLL_LOCK_NAME = "poll_mailbox"
MISSING_ID_DOMAIN = "mesa-servicio.invalid"

# Fields of the mailbox form, in the order they are audited (the password is "credentials").
MAILBOX_FIELDS: tuple[str, ...] = (
    "address",
    "host",
    "port",
    "username",
    "folder",
    "processed_folder",
    "use_tls",
    "default_ticket_type",
    "is_active",
)


# --- Configuration (Administración → Buzón de soporte) ---------------------------------------


def config_from_mailbox(mailbox: Mailbox) -> ImapConfig:
    return ImapConfig(
        host=mailbox.host,
        port=mailbox.port,
        username=mailbox.username,
        password=mailbox.credentials,
        use_tls=mailbox.use_tls,
        folder=mailbox.folder,
        processed_folder=mailbox.processed_folder,
    )


@transaction.atomic
def save_mailbox(
    mailbox: Mailbox | None,
    data: Mapping[str, Any],
    *,
    password: str,
    by: User,
    request: HttpRequest | None = None,
) -> Mailbox:
    """MAIL-01: create or edit the support mailbox.

    ``password`` empty keeps the stored one (it is write-only: never shown back). The audit
    event (spec 12.5) lists the names of the changed fields, never their values for the
    password ("credentials").
    """
    created = mailbox is None
    target = mailbox if mailbox is not None else Mailbox(created_by=by)
    changed: list[str] = []
    for name in MAILBOX_FIELDS:
        value = data[name]
        if name == "address":
            value = value.strip().lower()
        if created or getattr(target, name) != value:
            changed.append(name)
            setattr(target, name, value)
    if password:
        if created or password != target.credentials:
            changed.append("credentials")
        target.credentials = password
    if not changed:
        return target
    target.updated_by = by
    target.save()
    record_event(
        AuditAction.CONFIG_CHANGED,
        actor=by,
        obj=target,
        detail={"section": "mailbox", "created": created, "fields": changed},
        request=request,
    )
    return target


@dataclass(frozen=True)
class ConnectionCheck:
    ok: bool
    messages: int = 0
    processed_folder_exists: bool = False
    error: str = ""


def check_connection(
    config: ImapConfig, client_factory: ClientFactory | None = None
) -> ConnectionCheck:
    """MAIL-01 "Probar conexión": connect, log in and count the messages of the inbox folder with
    STATUS, without reading any message. Changes nothing, neither on the server nor here."""
    try:
        with (client_factory or open_client)(config) as client:
            status = client.status(config.folder)
            processed_exists = client.folder_exists(config.processed_folder)
    except Exception as exc:
        logger.info("mailbox_connection_test_failed error=%s", error_code(exc))
        return ConnectionCheck(ok=False, error=safe_error_message(exc, _secrets(config)))
    logger.info("mailbox_connection_test_ok")
    return ConnectionCheck(
        ok=True, messages=status.messages, processed_folder_exists=processed_exists
    )


def _secrets(config: ImapConfig) -> tuple[str, ...]:
    return (config.password,)


# --- Registration of one message (MAIL-06, MAIL-09) --------------------------------------------


@dataclass(frozen=True)
class EmailHeaders:
    message_id: str
    in_reply_to: str
    references: str
    from_address: str
    subject: str


def _header(message: Any, name: str) -> str:
    """The header as one line, or "" if missing or unreadable."""
    try:
        value = message.get(name)
    except (TypeError, ValueError, IndexError, LookupError):
        return ""
    if value is None:
        return ""
    return " ".join(str(value).split())


def missing_message_id(raw: bytes) -> str:
    """A deterministic id for a message without a usable Message-ID: reading it again gives
    the same id, so it is never registered twice."""
    return f"<sin-id-{hashlib.sha256(raw).hexdigest()[:40]}@{MISSING_ID_DOMAIN}>"


def parse_headers(raw: bytes) -> EmailHeaders:
    """Only the headers of ``raw``: the body is never parsed here (MAIL-02 does that)."""
    message = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    message_id = _header(message, "Message-ID")
    if not message_id or len(message_id) > HEADER_MAX_LENGTH:
        message_id = missing_message_id(raw)
    from_address = parseaddr(_header(message, "From"))[1].strip().lower()
    return EmailHeaders(
        message_id=message_id,
        in_reply_to=_header(message, "In-Reply-To")[:HEADER_MAX_LENGTH],
        references=_header(message, "References"),
        from_address=from_address[:320],
        subject=_header(message, "Subject")[:HEADER_MAX_LENGTH],
    )


def _delete_quietly(inbound: InboundEmail) -> None:
    try:
        inbound.eml_file.delete(save=False)
    except Exception:
        logger.warning("inbound_eml_discard_failed mailbox_id=%s", inbound.mailbox_id)


def register_inbound_email(mailbox_id: int, uidvalidity: int, fetched: FetchedMessage) -> bool:
    """MAIL-01, MAIL-06, MAIL-09: store the original ``.eml`` and create its pending
    ``InboundEmail`` in one transaction. Returns False, storing nothing, if the Message-ID is
    already registered.

    The file is written first; if the row cannot be created the file is deleted, so no row
    ever points to a missing file.
    """
    headers = parse_headers(fetched.raw)
    if InboundEmail.objects.filter(message_id=headers.message_id).exists():
        return False
    inbound = InboundEmail(
        mailbox_id=mailbox_id,
        message_id=headers.message_id,
        in_reply_to=headers.in_reply_to,
        references=headers.references,
        from_address=headers.from_address,
        subject=headers.subject,
        received_at=fetched.internal_date or timezone.now(),
        uid=fetched.uid,
        uidvalidity=uidvalidity,
    )
    try:
        inbound.eml_file.save("correo.eml", ContentFile(fetched.raw), save=False)
    except Exception as exc:
        raise EmlStorageError() from exc
    try:
        with transaction.atomic():
            inbound.save()
            # MAIL-02. ``robust``: with the broker down the row and its .eml are already
            # committed, so the error must not reach the ``except`` below, which deletes the
            # file; the sweep of pending emails picks this one up later.
            # A lambda, not a partial: Django logs the ``__qualname__`` of a robust callback.
            transaction.on_commit(lambda: process_inbound_email.delay(inbound.pk), robust=True)
    except IntegrityError:
        _delete_quietly(inbound)
        # Another run registered it in between (the lock should prevent it): a duplicate.
        if InboundEmail.objects.filter(message_id=headers.message_id).exists():
            return False
        raise
    except BaseException:
        _delete_quietly(inbound)
        raise
    return True


# --- Reading the mailbox (spec 9.2 step 1) ---------------------------------------------------


@dataclass
class PollResult:
    mailbox_id: int | None = None
    fetched: int = 0
    created: int = 0
    duplicates: int = 0
    moved: int = 0
    error: str = ""
    skipped: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.skipped


def _chunks(items: Sequence[int], size: int) -> Iterator[Sequence[int]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _read(client: ImapClient, mailbox: Mailbox, config: ImapConfig, result: PollResult) -> None:
    if not client.folder_exists(config.processed_folder):
        client.create_folder(config.processed_folder)
    uidvalidity = client.status(config.folder).uidvalidity
    # Every message of the folder, read or not (spec 9.1); the rest waits for the next run.
    uids = client.uids(config.folder)[:POLL_MAX_PER_RUN]
    for batch in _chunks(uids, POLL_BATCH_SIZE):
        to_move: list[int] = []
        failure: Exception | None = None
        for fetched in client.fetch_raw(batch):
            result.fetched += 1
            try:
                created = register_inbound_email(mailbox.pk, uidvalidity, fetched)
            except Exception as exc:
                failure = exc  # not moved: it is read again next time
                break
            if created:
                result.created += 1
            else:
                result.duplicates += 1
            to_move.append(fetched.uid)
        # Only after their rows are committed (or already existed).
        client.move(to_move, config.processed_folder)
        result.moved += len(to_move)
        if failure is not None:
            raise failure


def poll_mailbox_once(client_factory: ClientFactory | None = None) -> PollResult:
    """MAIL-01: read the active mailbox once (without the lock: see ``run_poll_mailbox``).

    Any failure is recorded with ``record_poll_failure`` (safe text, never credentials) and
    returned in ``PollResult.error``; a full reading resets the failure streak.
    """
    mailbox = get_active_mailbox()
    if mailbox is None:
        logger.info("mailbox_poll_skipped reason=no_active_mailbox")
        return PollResult(skipped="no_active_mailbox")
    config = config_from_mailbox(mailbox)
    result = PollResult(mailbox_id=mailbox.pk)
    try:
        with (client_factory or open_client)(config) as client:
            _read(client, mailbox, config, result)
    except Exception as exc:
        # No traceback: an exception text may carry server data. Code and type only.
        logger.warning(
            "mailbox_poll_failed mailbox_id=%s error=%s kind=%s created=%s moved=%s",
            mailbox.pk,
            error_code(exc),
            type(exc).__name__,
            result.created,
            result.moved,
        )
        result.error = safe_error_message(exc, _secrets(config))
        record_poll_failure(mailbox.pk, result.error)
        return result
    record_poll_success(mailbox.pk)
    logger.info(
        "mailbox_poll_done mailbox_id=%s fetched=%s created=%s duplicates=%s moved=%s",
        mailbox.pk,
        result.fetched,
        result.created,
        result.duplicates,
        result.moved,
    )
    return result


def run_poll_mailbox(client_factory: ClientFactory | None = None) -> PollResult:
    """``poll_mailbox_once`` under the Redis lock (spec 9.2, 10.1): two readings never overlap.

    The lock expires with the task's time limit, so a worker that dies holding it blocks the
    next readings for at most that long.
    """
    with redis_lock(POLL_LOCK_NAME, timeout=settings.CELERY_TASK_TIME_LIMIT) as acquired:
        if not acquired:
            logger.info("mailbox_poll_skipped reason=locked")
            return PollResult(skipped="locked")
        return poll_mailbox_once(client_factory)


@transaction.atomic
def record_poll_success(mailbox_id: int) -> None:
    """A full reading: reset the failure streak (spec 9.1)."""
    now = timezone.now()
    Mailbox.objects.filter(pk=mailbox_id).update(
        last_polled_at=now,
        last_success_at=now,
        last_error="",
        consecutive_failures=0,
        alert_sent_at=None,
        updated_at=now,
    )


@transaction.atomic
def record_poll_failure(mailbox_id: int, message: str) -> bool:
    """A failed reading (spec 9.1, 12.2): count it and keep its safe text in ``last_error``.

    On the third failure in a row the active Administradores are notified (spec 10.4), once
    per streak: ``alert_sent_at`` stays set until a reading succeeds. Returns whether this call
    notified.
    """
    mailbox = Mailbox.objects.select_for_update().filter(pk=mailbox_id).first()
    if mailbox is None:
        return False
    mailbox.consecutive_failures += 1
    mailbox.last_polled_at = timezone.now()
    mailbox.last_error = message
    fields = ["consecutive_failures", "last_polled_at", "last_error", "updated_at"]
    alert = mailbox.consecutive_failures >= FAILURES_BEFORE_ALERT and mailbox.alert_sent_at is None
    if alert:
        mailbox.alert_sent_at = mailbox.last_polled_at
        fields.append("alert_sent_at")
    mailbox.save(update_fields=fields)
    if alert:
        notify(
            mailbox_alert_recipients(),
            NotificationEvent.MAILBOX_POLL_FAILED,
            mailbox,
            None,
            {
                "buzon": {
                    "direccion": mailbox.address,
                    "fallos": mailbox.consecutive_failures,
                    "error": message,
                }
            },
        )
        logger.warning(
            "mailbox_poll_alert_sent mailbox_id=%s failures=%s",
            mailbox.pk,
            mailbox.consecutive_failures,
        )
    return alert
