"""Ticket read queries: visibility, priority preview and SLA indicators (TKT-01, TKT-02, TKT-07).

``ticket_visibility_q`` is the single statement of who sees which ticket (spec 3); the
``tickets.view_ticket`` rule evaluates it through ``visible_tickets``, so the rule and the
lists of T43 cannot drift apart.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Literal

from django.db.models import Q, QuerySet
from django.http import Http404
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from apps.accounts.models import User
from apps.catalog.models import Category, ItilClass, Priority, TicketType
from apps.catalog.selectors import calculate_priority, get_schedule, get_sla_target
from apps.core.business_time import business_minutes_between
from apps.core.permissions import Role, UserLike, has_role, is_active_superuser, is_active_user
from apps.staff.models import SupportGroup
from apps.tickets.models import FINAL_STATUSES, Ticket, TicketStatusChange

# --- Visibility (spec 3) ----------------------------------------------------------------------


def ticket_visibility_q(user: UserLike) -> Q | None:
    """Filter of the tickets ``user`` may read; ``None`` means all of them.

    Administrador and Coordinador: all. Agente: those of their support groups
    (``StaffMember.groups``), those assigned to them and those they created. Solicitante:
    those whose requester is their Contact. Consulta: those of their consult entities.
    Anyone else (anonymous, inactive, without role): an always-false filter.
    """
    if is_active_superuser(user) or has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR):
        return None
    nothing = Q(pk__in=[])
    if not is_active_user(user):
        return nothing
    if has_role(user, Role.AGENTE):
        own_groups = SupportGroup.objects.filter(members__user_id=user.pk).values("pk")
        return Q(group_id__in=own_groups) | Q(assignee_id=user.pk) | Q(created_by_id=user.pk)
    if has_role(user, Role.SOLICITANTE):
        return Q(requester__user_id=user.pk)
    if has_role(user, Role.CONSULTA):
        consulted = User.consult_entities.through.objects.filter(user_id=user.pk).values(
            "entity_id"
        )
        return Q(entity_id__in=consulted)
    return nothing


def visible_tickets(user: UserLike) -> QuerySet[Ticket]:
    """Tickets ``user`` may read (spec 3), with the relations the screens show."""
    tickets = Ticket.objects.select_related(
        "ticket_type", "requester", "entity", "category__parent__service", "group", "assignee"
    )
    condition = ticket_visibility_q(user)
    return tickets if condition is None else tickets.filter(condition)


def get_visible_ticket(user: UserLike, number: str) -> Ticket:
    """The ticket ``number`` if ``user`` may read it; ``Http404`` otherwise.

    A ticket that exists but is not visible answers exactly like one that does not exist,
    so its number cannot be probed (IDOR, TKT-02).
    """
    ticket = visible_tickets(user).filter(number=number).first()
    if ticket is None:
        raise Http404
    return ticket


def ticket_status_history(ticket: Ticket) -> QuerySet[TicketStatusChange]:
    """State changes of ``ticket`` in chronological order (spec 8.2)."""
    return ticket.status_changes.select_related("changed_by").order_by("changed_at", "id")


# --- Priority (spec 2.1, 2.3; TKT-02) --------------------------------------------------------


def resolve_priority(
    ticket_type: TicketType, impact: str, urgency: str, category: Category | None
) -> Priority:
    """Priority of a new ticket (spec 2.1).

    Incidente: the impact x urgency matrix. Solicitud de servicio: the default priority of
    the category or, if empty, of its parent category; without one, the matrix.
    """
    if ticket_type.itil_class == ItilClass.SERVICE_REQUEST and category is not None:
        for level in (category, category.parent):
            if level is not None and level.default_priority:
                return Priority(level.default_priority)
    return calculate_priority(impact, urgency)


# --- SLA indicator (spec 6.5; TKT-07) --------------------------------------------------------

SlaState = Literal["ok", "warning", "breached", "paused"]
SlaKind = Literal["response", "resolution"]
WARNING_FRACTION = 0.25  # amber with 25 % or less of the target left (TKT-07)


@dataclass(frozen=True)
class SlaIndicator:
    """What ``components/sla_badge.html`` shows for one deadline."""

    state: SlaState
    remaining: str
    due: dt.datetime


def _duration_text(minutes: int) -> str:
    """ "2 h 30 min", "45 min", "3 h" in business time."""
    hours, mins = divmod(max(minutes, 0), 60)
    if hours and mins:
        return _("%(hours)d h %(minutes)d min") % {"hours": hours, "minutes": mins}
    if hours:
        return _("%(hours)d h") % {"hours": hours}
    return ngettext("%(minutes)d min", "%(minutes)d min", mins) % {"minutes": mins}


def sla_indicator(
    ticket: Ticket, kind: SlaKind, now: dt.datetime | None = None
) -> SlaIndicator | None:
    """State and remaining business time of the response or resolution deadline.

    ``None`` when the deadline no longer runs: response already given, or ticket closed or
    cancelled. The response clock never pauses (spec 10.3 rule 3); the resolution clock is
    paused while ``sla_paused_at`` is set (En espera, Resuelto). Breached once the deadline
    passed or the breach flag is set (rule 6). Amber with 25 % or less of the target left.
    """
    if ticket.status in FINAL_STATUSES:
        return None
    if kind == "response":
        if ticket.first_response_at is not None:
            return None
        due, breached, paused_at = ticket.response_due, ticket.response_breached, None
    else:
        due, breached, paused_at = (
            ticket.resolution_due,
            ticket.resolution_breached,
            ticket.sla_paused_at,
        )
    now = now or timezone.now()
    reference = paused_at or now
    if breached or due <= reference:
        moment = date_format(timezone.localtime(due), "d/m/Y H:i")
        return SlaIndicator("breached", _("Venció el %(moment)s") % {"moment": moment}, due)

    target = get_sla_target(ticket.priority)
    schedule = get_schedule(target.calendar)
    left = business_minutes_between(reference, due, schedule)
    duration = _duration_text(left)
    if paused_at is not None:
        return SlaIndicator("paused", _("Quedan %(time)s") % {"time": duration}, due)
    total = target.response_minutes if kind == "response" else target.resolution_minutes
    state: SlaState = "warning" if left <= total * WARNING_FRACTION else "ok"
    return SlaIndicator(state, _("Vence en %(time)s") % {"time": duration}, due)
