"""Celery tasks of the support mailbox: queue ``mail`` by ``CELERY_TASK_ROUTES`` (spec 10.1,
10.2)."""

from __future__ import annotations

from celery import shared_task

# Loaded with the module on purpose: in a container whose image lacks a dependency (nh3) the
# worker must refuse to start, instead of failing inside each task and leaving the emails
# pending with no error recorded.
import apps.mailintake.parsing  # noqa: F401


@shared_task(name="apps.mailintake.tasks.poll_mailbox", ignore_result=True)
def poll_mailbox() -> None:
    """MAIL-01, spec 9.2 step 1: read the active mailbox, every 60 s by beat.

    Takes no objects: it reads the mailbox from the database. Idempotent: a message already
    registered (same Message-ID) is only moved. Failures are recorded on the mailbox, not
    raised, so Celery does not retry or log the exception text.
    """
    from apps.mailintake.services import run_poll_mailbox

    run_poll_mailbox()


@shared_task(name="apps.mailintake.tasks.process_inbound_email", ignore_result=True)
def process_inbound_email(inbound_id: int) -> None:
    """MAIL-02, spec 9.2 step 2: turn one pending email into a ticket.

    Queued when ``poll_mailbox`` commits the email. Idempotent: an email already processed,
    or whose next attempt is not due, is skipped. Attempts are counted in the database and
    failures are recorded on the email, not raised, so no exception text reaches the logs.
    """
    from apps.mailintake.processing import process_inbound

    process_inbound(inbound_id)


@shared_task(name="apps.mailintake.tasks.process_pending_inbound", ignore_result=True)
def process_pending_inbound() -> None:
    """MAIL-02: every 60 s, queue again the pending emails whose task was lost (broker down,
    dead worker) or whose retry is due."""
    from apps.mailintake.processing import run_process_pending

    run_process_pending()
