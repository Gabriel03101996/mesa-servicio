"""PER-03: staff directory and read-only record (spec 4.4, 6.3, 6.5, PER-05, RNF-02, RNF-07)."""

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
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.catalog.tests.factories import ServiceFactory
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role, can
from apps.core.tests.helpers import clear_filters
from apps.staff.models import StaffMember, StaffStatus, SupportLevel
from apps.staff.rules import LIST_MEMBERS
from apps.staff.selectors import list_staff, looks_like_document
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db

URL = "/personal/"
HTMX = {"HX-Request": "true"}
MAX_QUERIES = 20  # RNF-02
DOCUMENT = "1098765432"
EXPLICIT = {"buscar": "1"}  # sent only by the submit button (Enter or "Buscar")


class RowParser(HTMLParser):
    """Collects the visible text of each cell of the directory rows."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_row = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr" and "data-member-row" in dict(attrs):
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
    return [row[0] for row in rows(html)]


def logged(client: Client, role: str) -> User:
    user = UserFactory.create(role=role)
    login_verified(client, user)
    return user


def detail_url(member: StaffMember) -> str:
    return f"/personal/{member.pk}/"


# --- Permissions --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.ADMINISTRADOR, True),
        (Role.COORDINADOR, True),
        (Role.AGENTE, True),
        (Role.SOLICITANTE, False),
        (Role.CONSULTA, False),
    ],
)
def test_per03_list_members_rule_by_role(role: Role, allowed: bool) -> None:
    assert can(UserFactory.create(role=role), LIST_MEMBERS) is allowed


@pytest.mark.parametrize(
    ("role", "status"),
    [
        (Role.ADMINISTRADOR, 200),
        (Role.COORDINADOR, 200),
        (Role.AGENTE, 200),
        (Role.SOLICITANTE, 403),
        (Role.CONSULTA, 403),
    ],
)
def test_per03_directory_and_record_access_by_role(client: Client, role: Role, status: int) -> None:
    member = StaffMemberFactory.create()
    logged(client, role)
    assert client.get(URL).status_code == status
    assert client.get(detail_url(member)).status_code == status


def test_per03_anonymous_redirects_to_login(client: Client) -> None:
    member = StaffMemberFactory.create()
    for url in (URL, detail_url(member)):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("login"))


def test_per03_unknown_record_is_404(client: Client) -> None:
    logged(client, Role.AGENTE)
    assert client.get("/personal/999999/").status_code == 404


def test_per03_url_is_the_personal_menu_entry(client: Client) -> None:
    logged(client, Role.AGENTE)
    html = client.get(URL).content.decode()
    assert reverse("staff:member_list") == URL
    assert f'href="{URL}" aria-current="page">Personal</a>' in html


def test_per03_agent_sees_no_new_member_edit_or_show_button(client: Client) -> None:
    member = StaffMemberFactory.create(document_number=DOCUMENT, personal_phone="3001239876")
    logged(client, Role.AGENTE)
    directory = client.get(URL).content.decode()
    record = client.get(detail_url(member)).content.decode()
    assert "Nuevo integrante" not in directory
    assert "Editar" not in record
    assert "Mostrar" not in record
    assert "Datos sensibles" not in record
    assert "5432" not in record  # not even the masked tail (PER-05)
    assert DOCUMENT not in record


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
def test_per03_admin_and_coordinator_see_actions_and_masked_data(
    client: Client, role: Role
) -> None:
    member = StaffMemberFactory.create(document_number=DOCUMENT, personal_phone="3001239876")
    logged(client, role)
    directory = client.get(URL).content.decode()
    record = client.get(detail_url(member)).content.decode()
    assert "Nuevo integrante" in directory
    assert reverse("staff:member_create") in directory
    assert reverse("staff:member_edit", args=[member.pk]) in record
    assert "Mostrar" in record
    assert "••••••5432" in record
    assert "••••••9876" in record
    assert DOCUMENT not in record  # the full value only through the audited POST


def test_per03_record_shows_work_data(client: Client) -> None:
    group = SupportGroupFactory.create(name="Redes")
    service = ServiceFactory.create(name="Correo institucional")
    member = StaffMemberFactory.create(
        full_name="Laura Gómez",
        position="Ingeniera de redes",
        level=SupportLevel.N2,
        work_email="laura@example.co",
        work_phone="6015550000",
    )
    member.groups.set([group])
    member.skills.set([service])
    logged(client, Role.AGENTE)
    html = client.get(detail_url(member)).content.decode()
    for text in (
        "Laura Gómez",
        "Ingeniera de redes",
        "Nivel 2",
        "Redes",
        "Correo institucional",
        "laura@example.co",
        "6015550000",
        "15/01/2025",
        "Activo",
    ):
        assert text in html


# --- Table, filters and search ------------------------------------------------------------


def test_per03_table_columns_and_status_with_text_and_icon(client: Client) -> None:
    group = SupportGroupFactory.create(name="Mesa N1")
    service = ServiceFactory.create(name="Ofimática")
    member = StaffMemberFactory.create(
        full_name="Pedro Ruiz", position="Técnico", level=SupportLevel.N3
    )
    member.groups.set([group])
    member.skills.set([service])
    StaffMemberFactory.create(full_name="Rita Retirada", status=StaffStatus.RETIRED)
    logged(client, Role.AGENTE)
    response = client.get(URL, {"status": "all"})  # PER-04: retired only on demand
    html = response.content.decode()
    assert rows(response.content) == [
        ["Pedro Ruiz", "Técnico", "Nivel 3", "Mesa N1", "Ofimática", "Activo", "0"],
        ["Rita Retirada", "Analista de soporte", "Nivel 1", "—", "—", "Retirado", "0"],
    ]
    assert "bi-person-dash" in html and "bi-check-circle" in html


def test_per03_filters_by_group_level_skill_and_status(client: Client) -> None:
    group = SupportGroupFactory.create()
    service = ServiceFactory.create()
    in_group = StaffMemberFactory.create(full_name="A en grupo")
    in_group.groups.set([group])
    skilled = StaffMemberFactory.create(full_name="B especialista")
    skilled.skills.set([service])
    StaffMemberFactory.create(full_name="C nivel 3", level=SupportLevel.N3)
    StaffMemberFactory.create(full_name="D retirado", status=StaffStatus.RETIRED)
    logged(client, Role.AGENTE)
    assert names(client.get(URL, {"group": group.pk}).content) == ["A en grupo"]
    assert names(client.get(URL, {"skill": service.pk}).content) == ["B especialista"]
    assert names(client.get(URL, {"level": "N3"}).content) == ["C nivel 3"]
    assert names(client.get(URL, {"status": "retired"}).content) == ["D retirado"]
    assert len(names(client.get(URL, {"status": "active"}).content)) == 3


def test_per03_member_in_two_groups_listed_once(client: Client) -> None:
    groups = SupportGroupFactory.create_batch(2)
    member = StaffMemberFactory.create(full_name="Doble grupo")
    member.groups.set(groups)
    member.skills.set(ServiceFactory.create_batch(2))
    logged(client, Role.AGENTE)
    assert names(client.get(URL, {"group": groups[0].pk}).content) == ["Doble grupo"]


def test_per03_invalid_filters_are_ignored(client: Client) -> None:
    StaffMemberFactory.create_batch(2)
    logged(client, Role.AGENTE)
    response = client.get(URL, {"group": "x", "level": "N9", "skill": "999999", "status": "?"})
    assert response.status_code == 200
    assert len(names(response.content)) == 2


@pytest.mark.parametrize("term", ["jose", "José", "JOSE", "PÉREZ", "perez"])
def test_per03_search_by_name_ignores_case_and_accents(client: Client, term: str) -> None:
    StaffMemberFactory.create(full_name="José Pérez")
    StaffMemberFactory.create(full_name="Jose Perez Sin Tilde")
    StaffMemberFactory.create(full_name="María Gómez")
    logged(client, Role.AGENTE)
    assert sorted(names(client.get(URL, {"q": term}).content)) == [
        "Jose Perez Sin Tilde",
        "José Pérez",
    ]


def test_per03_search_by_position_ignores_accents(client: Client) -> None:
    StaffMemberFactory.create(full_name="Ana", position="Técnica de campo")
    StaffMemberFactory.create(full_name="Beto", position="Analista")
    logged(client, Role.AGENTE)
    assert names(client.get(URL, {"q": "tecnica"}).content) == ["Ana"]


def test_per03_pagination_25_per_page(client: Client) -> None:
    StaffMemberFactory.create_batch(30)
    logged(client, Role.AGENTE)
    first = client.get(URL)
    second = client.get(URL, {"page": 2})
    assert len(rows(first.content)) == 25
    assert len(rows(second.content)) == 5
    assert "Página 1 de 2" in first.content.decode()
    assert "30 integrantes" in first.content.decode()


def test_per03_pagination_links_keep_filters(client: Client) -> None:
    StaffMemberFactory.create_batch(26, level=SupportLevel.N2)
    logged(client, Role.AGENTE)
    html = client.get(URL, {"level": "N2"}).content.decode()
    assert "?level=N2&amp;page=2" in html


def test_per03_htmx_returns_only_the_table(client: Client) -> None:
    StaffMemberFactory.create(full_name="Solo tabla")
    logged(client, Role.AGENTE)
    response = client.get(URL, {"q": "solo"}, headers=HTMX)
    html = response.content.decode()
    assert html.lstrip().startswith('<div id="tabla-personal"')
    assert "<html" not in html
    assert names(response.content) == ["Solo tabla"]
    assert "HX-Request" in response["Vary"]


def test_per03_full_page_has_filters_in_one_row_bound_to_url(client: Client) -> None:
    logged(client, Role.AGENTE)
    html = client.get(URL, {"q": "ana"}).content.decode()
    assert 'hx-target="#tabla-personal"' in html
    assert 'hx-push-url="true"' in html
    assert 'value="ana"' in html


def test_per03_only_the_submit_button_marks_an_explicit_search(client: Client) -> None:
    """The form issues only the submit; the live search comes from an inner element whose
    hx-include (FormData of the form) never carries the button."""
    logged(client, Role.COORDINADOR)
    html = client.get(URL).content.decode()
    assert 'hx-trigger="submit"' in html
    assert 'name="buscar" value="1"' in html
    assert "<span>Buscar</span>" in html
    start = html.index("data-live-search")
    live = html[start : html.index(">", start)]  # the opening tag of the live-search element
    assert 'hx-include="closest form"' in live
    assert 'hx-trigger="input changed delay:400ms from:#id_q, change from:select"' in live


def test_per03_empty_state_with_filters_offers_to_clear(client: Client) -> None:
    StaffMemberFactory.create(full_name="Alguien")
    logged(client, Role.AGENTE)
    html = client.get(URL, {"q": "nadie"}).content.decode()
    assert "No hay integrantes con estos filtros" in html
    assert "Limpiar filtros" in html


def test_per03_empty_directory_offers_new_member_to_coordinator(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    html = client.get(URL).content.decode()
    assert "Aún no hay fichas de personal" in html
    assert html.count(reverse("staff:member_create")) == 2  # header button and empty state


def test_per03_empty_directory_without_action_for_agent(client: Client) -> None:
    logged(client, Role.AGENTE)
    html = client.get(URL).content.decode()
    assert "Aún no hay fichas de personal" in html
    assert reverse("staff:member_create") not in html


# --- Search by document (PER-05, RNF-07) --------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1098765432", True),
        ("1.098.765.432", True),
        ("1 098 765", True),
        ("123456", True),
        ("12345", False),
        ("1.2.3.4.5", False),
        ("CE123456", False),
        ("123-456-789", False),
        ("", False),
        ("   ", False),
    ],
)
def test_per03_looks_like_document(text: str, expected: bool) -> None:
    assert looks_like_document(text) is expected


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
@pytest.mark.parametrize("term", ["1098765432", "1.098.765.432", " 1 098 765 432 "])
def test_per03_document_search_with_permission_finds_and_audits(
    client: Client, role: Role, term: str
) -> None:
    StaffMemberFactory.create(full_name="Con documento", document_number=DOCUMENT)
    StaffMemberFactory.create(full_name="Otra persona")
    user = logged(client, role)
    assert names(client.get(URL, {"q": term, **EXPLICIT}).content) == ["Con documento"]
    event = AuditEvent.objects.get(action=AuditAction.STAFF_DOCUMENT_SEARCHED)
    assert event.actor == user
    assert event.object_type == "staff.staffmember"
    assert event.detail == {"document_last4": "5432"}
    assert DOCUMENT not in str(event.detail)


def test_per03_document_search_without_match_is_also_audited(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    client.get(URL, {"q": "55554444", **EXPLICIT})
    event = AuditEvent.objects.get(action=AuditAction.STAFF_DOCUMENT_SEARCHED)
    assert event.detail == {"document_last4": "4444"}


def test_per03_document_search_without_permission_not_matched_nor_audited(
    client: Client,
) -> None:
    StaffMemberFactory.create(full_name="Con documento", document_number=DOCUMENT)
    logged(client, Role.AGENTE)
    html = client.get(URL, {"q": DOCUMENT, **EXPLICIT}).content
    assert names(html) == []
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_DOCUMENT_SEARCHED).exists()


def test_per03_name_search_is_not_audited(client: Client) -> None:
    StaffMemberFactory.create(full_name="Ana")
    logged(client, Role.COORDINADOR)
    client.get(URL, {"q": "ana", **EXPLICIT})
    client.get(URL, {"q": "12345", **EXPLICIT})  # too short to be a document
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_DOCUMENT_SEARCHED).exists()


def test_per03_selector_reports_document_tail_only_with_permission() -> None:
    StaffMemberFactory.create(document_number=DOCUMENT)
    coordinator = UserFactory.create(role=Role.COORDINADOR)
    agent = UserFactory.create(role=Role.AGENTE)
    with_permission = list_staff(search="1.098.765.432", by_document=True, user=coordinator)
    without = list_staff(search="1.098.765.432", by_document=True, user=agent)
    assert with_permission.document_tail == "5432"
    assert with_permission.members.count() == 1
    assert not with_permission.document_deferred
    assert without.document_tail == ""
    assert without.members.count() == 0
    assert not without.document_deferred


def test_per03_selector_searches_document_only_when_asked() -> None:
    StaffMemberFactory.create(document_number=DOCUMENT)
    coordinator = UserFactory.create(role=Role.COORDINADOR)
    result = list_staff(search=DOCUMENT, user=coordinator)
    assert result.document_tail == ""
    assert result.members.count() == 0
    assert result.document_deferred


def test_per03_live_document_search_neither_searches_nor_audits(client: Client) -> None:
    """While typing, htmx sends the text without the button: no blind-index search, no
    AuditEvent, and 204 so the table is not replaced (a late live request cannot hide the
    result of an explicit search)."""
    StaffMemberFactory.create(full_name="Con documento", document_number=DOCUMENT)
    logged(client, Role.COORDINADOR)
    response = client.get(URL, {"q": DOCUMENT}, headers=HTMX)
    assert response.status_code == 204
    assert response.content == b""
    assert "HX-Request" in response["Vary"]
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_DOCUMENT_SEARCHED).exists()


def test_per03_explicit_document_search_with_htmx_finds_and_audits(client: Client) -> None:
    StaffMemberFactory.create(full_name="Con documento", document_number=DOCUMENT)
    user = logged(client, Role.COORDINADOR)
    response = client.get(URL, {"q": DOCUMENT, **EXPLICIT}, headers=HTMX)
    assert response.status_code == 200
    assert names(response.content) == ["Con documento"]
    event = AuditEvent.objects.get(action=AuditAction.STAFF_DOCUMENT_SEARCHED)
    assert event.actor == user
    assert event.detail == {"document_last4": "5432"}


def test_per03_page_load_without_submit_does_not_search_document(client: Client) -> None:
    """A URL without the button (a live search pushed to history, a pagination link) shows
    the page but neither searches by document nor audits."""
    StaffMemberFactory.create(full_name="Con documento", document_number=DOCUMENT)
    logged(client, Role.COORDINADOR)
    response = client.get(URL, {"q": DOCUMENT})
    assert response.status_code == 200
    assert names(response.content) == []
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_DOCUMENT_SEARCHED).exists()


def test_per03_live_name_search_still_updates_the_table(client: Client) -> None:
    StaffMemberFactory.create(full_name="Ana")
    logged(client, Role.COORDINADOR)
    response = client.get(URL, {"q": "ana"}, headers=HTMX)
    assert response.status_code == 200
    assert names(response.content) == ["Ana"]


# --- Queries (RNF-02) ---------------------------------------------------------------------


def _seed(total: int) -> list[StaffMember]:
    groups = SupportGroupFactory.create_batch(3)
    services = ServiceFactory.create_batch(3)
    members = []
    for index in range(total):
        member = StaffMemberFactory.create(level=SupportLevel.values[index % 3])
        member.groups.set(groups[: 1 + index % 3])
        member.skills.set(services[: index % 3])
        members.append(member)
    return members


def _count_queries(client: Client, url: str) -> int:
    with CaptureQueriesContext(connection) as queries:
        assert client.get(url).status_code == 200
    return len(queries)


def test_per03_directory_query_count_is_constant_with_5_and_30_records(
    client: Client, django_assert_num_queries: Callable[..., Any]
) -> None:
    logged(client, Role.COORDINADOR)
    _seed(5)
    with_five = _count_queries(client, URL)
    assert with_five <= MAX_QUERIES
    _seed(25)
    with django_assert_num_queries(with_five):
        assert client.get(URL).status_code == 200


def test_per03_record_query_count_is_constant(
    client: Client, django_assert_num_queries: Callable[..., Any]
) -> None:
    logged(client, Role.COORDINADOR)
    small = _seed(1)[0]
    with_one = _count_queries(client, detail_url(small))
    assert with_one <= MAX_QUERIES
    big = StaffMemberFactory.create()
    big.groups.set(SupportGroupFactory.create_batch(5))
    big.skills.set(ServiceFactory.create_batch(5))
    with django_assert_num_queries(with_one):
        assert client.get(detail_url(big)).status_code == 200


# --- "Limpiar filtros" in the filter row (same behavior as /tickets/) -------------------------


@pytest.mark.parametrize(
    ("query", "href"),
    [
        ("", None),
        ("?level=N9&status=nope", None),  # invalid values are not filters
        ("?q=ana", URL),
        ("?level=N1", URL),
        ("?status=active&q=x", URL),
    ],
)
def test_per03_clear_filters_link_only_with_active_filters(
    client: Client, query: str, href: str | None
) -> None:
    logged(client, Role.COORDINADOR)
    slot = clear_filters(client.get(URL + query).content.decode())
    assert slot == {"id": "limpiar-filtros-personal", "oob": False, "href": href}


def test_per03_clear_filters_follows_htmx_changes(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    shown = clear_filters(client.get(URL + "?level=N2", headers=HTMX).content.decode())
    assert shown == {"id": "limpiar-filtros-personal", "oob": True, "href": URL}
    hidden = clear_filters(client.get(URL, headers=HTMX).content.decode())
    assert hidden == {"id": "limpiar-filtros-personal", "oob": True, "href": None}
