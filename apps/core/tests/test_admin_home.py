"""Home page of Administración: cards by permission, 403 for other roles and links
(spec 3, 6.2, 7.3 rule 5; MAIL-01 state of the mailbox)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client
from pytest_django import DjangoAssertNumQueries

from apps.accounts.rules import register_rules as register_accounts_rules
from apps.accounts.tests.mfa import login_verified
from apps.catalog.rules import register_rules as register_catalog_rules
from apps.catalog.tests.factories import TicketTypeFactory
from apps.core import admin_home
from apps.core.admin_home import (
    AdminSection,
    register_admin_section,
    visible_sections,
)
from apps.core.admin_home import register_rules as register_admin_home_rules
from apps.core.permissions import Role, register_rule
from apps.mailintake.models import Mailbox
from apps.mailintake.rules import register_rules as register_mailintake_rules

pytestmark = pytest.mark.django_db

URL = "/administracion/"
SECTION_LINKS = {
    "users": "/administracion/usuarios/",
    "mailbox": "/administracion/buzon/",
    "itil": "/admin/",
}


@pytest.fixture(autouse=True)
def real_rules(isolated_rules: None) -> None:
    """The core conftest empties the rule registry; these pages use the real rules."""
    register_admin_home_rules()
    register_accounts_rules()
    register_catalog_rules()
    register_mailintake_rules()


def _cards(html: str) -> list[str]:
    return [key for key in SECTION_LINKS if f'data-admin-section="{key}"' in html]


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
def test_admin_home_shows_the_sections_with_their_links(
    client: Client, make_user: Callable[..., Any], role: Role
) -> None:
    login_verified(client, make_user(role=role))

    response = client.get(URL)

    assert response.status_code == 200
    html = response.content.decode()
    assert _cards(html) == ["users", "mailbox", "itil"]  # in this order
    for title in ("Usuarios", "Buzón de correo", "Configuración ITIL"):
        assert title in html
    for link in SECTION_LINKS.values():
        assert f'href="{link}"' in html
    assert [section.url for section in visible_sections(response.wsgi_request.user)] == list(
        SECTION_LINKS.values()
    )


@pytest.mark.parametrize("role", [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_admin_home_is_forbidden_to_other_roles(
    client: Client, make_user: Callable[..., Any], role: Role
) -> None:
    login_verified(client, make_user(role=role))
    assert client.get(URL).status_code == 403


def test_admin_home_requires_login(client: Client) -> None:
    response = client.get(URL)
    assert response.status_code == 302 and response["Location"].startswith("/ingresar/")


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
def test_admin_home_menu_entry_leads_to_the_home_page(
    client: Client, make_user: Callable[..., Any], role: Role
) -> None:
    login_verified(client, make_user(role=role))
    body = client.get(URL).content.decode()
    assert 'href="/administracion/" aria-current="page">Administración</a>' in body


def _mailbox(**fields: Any) -> Mailbox:
    return Mailbox.objects.create(
        address="soporte@mesa.local",
        host="imap.mesa.local",
        username="soporte",
        credentials="secreta",
        default_ticket_type=TicketTypeFactory.create(),
        **fields,
    )


def _mailbox_card(client: Client) -> str:
    html = client.get(URL).content.decode()
    start = html.index('data-admin-section="mailbox"')
    return html[start : html.index("</section>", start)]


def test_admin_home_mailbox_card_state(client: Client, make_user: Callable[..., Any]) -> None:
    login_verified(client, make_user(role=Role.ADMINISTRADOR))

    card = _mailbox_card(client)
    assert 'data-section-state="empty"' in card and "Sin configurar" in card

    mailbox = _mailbox(
        last_polled_at=dt.datetime(2027, 3, 3, 14, 0, tzinfo=dt.UTC), consecutive_failures=1
    )
    card = _mailbox_card(client)
    assert 'data-section-state="ok"' in card and "Funcionando" in card
    assert "Última lectura" in card and "03/03/2027 09:00" in card  # America/Bogota
    assert "Fallos seguidos" in card and '<dd class="col-5 mb-1">1</dd>' in card
    assert "secreta" not in card

    Mailbox.objects.filter(pk=mailbox.pk).update(consecutive_failures=3)
    card = _mailbox_card(client)
    assert 'data-section-state="alert"' in card and "Con fallos" in card
    assert '<dd class="col-5 mb-1">3</dd>' in card

    Mailbox.objects.filter(pk=mailbox.pk).update(consecutive_failures=0, is_active=False)
    assert "Inactivo" in _mailbox_card(client)


def test_admin_home_mailbox_card_never_polled(
    client: Client, make_user: Callable[..., Any]
) -> None:
    login_verified(client, make_user(role=Role.COORDINADOR))
    _mailbox()
    card = _mailbox_card(client)
    assert "Nunca" in card and 'href="/administracion/buzon/"' in card


def test_admin_home_card_follows_its_rule(
    make_user: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_home, "_sections", {})
    register_admin_section(
        AdminSection(
            key="prueba",
            order=1,
            title="Prueba",
            description="",
            icon="gear",
            url_name="admin_home",
            action="test.only_consulta",
        )
    )
    admin = make_user(role=Role.ADMINISTRADOR)
    consulta = make_user(role=Role.CONSULTA)
    assert visible_sections(admin) == []  # no rule: denied by default

    def only_consulta(user: Any, obj: Any = None) -> bool:
        return bool(user.role == Role.CONSULTA)

    register_rule("test.only_consulta", only_consulta)
    assert visible_sections(admin) == []
    assert [section.key for section in visible_sections(consulta)] == ["prueba"]


def test_admin_home_query_count(
    client: Client,
    make_user: Callable[..., Any],
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    login_verified(client, make_user(role=Role.ADMINISTRADOR))
    _mailbox()
    with django_assert_max_num_queries(20):  # RNF-02
        assert client.get(URL).status_code == 200
