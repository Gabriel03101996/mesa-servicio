"""USR-01 end to end: create a user, read the activation email in Mailpit, activate, log in
(and, being a Coordinador, enroll MFA: USR-04).

Needs Mailpit (see ``tests/e2e/conftest.py``). The live server sends through real SMTP to
Mailpit and the Celery task runs eagerly in this process.
"""

from __future__ import annotations

import re
import uuid
from base64 import b32decode
from collections.abc import Callable
from typing import Any

import pytest
from django_otp.oath import totp
from playwright.sync_api import APIRequestContext, Page, expect
from pytest_django.live_server_helper import LiveServer

from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role
from tests.e2e.conftest import wait_for_email

pytestmark = pytest.mark.e2e

NEW_PASSWORD = "Cordillera-Andina-2026"
LINK_RE = re.compile(r"https?://\S+/activar/[^/\s]+/[^/\s]+/")


def test_usr01_create_user_read_email_activate_and_log_in(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
    mailpit: APIRequestContext,
    real_mail: None,
) -> None:
    EntityFactory.create(name="Alcaldía de Prueba")
    email = f"e2e-{uuid.uuid4().hex[:10]}@example.test"

    # 1. The Administrador creates a Coordinador (who can use the temporary admin login).
    login_as(make_role_user(Role.ADMINISTRADOR))
    page.goto(f"{live_server.url}/administracion/usuarios/")
    page.get_by_role("link", name="Nuevo usuario").click()
    page.fill("#id_email", email)
    page.fill("#id_full_name", "Carla Coordinadora")

    # The Alpine component shows the entity only for the Solicitante role.
    role = page.locator("#id_new_role")
    entity = page.locator("#id_new_entity")
    expect(entity).to_be_hidden()
    role.select_option(Role.SOLICITANTE.value)
    expect(entity).to_be_visible()
    role.select_option(Role.COORDINADOR.value)
    expect(entity).to_be_hidden()

    page.get_by_role("button", name="Crear usuario").click()
    expect(page).to_have_url(f"{live_server.url}/administracion/usuarios/")
    expect(page.locator(".sd-messages")).to_contain_text("Se envió el enlace de activación")
    row = page.locator("tr[data-user-row]", has_text=email)
    expect(row).to_contain_text("Pendiente de activación")

    # 2. The email arrives in Mailpit, in Spanish, with HTML and plain text.
    message = wait_for_email(mailpit, email)
    assert message["Subject"] == "Active su cuenta de la Mesa de servicio"
    assert "Activar mi cuenta" in message["HTML"]
    match = LINK_RE.search(message["Text"])
    assert match is not None, "el correo no trae el enlace de activación"
    link = match.group(0)
    assert link.startswith(f"{live_server.url}/activar/")

    # 3. The new user activates the account (fresh browser session).
    page.context.clear_cookies()
    page.goto(link)
    page.fill("#id_new_password1", NEW_PASSWORD)
    page.fill("#id_new_password2", NEW_PASSWORD)
    page.get_by_role("button", name="Activar cuenta").click()
    expect(page).to_have_url(f"{live_server.url}/ingresar/")
    expect(page.locator(".sd-messages")).to_contain_text("Su cuenta está activa")

    # 4. ...and logs in with the new password on the application's login (USR-04).
    page.fill("#id_username", email)
    page.fill("#id_password", NEW_PASSWORD)
    page.get_by_role("button", name="Ingresar").click()

    # 4b. A Coordinador must enroll MFA first (USR-04): type the secret into an "app", confirm
    # with its code and see the 10 backup codes once.
    expect(page).to_have_url(f"{live_server.url}/ingresar/mfa/configurar/")
    expect(page.locator("[data-qr] svg")).to_be_visible()
    secret = page.locator("[data-secret]").inner_text().replace(" ", "")
    key = b32decode(secret + "=" * (-len(secret) % 8))
    page.fill("#id_token", f"{totp(key):06d}")
    page.get_by_role("button", name="Confirmar").click()
    expect(page).to_have_url(f"{live_server.url}/ingresar/mfa/codigos-respaldo/")
    expect(page.locator("[data-backup-codes] li")).to_have_count(10)
    page.get_by_role("link", name="Ya los guardé, continuar").click()
    expect(page).to_have_url(f"{live_server.url}/")
    expect(page.locator(".sd-topbar .dropdown-toggle")).to_contain_text("Carla Coordinadora")

    # 5. The link was single use.
    page.goto(link)
    expect(page.get_by_role("heading", level=1)).to_have_text("El enlace no es válido o ya venció")
