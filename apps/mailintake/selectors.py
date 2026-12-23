"""Read queries of the support mailbox and its inbound emails (MAIL-01, MAIL-02)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from django.db.models import Count, Q, QuerySet
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.accounts.models import User
from apps.core.admin_home import SectionStatus
from apps.core.permissions import Role
from apps.mailintake.models import InboundEmail, InboundStatus, Mailbox

# Spec 9.1: the state turns red on the third failed reading in a row.
FAILURES_BEFORE_ALERT = 3
FAILED_INBOUND_LIMIT = 20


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


@dataclass(frozen=True)
class InboundSummary:
    """What the mailbox page shows of the processing of emails (MAIL-02)."""

    pending: int
    replies: int
    failed: int
    failures: list[InboundEmail]


def inbound_summary() -> InboundSummary:
    """MAIL-02: emails waiting, answers waiting for MAIL-03 and the latest failed ones. Only
    date, sender, attempts and reason are loaded: never the subject nor the body."""
    pending = Q(status=InboundStatus.PENDING)
    failed = Q(status=InboundStatus.ERROR)
    counts = InboundEmail.objects.aggregate(
        pending=Count("pk", filter=pending & Q(is_reply=False)),
        replies=Count("pk", filter=pending & Q(is_reply=True)),
        failed=Count("pk", filter=failed),
    )
    failures = (
        InboundEmail.objects.filter(failed)
        .only("received_at", "from_address", "attempts", "reason")
        .order_by("-received_at", "-id")[:FAILED_INBOUND_LIMIT]
    )
    return InboundSummary(**counts, failures=list(failures))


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
