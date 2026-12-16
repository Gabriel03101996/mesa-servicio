"""Permission rules of the staff app (spec 3: PER row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule

LIST_MEMBERS = "staff.list_members"
CREATE_MEMBER = "staff.create_member"
EDIT_MEMBER = "staff.edit_member"
VIEW_SENSITIVE = "staff.view_sensitive"
MANAGE_ABSENCES = "staff.manage_absences"


def can_list_members(user: UserLike, obj: Any = None) -> bool:
    """PER-03: Administrador, Coordinador and Agente see the directory and the records."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE)


def can_create_member(user: UserLike, obj: Any = None) -> bool:
    """PER-01: Administrador (C L E D) and Coordinador (C L E) create staff records."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def can_edit_member(user: UserLike, obj: Any = None) -> bool:
    """PER-01: Administrador and Coordinador edit staff records."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def can_view_sensitive(user: UserLike, obj: Any = None) -> bool:
    """PER-05: document and personal phone only for Administrador and Coordinador."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def can_manage_absences(user: UserLike, obj: Any = None) -> bool:
    """PER-02: Administrador and Coordinador register and cancel absences."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def register_rules() -> None:
    register_rule(LIST_MEMBERS, can_list_members)
    register_rule(CREATE_MEMBER, can_create_member)
    register_rule(EDIT_MEMBER, can_edit_member)
    register_rule(VIEW_SENSITIVE, can_view_sensitive)
    register_rule(MANAGE_ABSENCES, can_manage_absences)
