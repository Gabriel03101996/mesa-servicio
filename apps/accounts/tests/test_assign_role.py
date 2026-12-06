"""USR-01 / USR-02: role assignment through ``assign_role`` and ``create_user_with_role``."""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from apps.accounts.services import assign_role, create_user_with_role
from apps.accounts.tests.factories import UserFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin() -> User:
    """The acting Administrador (also keeps the system with one active Administrador)."""
    return UserFactory.create(role=Role.ADMINISTRADOR, is_staff=True)


def group_names(user: User) -> set[str]:
    return set(user.groups.values_list("name", flat=True))


def role_events(user: User) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=AuditAction.USER_ROLE_CHANGED, object_type="accounts.user", object_id=user.pk
        ).order_by("pk")
    )


def entities_for(role: Role) -> dict[str, Any]:
    if role == Role.SOLICITANTE:
        return {"entity": EntityFactory.create()}
    if role == Role.CONSULTA:
        return {"consult_entities": [EntityFactory.create()]}
    return {}


# --- Groups and is_staff -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("role", "is_staff"),
    [
        (Role.ADMINISTRADOR, True),
        (Role.COORDINADOR, True),
        (Role.AGENTE, False),
        (Role.SOLICITANTE, False),
        (Role.CONSULTA, False),
    ],
)
def test_usr02_assign_role_syncs_group_and_is_staff(
    admin: User, role: Role, is_staff: bool
) -> None:
    start = Role.AGENTE if role == Role.COORDINADOR else Role.COORDINADOR
    user = UserFactory.create(role=start, is_staff=start == Role.COORDINADOR)
    other = Group.objects.create(name="Otro grupo")
    user.groups.add(other, *(Group.objects.get_or_create(name=r)[0] for r in Role))

    assign_role(user, role, by=admin, **entities_for(role))

    user.refresh_from_db()
    assert user.role == role
    assert user.is_staff is is_staff
    assert group_names(user) == {role.value, "Otro grupo"}


def test_usr02_superuser_keeps_is_staff(admin: User) -> None:
    root = User.objects.create_superuser("root@example.co", "clave-segura-12345", full_name="R")
    assign_role(root, Role.AGENTE, by=admin)
    root.refresh_from_db()
    assert root.is_staff is True
    assert root.role == Role.AGENTE


# --- Entities ------------------------------------------------------------------------------
def test_usr01_requester_gets_entity(admin: User) -> None:
    entity = EntityFactory.create()
    user = assign_role(UserFactory.create(), Role.SOLICITANTE, by=admin, entity=entity)
    assert user.entity == entity


@pytest.mark.parametrize("entity", [None, "inactive"])
def test_usr01_requester_without_active_entity_rejected(admin: User, entity: str | None) -> None:
    value = EntityFactory.create(is_active=False) if entity else None
    user = UserFactory.create()
    with pytest.raises(ValidationError):
        assign_role(user, Role.SOLICITANTE, by=admin, entity=value)
    user.refresh_from_db()
    assert user.role == Role.AGENTE


def test_usr01_consult_without_entities_rejected(admin: User) -> None:
    user = UserFactory.create()
    empties: list[list[Any] | None] = [None, []]
    for empty in empties:
        with pytest.raises(ValidationError) as exc:
            assign_role(user, Role.CONSULTA, by=admin, consult_entities=empty)
        assert exc.value.code == "consult_entities_required"
    user.refresh_from_db()
    assert user.role == Role.AGENTE


def test_usr01_consult_with_inactive_entity_rejected(admin: User) -> None:
    with pytest.raises(ValidationError):
        assign_role(
            UserFactory.create(),
            Role.CONSULTA,
            by=admin,
            consult_entities=[EntityFactory.create(), EntityFactory.create(is_active=False)],
        )


def test_usr01_consult_with_several_entities(admin: User) -> None:
    first, second = EntityFactory.create(), EntityFactory.create()
    user = assign_role(
        UserFactory.create(), Role.CONSULTA, by=admin, consult_entities=[first, second]
    )
    assert set(user.consult_entities.all()) == {first, second}
    assert user.entity is None


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.AGENTE, Role.SOLICITANTE])
def test_usr02_consult_entities_cleared_on_role_change(admin: User, role: Role) -> None:
    user = assign_role(
        UserFactory.create(), Role.CONSULTA, by=admin, consult_entities=[EntityFactory.create()]
    )
    assign_role(user, role, by=admin, **entities_for(role))
    assert not user.consult_entities.exists()


def test_usr02_entity_cleared_when_requester_changes_role(admin: User) -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    assign_role(user, Role.AGENTE, by=admin)
    user.refresh_from_db()
    assert user.entity is None


@pytest.mark.parametrize(
    "kwargs",
    [{"entity": "entity"}, {"consult_entities": "consult"}],
)
def test_usr01_entities_rejected_for_roles_that_do_not_use_them(
    admin: User, kwargs: dict[str, str]
) -> None:
    values: dict[str, Any] = {
        key: EntityFactory.create() if key == "entity" else [EntityFactory.create()]
        for key in kwargs
    }
    with pytest.raises(ValidationError):
        assign_role(UserFactory.create(), Role.COORDINADOR, by=admin, **values)


def test_usr01_invalid_role_rejected(admin: User) -> None:
    with pytest.raises(ValidationError):
        assign_role(UserFactory.create(), "Jefe", by=admin)


# --- Audit ---------------------------------------------------------------------------------
def test_usr02_role_change_is_audited_with_old_and_new_values(admin: User) -> None:
    old_entity = EntityFactory.create()
    first, second = EntityFactory.create(), EntityFactory.create()
    user = UserFactory.create(role=Role.SOLICITANTE, entity=old_entity)

    assign_role(user, Role.CONSULTA, by=admin, consult_entities=[second, first])

    [event] = role_events(user)
    assert event.actor == admin
    assert event.detail == {
        "old": {"role": "Solicitante", "entity": old_entity.pk, "consult_entities": []},
        "new": {
            "role": "Consulta",
            "entity": None,
            "consult_entities": sorted([first.pk, second.pk]),
        },
    }


def test_usr02_consult_entities_change_is_audited(admin: User) -> None:
    first, second = EntityFactory.create(), EntityFactory.create()
    user = assign_role(UserFactory.create(), Role.CONSULTA, by=admin, consult_entities=[first])
    assign_role(user, Role.CONSULTA, by=admin, consult_entities=[first, second])
    last = role_events(user)[-1]
    assert last.detail["old"]["consult_entities"] == [first.pk]
    assert last.detail["new"]["consult_entities"] == sorted([first.pk, second.pk])


def test_usr02_no_change_writes_no_event(admin: User) -> None:
    user = UserFactory.create(role=Role.AGENTE)
    assign_role(user, Role.AGENTE, by=admin)
    assert role_events(user) == []


# --- Business rules (spec 3) ---------------------------------------------------------------
def test_usr02_own_role_change_rejected(admin: User) -> None:
    UserFactory.create(role=Role.ADMINISTRADOR)  # not the last Administrador
    with pytest.raises(BusinessRuleViolation) as exc:
        assign_role(admin, Role.AGENTE, by=admin)
    assert exc.value.code == "own_role_change"
    admin.refresh_from_db()
    assert admin.role == Role.ADMINISTRADOR
    assert role_events(admin) == []


def test_usr02_last_active_admin_cannot_be_demoted() -> None:
    last = UserFactory.create(role=Role.ADMINISTRADOR)
    UserFactory.create(role=Role.ADMINISTRADOR, is_active=False)  # an inactive one does not count
    root = User.objects.create_superuser("root@example.co", "clave-segura-12345", full_name="R")
    with pytest.raises(BusinessRuleViolation) as exc:
        assign_role(last, Role.COORDINADOR, by=root)
    assert exc.value.code == "last_admin"
    last.refresh_from_db()
    assert last.role == Role.ADMINISTRADOR


def test_usr02_admin_can_be_demoted_when_another_is_active(admin: User) -> None:
    other = UserFactory.create(role=Role.ADMINISTRADOR)
    assign_role(other, Role.COORDINADOR, by=admin)
    other.refresh_from_db()
    assert other.role == Role.COORDINADOR


def test_usr02_inactive_admin_can_be_demoted(admin: User) -> None:
    inactive = UserFactory.create(role=Role.ADMINISTRADOR, is_active=False)
    assign_role(inactive, Role.AGENTE, by=admin)
    inactive.refresh_from_db()
    assert inactive.role == Role.AGENTE


# --- Creation (admin add form) -------------------------------------------------------------
def test_usr01_create_user_with_role(admin: User) -> None:
    entity = EntityFactory.create()
    user = create_user_with_role(
        email="Nueva@Entidad.gov.co",
        full_name="Nueva",
        password="clave-segura-12345",
        role=Role.SOLICITANTE,
        by=admin,
        entity=entity,
    )
    assert user.email == "nueva@entidad.gov.co"
    assert user.entity == entity
    assert group_names(user) == {Role.SOLICITANTE.value}
    assert user.is_staff is False
    event = AuditEvent.objects.get(action=AuditAction.USER_CREATED, object_id=user.pk)
    assert event.actor == admin
    assert event.detail == {
        "new": {"role": "Solicitante", "entity": entity.pk, "consult_entities": []}
    }


def test_usr01_create_coordinator_is_staff(admin: User) -> None:
    user = create_user_with_role(
        email="c@example.co", full_name="C", password=None, role=Role.COORDINADOR, by=admin
    )
    assert user.is_staff is True
    assert group_names(user) == {Role.COORDINADOR.value}


def test_usr01_create_consult_user_without_entities_rejected(admin: User) -> None:
    with pytest.raises(ValidationError):
        create_user_with_role(
            email="c@example.co", full_name="C", password=None, role=Role.CONSULTA, by=admin
        )
    assert not User.objects.filter(email="c@example.co").exists()
