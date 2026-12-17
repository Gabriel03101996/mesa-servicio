"""FND-06: main menu by role (spec 3 and 6.2; apps/core/navigation.py)."""

from __future__ import annotations

from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.mfa import login_verified
from apps.core import navigation
from apps.tickets.rules import register_rules as register_ticket_rules

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def ticket_rules(isolated_rules: None) -> None:
    """The "Nuevo ticket" button follows the ``tickets.create_ticket`` rule (T42)."""
    register_ticket_rules()


ALL_ENTRIES = [
    "Inicio",
    "Tickets",
    "Tareas",
    "Agenda",
    "Contratos",
    "Personal",
    "Reportes",
    "Administración",
]

# (role or special case, visible entries, "Nuevo ticket" shown)
CASES: list[tuple[str, list[str], bool]] = [
    ("Administrador", ALL_ENTRIES, True),
    ("Coordinador", ALL_ENTRIES, True),
    (
        "Agente",
        ["Inicio", "Tickets", "Tareas", "Agenda", "Contratos", "Personal", "Reportes"],
        True,
    ),
    ("Solicitante", ["Tickets"], True),
    ("Consulta", ["Inicio", "Tickets", "Tareas", "Agenda", "Contratos", "Reportes"], False),
    ("sin-rol", ["Inicio"], False),
    ("superusuario", ALL_ENTRIES, True),
]


# A user without a role can no longer be saved unless superuser
# (accounts_user_role_required_ck), so that case is an unsaved instance: it cannot log in.
RENDERED_CASES = [case for case in CASES if case[0] != "sin-rol"]


@pytest.fixture
def user_for(make_user: Callable[..., Any]) -> Callable[[str], Any]:
    def _user(case: str) -> Any:
        if case == "superusuario":
            return make_user(is_superuser=True)
        if case == "sin-rol":
            return get_user_model()(email="sin-rol@example.com", role="", is_active=True)
        return make_user(role=case)

    return _user


class NavParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[str] = []
        self.new_ticket = False
        self._in_item = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = dict(attrs)
        if tag == "a" and "data-nav-item" in names:
            self._in_item = True
            self.entries.append("")
        if "data-new-ticket" in names:
            self.new_ticket = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._in_item = False

    def handle_data(self, data: str) -> None:
        if self._in_item:
            self.entries[-1] += data.strip()


def labels(items: list[navigation.NavItem]) -> list[str]:
    return [str(item.label) for item in items]


def test_fnd06_menu_has_the_eight_entries_of_spec_6_2_in_order() -> None:
    assert labels(list(navigation.MENU)) == ALL_ENTRIES
    assert len({item.key for item in navigation.MENU}) == len(navigation.MENU)


@pytest.mark.parametrize(("case", "expected", "new_ticket"), CASES)
def test_fnd06_visible_items_by_role(
    user_for: Callable[[str], Any], case: str, expected: list[str], new_ticket: bool
) -> None:
    user = user_for(case)
    assert labels(navigation.visible_items(user)) == expected
    assert navigation.can_create_ticket(user) is new_ticket


@pytest.mark.parametrize(("case", "expected", "new_ticket"), RENDERED_CASES)
def test_fnd06_rendered_menu_by_role(
    client: Client,
    user_for: Callable[[str], Any],
    case: str,
    expected: list[str],
    new_ticket: bool,
) -> None:
    login_verified(client, user_for(case))
    page = NavParser()
    page.feed(client.get("/").content.decode())
    assert page.entries == expected
    assert page.new_ticket is new_ticket


def test_fnd06_anonymous_user_gets_no_menu() -> None:
    assert navigation.visible_items(AnonymousUser()) == []
    assert navigation.can_create_ticket(AnonymousUser()) is False
    assert navigation.visible_items(None) == []


@pytest.mark.parametrize("case", ["Administrador", "sin-rol", "superusuario"])
def test_fnd06_inactive_user_gets_no_menu(user_for: Callable[[str], Any], case: str) -> None:
    user = user_for(case)
    user.is_active = False
    assert navigation.visible_items(user) == []
    assert navigation.can_create_ticket(user) is False


def test_fnd06_usr02_menu_does_not_query_the_user_groups(
    client: Client, user_for: Callable[[str], Any]
) -> None:
    """has_role reads User.role: building the menu runs no query on the groups."""
    login_verified(client, user_for("Agente"))
    with CaptureQueriesContext(connection) as queries:
        client.get("/")
    group_queries = [q for q in queries.captured_queries if "auth_group" in q["sql"]]
    assert group_queries == []
