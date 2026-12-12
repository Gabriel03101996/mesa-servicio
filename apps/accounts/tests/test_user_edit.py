"""USR-02: the Administrador edits users; role and email changes are audited (spec 3, 12.5)."""

from __future__ import annotations

from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client

from apps.accounts.models import User
from apps.accounts.services import update_user
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.contracts.tests.factories import EntityFactory
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

DUPLICATE = "Ya existe un usuario con este correo"


def edit_url(user: User) -> str:
    return f"/administracion/usuarios/{user.pk}/editar/"


@pytest.fixture
def admin() -> User:
    return UserFactory.create(role=Role.ADMINISTRADOR, email="admin@empresa.com.co")


@pytest.fixture
def admin_client(client: Client, admin: User) -> Client:
    login_verified(client, admin)
    return client


def data_for(user: User, **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "email": user.email,
        "full_name": user.full_name,
        "phone": user.phone,
        "new_role": user.role,
        "new_entity": user.entity_id or "",
        "new_consult_entities": list(user.consult_entities.values_list("pk", flat=True)),
    }
    data.update(changes)
    return data


def test_usr02_edit_user_data_and_role_audited(admin_client: Client, admin: User) -> None:
    alcaldia = EntityFactory.create()
    user = UserFactory.create(role=Role.AGENTE, full_name="Antes", phone="1")
    form = admin_client.get(edit_url(user))
    assert form.status_code == 200
    assert 'value="Antes"' in form.content.decode()

    response = admin_client.post(
        edit_url(user),
        data_for(
            user,
            full_name="Después",
            phone="3009998877",
            new_role=Role.CONSULTA,
            new_consult_entities=[alcaldia.pk],
        ),
    )
    assert response.status_code == 302
    user.refresh_from_db()
    assert (user.full_name, user.phone, user.role) == ("Después", "3009998877", Role.CONSULTA)
    assert list(user.consult_entities.all()) == [alcaldia]
    event = AuditEvent.objects.get(action=AuditAction.USER_ROLE_CHANGED)
    assert event.actor == admin
    assert event.detail["old"]["role"] == Role.AGENTE
    assert event.detail["new"] == {
        "role": Role.CONSULTA,
        "entity": None,
        "consult_entities": [alcaldia.pk],
    }
    assert not AuditEvent.objects.filter(action=AuditAction.USER_EMAIL_CHANGED).exists()


def test_usr02_edit_without_role_change_writes_no_role_event(
    admin_client: Client,
) -> None:
    user = UserFactory.create(role=Role.AGENTE)
    admin_client.post(edit_url(user), data_for(user, full_name="Solo nombre"))
    user.refresh_from_db()
    assert user.full_name == "Solo nombre"
    assert not AuditEvent.objects.filter(action=AuditAction.USER_ROLE_CHANGED).exists()


def test_usr02_email_change_unique_and_audited(admin_client: Client, admin: User) -> None:
    UserFactory.create(email="ocupado@entidad.gov.co")
    user = UserFactory.create(email="viejo@entidad.gov.co")

    duplicate = admin_client.post(edit_url(user), data_for(user, email="OCUPADO@entidad.gov.co"))
    assert duplicate.status_code == 200
    assert DUPLICATE in duplicate.content.decode()
    with pytest.raises(ValidationError):
        update_user(user, by=admin, **{**service_args(user), "email": "Ocupado@Entidad.gov.co"})

    response = admin_client.post(edit_url(user), data_for(user, email="Nuevo@Entidad.gov.co"))
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.email == "nuevo@entidad.gov.co"
    event = AuditEvent.objects.get(action=AuditAction.USER_EMAIL_CHANGED)
    assert event.actor == admin
    assert event.detail == {"old": "viejo@entidad.gov.co", "new": "nuevo@entidad.gov.co"}


def test_usr02_same_email_in_other_case_is_not_a_change(admin: User) -> None:
    user = UserFactory.create(email="igual@entidad.gov.co")
    update_user(user, by=admin, **{**service_args(user), "email": "IGUAL@entidad.gov.co"})
    assert not AuditEvent.objects.filter(action=AuditAction.USER_EMAIL_CHANGED).exists()


def service_args(user: User) -> dict[str, Any]:
    return {
        "email": user.email,
        "full_name": user.full_name,
        "phone": user.phone,
        "role": user.role,
        "entity": user.entity,
        "consult_entities": list(user.consult_entities.all()),
    }


def test_usr02_own_role_change_rejected(admin_client: Client, admin: User) -> None:
    UserFactory.create(role=Role.ADMINISTRADOR)  # not the last Administrador
    response = admin_client.post(
        edit_url(admin), data_for(admin, full_name="Nombre nuevo", new_role=Role.COORDINADOR)
    )
    assert response.status_code == 200  # form shown again with the message, input kept
    html = response.content.decode()
    assert "No puede cambiar su propio rol." in html
    assert 'value="Nombre nuevo"' in html
    admin.refresh_from_db()
    assert admin.role == Role.ADMINISTRADOR
    assert admin.full_name != "Nombre nuevo"  # the whole edit was rolled back
    with pytest.raises(BusinessRuleViolation):
        update_user(admin, by=admin, **{**service_args(admin), "role": Role.AGENTE})


def test_usr02_admin_can_edit_own_data(admin_client: Client, admin: User) -> None:
    response = admin_client.post(edit_url(admin), data_for(admin, full_name="Ana Actualizada"))
    assert response.status_code == 302
    admin.refresh_from_db()
    assert admin.full_name == "Ana Actualizada"


@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_usr02_other_roles_cannot_edit(client: Client, role: Role) -> None:
    other = UserFactory.create(role=role)
    user = UserFactory.create(full_name="Intacto")
    login_verified(client, other)
    assert client.get(edit_url(user)).status_code == 403
    assert client.post(edit_url(user), data_for(user, full_name="Cambiado")).status_code == 403
    with pytest.raises(PermissionDenied):
        update_user(user, by=other, **{**service_args(user), "full_name": "Cambiado"})
    user.refresh_from_db()
    assert user.full_name == "Intacto"


def test_usr02_unknown_user_is_404(admin_client: Client) -> None:
    assert admin_client.get("/administracion/usuarios/999999/editar/").status_code == 404


def test_usr01_usr02_form_uses_alpine_component_without_inline_expressions(
    admin_client: Client,
) -> None:
    """CSP build of Alpine: only names in the template; without JS every field is present."""
    html = admin_client.get("/administracion/usuarios/nuevo/").content.decode()
    assert 'x-data="roleFields"' in html
    assert 'x-show="showEntity"' in html
    assert 'x-show="showConsult"' in html
    assert 'x-on:change="sync"' in html
    assert 'name="new_entity"' in html
    assert 'name="new_consult_entities"' in html
    assert "x-cloak" not in html.split('x-data="roleFields"')[1]  # visible without JavaScript
