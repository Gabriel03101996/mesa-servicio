"""Who is notified of what happens to a ticket (NOT-01; spec 10.4).

Called by ``apps.tickets.services`` inside their transaction; ``apps.core.services.notify``
stores the notices, leaves out the author (``by``) and inactive users, and queues the emails
after the commit. "Available members" of a group are those a ticket could be assigned to
today (``assignable_agents``: active, in the group, without a current absence; PER-02).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.catalog.models import Priority
from apps.core.models import NotificationEvent
from apps.core.permissions import Role
from apps.core.services import notify
from apps.staff.models import SupportGroup
from apps.tickets.models import AssignmentKind, SlaKind, Ticket
from apps.tickets.selectors import assignable_agents
from apps.tickets.workflow import AssignmentChange

E = NotificationEvent


def ticket_context(ticket: Ticket, *, internal: bool = True) -> dict[str, Any]:
    """Plain-text variables of the title and mail template (``apps.core.notifications``).

    ``internal=False`` (notices to the requester) leaves out the support group.
    """
    context: dict[str, Any] = {
        "ticket": {
            "number": ticket.number,
            "subject": ticket.subject,
            "priority": Priority(ticket.priority).label,
        },
        "solicitante": {"nombre": ticket.requester.name},
    }
    if internal:
        context["grupo"] = {"nombre": ticket.group.name if ticket.group else ""}
    return context


def group_members(group: SupportGroup | None) -> list[User]:
    """Available members of ``group`` today; nobody without a group."""
    return list(assignable_agents(group)) if group is not None else []


def notify_assignment(change: AssignmentChange, kind: AssignmentKind, by: User | None) -> None:
    """Take, assign and escalate (TKT-03; spec 10.4 "asignado a mí o a mi grupo sin agente").

    - A new agent: they are told (when they took it themselves, ``by`` is them: nobody is).
    - No agent: the available members of the group, if the ticket changed group or lost its
      agent.
    Escalations use their own event in both cases.
    """
    ticket = change.ticket
    escalated = kind == AssignmentKind.ESCALATE
    if ticket.assignee is not None:
        if ticket.assignee_id == change.from_user_id and not escalated:
            return
        event = E.TICKET_ESCALATED if escalated else E.TICKET_ASSIGNED
        notify([ticket.assignee], event, ticket, by, ticket_context(ticket))
        return
    if ticket.group_id == change.from_group_id and change.from_user_id is None:
        return
    event = E.TICKET_ESCALATED if escalated else E.TICKET_GROUP_ASSIGNED
    notify(group_members(ticket.group), event, ticket, by, ticket_context(ticket))


def notify_requester_reply(ticket: Ticket, by: User) -> None:
    """The requester answered (TKT-04): their agent or, without one, the group."""
    recipients = [ticket.assignee] if ticket.assignee is not None else group_members(ticket.group)
    notify(recipients, E.TICKET_REQUESTER_REPLY, ticket, by, ticket_context(ticket))


def notify_resolved(ticket: Ticket, by: User | None) -> None:
    """Resolved (TKT-06): the requester's account, only in the bell. The solution note was
    already emailed to them as a public reply (T46), so a second email is not sent."""
    user = ticket.requester.user
    if user is not None:
        notify(
            [user],
            E.TICKET_RESOLVED,
            ticket,
            by,
            ticket_context(ticket, internal=False),
            email=False,
        )


def became_p1(old_priority: str, new_priority: str) -> bool:
    return new_priority == Priority.P1 and old_priority != Priority.P1


def p1_recipients(ticket: Ticket) -> list[User]:
    """Spec 10.4 "Ticket P1 creado": the group's coordinator and its available members.
    Without a group, every active Coordinador, so a P1 is never left unseen."""
    return [*_coordinators(ticket), *group_members(ticket.group)]


def notify_p1(ticket: Ticket, by: User | None, *, exclude: Iterable[User | None] = ()) -> None:
    """A ticket is born P1 or becomes P1 (forced or recalculated priority)."""
    skip = {user.pk for user in exclude if user is not None}
    recipients = [user for user in p1_recipients(ticket) if user.pk not in skip]
    notify(recipients, E.TICKET_P1, ticket, by, ticket_context(ticket))


def notify_priority_forced(ticket: Ticket, old_priority: str, by: User) -> None:
    """TKT-02: the agent is told of the forced priority; if it became P1, the group too
    (without telling the agent twice)."""
    if ticket.assignee is not None:
        notify([ticket.assignee], E.TICKET_PRIORITY_FORCED, ticket, by, ticket_context(ticket))
    if became_p1(old_priority, ticket.priority):
        notify_p1(ticket, by, exclude=[ticket.assignee])


# --- SLA (SLA-01; spec 2.4, 10.4) -------------------------------------------------------------


def _sla_context(ticket: Ticket, kind: SlaKind) -> dict[str, Any]:
    target = _("primera respuesta") if kind == "response" else _("resolución")
    return {**ticket_context(ticket), "sla": {"meta": target}}


def _coordinators(ticket: Ticket) -> list[User]:
    """The coordinator of the ticket's group; without a group, every active Coordinador."""
    if ticket.group is None:
        return list(User.objects.filter(role=Role.COORDINADOR, is_active=True).order_by("pk"))
    return [ticket.group.coordinator]


def notify_sla_warning(ticket: Ticket, kind: SlaKind) -> None:
    """75 % of a target consumed: the assigned agent or, without one, the available members
    of the group (spec 10.4 "SLA al 75 %"). Sent by the system."""
    recipients = [ticket.assignee] if ticket.assignee is not None else group_members(ticket.group)
    notify(recipients, E.SLA_WARNING, ticket, None, _sla_context(ticket, kind))


def notify_sla_breached(ticket: Ticket, kind: SlaKind, by: User | None = None) -> None:
    """A target was breached: the assigned agent and the group's coordinator, the
    hierarchical escalation of spec 2.4 (spec 10.4 "SLA incumplido"). ``by`` is who caused
    it (a priority change) or ``None`` when ``check_sla`` found it; ``notify`` skips ``by``."""
    agent = [ticket.assignee] if ticket.assignee is not None else []
    notify([*agent, *_coordinators(ticket)], E.SLA_BREACHED, ticket, by, _sla_context(ticket, kind))
