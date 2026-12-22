"""Main navigation: the single place that says who sees each menu entry (spec 6.2).

Visibility is decided with ``has_role`` from ``apps.core.permissions`` (spec 7.3 rule 5).
Entries whose screen does not exist yet have ``url_name=None`` and render disabled.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.core.permissions import (
    Role,
    UserLike,
    can,
    has_role,
    is_active_superuser,
    is_active_user,
)

ADMIN, COORD, AGENT, REQUESTER, VIEWER = (
    Role.ADMINISTRADOR,
    Role.COORDINADOR,
    Role.AGENTE,
    Role.SOLICITANTE,
    Role.CONSULTA,
)


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str | Promise
    url_name: str | None
    roles: tuple[Role, ...]


# Spec 6.2: eight entries in this order.
MENU: tuple[NavItem, ...] = (
    NavItem("home", _("Inicio"), "home", (ADMIN, COORD, AGENT, VIEWER)),
    NavItem("tickets", _("Tickets"), "tickets:list", (ADMIN, COORD, AGENT, REQUESTER, VIEWER)),
    NavItem("tasks", _("Tareas"), None, (ADMIN, COORD, AGENT, VIEWER)),
    NavItem("agenda", _("Agenda"), None, (ADMIN, COORD, AGENT, VIEWER)),
    NavItem("contracts", _("Contratos"), None, (ADMIN, COORD, AGENT, VIEWER)),
    NavItem("staff", _("Personal"), "staff:member_list", (ADMIN, COORD, AGENT)),
    NavItem("reports", _("Reportes"), None, (ADMIN, COORD, AGENT, VIEWER)),
    NavItem("admin", _("Administración"), "accounts:user_list", (ADMIN, COORD)),
)

# Tabs of the Administración section, in this order (spec 6.2, 9.1 "Administración → Buzones").
ADMIN_TABS: tuple[NavItem, ...] = (
    NavItem("users", _("Usuarios"), "accounts:user_list", (ADMIN, COORD)),
    NavItem("mailbox", _("Buzón de soporte"), "mailintake:mailbox", (ADMIN, COORD)),  # MAIL-01
)

# Action of the rule registered by apps.tickets (core cannot import it, 7.3 rule 4).
CREATE_TICKET_ACTION = "tickets.create_ticket"

# An authenticated user without any role sees only these entries.
ROLELESS_KEYS: frozenset[str] = frozenset({"home"})

ALL_ROLES: tuple[Role, ...] = tuple(Role)


def visible_items(user: UserLike) -> list[NavItem]:
    """Menu entries ``user`` may see, in menu order. Anonymous or inactive: none."""
    if is_active_superuser(user):
        return list(MENU)
    if not is_active_user(user):
        return []
    if not has_role(user, *ALL_ROLES):
        return [item for item in MENU if item.key in ROLELESS_KEYS]
    return [item for item in MENU if has_role(user, *item.roles)]


def visible_admin_tabs(user: UserLike) -> list[NavItem]:
    """Tabs of Administración that ``user`` may see. Anonymous, inactive or roleless: none."""
    if is_active_superuser(user):
        return list(ADMIN_TABS)
    return [item for item in ADMIN_TABS if has_role(user, *item.roles)]


def can_create_ticket(user: UserLike) -> bool:
    """Whether the "Nuevo ticket" button is shown: the ``tickets.create_ticket`` rule (TKT-01)."""
    return can(user, CREATE_TICKET_ACTION)
