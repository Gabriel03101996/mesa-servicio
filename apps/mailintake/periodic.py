"""Beat entries of the support mailbox (MAIL-01, MAIL-02; spec 10.2, 14.3), created by the
bootstrap command: ``poll_mailbox`` and the sweep of pending emails.

Kept apart from ``services`` on purpose: ``MailintakeConfig.ready()`` imports this module to
register the bootstrap step, and it must load neither imap-tools nor anything that touches the
database at startup. The entries are created only when ``bootstrap`` runs the step.
"""

from __future__ import annotations

from django.db import transaction
from django_celery_beat.models import IntervalSchedule

from apps.core.services import BootstrapResult, ensure_interval_tasks

POLL_TASK_NAME = "Lectura del buzón de soporte"
PROCESS_TASK_NAME = "Procesamiento de correos pendientes"
# Spec 10.2: both every 60 s. (name, task, every, period)
MAIL_PERIODIC_TASKS: tuple[tuple[str, str, int, str], ...] = (
    (POLL_TASK_NAME, "apps.mailintake.tasks.poll_mailbox", 60, IntervalSchedule.SECONDS),
    (
        PROCESS_TASK_NAME,
        "apps.mailintake.tasks.process_pending_inbound",
        60,
        IntervalSchedule.SECONDS,
    ),
)


@transaction.atomic
def ensure_mailbox_periodic_task() -> BootstrapResult:
    """Bootstrap step: create the missing entries; an existing one
    (perhaps adjusted by an administrator) is never changed."""
    return ensure_interval_tasks(MAIL_PERIODIC_TASKS)
