"""USR-06: user list with search, filters and pagination (spec 4.1, 6.3, 6.5, RNF-02)."""

from __future__ import annotations

from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.rules import LIST_USERS
from apps.accounts.selectors import list_users
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.contracts.models import Entity
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role, can
from apps.core.tests.helpers import clear_filters

pytestmark = pytest.mark.django_db

URL = "/administracion/usuarios/"
MAX_QUERIES = 20  # RNF-02


class RowParser(HTMLParser):
    """Collects the cells (visible text) of each user row of the table."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_row = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr" and "data-user-row" in dict(attrs):
            self._in_row = True
            self.rows.append([])
        elif tag == "td" and self._in_row:
            self.rows[-1].append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "tr":
            self._in_row = False

    def handle_data(self, data: str) -> None:
        if self._in_row and self.rows[-1]:
            self.rows[-1][-1] += data.strip()


def rows(html: bytes) -> list[list[str]]:
    parser = RowParser()
    parser.feed(html.decode())
    return parser.rows


def names(html: bytes) -> list[str]:
    """Names (first column) of the listed users, in page order."""
    return [row[0] for row in rows(html)]


@pytest.fixture
def admin_client(client: Client) -> Client:
    login_verified(
        client, UserFactory.create(role=Role.ADMINISTRADOR, full_name="Ana Administradora")
    )
    return client


def consult_user(*entities: Entity, **extra: Any) -> User:
    user = UserFactory.create(role=Role.CONSULTA, **extra)
    user.consult_entities.set(entities)
    return user


# --- Permission --------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
def test_usr06_admin_and_coordinator_get_200(client: Client, role: Role) -> None:
    login_verified(client, UserFactory.create(role=role))
    response = client.get(URL)
    assert response.status_code == 200
    assert "Usuarios" in response.content.decode()


@pytest.mark.parametrize("role", [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_usr06_other_roles_get_403(client: Client, role: Role) -> None:
    login_verified(client, UserFactory.create(role=role))
    assert client.get(URL).status_code == 403


def test_usr06_anonymous_redirects_to_login(client: Client) -> None:
    response = client.get(URL)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.ADMINISTRADOR, True),
        (Role.COORDINADOR, True),
        (Role.AGENTE, False),
        (Role.SOLICITANTE, False),
        (Role.CONSULTA, False),
    ],
)
def test_usr06_list_users_rule_by_role(role: Role, allowed: bool) -> None:
    assert can(UserFactory.create(role=role), LIST_USERS) is allowed


def test_usr06_inactive_admin_cannot_list_users() -> None:
    assert can(UserFactory.create(role=Role.ADMINISTRADOR, is_active=False), LIST_USERS) is False


def test_usr06_list_is_reached_from_administration(admin_client: Client) -> None:
    """The menu entry leads to the Administración home page, whose "Usuarios" card and tab
    lead here."""
    html = admin_client.get(URL).content.decode()
    assert reverse("accounts:user_list") == URL
    assert 'href="/administracion/">Administración</a>' in html
    assert f'href="{URL}" aria-current="page">Usuarios</a>' in html
    assert f'href="{URL}"' in admin_client.get("/administracion/").content.decode()


# --- Search ------------------------------------------------------------------------------


@pytest.mark.parametrize("term", ["jose", "José", "JOSE", "josé", "PÉREZ", "perez"])
def test_usr06_search_by_name_ignores_case_and_accents(admin_client: Client, term: str) -> None:
    UserFactory.create(full_name="José Pérez")
    UserFactory.create(full_name="Jose Perez Sin Tilde")
    UserFactory.create(full_name="María Gómez")
    assert sorted(names(admin_client.get(URL, {"q": term}).content)) == [
        "Jose Perez Sin Tilde",
        "José Pérez",
    ]


def test_usr06_search_by_email(admin_client: Client) -> None:
    UserFactory.create(email="soporte.nuñez@alcaldia.gov.co", full_name="Carlos Núñez")
    UserFactory.create(email="otro@example.co")
    assert names(admin_client.get(URL, {"q": "NUNEZ@ALCALDIA"}).content) == ["Carlos Núñez"]


def test_usr06_search_treats_like_wildcards_literally() -> None:
    UserFactory.create(full_name="Cien por ciento")
    assert list_users(search="%").count() == 0
    assert list_users(search="_").count() == 0


# --- Filters -----------------------------------------------------------------------------


def test_usr06_filter_by_role(admin_client: Client) -> None:
    UserFactory.create(role=Role.COORDINADOR, full_name="Carla Coordinadora")
    UserFactory.create(role=Role.AGENTE, full_name="Andrés Agente")
    assert names(admin_client.get(URL, {"role": Role.COORDINADOR}).content) == [
        "Carla Coordinadora"
    ]


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("activos", ["Activa", "Ana Administradora"]),
        ("pendientes", ["Pendiente"]),
        ("desactivados", ["Inactiva"]),
        ("", ["Activa", "Ana Administradora", "Inactiva", "Pendiente"]),
    ],
)
def test_usr06_usr01_filter_by_status(
    admin_client: Client, status: str, expected: list[str]
) -> None:
    """Three states (USR-01): Activo, Pendiente de activación (no usable password), Desactivado."""
    UserFactory.create(full_name="Activa")
    UserFactory.create(full_name="Inactiva", is_active=False)
    UserFactory.create(full_name="Pendiente", password=None)
    assert names(admin_client.get(URL, {"status": status}).content) == expected


def test_usr06_usr01_status_is_shown_with_text_and_icon(admin_client: Client) -> None:
    UserFactory.create(full_name="Inactiva", is_active=False)
    UserFactory.create(full_name="Pendiente", password=None)
    html = admin_client.get(URL).content.decode()
    assert '<i class="bi bi-slash-circle" aria-hidden="true"></i>Desactivado' in html
    assert '<i class="bi bi-hourglass-split" aria-hidden="true"></i>Pendiente de activación' in html
    assert '<i class="bi bi-check-circle" aria-hidden="true"></i>Activo' in html


def test_usr06_filter_by_entity_matches_requester_and_viewer_once(admin_client: Client) -> None:
    alcaldia, gobernacion = (
        EntityFactory.create(name="Alcaldía"),
        EntityFactory.create(name="Gobernación"),
    )
    UserFactory.create(role=Role.SOLICITANTE, entity=alcaldia, full_name="Sol Alcaldía")
    UserFactory.create(role=Role.SOLICITANTE, entity=gobernacion, full_name="Sol Gobernación")
    consult_user(alcaldia, gobernacion, full_name="Consulta Ambas")
    consult_user(gobernacion, full_name="Consulta Gobernación")
    found = rows(admin_client.get(URL, {"entity": alcaldia.pk}).content)
    assert [row[0] for row in found] == ["Consulta Ambas", "Sol Alcaldía"]
    assert found[0][3] == "Alcaldía, Gobernación"
    assert found[1][3] == "Alcaldía"


def test_usr06_filters_combine(admin_client: Client) -> None:
    alcaldia = EntityFactory.create()
    UserFactory.create(role=Role.SOLICITANTE, entity=alcaldia, full_name="Lucía Activa")
    UserFactory.create(
        role=Role.SOLICITANTE, entity=alcaldia, full_name="Lucía Inactiva", is_active=False
    )
    UserFactory.create(role=Role.AGENTE, full_name="Lucía Agente")
    params: dict[str, str | int] = {
        "q": "lucia",
        "role": Role.SOLICITANTE,
        "status": "activos",
        "entity": alcaldia.pk,
    }
    assert names(admin_client.get(URL, params).content) == ["Lucía Activa"]


def test_usr06_invalid_filter_values_are_ignored(admin_client: Client) -> None:
    response = admin_client.get(URL, {"role": "Rey", "status": "x", "entity": "abc"})
    assert response.status_code == 200
    assert len(rows(response.content)) == 1


# --- Pagination and empty state ----------------------------------------------------------


def test_usr06_paginates_25_per_page_keeping_filters(admin_client: Client) -> None:
    UserFactory.create_batch(30, role=Role.AGENTE)
    first = admin_client.get(URL, {"role": Role.AGENTE})
    assert len(rows(first.content)) == 25
    assert "page=2" in first.content.decode()
    assert "role=Agente&amp;page=2" in first.content.decode()
    second_page: dict[str, str | int] = {"role": Role.AGENTE, "page": 2}
    second = admin_client.get(URL, second_page)
    assert len(rows(second.content)) == 5
    assert "30 usuarios" in second.content.decode()


def test_usr06_out_of_range_page_shows_last_page(admin_client: Client) -> None:
    UserFactory.create_batch(26)
    assert len(rows(admin_client.get(URL, {"page": 99}).content)) == 2


def test_usr06_empty_state_offers_clear_filters(admin_client: Client) -> None:
    html = admin_client.get(URL, {"q": "nadie se llama así"}).content.decode()
    assert "No hay usuarios con estos filtros" in html
    assert "Limpiar filtros" in html
    assert f'href="{URL}"' in html
    assert "<table" not in html


# --- htmx --------------------------------------------------------------------------------


def test_usr06_htmx_request_returns_only_the_table(admin_client: Client) -> None:
    UserFactory.create(full_name="José Pérez")
    response = admin_client.get(URL, {"q": "jose"}, HTTP_HX_REQUEST="true")
    html = response.content.decode()
    assert response.status_code == 200
    assert html.lstrip().startswith('<div id="tabla-usuarios"')
    assert "<html" not in html
    assert "<form" not in html
    assert names(response.content) == ["José Pérez"]
    assert "HX-Request" in response["Vary"]


def test_usr06_history_restore_returns_the_full_page(admin_client: Client) -> None:
    response = admin_client.get(URL, HTTP_HX_REQUEST="true", HTTP_HX_HISTORY_RESTORE_REQUEST="true")
    assert "<html" in response.content.decode()


def test_usr06_full_page_form_works_without_javascript(admin_client: Client) -> None:
    html = admin_client.get(URL, {"q": "ana"}).content.decode()
    assert '<form method="get" action="/administracion/usuarios/"' in html
    assert 'hx-push-url="true"' in html
    assert 'value="ana"' in html
    assert 'id="tabla-usuarios"' in html


# --- Queries (RNF-02) --------------------------------------------------------------------


def _seed(total: int) -> None:
    entities = EntityFactory.create_batch(3)
    for index in range(total):
        role = list(Role)[index % len(Role)]
        if role == Role.SOLICITANTE:
            UserFactory.create(role=role, entity=entities[index % 3])
        elif role == Role.CONSULTA:
            consult_user(*entities[: 1 + index % 3])
        else:
            UserFactory.create(role=role)


def _count_queries(client: Client) -> int:
    with CaptureQueriesContext(connection) as queries:
        assert client.get(URL).status_code == 200
    return len(queries)


def test_usr06_query_count_is_constant_with_5_and_30_users(
    admin_client: Client, django_assert_num_queries: Callable[..., Any]
) -> None:
    _seed(4)  # plus the logged-in administrator: 5 users
    with_five = _count_queries(admin_client)
    assert with_five <= MAX_QUERIES
    _seed(25)  # 30 users
    with django_assert_num_queries(with_five):
        assert admin_client.get(URL).status_code == 200


# --- "Limpiar filtros" in the filter row (same behavior as /tickets/) -------------------------


@pytest.mark.parametrize(
    ("query", "href"),
    [
        ("", None),
        ("?role=Nope&status=nope", None),  # invalid values are not filters
        ("?q=ana", URL),
        (f"?role={Role.AGENTE.value}", URL),
        (f"?role={Role.CONSULTA.value}&q=x", URL),
    ],
)
def test_usr06_clear_filters_link_only_with_active_filters(
    admin_client: Client, query: str, href: str | None
) -> None:
    slot = clear_filters(admin_client.get(URL + query).content.decode())
    assert slot == {"id": "limpiar-filtros-usuarios", "oob": False, "href": href}


def test_usr06_clear_filters_follows_htmx_changes(admin_client: Client) -> None:
    htmx = {"HX-Request": "true"}
    shown = clear_filters(admin_client.get(URL + "?q=ana", headers=htmx).content.decode())
    assert shown == {"id": "limpiar-filtros-usuarios", "oob": True, "href": URL}
    hidden = clear_filters(admin_client.get(URL, headers=htmx).content.decode())
    assert hidden == {"id": "limpiar-filtros-usuarios", "oob": True, "href": None}
