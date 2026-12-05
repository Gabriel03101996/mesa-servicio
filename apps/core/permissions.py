"""Centralized permissions (spec 3 and 7.3 rule 5).

Every access decision goes through ``can()``. Modules register one rule per action with
``register_rule``; an action without a rule is denied.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import models
from django.http import HttpRequest, HttpResponse
from django.utils.translation import gettext_lazy as _

type UserLike = Any  # AbstractBaseUser | AnonymousUser; core must not import accounts
type Rule = Callable[[Any, Any], bool]

_ROLE_CACHE_ATTR = "_role_names_cache"
_RULES: dict[str, Rule] = {}


class Role(models.TextChoices):
    """The five fixed roles (spec 3). Values are the Django group names."""

    ADMINISTRADOR = "Administrador", _("Administrador")
    COORDINADOR = "Coordinador", _("Coordinador")
    AGENTE = "Agente", _("Agente")
    SOLICITANTE = "Solicitante", _("Solicitante")
    CONSULTA = "Consulta", _("Consulta")


def is_active_user(user: UserLike) -> bool:
    """True for an authenticated, active user (anonymous and inactive users are not)."""
    return (
        user is not None
        and not isinstance(user, AnonymousUser)
        and bool(getattr(user, "is_authenticated", False))
        and bool(getattr(user, "is_active", False))
    )


def is_active_superuser(user: UserLike) -> bool:
    """True for an authenticated, active superuser: they pass every check."""
    return is_active_user(user) and bool(getattr(user, "is_superuser", False))


def has_role(user: UserLike, *roles: str) -> bool:
    """True if ``user`` belongs to any of ``roles`` (group membership).

    Group names are read once and cached on the user instance, so a request (one
    ``request.user`` object) hits the database a single time. The cache does not see
    group changes made later in the same request.
    """
    if not roles or not is_active_user(user):
        return False
    names: frozenset[str] | None = getattr(user, _ROLE_CACHE_ATTR, None)
    if names is None:
        names = frozenset(user.groups.values_list("name", flat=True))
        setattr(user, _ROLE_CACHE_ATTR, names)
    return any(str(role) in names for role in roles)


def register_rule(action: str, func: Rule) -> None:
    """Register ``func(user, obj) -> bool`` as the rule for ``action``."""
    if action in _RULES:
        raise ImproperlyConfigured(f"A permission rule for {action!r} is already registered.")
    _RULES[action] = func


def can(user: UserLike, action: str, obj: Any = None) -> bool:
    """Deny by default. Anonymous/inactive: False. Active superuser: True."""
    if not is_active_user(user):
        return False
    if is_active_superuser(user):
        return True
    rule = _RULES.get(action)
    if rule is None:
        return False
    return bool(rule(user, obj))


def ensure_can(user: UserLike, action: str, obj: Any = None) -> None:
    """Raise Django's ``PermissionDenied`` (HTTP 403) unless ``can()`` allows."""
    if not can(user, action, obj):
        raise PermissionDenied(_("No tiene permiso para realizar esta acción."))


def permission_required(
    action: str,
    get_object: Callable[..., Any] | None = None,
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """View decorator: 403 unless ``can(request.user, action, obj)``.

    ``get_object(request, *args, **kwargs)`` supplies the object for object rules.
    """

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @wraps(view)
        def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            obj = get_object(request, *args, **kwargs) if get_object else None
            ensure_can(request.user, action, obj)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


class PermissionRequiredMixin:
    """Class-based view mixin: 403 unless ``can(user, permission_action, obj)``."""

    permission_action: str = ""

    def get_permission_object(self) -> Any:
        return None

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not self.permission_action:
            raise ImproperlyConfigured(f"{type(self).__name__} must set permission_action.")
        # Views set args/kwargs in setup(); make them available for get_permission_object.
        ensure_can(request.user, self.permission_action, self.get_permission_object())
        return super().dispatch(request, *args, **kwargs)  # type: ignore[misc, no-any-return]
