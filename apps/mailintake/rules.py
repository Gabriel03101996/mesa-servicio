"""Permission rules of the support mailbox (spec 3 "MAIL Configurar buzones", 7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule

VIEW_MAILBOX = "mailintake.view_mailbox"
MANAGE_MAILBOX = "mailintake.manage_mailbox"


def can_view_mailbox(user: UserLike, obj: Any = None) -> bool:
    """MAIL-01: Administrador (C L E D) and Coordinador (L) see the mailbox and its state."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def can_manage_mailbox(user: UserLike, obj: Any = None) -> bool:
    """MAIL-01: only the Administrador configures the mailbox and tests the connection."""
    return has_role(user, Role.ADMINISTRADOR)


def register_rules() -> None:
    register_rule(VIEW_MAILBOX, can_view_mailbox)
    register_rule(MANAGE_MAILBOX, can_manage_mailbox)
