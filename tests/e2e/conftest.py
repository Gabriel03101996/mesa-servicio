"""Shared fixtures for the end-to-end tests (spec 13.1).

Run with ``pytest -m e2e`` (the root conftest.py switches coverage off for that run).
The browser talks to pytest-django's ``live_server``, which runs in a thread of this same
process: sessions live in the LocMem cache (config.settings.test), so a session created
here with ``force_login`` is valid for the browser too.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import APIRequestContext, Page, Playwright
from pytest_django.live_server_helper import LiveServer

from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role
from config.celery import app as celery_app

# Playwright's sync API runs an event loop in the main thread; without this Django refuses
# ORM calls made by the test itself (fixtures creating users) as "async-unsafe".
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

AXE_JS = Path(__file__).parent / "vendor" / "axe.min.js"
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]
BLOCKING_IMPACTS = {"serious", "critical"}
PASSWORD = "e2e-Pass-12345"

# Mailpit (docker compose service ``mailpit``; in CI a service container), used by the flows
# that send email (USR-01, USR-05). Hosts: ``E2E_MAILPIT_HOST`` (default ``mailpit``),
# ``E2E_MAILPIT_SMTP_PORT`` (1025) and ``E2E_MAILPIT_API_URL`` (``http://<host>:8025``).
MAILPIT_HOST = os.environ.get("E2E_MAILPIT_HOST", "mailpit")
MAILPIT_SMTP_PORT = int(os.environ.get("E2E_MAILPIT_SMTP_PORT", "1025"))
MAILPIT_API = os.environ.get("E2E_MAILPIT_API_URL", f"http://{MAILPIT_HOST}:8025").rstrip("/")


@pytest.fixture
def make_role_user(transactional_db: None) -> Callable[..., Any]:
    """Create an active user with ``role`` (None: a superuser, the only user without role).

    A Solicitante gets an entity (accounts_user_requester_entity_ck).
    """
    from django.contrib.auth import get_user_model

    from apps.contracts.tests.factories import EntityFactory

    counter = {"n": 0}

    def _make(role: Role | None, **extra: Any) -> Any:
        counter["n"] += 1
        name = role.value if role else "Sin rol"
        if role == Role.SOLICITANTE:
            extra.setdefault("entity", EntityFactory.create())
        if role is None:
            extra.setdefault("is_superuser", True)
        return get_user_model().objects.create_user(
            email=f"e2e{counter['n']}@example.test",
            password=PASSWORD,
            full_name=f"{name} Prueba",
            role=role.value if role else "",
            **extra,
        )

    return _make


@pytest.fixture
def login_as(page: Page, live_server: LiveServer) -> Callable[[Any], None]:
    """Give the browser a valid session for ``user`` without going through a login form."""

    def _login(user: Any) -> None:
        client = Client()
        login_verified(client, user)
        cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        page.context.add_cookies(
            [{"name": settings.SESSION_COOKIE_NAME, "value": cookie.value, "url": live_server.url}]
        )

    return _login


def serious_axe_violations(page: Page) -> list[str]:
    """Run axe-core (WCAG 2.1 A/AA) on the current page; return serious/critical findings."""
    page.add_script_tag(path=str(AXE_JS))
    result: dict[str, Any] = page.evaluate(
        "tags => axe.run(document, {runOnly: {type: 'tag', values: tags}})", AXE_TAGS
    )
    findings = []
    for violation in result["violations"]:
        if violation["impact"] in BLOCKING_IMPACTS:
            targets = ", ".join(" ".join(node["target"]) for node in violation["nodes"])
            findings.append(
                f"[{violation['impact']}] {violation['id']}: {violation['help']} -> {targets}"
            )
    return findings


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


def wait_for_email(mailpit: APIRequestContext, to: str) -> dict[str, Any]:
    """The first message Mailpit received for ``to`` (waits up to 10 s); it is deleted."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = mailpit.get("/api/v1/search", params={"query": f'to:"{to}"'}).json()
        if found["messages"]:
            message_id = found["messages"][0]["ID"]
            message: dict[str, Any] = mailpit.get(f"/api/v1/message/{message_id}").json()
            mailpit.delete("/api/v1/messages", data={"IDs": [message_id]})
            return message
        time.sleep(0.25)
    pytest.fail(f"Mailpit no recibió el correo para {to}")
