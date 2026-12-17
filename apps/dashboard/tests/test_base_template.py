"""Base template, navigation and home page (FND-06; spec 6.2 and 7.1)."""

from __future__ import annotations

import json
from html.parser import HTMLParser

import pytest
from django.conf import settings
from django.contrib import messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.cache import SessionStore
from django.contrib.staticfiles import finders
from django.test import Client, RequestFactory

from apps.accounts.models import User
from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role
from apps.dashboard.views import home

pytestmark = pytest.mark.django_db

NAV_ENTRIES = [
    "Inicio",
    "Tickets",
    "Tareas",
    "Agenda",
    "Contratos",
    "Personal",
    "Reportes",
    "Administración",
]


class PageParser(HTMLParser):
    """Collects what the tests look at: asset URLs, nav entries, htmx config and body attrs."""

    def __init__(self) -> None:
        super().__init__()
        self.asset_urls: list[str] = []
        self.nav_entries: list[str] = []
        self.disabled_nav_entries: list[str] = []
        self.htmx_config: str | None = None
        self.body_attrs: dict[str, str | None] = {}
        self._in_nav_item = False
        self._nav_disabled = False
        self._nav_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "script" and attributes.get("src"):
            self.asset_urls.append(attributes["src"] or "")
        elif tag == "link" and attributes.get("href"):
            self.asset_urls.append(attributes["href"] or "")
        elif tag == "meta" and attributes.get("name") == "htmx-config":
            self.htmx_config = attributes.get("content")
        elif tag == "body":
            self.body_attrs = attributes
        elif tag == "a" and "data-nav-item" in attributes:
            self._in_nav_item = True
            self._nav_disabled = attributes.get("aria-disabled") == "true"
            self._nav_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_nav_item:
            label = "".join(self._nav_text).strip()
            self.nav_entries.append(label)
            if self._nav_disabled:
                self.disabled_nav_entries.append(label)
            self._in_nav_item = False

    def handle_data(self, data: str) -> None:
        if self._in_nav_item:
            self._nav_text.append(data)


@pytest.fixture
def user() -> User:
    """An Administrador: sees the eight entries and "Nuevo ticket" (menu by role: T21)."""
    return User.objects.create_user(
        "ana.perez@example.co", "pass-12345-xyz", full_name="Ana Pérez", role=Role.ADMINISTRADOR
    )


@pytest.fixture
def logged_client(client: Client, user: User) -> Client:
    login_verified(client, user)
    return client


def parse(html: str) -> PageParser:
    parser = PageParser()
    parser.feed(html)
    return parser


def test_fnd06_home_redirects_anonymous_user_to_login(client: Client) -> None:
    response = client.get("/")
    assert response.status_code == 302
    assert response["Location"] == "/ingresar/?next=/"


def test_fnd06_home_renders_base_for_authenticated_user(logged_client: Client) -> None:
    response = logged_client.get("/")
    assert response.status_code == 200
    templates = {t.name for t in response.templates}
    assert {"base.html", "dashboard/home.html"} <= templates
    body = response.content.decode()
    assert "Hola, Ana Pérez. Te damos la bienvenida a la mesa de servicio." in body
    assert '<html lang="es-CO">' in body
    assert 'role="search"' in body
    for text in ("Nuevo ticket", "Notificaciones", "Cerrar sesión", "ana.perez@example.co"):
        assert text in body


def test_fnd06_no_script_or_link_points_to_external_domain(logged_client: Client) -> None:
    urls = parse(logged_client.get("/").content.decode()).asset_urls
    assert urls, "the page must load its CSS and JS"
    external = [u for u in urls if u.lower().startswith(("http:", "https:", "//"))]
    assert external == []
    # Every local asset actually exists in the static directories.
    static_prefix = "/" + settings.STATIC_URL.lstrip("/")
    for url in urls:
        assert url.startswith(static_prefix), url
        assert finders.find(url.removeprefix(static_prefix)), f"missing static file: {url}"


def test_fnd06_sidebar_lists_eight_entries_in_order(logged_client: Client) -> None:
    body = logged_client.get("/").content.decode()
    page = parse(body)
    assert page.nav_entries == NAV_ENTRIES
    assert 'href="/" aria-current="page">Inicio</a>' in body
    # Entries without a screen yet are marked disabled for assistive technology. Inicio,
    # Personal (PER-03), Administración (USR-06) and Tickets (TKT-08) already have their screen.
    assert page.disabled_nav_entries == ["Tareas", "Agenda", "Contratos", "Reportes"]
    assert body.count('href="#" aria-disabled="true"') == len(page.disabled_nav_entries)
    assert 'href="/personal/">Personal</a>' in body
    assert 'href="/administracion/usuarios/">Administración</a>' in body


def test_fnd06_htmx_config_swaps_422_and_503_and_sends_csrf(logged_client: Client) -> None:
    page = parse(logged_client.get("/").content.decode())
    assert page.htmx_config is not None
    config = json.loads(page.htmx_config)
    assert config["includeIndicatorStyles"] is False  # no inline <style> (future CSP)
    codes = [rule["code"] for rule in config["responseHandling"]]
    for code in ("422", "503"):
        rule = config["responseHandling"][codes.index(code)]
        assert rule["swap"] is True
        assert rule["error"] is False
        # htmx uses the first matching rule, so it must come before the generic error rule.
        assert codes.index(code) < codes.index("[45]..")

    headers = json.loads(page.body_attrs["hx-headers"] or "{}")
    assert len(headers["X-CSRFToken"]) >= 32


def test_fnd06_django_messages_are_rendered(rf: RequestFactory, user: User) -> None:
    request = rf.get("/")
    request.user = user
    request.session = SessionStore()
    request._messages = FallbackStorage(request)  # type: ignore[attr-defined]
    messages.error(request, "No se pudo guardar.")

    body = home(request).content.decode()
    assert 'class="alert sd-alert sd-alert--error alert-dismissible fade show" role="alert"' in body
    assert "No se pudo guardar." in body
