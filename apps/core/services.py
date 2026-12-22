"""Core write services (spec 7.3 rule 2): role groups, notifications (NOT-01, 10.4), their
mail templates (spec 9.3) and the beat entries of periodic tasks (spec 10.2)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone
from django_celery_beat.models import IntervalSchedule, PeriodicTask

from apps.core.models import EmailTemplate, Notification, NotificationEvent
from apps.core.notifications import EVENTS, plain_context, render_title
from apps.core.permissions import ROLE_MODEL_PERMISSIONS, Role, UserLike, is_active_user
from apps.core.selectors import get_own_notification, user_notifications
from apps.core.tasks import send_notification_email


@dataclass
class BootstrapResult:
    """What one bootstrap section created and found (CFG-02)."""

    created: int = 0
    existing: int = 0
    notes: list[str] = field(default_factory=list)
    extra: dict[str, int] = field(default_factory=dict)


def _table_permissions(role: Role) -> list[Permission]:
    wanted = {
        (label.split(".")[0], f"{action}_{label.split('.')[1]}")
        for label, actions in ROLE_MODEL_PERMISSIONS[role].items()
        for action in actions
    }
    found = [
        perm
        for perm in Permission.objects.select_related("content_type").filter(
            codename__in={codename for _app, codename in wanted}
        )
        if (perm.content_type.app_label, perm.codename) in wanted
    ]
    missing = wanted - {(perm.content_type.app_label, perm.codename) for perm in found}
    if missing:
        names = ", ".join(sorted(f"{app}.{codename}" for app, codename in missing))
        raise ImproperlyConfigured(f"ROLE_MODEL_PERMISSIONS names unknown permissions: {names}")
    return found


@transaction.atomic
def ensure_role_groups() -> BootstrapResult:
    """Create the five role groups and add the permissions of the table they lack.

    Permissions are only added, never removed: an administrator may have granted more.
    """
    result = BootstrapResult(extra={"permissions": 0})
    for role in Role:
        group, created = Group.objects.get_or_create(name=role.value)
        if created:
            result.created += 1
        else:
            result.existing += 1
        current = set(group.permissions.values_list("pk", flat=True))
        to_add = [perm for perm in _table_permissions(role) if perm.pk not in current]
        group.permissions.add(*to_add)
        result.extra["permissions"] += len(to_add)
    return result


# --- Notifications (NOT-01; spec 10.4) ----------------------------------------------------------


class Linkable(Protocol):
    """What a notification points to: any model with ``get_absolute_url``."""

    def get_absolute_url(self) -> str: ...


def _recipients(recipients: Iterable[UserLike], by: UserLike | None) -> list[UserLike]:
    """Active recipients without duplicates and without ``by``, in the given order."""
    by_pk = getattr(by, "pk", None)
    seen: set[int] = set()
    kept: list[UserLike] = []
    for user in recipients:
        if user is None or user.pk in seen or user.pk == by_pk or not is_active_user(user):
            continue
        seen.add(user.pk)
        kept.append(user)
    return kept


@transaction.atomic
def notify(
    recipients: Iterable[UserLike],
    event: NotificationEvent | str,
    target: Linkable,
    by: UserLike | None,
    context: Mapping[str, Any],
    *,
    email: bool = True,
) -> list[Notification]:
    """NOT-01, spec 10.4: one notification per recipient, in the bell and by email.

    - Never to ``by`` (nobody is told about their own action), never to inactive users, and
      once per person even if they come twice.
    - ``url``: ``target.get_absolute_url()``; ``context``: plain-text variables of the title
      and the mail template (``apps.core.notifications``).
    - Email: queued after the commit (spec 7.3 rule 2), only when ``email`` is true and the
      recipient keeps "Avisos por correo" on. ``email=False`` leaves only the bell (e.g. the
      requester already got the solution note by email, T46).
    """
    event = NotificationEvent(event)
    people = _recipients(recipients, by)
    if not people:
        return []
    url = target.get_absolute_url()
    stored: dict[str, Any] = plain_context(context)
    title = render_title(event, stored)
    now = timezone.now()
    created = Notification.objects.bulk_create(
        Notification(
            recipient=user, event=event, title=title, url=url, context=stored, created_at=now
        )
        for user in people
    )
    if email:
        for notification, user in zip(created, people, strict=True):
            if getattr(user, "email_notifications", True):
                transaction.on_commit(partial(send_notification_email.delay, notification.pk))
    return created


@transaction.atomic
def mark_read(user: UserLike, pk: int) -> Notification:
    """NOT-01: mark one of ``user``'s notifications as read (once: the first time stays).

    Another person's notification raises ``Http404``.
    """
    notification = get_own_notification(user, pk)
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=["read_at"])
    return notification


@transaction.atomic
def mark_all_read(user: UserLike) -> int:
    """NOT-01 "Marcar todas como leídas": only ``user``'s unread ones. Returns how many."""
    return user_notifications(user).filter(read_at__isnull=True).update(read_at=timezone.now())


@transaction.atomic
def ensure_notification_templates() -> BootstrapResult:
    """Bootstrap step (spec 14.3): create the mail template of every notification event that
    lacks one, from the defaults of ``apps.core.notifications.EVENTS``. Existing templates
    (perhaps edited by the Administrador) are never changed or reactivated."""
    result = BootstrapResult()
    existing = set(EmailTemplate.objects.values_list("code", flat=True))
    for code, definition in EVENTS.items():
        if code in existing:
            result.existing += 1
            continue
        EmailTemplate.objects.create(
            code=code,
            name=str(definition.name),
            # Stripped like the admin form strips them, so saving unchanged texts there
            # does not report them as changed.
            subject=str(definition.subject).strip(),
            body_text=str(definition.body_text).strip(),
            body_html=str(definition.body_html).strip(),
        )
        result.created += 1
    return result


def ensure_interval_tasks(specs: Sequence[tuple[str, str, int, str]]) -> BootstrapResult:
    """Create the missing beat entries of ``specs`` (name, task, every, period) by name;
    never change an existing entry (an administrator may have adjusted it). Spec 10.2."""
    result = BootstrapResult()
    for name, task, every, period in specs:
        if PeriodicTask.objects.filter(name=name).exists():
            result.existing += 1
            continue
        interval, _created = IntervalSchedule.objects.get_or_create(every=every, period=period)
        PeriodicTask.objects.create(name=name, task=task, interval=interval)
        result.created += 1
    return result
