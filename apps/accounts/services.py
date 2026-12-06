"""Accounts write services: the single role of each user (USR-01, USR-02; spec 3, 8.2, 12.5).

``User.role``, ``User.entity`` and ``User.consult_entities`` are written only here. The
role's Django group and ``is_staff`` follow the role, so the admin permissions of
``ROLE_MODEL_PERMISSIONS`` always match ``User.role``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.contracts.models import Entity
from apps.core.audit import record_event
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction
from apps.core.permissions import Role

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
    # Lock the active Administradores too, so two demotions cannot both pass the check.
    list(
        User.objects.select_for_update()
        .filter(role=Role.ADMINISTRADOR, is_active=True)
        .values_list("pk", flat=True)
    )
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
