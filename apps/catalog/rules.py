"""Permission rules of the ITIL configuration (spec 3 "Configuración ITIL", 7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule

VIEW_ITIL_CONFIG = "catalog.view_itil_config"


def can_view_itil_config(user: UserLike, obj: Any = None) -> bool:
    """Spec 3: Administrador (C L E D) and Coordinador (L E) use the ITIL configuration, which
    lives in the technical panel /admin/ with the model permissions of their role group."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def register_rules() -> None:
    register_rule(VIEW_ITIL_CONFIG, can_view_itil_config)
