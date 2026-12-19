"""Core read queries (spec 7.3): the notifications of the bell (NOT-01).

Every query is filtered by the recipient: nobody reads another person's notifications, and
an id that is not theirs answers like a missing one (404), so ids cannot be probed.
"""

from __future__ import annotations

from django.db.models import QuerySet
from django.http import Http404

from apps.core.models import Notification
from apps.core.permissions import UserLike, is_active_user

MENU_SIZE = 10  # NOT-01: latest notifications in the bell's menu


def user_notifications(user: UserLike) -> QuerySet[Notification]:
    """Notifications of ``user``, newest first. None for anonymous or inactive users."""
    if not is_active_user(user):
        return Notification.objects.none()
    return Notification.objects.filter(recipient_id=user.pk).order_by("-created_at", "-id")


def unread_count(user: UserLike) -> int:
    return user_notifications(user).filter(read_at__isnull=True).count()


def latest_notifications(user: UserLike, limit: int = MENU_SIZE) -> list[Notification]:
    return list(user_notifications(user)[:limit])


def get_own_notification(user: UserLike, pk: int) -> Notification:
    """The notification ``pk`` of ``user``; ``Http404`` if it does not exist or is not theirs."""
    notification = user_notifications(user).filter(pk=pk).first()
    if notification is None:
        raise Http404
    return notification
