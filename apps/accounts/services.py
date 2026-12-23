"""Accounts write services: users, their single role and status (USR-01..03; spec 3, 8.2, 12.5).

``User.role``, ``User.entity`` and ``User.consult_entities`` are written only here. The
role's Django group and ``is_staff`` follow the role, so the admin permissions of
``ROLE_MODEL_PERMISSIONS`` always match ``User.role``.

A user created from the application has no usable password: the activation email
(``tasks.send_activation_email``, queued after commit) lets them choose one (USR-01).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from axes.handlers.proxy import AxesProxyHandler
from axes.utils import reset as reset_lockout_counter
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.auth.signals import user_login_failed
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django_otp import login as otp_login
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import Contact, User, UserManager
from apps.accounts.rules import (
    CREATE_USER,
    DEACTIVATE_USER,
    EDIT_OWN_PROFILE,
    EDIT_USER,
    RESET_MFA,
)
from apps.accounts.selectors import find_user_by_email, is_pending_activation, is_reset_eligible
from apps.accounts.tasks import send_activation_email, send_password_reset_email
from apps.accounts.tokens import password_reset_token_generator
from apps.contracts.models import Entity
from apps.contracts.selectors import entity_for_email
from apps.core.audit import record_event
from apps.core.events import USER_DEACTIVATED, publish
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction
from apps.core.permissions import Role, ensure_can

DUPLICATE_EMAIL_MESSAGE = _("Ya existe un usuario con este correo")  # USR-01, exact text
INVALID_LINK_MESSAGE = _("El enlace no es válido o ya venció. Pida al administrador uno nuevo.")
INVALID_RESET_LINK_MESSAGE = _("El enlace no es válido o ya venció. Pida uno nuevo.")  # USR-05

STAFF_ROLES: frozenset[str] = frozenset({Role.ADMINISTRADOR, Role.COORDINADOR})


def validate_role_data(
    role: str,
    entity: Entity | None,
    consult_entities: Iterable[Entity] | None,
) -> tuple[Entity | None, list[Entity]]:
    """Check the role and the entities it needs; return them normalized (spec 8.2)."""
    if role not in Role.values:
        raise ValidationError(_("El rol no es válido."), code="invalid_role")
    consult = list(consult_entities or [])
    if role == Role.SOLICITANTE:
        if entity is None:
            raise ValidationError(_("Un Solicitante debe tener entidad."), code="entity_required")
        if not entity.is_active:
            raise ValidationError(_("La entidad está inactiva."), code="entity_inactive")
    elif entity is not None:
        raise ValidationError(
            _("Solo un Solicitante puede tener entidad."), code="entity_not_allowed"
        )
    if role == Role.CONSULTA:
        if not consult:
            raise ValidationError(
                _("Un usuario de Consulta debe tener al menos una entidad."),
                code="consult_entities_required",
            )
        if any(not item.is_active for item in consult):
            raise ValidationError(
                _("Las entidades de consulta deben estar activas."),
                code="consult_entities_inactive",
            )
    elif consult:
        raise ValidationError(
            _("Solo un usuario de Consulta puede tener entidades de consulta."),
            code="consult_entities_not_allowed",
        )
    return entity, consult


def _sync_role_side_effects(user: User, role: str, consult_entities: list[Entity]) -> None:
    """Keep only the role's group among the role groups and set the consult entities."""
    role_groups = Group.objects.filter(name__in=Role.values).exclude(name=role)
    user.groups.remove(*role_groups)
    group, _created = Group.objects.get_or_create(name=role)
    user.groups.add(group)
    user.consult_entities.set(consult_entities)


def _is_staff_for(user: User, role: str) -> bool:
    # A superuser keeps admin access: create_superuser requires is_staff=True.
    return role in STAFF_ROLES or user.is_superuser


def _snapshot(role: str, entity_id: int | None, consult_ids: Iterable[int]) -> dict[str, Any]:
    return {"role": role, "entity": entity_id, "consult_entities": sorted(consult_ids)}


def _lock_active_admins() -> None:
    """Lock the active Administradores so two concurrent changes cannot both pass the
    last-Administrador check (spec 3)."""
    list(
        User.objects.select_for_update()
        .filter(role=Role.ADMINISTRADOR, is_active=True)
        .values_list("pk", flat=True)
    )


@transaction.atomic
def assign_role(
    user: User,
    role: str,
    by: User,
    entity: Entity | None = None,
    consult_entities: Iterable[Entity] | None = None,
) -> User:
    """Change the role (and entities) of ``user`` on behalf of ``by`` (USR-02).

    Rejects changing one's own role and leaving no active Administrador (spec 3). The
    change is recorded in the audit log with old and new values; a call that changes
    nothing writes nothing.
    """
    if by.pk == user.pk:
        raise BusinessRuleViolation(
            gettext("No puede cambiar su propio rol."), code="own_role_change"
        )
    _lock_active_admins()
    locked = User.objects.select_for_update().get(pk=user.pk)
    entity, consult = validate_role_data(role, entity, consult_entities)

    old = _snapshot(
        locked.role,
        locked.entity_id,
        locked.consult_entities.values_list("pk", flat=True),
    )
    new = _snapshot(role, entity.pk if entity else None, (item.pk for item in consult))
    if old == new:
        return locked

    if (
        locked.role == Role.ADMINISTRADOR
        and locked.is_active
        and role != Role.ADMINISTRADOR
        and not User.objects.filter(role=Role.ADMINISTRADOR, is_active=True)
        .exclude(pk=locked.pk)
        .exists()
    ):
        raise BusinessRuleViolation(
            gettext("No se puede quitar el rol al último Administrador activo."),
            code="last_admin",
        )

    locked.role = role
    locked.entity = entity
    locked.is_staff = _is_staff_for(locked, role)
    locked.save(update_fields=["role", "entity", "is_staff"])
    _sync_role_side_effects(locked, role, consult)
    record_event(
        AuditAction.USER_ROLE_CHANGED,
        actor=by,
        obj=locked,
        detail={"old": old, "new": new},
    )
    return locked


@transaction.atomic
def create_user_with_role(
    *,
    email: str,
    full_name: str,
    password: str | None,
    role: str,
    by: User | None,
    entity: Entity | None = None,
    consult_entities: Iterable[Entity] | None = None,
    phone: str = "",
) -> User:
    """Create a user with its role already set, as the role CHECK requires (USR-01).

    Same validation and side effects as ``assign_role``; the creation is audited.
    """
    entity, consult = validate_role_data(role, entity, consult_entities)
    user = User.objects.create_user(
        email,
        password,
        full_name=full_name,
        role=role,
        entity=entity,
        is_staff=role in STAFF_ROLES,
        phone=phone,
    )
    _sync_role_side_effects(user, role, consult)
    record_event(
        AuditAction.USER_CREATED,
        actor=by,
        obj=user,
        detail={"new": _snapshot(role, user.entity_id, (item.pk for item in consult))},
    )
    return user


def ensure_email_free(email: str, exclude_pk: int | None = None) -> str:
    """Normalize ``email`` and reject it if another user has it, ignoring case (USR-01).

    Model validation skips expression constraints, so this is checked by hand; the
    ``accounts_user_email_ci_unique`` constraint remains the last line.
    """
    email = UserManager.normalize_email(email)
    duplicates = User.objects.filter(email__iexact=email)
    if exclude_pk is not None:
        duplicates = duplicates.exclude(pk=exclude_pk)
    if duplicates.exists():
        raise ValidationError({"email": DUPLICATE_EMAIL_MESSAGE}, code="duplicate")
    return email


def _enqueue_activation_email(user_id: int) -> None:
    """Send the activation email only if the transaction commits (spec 7.3 rule 2)."""
    transaction.on_commit(lambda: send_activation_email.delay(user_id))


@transaction.atomic
def create_user(
    email: str,
    full_name: str,
    phone: str,
    role: str,
    entity: Entity | None,
    consult_entities: Iterable[Entity] | None,
    by: User,
) -> User:
    """USR-01: the Administrador creates a user pending activation.

    The password is unusable until the user follows the emailed link (valid 48 h). Role and
    entities follow the same rules as ``assign_role``; the creation is audited.
    """
    ensure_can(by, CREATE_USER)
    user = create_user_with_role(
        email=ensure_email_free(email),
        full_name=full_name,
        password=None,
        role=role,
        by=by,
        entity=entity,
        consult_entities=consult_entities,
        phone=phone,
    )
    _enqueue_activation_email(user.pk)
    return user


@transaction.atomic
def update_user(
    user: User,
    *,
    by: User,
    email: str,
    full_name: str,
    phone: str,
    role: str,
    entity: Entity | None = None,
    consult_entities: Iterable[Entity] | None = None,
) -> User:
    """USR-02: edit name, phone, email, role and entities on behalf of the Administrador.

    An email change is audited with old and new values. The role goes through
    ``assign_role`` only when role or entities change, so an Administrador can edit their
    own name while changing their own role is still rejected.
    """
    ensure_can(by, EDIT_USER)
    locked = User.objects.select_for_update().get(pk=user.pk)
    email = ensure_email_free(email, exclude_pk=locked.pk)
    if email != locked.email:
        record_event(
            AuditAction.USER_EMAIL_CHANGED,
            actor=by,
            obj=locked,
            detail={"old": locked.email, "new": email},
        )
    locked.email = email
    locked.full_name = full_name
    locked.phone = phone
    locked.save(update_fields=["email", "full_name", "phone"])

    consult = list(consult_entities or [])
    current = _snapshot(
        locked.role, locked.entity_id, locked.consult_entities.values_list("pk", flat=True)
    )
    wanted = _snapshot(role, entity.pk if entity else None, (item.pk for item in consult))
    if wanted != current:
        assign_role(locked, role, by, entity=entity, consult_entities=consult)
    locked.refresh_from_db()
    return locked


@transaction.atomic
def resend_activation(user: User, by: User) -> User:
    """USR-01: send a new activation link to a user still pending activation.

    The unusable password is regenerated, so earlier links stop working. Audited.
    """
    ensure_can(by, EDIT_USER)
    locked = User.objects.select_for_update().get(pk=user.pk)
    if not is_pending_activation(locked):
        raise BusinessRuleViolation(
            gettext("Este usuario ya activó su cuenta o está desactivado."), code="not_pending"
        )
    locked.set_unusable_password()
    locked.save(update_fields=["password"])
    record_event(AuditAction.ACTIVATION_LINK_RESENT, actor=by, obj=locked)
    _enqueue_activation_email(locked.pk)
    return locked


@transaction.atomic
def activate_user(user: User, password: str) -> User:
    """USR-01: set the password chosen through a valid activation link.

    The caller has checked the token and validated the password. The pending state is checked
    again under a row lock, so the same link cannot be used twice even by parallel requests.
    """
    locked = User.objects.select_for_update().get(pk=user.pk)
    if not is_pending_activation(locked):
        raise BusinessRuleViolation(str(INVALID_LINK_MESSAGE), code="not_pending")
    locked.set_password(password)
    locked.save(update_fields=["password"])
    return locked


@transaction.atomic
def deactivate_user(user: User, by: User, reason: str = "") -> User:
    """USR-03: deactivate ``user`` on behalf of the Administrador ``by``; audited with the reason.

    Rejected for one's own account, for superusers (managed only outside the application)
    and for the last active Administrador (spec 3). Deactivating an inactive user changes
    nothing and writes nothing.

    Sessions: they live in the cache (SESSION_ENGINE) and cannot be listed per user, so they
    are closed by authentication itself: ``ModelBackend.get_user`` rejects inactive users,
    the next request is anonymous and ``login_required`` sends it to the login page.

    A user still pending activation gets a fresh unusable password, so activation links
    issued before the deactivation stop working; after a reactivation the Administrador
    sends a new one ("Reenviar enlace").
    """
    ensure_can(by, DEACTIVATE_USER)
    if by.pk == user.pk:
        raise BusinessRuleViolation(
            gettext("No puede desactivar su propia cuenta."), code="self_deactivation"
        )
    _lock_active_admins()
    locked = User.objects.select_for_update().get(pk=user.pk)
    if locked.is_superuser:
        raise BusinessRuleViolation(
            gettext("Los superusuarios no se desactivan desde la aplicación."),
            code="superuser",
        )
    if not locked.is_active:
        return locked
    if (
        locked.role == Role.ADMINISTRADOR
        and not User.objects.filter(role=Role.ADMINISTRADOR, is_active=True)
        .exclude(pk=locked.pk)
        .exists()
    ):
        raise BusinessRuleViolation(
            gettext("No se puede desactivar al último Administrador activo."),
            code="last_admin",
        )

    update_fields = ["is_active"]
    if is_pending_activation(locked):
        locked.set_unusable_password()
        update_fields.append("password")
    locked.is_active = False
    locked.save(update_fields=update_fields)
    record_event(AuditAction.USER_DEACTIVATED, actor=by, obj=locked, detail={"reason": reason})
    # USR-03: the tickets app returns the user's open tickets to their group queue and the
    # staff app notifies the Coordinador of their groups (NOT-01); both subscribe to this
    # event, since accounts imports neither (spec 7.3 rule 4).
    publish(USER_DEACTIVATED, user_id=locked.pk, by_id=by.pk)
    return locked


@transaction.atomic
def reactivate_user(user: User, by: User, reason: str = "") -> User:
    """USR-03: reactivate ``user`` on behalf of the Administrador ``by``; audited.

    The status is derived (``selectors.user_status``): a user who never chose a password
    comes back as "Pendiente de activación". Reactivating an active user writes nothing.
    """
    ensure_can(by, DEACTIVATE_USER)
    locked = User.objects.select_for_update().get(pk=user.pk)
    if locked.is_active:
        return locked
    locked.is_active = True
    locked.save(update_fields=["is_active"])
    record_event(AuditAction.USER_REACTIVATED, actor=by, obj=locked, detail={"reason": reason})
    return locked


@transaction.atomic
def request_password_reset(email: str, request: HttpRequest | None = None) -> None:
    """USR-05: queue a password reset email for ``email`` if it belongs to an eligible user.

    Returns nothing, so the caller answers the same whether or not the email has an account.
    An unknown email writes nothing (not even to the audit log, so the typed address is never
    stored). A known user is audited, with ``sent`` false when they are not eligible
    (deactivated, or a superuser without a usable password). The email is queued only after
    the commit (spec 7.3 rule 2).
    """
    user = find_user_by_email(email)
    if user is None:
        return
    eligible = is_reset_eligible(user)
    record_event(
        AuditAction.PASSWORD_RESET_REQUESTED,
        actor=user,
        obj=user,
        request=request,
        detail={"sent": eligible},
    )
    if eligible:
        user_id = user.pk
        transaction.on_commit(lambda: send_password_reset_email.delay(user_id))


@transaction.atomic
def record_lockout(email: str, request: HttpRequest) -> None:
    """USR-04, spec 12.5: audit that ``email`` was locked out after 5 failed logins.

    The IP and user agent come from ``request``; the password never reaches this function.
    As in ``request_password_reset``, an email without an account is not stored: its event
    keeps only the IP and ``known_account`` false.
    """
    user = find_user_by_email(email)
    detail: dict[str, Any] = {"failures": settings.AXES_FAILURE_LIMIT}
    if user is None:
        detail["known_account"] = False
        record_event(
            AuditAction.LOCKOUT, object_type="accounts.user", detail=detail, request=request
        )
        return
    detail["known_account"] = True
    record_event(AuditAction.LOCKOUT, obj=user, detail=detail, request=request)


@transaction.atomic
def reset_password(
    user: User, token: str, password: str, request: HttpRequest | None = None
) -> User:
    """USR-05: set the password chosen through a valid reset link; audited.

    The caller has checked the token and validated the password. The token is checked again
    under a row lock, so the same link cannot be used twice even by parallel requests. A user
    pending activation becomes active. Sessions opened before stop working: Django's
    ``get_user`` compares the session hash with the new password.
    """
    locked = User.objects.select_for_update().get(pk=user.pk)
    if not password_reset_token_generator.check_token(locked, token):
        raise BusinessRuleViolation(str(INVALID_RESET_LINK_MESSAGE), code="invalid_link")
    locked.set_password(password)
    locked.save(update_fields=["password"])
    record_event(AuditAction.PASSWORD_RESET_COMPLETED, actor=locked, obj=locked, request=request)
    return locked


# --- MFA TOTP (USR-04) -----------------------------------------------------------------------
# Devices are django-otp's: one TOTPDevice (the authenticator app) and one StaticDevice with
# the backup codes. They are credentials, not business records: a reset deletes them and the
# AuditEvent keeps the trace.

TOTP_DEVICE_NAME = "Aplicación de autenticación"
BACKUP_DEVICE_NAME = "Códigos de respaldo"


def _lockout_credentials(user: User) -> dict[str, str]:
    """What axes keys the lockout on (``lockout.lockout_username``): the email (T34)."""
    return {"username": user.email}


def is_locked_out(user: User, request: HttpRequest) -> bool:
    """USR-04: True while ``user`` is locked by the 5-failure rule (passwords and codes)."""
    return bool(AxesProxyHandler.is_locked(request, _lockout_credentials(user)))


def record_failed_code(user: User, request: HttpRequest) -> bool:
    """USR-04: a wrong MFA code counts as a failed login for the lockout of T34.

    Sends Django's ``user_login_failed``, which axes counts; at the 5th failure axes marks the
    request locked and sends ``user_locked_out`` (audited by ``lockout.on_user_locked_out``).
    Returns True if the account is locked now. The code itself is never passed on.
    """
    user_login_failed.send(sender=__name__, credentials=_lockout_credentials(user), request=request)
    return bool(getattr(request, "axes_locked_out", False)) or is_locked_out(user, request)


def complete_login(user: User) -> None:
    """USR-04: the login is complete (password, plus the second factor if required): the
    failure counter starts again. ``AXES_RESET_ON_SUCCESS`` is off so that the password alone
    does not reset it."""
    reset_lockout_counter(username=user.email)


@transaction.atomic
def start_mfa_enrollment(user: User) -> TOTPDevice:
    """USR-04: the TOTP device to scan, not yet confirmed.

    Reuses a pending one, so reloading the page keeps the same QR. Rejected if the user
    already has a confirmed device (only a reset allows a new enrollment).
    """
    if TOTPDevice.objects.filter(user=user, confirmed=True).exists():
        raise BusinessRuleViolation(
            gettext("Ya configuró la verificación en dos pasos."), code="mfa_already_enrolled"
        )
    device = (
        TOTPDevice.objects.select_for_update()
        .filter(user=user, confirmed=False)
        .order_by("pk")
        .first()
    )
    if device is None:
        device = TOTPDevice.objects.create(user=user, name=TOTP_DEVICE_NAME, confirmed=False)
    return device


@transaction.atomic
def confirm_mfa_enrollment(user: User, token: str, request: HttpRequest) -> list[str] | None:
    """USR-04: confirm the enrollment with a code from the app.

    On success: the device is confirmed, 10 new backup codes are created and returned in clear
    (the caller shows them once), the session counts as verified and the activation is audited
    (spec 12.5). A wrong code returns None and counts for the lockout.
    """
    device = start_mfa_enrollment(user)
    if not device.verify_token(token.strip()):
        return None
    device.confirmed = True
    device.save(update_fields=["confirmed"])
    TOTPDevice.objects.filter(user=user, confirmed=False).delete()
    StaticDevice.objects.filter(user=user).delete()
    backup = StaticDevice.objects.create(user=user, name=BACKUP_DEVICE_NAME, confirmed=True)
    codes = [StaticToken.random_token() for _ in range(settings.MFA_BACKUP_CODE_COUNT)]
    StaticToken.objects.bulk_create(StaticToken(device=backup, token=code) for code in codes)
    otp_login(request, device)
    complete_login(user)
    record_event(AuditAction.MFA_ENABLED, actor=user, obj=user, request=request)
    return codes


def normalize_backup_code(token: str) -> str:
    """Backup codes are lower-case base32; accept spaces, hyphens and capitals as typed."""
    return "".join(token.split()).replace("-", "").lower()


@transaction.atomic
def verify_mfa(user: User, token: str, request: HttpRequest) -> bool:
    """USR-04: check a 6-digit code or a backup code at login.

    A TOTP code is valid within one 30-second step of drift and only once (django-otp keeps
    the last step used). A backup code is deleted when used, so it works once. On success the
    session counts as verified and the failure counter starts again; a failure is not counted
    here (``record_failed_code``), so the caller decides what to show.
    """
    token = token.strip()
    totp = TOTPDevice.objects.select_for_update().filter(user=user, confirmed=True).first()
    if totp is not None and token.isdigit() and totp.verify_token(token):
        otp_login(request, totp)
        complete_login(user)
        return True
    code = normalize_backup_code(token)
    if not code:
        return False
    for backup in StaticDevice.objects.select_for_update().filter(user=user, confirmed=True):
        if backup.verify_token(code):
            otp_login(request, backup)
            complete_login(user)
            return True
    return False


def _delete_mfa_devices(user: User) -> int:
    totp_deleted: int = (
        TOTPDevice.objects.filter(user=user).delete()[1].get(TOTPDevice._meta.label, 0)
    )
    static_deleted: int = (
        StaticDevice.objects.filter(user=user).delete()[1].get(StaticDevice._meta.label, 0)
    )
    return totp_deleted + static_deleted


@transaction.atomic
def reset_mfa(user: User, by: User, request: HttpRequest | None = None) -> User:
    """USR-04: an Administrador forces ``user`` to enroll MFA again; audited.

    Not one's own (from the application nobody resets their own second factor) and not a
    superuser's (managed outside the application): for those, ``manage.py reset_mfa``. Open
    sessions of ``user`` stop being verified (their device no longer exists), so the
    middleware sends them to the enrollment.
    """
    ensure_can(by, RESET_MFA)
    if by.pk == user.pk:
        raise BusinessRuleViolation(
            gettext("No puede restablecer su propia verificación en dos pasos."),
            code="own_mfa_reset",
        )
    locked = User.objects.select_for_update().get(pk=user.pk)
    if locked.is_superuser:
        raise BusinessRuleViolation(
            gettext(
                "La verificación en dos pasos de un superusuario se restablece solo por comando."
            ),
            code="superuser",
        )
    deleted = _delete_mfa_devices(locked)
    record_event(
        AuditAction.MFA_RESET,
        actor=by,
        obj=locked,
        request=request,
        detail={"source": "application", "devices_deleted": deleted},
    )
    return locked


@transaction.atomic
def reset_mfa_by_command(email: str) -> User:
    """USR-04: emergency reset from ``manage.py reset_mfa`` (any user, superusers included).

    Whoever runs it has shell access to the server, so there is no role check. Audited with
    no actor and ``source`` "command". Raises ``User.DoesNotExist`` for an unknown email.
    """
    user = find_user_by_email(email)
    if user is None:
        raise User.DoesNotExist
    locked = User.objects.select_for_update().get(pk=user.pk)
    deleted = _delete_mfa_devices(locked)
    record_event(
        AuditAction.MFA_RESET,
        obj=locked,
        detail={"source": "command", "devices_deleted": deleted},
    )
    return locked


# --- Contacts: the requesters of tickets (TKT-01; spec 8.2) -----------------------------------
CONTACT_NAME_MAX_LENGTH = 150
DUPLICATE_CONTACT_MESSAGE = _("Ya existe un contacto con ese correo.")


@transaction.atomic
def create_contact(*, email: str, name: str, entity: Entity, by: User | None) -> Contact:
    """TKT-01: register a requester from the new ticket screen.

    The email is unique ignoring case; the entity must be active (the placeholder "Por
    identificar" is allowed). The ``accounts_contact_email_ci_unique`` constraint remains
    the last line against a concurrent creation.
    """
    email = UserManager.normalize_email(email)
    name = name.strip()
    if Contact.objects.filter(email__iexact=email).exists():
        raise ValidationError({"email": DUPLICATE_CONTACT_MESSAGE}, code="duplicate")
    if not entity.is_active:
        raise ValidationError(
            {"entity": _("La entidad «%(entity)s» está inactiva.") % {"entity": entity.name}},
            code="entity_inactive",
        )
    return Contact.objects.create(
        email=email, name=name, entity=entity, created_by=by, updated_by=by
    )


@transaction.atomic
def get_or_create_own_contact(user: User) -> Contact:
    """TKT-01: the Contact of a Solicitante, created on the fly when missing.

    A contact with the user's email and no user is linked to them when it belongs to the
    user's entity; one of another entity is not taken over (``BusinessRuleViolation``).
    """
    if user.role != Role.SOLICITANTE or user.entity_id is None:
        raise BusinessRuleViolation(
            gettext("Solo un Solicitante con entidad tiene un contacto propio."),
            code="not_a_requester",
        )
    own = Contact.objects.filter(user=user).first()
    if own is not None:
        return own
    existing = Contact.objects.select_for_update().filter(email__iexact=user.email).first()
    if existing is None:
        return Contact.objects.create(
            email=user.email,
            name=user.full_name,
            entity_id=user.entity_id,
            user=user,
            created_by=user,
            updated_by=user,
        )
    if existing.user_id is not None or existing.entity_id != user.entity_id:
        raise BusinessRuleViolation(
            gettext(
                "Su correo está registrado como contacto de otra entidad o de otro usuario. "
                "Comuníquese con la mesa de servicio."
            ),
            code="contact_conflict",
        )
    existing.user = user
    existing.updated_by = user
    existing.save(update_fields=["user", "updated_by", "updated_at"])
    return existing


@transaction.atomic
def get_or_create_mail_contact(*, email: str, name: str) -> Contact:
    """MAIL-04: the Contact of someone who writes by email, registered when missing.

    - A known contact (ignoring case) is returned as it is, with its own entity.
    - A Solicitante without a contact gets their own one, in the entity of their account.
    - Anyone else: a new contact in the entity of their domain, or "Por identificar".
    """
    email = UserManager.normalize_email(email)
    contact = Contact.objects.filter(email__iexact=email).first()
    if contact is not None:
        return contact
    user = find_user_by_email(email)
    if user is not None and user.role == Role.SOLICITANTE:
        return get_or_create_own_contact(user)
    name = " ".join(name.split())[:CONTACT_NAME_MAX_LENGTH] or email.partition("@")[0]
    try:
        with transaction.atomic():
            return create_contact(email=email, name=name, entity=entity_for_email(email), by=None)
    except (IntegrityError, ValidationError):
        # Another email of the same sender registered it in between.
        contact = Contact.objects.filter(email__iexact=email).first()
        if contact is None:
            raise
        return contact


@transaction.atomic
def set_email_notifications(user: User, enabled: bool) -> User:
    """NOT-01, spec 10.4: the user turns the email copy of their notifications on or off
    ("Mi perfil"). The bell keeps every notification either way."""
    ensure_can(user, EDIT_OWN_PROFILE)
    locked = User.objects.select_for_update().get(pk=user.pk)
    if locked.email_notifications != enabled:
        locked.email_notifications = enabled
        locked.save(update_fields=["email_notifications"])
    return locked
