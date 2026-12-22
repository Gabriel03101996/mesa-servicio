"""Read queries of the support mailbox (MAIL-01)."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.accounts.models import User
from apps.core.permissions import Role
from apps.mailintake.models import Mailbox


def get_mailbox() -> Mailbox | None:
    """The mailbox configured in Administración: the active one, or else the first one."""
    return (
        Mailbox.objects.select_related("default_ticket_type").order_by("-is_active", "id").first()
    )


def get_active_mailbox() -> Mailbox | None:
    """The mailbox that ``poll_mailbox`` reads (at most one is active)."""
    return Mailbox.objects.filter(is_active=True).first()


def mailbox_alert_recipients() -> QuerySet[User]:
    """Spec 10.4 "Fallo de lectura de buzón": the active Administradores."""
    return User.objects.filter(role=Role.ADMINISTRADOR, is_active=True).order_by("id")
