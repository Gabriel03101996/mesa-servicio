"""FND-06 end to end: login (USR-04), menu by role and collapsible sidebar (spec 6.2)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from apps.core.permissions import Role
from tests.e2e.conftest import PASSWORD

pytestmark = pytest.mark.e2e

NAV = "[data-nav-item]"
NEW_TICKET = "[data-new-ticket]"


def test_fnd06_usr04_login_and_logout_from_user_menu(
    page: Page, live_server: LiveServer, make_role_user: Callable[..., Any]
) -> None:
    """USR-04: an Agente (refused by the old admin login) signs in at /ingresar/ and out."""
    user = make_role_user(Role.AGENTE)

    page.goto(f"{live_server.url}/")
    expect(page).to_have_url(f"{live_server.url}/ingresar/?next=/")
    page.fill("#id_username", user.email)
    page.fill("#id_password", PASSWORD)
    page.get_by_role("button", name="Ingresar").click()

    expect(page).to_have_url(f"{live_server.url}/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Inicio")
    menu = page.locator(".sd-topbar .dropdown-toggle")
    expect(menu).to_contain_text(user.full_name)

    menu.click()
    page.get_by_role("button", name="Cerrar sesión").click()
    expect(page).to_have_url(f"{live_server.url}/ingresar/")
    page.goto(f"{live_server.url}/")
    expect(page).to_have_url(f"{live_server.url}/ingresar/?next=/")


def test_fnd06_agent_menu(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
) -> None:
    login_as(make_role_user(Role.AGENTE))
    page.goto(f"{live_server.url}/")

    expect(page.locator(NAV)).to_have_text(
        ["Inicio", "Tickets", "Tareas", "Agenda", "Contratos", "Personal", "Reportes"]
    )
    expect(page.locator(NEW_TICKET)).to_be_visible()


def test_fnd06_requester_menu(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
) -> None:
    login_as(make_role_user(Role.SOLICITANTE))
    page.goto(f"{live_server.url}/")

    expect(page.locator(NAV)).to_have_text(["Tickets"])
    expect(page.locator(NEW_TICKET)).to_be_visible()


def test_fnd06_sidebar_collapses_on_mobile(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
) -> None:
    login_as(make_role_user(Role.AGENTE))
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(f"{live_server.url}/")

    sidebar = page.locator("#barra-lateral")
    toggle = page.locator("button[aria-controls='barra-lateral']")
    expect(sidebar).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")

    toggle.click()
    expect(sidebar).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "true")

    page.keyboard.press("Escape")
    expect(sidebar).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")

    # The dark backdrop also closes it (click on the part the panel does not cover).
    toggle.click()
    expect(sidebar).to_be_visible()
    page.locator(".sd-backdrop").click(position={"x": 340, "y": 400})
    expect(sidebar).to_be_hidden()
