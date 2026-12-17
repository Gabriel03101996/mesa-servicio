"""Permission rules of the tickets app (spec 3: TKT row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule
from apps.tickets.selectors import visible_tickets

CREATE_TICKET = "tickets.create_ticket"
VIEW_TICKET = "tickets.view_ticket"
# TKT-08: save, apply and delete one's own filters of the ticket list.
SAVE_FILTERS = "tickets.save_filters"
# Full creation form: pick any requester, impact, urgency, category and channel (TKT-01).
CREATE_FOR_OTHERS = "tickets.create_for_others"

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


def register_rules() -> None:
    register_rule(CREATE_TICKET, can_create_ticket)
    register_rule(CREATE_FOR_OTHERS, can_create_for_others)
    register_rule(VIEW_TICKET, can_view_ticket)
    register_rule(SAVE_FILTERS, can_save_filters)
