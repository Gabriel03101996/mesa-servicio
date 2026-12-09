"""USR-05 end to end: ask for a reset link, read it in Mailpit, choose a new password, log in.

Needs Mailpit (see ``tests/e2e/conftest.py``). The live server sends through real SMTP to
Mailpit and the Celery task runs eagerly in this process.
"""

from __future__ import annotations

import re
import uuid

import pytest
from playwright.sync_api import APIRequestContext, Page, expect
from pytest_django.live_server_helper import LiveServer

from apps.accounts.tests.factories import UserFactory
from tests.e2e.conftest import PASSWORD, wait_for_email

pytestmark = pytest.mark.e2e

NEW_PASSWORD = "Paramo-Sumapaz-2026"
LINK_RE = re.compile(r"https?://\S+/recuperar/[^/\s]+/[^/\s]+/")


def test_usr05_request_link_read_email_reset_and_log_in(
    page: Page,
    live_server: LiveServer,
    transactional_db: None,
    mailpit: APIRequestContext,
    real_mail: None,
) -> None:
    email = f"e2e-{uuid.uuid4().hex[:10]}@example.test"
    UserFactory.create(email=email, full_name="Rosa Restablece", password=PASSWORD)

    # 1. From the login page, "¿Olvidó su contraseña?" leads to the request form.
    page.goto(f"{live_server.url}/ingresar/")
    page.get_by_role("link", name="¿Olvidó su contraseña?").click()
    expect(page).to_have_url(f"{live_server.url}/recuperar/")
    page.fill("#id_email", email)
    page.get_by_role("button", name="Enviar enlace").click()
    expect(page).to_have_url(f"{live_server.url}/recuperar/enviado/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Revise su correo")

    # 2. The email arrives in Mailpit, in Spanish, with HTML and plain text.
    message = wait_for_email(mailpit, email)
    assert message["Subject"] == "Recupere su contraseña de la Mesa de servicio"
    assert "Elegir contraseña nueva" in message["HTML"]
    match = LINK_RE.search(message["Text"])
    assert match is not None, "el correo no trae el enlace para recuperar la contraseña"
    link = match.group(0)
    assert link.startswith(f"{live_server.url}/recuperar/")

    # 3. The user chooses a new password.
    page.goto(link)
    page.fill("#id_new_password1", NEW_PASSWORD)
    page.fill("#id_new_password2", NEW_PASSWORD)
    page.get_by_role("button", name="Cambiar contraseña").click()
    expect(page).to_have_url(f"{live_server.url}/recuperar/listo/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Contraseña cambiada")

    # 4. ...and logs in with it.
    page.get_by_role("link", name="Ingresar").click()
    page.fill("#id_username", email)
    page.fill("#id_password", NEW_PASSWORD)
    page.get_by_role("button", name="Ingresar").click()
    expect(page).to_have_url(f"{live_server.url}/")
    expect(page.locator(".sd-topbar .dropdown-toggle")).to_contain_text("Rosa Restablece")

    # 5. The link was single use.
    page.goto(link)
    expect(page.get_by_role("heading", level=1)).to_have_text("El enlace no es válido o ya venció")
