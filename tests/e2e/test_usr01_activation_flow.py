"""USR-01 end to end: create a user, read the activation email in Mailpit, activate, log in.

Needs Mailpit (docker compose service ``mailpit``; in CI a service container). The live server
sends through real SMTP to Mailpit and the Celery task runs eagerly in this process. Hosts:
``E2E_MAILPIT_HOST`` (default ``mailpit``), ``E2E_MAILPIT_SMTP_PORT`` (1025) and
``E2E_MAILPIT_API_URL`` (``http://<host>:8025``).
"""

from __future__ import annotations

import os
import re
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from playwright.sync_api import APIRequestContext, Page, Playwright, expect
from pytest_django.live_server_helper import LiveServer

from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role
from config.celery import app as celery_app

pytestmark = pytest.mark.e2e

MAILPIT_HOST = os.environ.get("E2E_MAILPIT_HOST", "mailpit")
MAILPIT_SMTP_PORT = int(os.environ.get("E2E_MAILPIT_SMTP_PORT", "1025"))
MAILPIT_API = os.environ.get("E2E_MAILPIT_API_URL", f"http://{MAILPIT_HOST}:8025").rstrip("/")
NEW_PASSWORD = "Cordillera-Andina-2026"
LINK_RE = re.compile(r"https?://\S+/activar/[^/\s]+/[^/\s]+/")


@pytest.fixture
def mailpit(playwright: Playwright) -> Iterator[APIRequestContext]:
    api = playwright.request.new_context(base_url=MAILPIT_API)
    try:
        api.get("/api/v1/info", timeout=3000)
    except Exception as exc:  # any connection error means the same: Mailpit is not there
        pytest.fail(
            f"Mailpit no responde en {MAILPIT_API} ({exc.__class__.__name__}). "
            "Levántelo con: docker compose up -d mailpit"
        )
    yield api
    api.dispose()


@pytest.fixture
def real_mail(settings: Any, live_server: LiveServer) -> Iterator[None]:
    """SMTP to Mailpit, links built from the live server and Celery tasks run in-process."""
    settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    settings.EMAIL_HOST = MAILPIT_HOST
    settings.EMAIL_PORT = MAILPIT_SMTP_PORT
    settings.EMAIL_USE_TLS = False
    settings.EMAIL_USE_SSL = False
    settings.EMAIL_HOST_USER = ""
    settings.EMAIL_HOST_PASSWORD = ""
    settings.SITE_URL = live_server.url
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    yield
    celery_app.conf.task_always_eager = previous


def activation_email(mailpit: APIRequestContext, to: str) -> dict[str, Any]:
    """The activation message sent to ``to`` (waits up to 10 s)."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = mailpit.get("/api/v1/search", params={"query": f'to:"{to}"'}).json()
        if found["messages"]:
            message_id = found["messages"][0]["ID"]
            message: dict[str, Any] = mailpit.get(f"/api/v1/message/{message_id}").json()
            mailpit.delete("/api/v1/messages", data={"IDs": [message_id]})
            return message
        time.sleep(0.25)
    pytest.fail(f"Mailpit no recibió el correo de activación para {to}")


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
    message = activation_email(mailpit, email)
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
    expect(page).to_have_url(f"{live_server.url}/")
    expect(page.locator(".sd-topbar .dropdown-toggle")).to_contain_text("Carla Coordinadora")

    # 5. The link was single use.
    page.goto(link)
    expect(page.get_by_role("heading", level=1)).to_have_text("El enlace no es válido o ya venció")
