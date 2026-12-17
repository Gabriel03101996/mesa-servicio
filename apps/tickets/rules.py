"""Permission rules of the tickets app (spec 3: TKT row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule
from apps.tickets.selectors import visible_tickets

CREATE_TICKET = "tickets.create_ticket"
VIEW_TICKET = "tickets.view_ticket"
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


def register_rules() -> None:
    register_rule(CREATE_TICKET, can_create_ticket)
    register_rule(CREATE_FOR_OTHERS, can_create_for_others)
    register_rule(VIEW_TICKET, can_view_ticket)
