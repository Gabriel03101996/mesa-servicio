"""Permission rules of the accounts app (spec 3: USR row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, is_active_user, register_rule

LIST_USERS = "accounts.list_users"
CREATE_USER = "accounts.create_user"
EDIT_USER = "accounts.edit_user"
DEACTIVATE_USER = "accounts.deactivate_user"
RESET_MFA = "accounts.reset_mfa"
EDIT_OWN_PROFILE = "accounts.edit_own_profile"


def can_list_users(user: UserLike, obj: Any = None) -> bool:
    """USR-06: Administrador (C L E D) and Coordinador (L) read the user list."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def can_create_user(user: UserLike, obj: Any = None) -> bool:
    """USR-01: only the Administrador creates users (Coordinador only reads, spec 3)."""
    return has_role(user, Role.ADMINISTRADOR)


def can_edit_user(user: UserLike, obj: Any = None) -> bool:
    """USR-02: only the Administrador edits users and resends their activation link."""
    return has_role(user, Role.ADMINISTRADOR)


def can_deactivate_user(user: UserLike, obj: Any = None) -> bool:
    """USR-03: only the Administrador deactivates and reactivates users (D of spec 3)."""
    return has_role(user, Role.ADMINISTRADOR)


def can_reset_mfa(user: UserLike, obj: Any = None) -> bool:
    """USR-04: an Administrador forces another user to enroll MFA again.

    Never their own (from the application nobody resets their own second factor) and never a
    superuser's (managed outside the application, like USR-03): for those, ``reset_mfa``.
    """
    if not has_role(user, Role.ADMINISTRADOR):
        return False
    if obj is None:
        return True
    return obj.pk != user.pk and not obj.is_superuser


def can_edit_own_profile(user: UserLike, obj: Any = None) -> bool:
    """NOT-01: every active user keeps their own preferences ("Mi perfil")."""
    return is_active_user(user)


def register_rules() -> None:
    register_rule(LIST_USERS, can_list_users)
    register_rule(CREATE_USER, can_create_user)
    register_rule(EDIT_USER, can_edit_user)
    register_rule(DEACTIVATE_USER, can_deactivate_user)
    register_rule(RESET_MFA, can_reset_mfa)
    register_rule(EDIT_OWN_PROFILE, can_edit_own_profile)
