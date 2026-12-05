"""FND-06 / RNF-09: axe-core finds no serious or critical WCAG 2.1 AA violations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from playwright.sync_api import Page
from pytest_django.live_server_helper import LiveServer

from apps.core.permissions import Role
from tests.e2e.conftest import serious_axe_violations

pytestmark = pytest.mark.e2e


def test_fnd06_rnf09_home_has_no_serious_axe_violations(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
) -> None:
    login_as(make_role_user(Role.AGENTE))
    page.goto(f"{live_server.url}/")
    assert serious_axe_violations(page) == []


@pytest.mark.parametrize("with_session", [False, True], ids=["anonymous", "logged-in"])
def test_fnd06_rnf09_404_has_no_serious_axe_violations(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
    with_session: bool,
) -> None:
    if with_session:
        login_as(make_role_user(Role.AGENTE))
    response = page.goto(f"{live_server.url}/no-existe/")
    assert response is not None and response.status == 404
    assert serious_axe_violations(page) == []
