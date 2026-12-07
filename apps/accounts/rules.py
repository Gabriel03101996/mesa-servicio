"""Permission rules of the accounts app (spec 3: USR row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule

LIST_USERS = "accounts.list_users"


def can_list_users(user: UserLike, obj: Any = None) -> bool:
    """USR-06: Administrador (C L E D) and Coordinador (L) read the user list."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def register_rules() -> None:
    register_rule(LIST_USERS, can_list_users)
