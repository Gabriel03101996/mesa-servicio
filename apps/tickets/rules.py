"""Permission rules of the tickets app (spec 3: TKT row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule
from apps.tickets.models import OPEN_STATUSES
from apps.tickets.selectors import is_group_member, visible_tickets

CREATE_TICKET = "tickets.create_ticket"
VIEW_TICKET = "tickets.view_ticket"
# TKT-08: save, apply and delete one's own filters of the ticket list.
SAVE_FILTERS = "tickets.save_filters"
# Full creation form: pick any requester, impact, urgency, category and channel (TKT-01).
CREATE_FOR_OTHERS = "tickets.create_for_others"
# TKT-03 (spec 3, row "TKT Reasignar a otro grupo").
TAKE_TICKET = "tickets.take"
ASSIGN_TICKET = "tickets.assign"
ESCALATE_TICKET = "tickets.escalate"

STAFF_ROLES: tuple[Role, ...] = (Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE)
MANAGER_ROLES: tuple[Role, ...] = (Role.ADMINISTRADOR, Role.COORDINADOR)

CREATOR_ROLES: tuple[Role, ...] = (
    Role.ADMINISTRADOR,
    Role.COORDINADOR,
    Role.AGENTE,
    Role.SOLICITANTE,
)


def can_create_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-01: every role except Consulta creates tickets."""
    return has_role(user, *CREATOR_ROLES)


def can_create_for_others(user: UserLike, obj: Any = None) -> bool:
    """TKT-01: the support staff fill the full form; a Solicitante only opens their own."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE)


def can_view_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-02: read a ticket. Without object: whether the user reads any ticket at all.

    With a ticket: the visibility of ``apps.tickets.selectors.ticket_visibility_q``.
    """
    if obj is None:
        return has_role(user, *Role)
    return visible_tickets(user).filter(pk=obj.pk).exists()


def can_save_filters(user: UserLike, obj: Any = None) -> bool:
    """TKT-08: the support staff and Consulta save filters; a Solicitante has one tab only.

    With a saved filter: only its owner.
    """
    if not has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE, Role.CONSULTA):
        return False
    return obj is None or obj.user_id == user.pk


def _is_open(ticket: Any) -> bool:
    return ticket.status in OPEN_STATUSES


def can_take_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-03: the support staff take tickets. With a ticket: open, without agent and of a
    group the user belongs to. Being available today is checked by the service."""
    if not has_role(user, *STAFF_ROLES):
        return False
    if obj is None:
        return True
    return _is_open(obj) and obj.assignee_id is None and is_group_member(user, obj.group_id)


def can_assign_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-03: Coordinador and Administrador assign any open ticket to any group."""
    if not has_role(user, *MANAGER_ROLES):
        return False
    return obj is None or _is_open(obj)


def can_escalate_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-03, spec 3 "Solo escalar": Coordinador and Administrador escalate any open
    ticket; an Agente an open ticket with a group, which they see and of whose group they
    are a member or whose agent they are. The target level is checked by the service."""
    if has_role(user, *MANAGER_ROLES):
        return obj is None or _is_open(obj)
    if not has_role(user, Role.AGENTE):
        return False
    if obj is None:
        return True
    return (
        _is_open(obj)
        and obj.group_id is not None
        and (obj.assignee_id == user.pk or is_group_member(user, obj.group_id))
        and can_view_ticket(user, obj)
    )


def register_rules() -> None:
    register_rule(CREATE_TICKET, can_create_ticket)
    register_rule(CREATE_FOR_OTHERS, can_create_for_others)
    register_rule(VIEW_TICKET, can_view_ticket)
    register_rule(SAVE_FILTERS, can_save_filters)
    register_rule(TAKE_TICKET, can_take_ticket)
    register_rule(ASSIGN_TICKET, can_assign_ticket)
    register_rule(ESCALATE_TICKET, can_escalate_ticket)
