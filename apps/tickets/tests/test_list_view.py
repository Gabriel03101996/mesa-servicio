"""TKT-08, TKT-07: the ticket list screen /tickets/ (spec 6.3, 6.5; RNF-02)."""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import Impact, TicketType, Urgency
from apps.core.permissions import Role
from apps.core.tests.helpers import clear_filters
from apps.staff.tests.factories import SupportGroupFactory
from apps.tickets.models import Channel, Ticket, TicketStatus
from apps.tickets.services import create_ticket
from apps.tickets.tests.factories import Desk, TicketWorld, user_with_role

S = TicketStatus
URL = "/tickets/"
HTMX = {"HX-Request": "true"}
MAX_QUERIES = 20  # RNF-02


class RowParser(HTMLParser):
    """Visible text of each cell of the ticket rows, and the tab labels."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self.tabs: list[str] = []
        self._in_row = False
        self._in_tab = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "tr" and "data-ticket-row" in attributes:
            self._in_row = True
            self.rows.append([])
        elif tag == "td" and self._in_row:
            self.rows[-1].append("")
        elif tag == "a" and "data-view-tab" in attributes:
            self._in_tab = True
            self.tabs.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "tr":
            self._in_row = False
        if tag == "a":
            self._in_tab = False

    def handle_data(self, data: str) -> None:
        if self._in_row and self.rows[-1]:
            self.rows[-1][-1] = " ".join(f"{self.rows[-1][-1]} {data.strip()}".split())
        if self._in_tab:
            self.tabs[-1] += data.strip()


def parse(content: bytes) -> RowParser:
    parser = RowParser()
    parser.feed(content.decode())
    return parser


def logged(client: Client, user: User) -> User:
    login_verified(client, user)
    return user


def test_tkt08_menu_and_global_search_point_to_the_list(world: TicketWorld, client: Client) -> None:
    logged(client, user_with_role(Role.AGENTE))
    page = client.get("/").content.decode()
    assert 'href="/tickets/"' in page
    assert 'action="/tickets/"' in page and 'name="view" value="all"' in page


def test_tkt08_anonymous_goes_to_login(client: Client, db: None) -> None:
    response = client.get(URL)
    assert response.status_code == 302
    assert response["Location"].startswith("/ingresar/")


def test_tkt08_superuser_without_role_sees_the_staff_tabs(
    world: TicketWorld, client: Client
) -> None:
    """Only a superuser may lack a role (spec 8.2); they read every ticket (spec 3)."""
    world.new_ticket()
    logged(client, UserFactory.create(role="", is_superuser=True, is_staff=True))
    response = client.get(URL + "?view=all")
    assert response.status_code == 200
    page = parse(response.content)
    assert page.tabs == ["Mis tickets", "Sin asignar", "Por vencer", "Incumplidos", "Todos"]
    assert len(page.rows) == 1


def test_tkt08_agent_sees_five_tabs_and_starts_on_mine(world: TicketWorld, client: Client) -> None:
    group = SupportGroupFactory.create()
    agent = logged(client, user_with_role(Role.AGENTE, groups=(group,)))
    world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)
    world.new_ticket(subject="Ticket de otro")  # created by world.agent: not visible
    response = client.get(URL)
    page = parse(response.content)
    assert page.tabs == ["Mis tickets", "Sin asignar", "Por vencer", "Incumplidos", "Todos"]
    assert 'aria-current="page"' in response.content.decode()
    assert len(page.rows) == 1


def test_tkt08_requester_sees_only_my_requests(world: TicketWorld, client: Client) -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    contact = ContactFactory.create(user=user, entity=user.entity, email=user.email)
    world.new_ticket(requester=contact, subject="Mi solicitud")
    world.new_ticket(subject="Solicitud ajena")
    logged(client, user)
    for query in ("", "?view=all", "?view=mine", "?view=breached"):
        response = client.get(URL + query)
        page = parse(response.content)
        html = response.content.decode()
        assert page.tabs == ["Mis solicitudes"]
        assert [row[1] for row in page.rows] == ["Mi solicitud"]
        assert "Solicitud ajena" not in html
        # A Solicitante only searches and filters by state; no saved filters.
        assert 'name="status"' in html and 'name="group"' not in html
        assert "data-saved-filters" not in html


def test_tkt07_row_shows_columns_priority_and_sla_in_words(
    world: TicketWorld, client: Client
) -> None:
    group = SupportGroupFactory.create(name="Mesa N1")
    agent = user_with_role(Role.AGENTE, groups=(group,), full_name="Laura Gómez")
    ticket = world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)
    logged(client, user_with_role(Role.COORDINADOR))
    response = client.get(URL + "?view=all")
    [row] = parse(response.content).rows
    assert row[0] == ticket.number
    assert row[1] == "No carga el módulo de nómina"
    assert row[2] == world.requester.name
    assert row[3] == "P4 Baja"
    assert row[4] == "Asignado"
    assert row[5].startswith("A tiempo · Vence en")
    assert row[6] == "Mesa N1"
    assert row[7] == "Laura Gómez"
    assert f'href="/tickets/{ticket.number}/"' in response.content.decode()


GROUP_HEADER = '<th scope="col">Grupo</th>'


def _ticket_without_group(world: TicketWorld, by: User, subject: str) -> Ticket:
    """A Nuevo ticket created by ``by`` without category, so without group."""
    return create_ticket(
        ticket_type=TicketType.objects.get(prefix="INC"),
        subject=subject,
        description="Sin categoría ni grupo.",
        requester=world.requester,
        impact=Impact.LOW,
        urgency=Urgency.MEDIUM,
        channel=Channel.WEB,
        by=by,
    )


@pytest.mark.parametrize("role", [Role.AGENTE, Role.COORDINADOR])
def test_tkt08_group_column_for_agent_and_coordinator(
    desk: Desk, client: Client, role: str
) -> None:
    """Internal staff see "Grupo" before "Asignado" in every tab; no group: "Sin grupo"."""
    user = logged(client, user_with_role(role, groups=(desk.n1,)))
    desk.new_ticket(subject="Con grupo")
    _ticket_without_group(desk.world, user, "Sin grupo asignado")
    for view in ("mine", "unassigned", "due", "breached", "all"):
        assert client.get(f"{URL}?view={view}").context["show_group"] is True
    for query in ("?view=all", "?view=unassigned"):
        html = client.get(URL + query).content.decode()
        assert GROUP_HEADER in html
        assert html.index(GROUP_HEADER) < html.index('<th scope="col">Asignado</th>')
    response = client.get(URL + "?view=all")
    rows = {row[1]: row for row in parse(response.content).rows}
    assert rows["Con grupo"][6] == "Mesa N1"
    assert rows["Sin grupo asignado"][6] == "Sin grupo"
    assert rows["Sin grupo asignado"][7] == "Sin asignar"
    html = response.content.decode()
    assert '<span class="text-body-secondary">Sin grupo</span>' in html
    # htmx (filters, pages) returns the table with the same column.
    assert GROUP_HEADER in client.get(URL + "?view=all", headers=HTMX).content.decode()


def test_tkt08_requester_does_not_see_group_column(world: TicketWorld, client: Client) -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    contact = ContactFactory.create(user=user, entity=user.entity, email=user.email)
    group = SupportGroupFactory.create(name="Mesa N1")
    ticket = world.new_ticket(requester=contact, subject="Mi solicitud")
    world.move(ticket, S.ASSIGNED, group=group)
    world.new_ticket(requester=contact, subject="Sin grupo todavía")
    logged(client, user)
    for headers in ({}, HTMX):
        response = client.get(URL + "?view=requests", headers=headers)
        html = response.content.decode()
        assert response.context["show_group"] is False
        assert GROUP_HEADER not in html
        assert "Mesa N1" not in html and "Sin grupo<" not in html
        assert all(len(row) == 7 for row in parse(response.content).rows)
        assert len(parse(response.content).rows) == 2


def test_tkt08_group_column_adds_no_queries_per_row(
    world: TicketWorld, client: Client, django_assert_max_num_queries: Any
) -> None:
    """RNF-02: the group comes with the tickets (select_related), not one query per row."""
    logged(client, user_with_role(Role.COORDINADOR))
    world.move(world.new_ticket(), S.ASSIGNED, group=SupportGroupFactory.create())
    baseline = _query_count(client)
    for _ in range(10):
        group = SupportGroupFactory.create()
        agent = user_with_role(Role.AGENTE, groups=(group,))
        world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)
    with django_assert_max_num_queries(baseline):
        response = client.get(URL + "?view=all")
    rows = parse(response.content).rows
    assert len(rows) == 11
    assert len({row[6] for row in rows}) == 11  # every row shows its own group


def _query_count(client: Client) -> int:
    with CaptureQueriesContext(connection) as queries:
        response = client.get(URL + "?view=all")
    assert response.status_code == 200
    return len(queries)


def _tickets(world: TicketWorld, count: int) -> None:
    group = SupportGroupFactory.create()
    agents = [user_with_role(Role.AGENTE, groups=(group,)) for _ in range(3)]
    for index in range(count):
        ticket = world.new_ticket(requester=ContactFactory.create())
        if index % 2:
            world.move(ticket, S.ASSIGNED, group=group, assignee=agents[index % 3])


def test_tkt08_rnf02_query_count_is_constant_with_5_and_30_tickets(
    world: TicketWorld, client: Client
) -> None:
    logged(client, user_with_role(Role.COORDINADOR))
    _tickets(world, 5)
    with_five = _query_count(client)
    _tickets(world, 25)
    with_thirty = _query_count(client)
    assert with_five == with_thirty
    assert with_thirty <= MAX_QUERIES


def test_tkt08_25_per_page_and_links_keep_filters(world: TicketWorld, client: Client) -> None:
    _tickets(world, 30)
    logged(client, user_with_role(Role.COORDINADOR))
    first = client.get(URL + "?view=all&priority=P4")
    assert len(parse(first.content).rows) == 25
    assert "view=all&amp;priority=P4&amp;page=2" in first.content.decode()
    second = client.get(URL + "?view=all&priority=P4&page=2")
    assert len(parse(second.content).rows) == 5
    assert "Página 2 de 2" in second.content.decode()


def test_tkt08_htmx_returns_only_the_table(world: TicketWorld, client: Client) -> None:
    world.new_ticket()
    logged(client, user_with_role(Role.COORDINADOR))
    response = client.get(URL + "?view=all", headers=HTMX)
    html = response.content.decode()
    assert html.lstrip().startswith('<div id="tabla-tickets"')
    assert "<nav" not in html.split('id="tabla-tickets"')[0]
    assert "data-view-tab" not in html
    assert "HX-Request" in response["Vary"]
    full = client.get(URL + "?view=all").content.decode()
    assert 'hx-target="#tabla-tickets"' in full and 'hx-push-url="true"' in full


def test_tkt08_invalid_filters_are_ignored(world: TicketWorld, client: Client) -> None:
    world.new_ticket()
    logged(client, user_with_role(Role.COORDINADOR))
    response = client.get(URL + "?view=nope&status=x&priority=P9&group=abc&entity=999999")
    assert response.status_code == 200
    page = parse(response.content)
    # Unknown view -> default "Mis tickets" (empty); the ticket shows in "Todos".
    assert page.rows == []
    response = client.get(URL + "?view=all&status=x&priority=P9&group=abc")
    assert len(parse(response.content).rows) == 1


@pytest.mark.parametrize(
    ("query", "text"),
    [
        ("?view=mine", "No tiene tickets abiertos asignados"),
        ("?view=unassigned", "No hay tickets sin asignar"),
        ("?view=due", "Ningún ticket está por vencer"),
        ("?view=breached", "No hay tickets incumplidos"),
        ("?view=all", "Aún no hay tickets"),
        ("?view=all&q=inexistente", "No hay tickets con estos filtros"),
    ],
)
def test_tkt08_empty_state_explains_why(
    world: TicketWorld, client: Client, query: str, text: str
) -> None:
    logged(client, user_with_role(Role.COORDINADOR))
    html = client.get(URL + query).content.decode()
    assert text in html
    assert "sd-empty-state" in html


def test_tkt08_empty_state_with_filters_offers_to_clear(world: TicketWorld, client: Client) -> None:
    logged(client, user_with_role(Role.COORDINADOR))
    html = client.get(URL + "?view=due&priority=P1").content.decode()
    assert "Limpiar filtros" in html and 'href="/tickets/?view=due"' in html


# --- "Limpiar filtros" in the filter row --------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "href"),
    [
        ("?view=all", None),
        ("?view=due", None),
        ("?view=all&status=nope&priority=P9", None),  # invalid values are not filters
        ("?view=all&q=nomina", "/tickets/?view=all"),
        ("?view=due&priority=P1", "/tickets/?view=due"),  # keeps the current tab
        ("?view=breached&status=assigned&q=x", "/tickets/?view=breached"),
    ],
)
def test_tkt08_clear_filters_link_only_with_active_filters(
    world: TicketWorld, client: Client, query: str, href: str | None
) -> None:
    logged(client, user_with_role(Role.COORDINADOR))
    slot = clear_filters(client.get(URL + query).content.decode())
    assert slot == {"id": "limpiar-filtros-tickets", "oob": False, "href": href}


def test_tkt08_clear_filters_follows_htmx_changes(world: TicketWorld, client: Client) -> None:
    """htmx replaces only the table: the slot travels out of band, so the link appears and
    disappears without reloading the page."""
    logged(client, user_with_role(Role.COORDINADOR))
    shown = clear_filters(client.get(URL + "?view=due&priority=P2", headers=HTMX).content.decode())
    assert shown == {"id": "limpiar-filtros-tickets", "oob": True, "href": "/tickets/?view=due"}
    hidden = clear_filters(client.get(URL + "?view=due", headers=HTMX).content.decode())
    assert hidden == {"id": "limpiar-filtros-tickets", "oob": True, "href": None}


def test_tkt08_clear_filters_link_resets_the_controls(world: TicketWorld, client: Client) -> None:
    world.new_ticket()
    logged(client, user_with_role(Role.COORDINADOR))
    href = clear_filters(client.get(URL + "?view=all&priority=P1").content.decode())["href"]
    html = client.get(href).content.decode()
    assert len(parse(html.encode()).rows) == 1
    assert 'value="P1" selected' not in html
    assert clear_filters(html)["href"] is None
