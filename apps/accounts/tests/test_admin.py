"""USR-01 / USR-02: the user admin changes role and entities only through the services."""

from __future__ import annotations

import pytest
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.contracts.tests.factories import EntityFactory
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


@pytest.fixture
def root_client(client: Client) -> Client:
    UserFactory.create(role=Role.ADMINISTRADOR)  # keeps one active Administrador
    root = User.objects.create_superuser("root@example.co", "clave-segura-12345", full_name="R")
    login_verified(client, root)
    return client


def change_data(user: User, **overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "email": user.email,
        "full_name": user.full_name,
        "phone": user.phone,
        "is_active": "on",
        "new_role": user.role,
        "new_entity": user.entity_id or "",
        "new_consult_entities": [],
    }
    data.update(overrides)
    return {key: value for key, value in data.items() if value is not None}


def test_usr02_admin_form_hides_groups_and_permissions(root_client: Client) -> None:
    user = UserFactory.create()
    body = root_client.get(f"/admin/accounts/user/{user.pk}/change/").content.decode()
    assert 'name="groups"' not in body
    assert 'name="user_permissions"' not in body
    assert 'name="is_staff"' not in body  # follows the role (shown read-only)
    assert 'name="new_role"' in body
    assert 'name="new_consult_entities"' in body


def test_usr02_admin_role_change_goes_through_assign_role(root_client: Client) -> None:
    user = UserFactory.create()
    first, second = EntityFactory.create(), EntityFactory.create()
    response = root_client.post(
        f"/admin/accounts/user/{user.pk}/change/",
        change_data(user, new_role=Role.CONSULTA, new_consult_entities=[first.pk, second.pk]),
    )
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.role == Role.CONSULTA
    assert set(user.consult_entities.all()) == {first, second}
    assert set(user.groups.values_list("name", flat=True)) == {Role.CONSULTA.value}
    assert AuditEvent.objects.filter(
        action=AuditAction.USER_ROLE_CHANGED, object_id=user.pk
    ).exists()


def test_usr02_admin_edit_without_role_change_is_not_audited(root_client: Client) -> None:
    user = UserFactory.create()
    response = root_client.post(
        f"/admin/accounts/user/{user.pk}/change/", change_data(user, full_name="Nuevo nombre")
    )
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.full_name == "Nuevo nombre"
    assert not AuditEvent.objects.filter(action=AuditAction.USER_ROLE_CHANGED).exists()


def test_usr01_admin_consult_without_entities_shows_form_error(root_client: Client) -> None:
    user = UserFactory.create()
    response = root_client.post(
        f"/admin/accounts/user/{user.pk}/change/", change_data(user, new_role=Role.CONSULTA)
    )
    assert response.status_code == 200
    assert "Un usuario de Consulta debe tener al menos una entidad." in response.content.decode()
    user.refresh_from_db()
    assert user.role == Role.AGENTE


def test_usr02_admin_last_admin_demotion_is_rolled_back(client: Client) -> None:
    last = UserFactory.create(role=Role.ADMINISTRADOR)
    root = User.objects.create_superuser("root@example.co", "clave-segura-12345", full_name="R")
    login_verified(client, root)
    response = client.post(
        f"/admin/accounts/user/{last.pk}/change/",
        change_data(last, full_name="Cambiado", new_role=Role.AGENTE),
    )
    assert response.status_code == 302  # DomainErrorMiddleware: back with the message
    last.refresh_from_db()
    assert last.role == Role.ADMINISTRADOR
    assert last.full_name != "Cambiado"  # the whole admin save was rolled back


def test_usr01_admin_add_creates_user_with_role_and_group(root_client: Client) -> None:
    entity = EntityFactory.create()
    response = root_client.post(
        "/admin/accounts/user/add/",
        {
            "email": "Nuevo@Entidad.gov.co",
            "full_name": "Nuevo",
            "phone": "3001234567",
            "password1": "clave-segura-12345",
            "password2": "clave-segura-12345",
            "new_role": Role.SOLICITANTE,
            "new_entity": entity.pk,
        },
    )
    assert response.status_code == 302
    user = User.objects.get(email="nuevo@entidad.gov.co")
    assert user.role == Role.SOLICITANTE
    assert user.entity == entity
    assert user.phone == "3001234567"
    assert user.check_password("clave-segura-12345")
    assert set(user.groups.values_list("name", flat=True)) == {Role.SOLICITANTE.value}
    assert AuditEvent.objects.filter(action=AuditAction.USER_CREATED, object_id=user.pk).exists()


def test_usr01_admin_add_requester_without_entity_shows_form_error(root_client: Client) -> None:
    response = root_client.post(
        "/admin/accounts/user/add/",
        {
            "email": "nuevo@entidad.gov.co",
            "full_name": "Nuevo",
            "password1": "clave-segura-12345",
            "password2": "clave-segura-12345",
            "new_role": Role.SOLICITANTE,
        },
    )
    assert response.status_code == 200
    assert "Un Solicitante debe tener entidad." in response.content.decode()
    assert not User.objects.filter(email="nuevo@entidad.gov.co").exists()
