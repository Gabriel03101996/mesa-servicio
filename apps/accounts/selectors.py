"""Read queries of the accounts app (spec 7.3: selectors read, services write)."""

from __future__ import annotations

from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX
from django.db import models
from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet
from django.utils.http import urlsafe_base64_decode
from django.utils.translation import gettext_lazy as _
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.contracts.models import Entity

from .models import Contact, User, UserManager


class UserStatus(models.TextChoices):
    """Status shown in the user list (USR-01, USR-06); derived, not stored."""

    ACTIVE = "activos", _("Activo")
    PENDING = "pendientes", _("Pendiente de activación")
    INACTIVE = "desactivados", _("Desactivado")


# A user created by create_user has an unusable password until they follow the link (USR-01).
_PENDING = Q(password__startswith=UNUSABLE_PASSWORD_PREFIX)
STATUS_FILTERS: dict[str, Q] = {
    UserStatus.ACTIVE: Q(is_active=True) & ~_PENDING,
    UserStatus.PENDING: Q(is_active=True) & _PENDING,
    UserStatus.INACTIVE: Q(is_active=False),
}


def user_status(user: User) -> UserStatus:
    """Activo, Pendiente de activación (no usable password yet) or Desactivado."""
    if not user.is_active:
        return UserStatus.INACTIVE
    if not user.has_usable_password():
        return UserStatus.PENDING
    return UserStatus.ACTIVE


def is_pending_activation(user: User) -> bool:
    return user_status(user) == UserStatus.PENDING


def is_reset_eligible(user: User) -> bool:
    """USR-05: whether ``user`` may receive and use a password reset link.

    Active users with a password and users still pending activation may; deactivated users
    and superusers without a usable password (managed outside the application) may not.
    """
    return user.is_active and (user.has_usable_password() or not user.is_superuser)


def find_user_by_email(email: str) -> User | None:
    """The user with ``email``, ignoring case (emails are unique without case, USR-01)."""
    return User.objects.filter(email__iexact=UserManager.normalize_email(email)).first()


def list_users(
    *,
    search: str = "",
    role: str = "",
    status: str = "",
    entity_id: int | None = None,
) -> QuerySet[User]:
    """USR-06: users filtered by role, status and entity, searched by name or email.

    ``status`` is a ``UserStatus`` value (empty: all). The search ignores case and accents
    (PostgreSQL unaccent) and treats ``%`` and ``_`` literally. The entity filter matches the
    Solicitante's entity and the Consulta user's consult entities, each user once. The query
    count does not grow with the rows (RNF-02).
    """
    users = User.objects.select_related("entity").prefetch_related(
        Prefetch("consult_entities", queryset=Entity.objects.order_by("name", "pk"))
    )
    search = search.strip()
    if search:
        users = users.filter(
            Q(full_name__unaccent__icontains=search) | Q(email__unaccent__icontains=search)
        )
    if role:
        users = users.filter(role=role)
    if status in STATUS_FILTERS:
        users = users.filter(STATUS_FILTERS[status])
    if entity_id is not None:
        consults = User.consult_entities.through.objects.filter(
            user_id=OuterRef("pk"), entity_id=entity_id
        )
        users = users.filter(Q(entity_id=entity_id) | Q(Exists(consults)))
    return users.order_by("full_name", "pk")


def user_from_uidb64(uidb64: str) -> User | None:
    """The user of an activation or reset link, or None for any malformed or unknown id."""
    try:
        pk = int(urlsafe_base64_decode(uidb64).decode())
    except (ValueError, TypeError, OverflowError, UnicodeDecodeError):
        return None
    return User.objects.filter(pk=pk).first()


def has_confirmed_mfa(user: User) -> bool:
    """USR-04: True if ``user`` finished the MFA enrollment (a confirmed TOTP device)."""
    return bool(TOTPDevice.objects.filter(user=user, confirmed=True).exists())


CONTACT_SEARCH_LIMIT = 10
CONTACT_SEARCH_MIN_LENGTH = 2


def search_contacts(text: str, limit: int = CONTACT_SEARCH_LIMIT) -> QuerySet[Contact]:
    """TKT-01: active contacts whose email or name contains ``text`` (case and accents ignored).

    Fewer than ``CONTACT_SEARCH_MIN_LENGTH`` characters return nothing, so that typing one
    letter does not list the whole directory.
    """
    text = text.strip()
    if len(text) < CONTACT_SEARCH_MIN_LENGTH:
        return Contact.objects.none()
    return (
        Contact.objects.filter(is_active=True)
        .filter(Q(email__unaccent__icontains=text) | Q(name__unaccent__icontains=text))
        .select_related("entity")
        .order_by("name", "pk")[:limit]
    )
