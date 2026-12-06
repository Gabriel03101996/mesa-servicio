"""Shared fixtures for the end-to-end tests (spec 13.1).

Run with ``pytest -m e2e`` (the root conftest.py switches coverage off for that run).
The browser talks to pytest-django's ``live_server``, which runs in a thread of this same
process: sessions live in the LocMem cache (config.settings.test), so a session created
here with ``force_login`` is valid for the browser too.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import Page
from pytest_django.live_server_helper import LiveServer

from apps.core.permissions import Role

# Playwright's sync API runs an event loop in the main thread; without this Django refuses
# ORM calls made by the test itself (fixtures creating users) as "async-unsafe".
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

AXE_JS = Path(__file__).parent / "vendor" / "axe.min.js"
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]
BLOCKING_IMPACTS = {"serious", "critical"}
PASSWORD = "e2e-Pass-12345"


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
        client.force_login(user)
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
