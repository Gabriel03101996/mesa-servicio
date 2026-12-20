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

_RULES: dict[str, Rule] = {}


class Role(models.TextChoices):
    """The five fixed roles (spec 3), stored in ``User.role``.

    Values are also the names of the Django groups that carry each role's admin permissions;
    ``apps.accounts.services.assign_role`` keeps the user's group in step with the role.
    """

    ADMINISTRADOR = "Administrador", _("Administrador")
    COORDINADOR = "Coordinador", _("Coordinador")
    AGENTE = "Agente", _("Agente")
    SOLICITANTE = "Solicitante", _("Solicitante")
    CONSULTA = "Consulta", _("Consulta")


# --- Role -> Django model permissions (spec 3; loaded by the bootstrap command, CFG-02) -----
# The single source of truth for the admin permissions of each role group. Keys are
# "app_label.model" strings so that core imports no other app (7.3 rule 4). No role gets
# "delete": business records are deactivated (change), never deleted (spec 3, RNF-08).
# Extend this table when a task adds models; re-running bootstrap adds the new permissions.
_ITIL_MODELS = (
    "catalog.service",
    "catalog.category",
    "catalog.prioritymatrix",
    "catalog.slapolicy",
    "catalog.slatarget",
    "catalog.closurecode",
    "catalog.businesscalendar",
    "catalog.holiday",
    "catalog.tickettype",
    "catalog.numberingpolicy",
)
# Read-only in the admin: tickets change only through apps.tickets.workflow (spec 7.3-3).
_TICKET_MODELS = (
    "tickets.ticket",
    "tickets.ticketstatuschange",
    "tickets.ticketassignment",
    "tickets.ticketmessage",
    "tickets.ticketevent",
    "tickets.attachment",  # TKT-05: metadata only; the content never goes through the admin
)
_FULL = ("add", "change", "view")
_READ_EDIT = ("change", "view")
_READ = ("view",)

ROLE_MODEL_PERMISSIONS: dict[Role, dict[str, tuple[str, ...]]] = {
    Role.ADMINISTRADOR: {
        "accounts.user": _FULL,  # USR: C L E D (D = deactivate, a change)
        **dict.fromkeys(_ITIL_MODELS, _FULL),  # Configuración ITIL: C L E D
        **dict.fromkeys(_TICKET_MODELS, _READ),
        "core.auditevent": _READ,  # Bitácora: L X (insert-only)
        "core.emailtemplate": _READ_EDIT,  # spec 9.3: created by bootstrap, never deleted
        "auth.group": _READ,  # roles are fixed; assigned from the user form
        "django_celery_beat.periodictask": _READ,
        "django_celery_beat.crontabschedule": _READ,
    },
    Role.COORDINADOR: {
        "accounts.user": _READ,  # USR: L
        **dict.fromkeys(_ITIL_MODELS, _READ_EDIT),  # Configuración ITIL: L E
        **dict.fromkeys(_TICKET_MODELS, _READ),
        "core.auditevent": _READ,  # Bitácora: L
    },
    Role.AGENTE: {},  # no admin access
    Role.SOLICITANTE: {},
    Role.CONSULTA: {},
}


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
    """True if the role of ``user`` (``user.role``) is any of ``roles``.

    Reads the field already loaded on the user: no database query.
    """
    if not roles or not is_active_user(user):
        return False
    role = getattr(user, "role", "")
    return bool(role) and role in {str(r) for r in roles}


MFA_ROLES: frozenset[str] = frozenset({Role.ADMINISTRADOR, Role.COORDINADOR})


def requires_mfa(user: UserLike) -> bool:
    """USR-04: Administrador, Coordinador and superusers must verify a second factor (TOTP).

    Every other role is never asked for one. Anonymous and inactive users: False.
    """
    if not is_active_user(user):
        return False
    return is_active_superuser(user) or getattr(user, "role", "") in MFA_ROLES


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
