"""USR-04 (part 3): "Restablecer MFA" by an Administrador and the reset_mfa command."""

from __future__ import annotations

from io import StringIO
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.test import Client
from django_otp.plugins.otp_static.models import StaticDevice
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.services import reset_mfa
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified, make_totp_device
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

SETUP_URL = "/ingresar/mfa/configurar/"


def reset_url(user: Any) -> str:
    return f"/administracion/usuarios/{user.pk}/restablecer-mfa/"


def enrolled(role: Role | str = Role.COORDINADOR, **extra: Any) -> Any:
    user = UserFactory.create(role=role, is_staff=True, **extra)
    make_totp_device(user)
    StaticDevice.objects.create(user=user, name="Códigos de respaldo")
    return user


@pytest.fixture
def admin(client: Client) -> Any:
    user = UserFactory.create(role=Role.ADMINISTRADOR, is_staff=True)
    login_verified(client, user)
    return user


def has_devices(user: Any) -> bool:
    return bool(
        TOTPDevice.objects.filter(user=user).exists()
        or StaticDevice.objects.filter(user=user).exists()
    )


def test_usr04_admin_resets_another_users_mfa(client: Client, admin: Any) -> None:
    target = enrolled()

    confirm = client.get(reset_url(target))
    response = client.post(reset_url(target))

    assert confirm.status_code == 200
    assert target.email in confirm.content.decode()
    assert response.status_code == 302
    assert response["Location"] == f"/administracion/usuarios/{target.pk}/editar/"
    assert not has_devices(target)
    event = AuditEvent.objects.get(action=AuditAction.MFA_RESET)
    assert event.actor == admin
    assert event.object_id == str(target.pk)
    assert event.detail == {"source": "application", "devices_deleted": 2}


def test_usr04_after_reset_the_user_must_enroll_again(client: Client, admin: Any) -> None:
    target = enrolled()
    their_client = login_verified(Client(), target)
    assert their_client.get("/").status_code == 200

    client.post(reset_url(target))

    response = their_client.get("/")  # their open session is no longer verified
    assert response.status_code == 302
    assert response["Location"] == SETUP_URL


def test_usr04_edit_page_offers_reset_only_for_another_enrolled_user(
    client: Client, admin: Any
) -> None:
    enrolled_user = enrolled()
    not_enrolled = UserFactory.create(role=Role.COORDINADOR, is_staff=True)
    superuser = enrolled(role="", is_superuser=True)

    def offered(user: Any) -> bool:
        body = client.get(f"/administracion/usuarios/{user.pk}/editar/").content.decode()
        return reset_url(user) in body

    assert offered(enrolled_user)
    assert not offered(not_enrolled)
    assert not offered(superuser)
    assert not offered(admin)


def test_usr04_nobody_resets_their_own_mfa(client: Client, admin: Any) -> None:
    response = client.post(reset_url(admin))
    assert response.status_code == 302
    assert has_devices(admin)
    with pytest.raises(BusinessRuleViolation):
        reset_mfa(admin, by=admin)
    assert not AuditEvent.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_usr04_superuser_mfa_is_not_reset_from_the_application(admin: Any) -> None:
    superuser = enrolled(role="", is_superuser=True)
    with pytest.raises(BusinessRuleViolation):
        reset_mfa(superuser, by=admin)
    assert has_devices(superuser)


@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.AGENTE])
def test_usr04_only_the_administrador_resets_mfa(client: Client, role: Role) -> None:
    actor = UserFactory.create(role=role)
    login_verified(client, actor)
    target = enrolled(role=Role.ADMINISTRADOR)

    assert client.post(reset_url(target)).status_code == 403
    assert has_devices(target)


def test_usr04_reset_mfa_command(client: Client) -> None:
    superuser = enrolled(role="", is_superuser=True)
    out = StringIO()

    call_command("reset_mfa", superuser.email.upper(), stdout=out)

    assert not has_devices(superuser)
    assert superuser.email in out.getvalue()
    event = AuditEvent.objects.get(action=AuditAction.MFA_RESET)
    assert event.actor is None
    assert event.object_id == str(superuser.pk)
    assert event.detail == {"source": "command", "devices_deleted": 2}
    client.post("/ingresar/", {"username": superuser.email, "password": "clave-segura-12345"})
    assert client.get("/")["Location"] == SETUP_URL


def test_usr04_reset_mfa_command_unknown_email() -> None:
    with pytest.raises(CommandError, match="No existe un usuario con ese correo"):
        call_command("reset_mfa", "nadie@example.co")
    assert not AuditEvent.objects.filter(action=AuditAction.MFA_RESET).exists()
