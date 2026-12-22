"""Celery tasks of the support mailbox: queue ``mail`` by ``CELERY_TASK_ROUTES`` (spec 10.1,
10.2)."""

from __future__ import annotations

from celery import shared_task


@shared_task(name="apps.mailintake.tasks.poll_mailbox", ignore_result=True)
def poll_mailbox() -> None:
    """MAIL-01, spec 9.2 step 1: read the active mailbox, every 60 s by beat.

    Takes no objects: it reads the mailbox from the database. Idempotent: a message already
    registered (same Message-ID) is only moved. Failures are recorded on the mailbox, not
    raised, so Celery does not retry or log the exception text.
    """
    from apps.mailintake.services import run_poll_mailbox

    run_poll_mailbox()
