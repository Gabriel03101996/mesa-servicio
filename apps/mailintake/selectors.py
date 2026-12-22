"""Read queries of the support mailbox (MAIL-01)."""

from __future__ import annotations

import datetime as dt

from django.db.models import QuerySet
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.accounts.models import User
from apps.core.admin_home import SectionStatus
from apps.core.permissions import Role
from apps.mailintake.models import Mailbox

# Spec 9.1: the state turns red on the third failed reading in a row.
FAILURES_BEFORE_ALERT = 3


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


def _when(value: dt.datetime | None) -> str:
    if value is None:
        return _("Nunca")
    return date_format(timezone.localtime(value), "d/m/Y H:i")


def mailbox_section_status() -> SectionStatus:
    """MAIL-01: state of the mailbox for its card on the Administración home page."""
    mailbox = get_mailbox()
    if mailbox is None:
        return SectionStatus(level="empty", text=gettext_lazy("Sin configurar"))
    items = (
        (gettext_lazy("Última lectura"), _when(mailbox.last_polled_at)),
        (gettext_lazy("Fallos seguidos"), str(mailbox.consecutive_failures)),
    )
    if mailbox.consecutive_failures >= FAILURES_BEFORE_ALERT:
        return SectionStatus(items=items, level="alert", text=gettext_lazy("Con fallos"))
    if not mailbox.is_active:
        return SectionStatus(items=items, level="empty", text=gettext_lazy("Inactivo"))
    return SectionStatus(items=items, level="ok", text=gettext_lazy("Funcionando"))
