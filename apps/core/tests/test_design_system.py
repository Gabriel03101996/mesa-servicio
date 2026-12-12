"""FND-06: visual system, components, error pages and component catalog.

Spec 2.6, 6.1 (states with text + icon + color), 6.5, 12.3 and RNF-09 (WCAG 2.1 AA).
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import Client, RequestFactory
from django.urls import clear_url_caches

from apps.accounts.tests.mfa import login_verified
from apps.core import error_views
from apps.core.tests.helpers import reload_root_urls

TOKENS_CSS = Path(django_settings.BASE_DIR) / "static" / "css" / "tokens.css"
AA_MIN_RATIO = 4.5

# Base text/background pairs that are not named -bg/-fg (foreground, background).
BASE_PAIRS = [
    ("color-text", "color-surface"),
    ("color-text", "color-background"),
    ("color-text-muted", "color-surface"),
    ("color-text-muted", "color-background"),
    ("color-primary-contrast", "color-primary"),
    ("color-sidebar-text", "color-sidebar"),
    ("color-sidebar-active", "color-sidebar"),
]


# --- Helpers --------------------------------------------------------------------------------


class Element:
    def __init__(self, tag: str, attrs: dict[str, str | None]) -> None:
        self.tag = tag
        self.attrs = attrs

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())


class FragmentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[Element] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append(Element(tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        self.text.append(data)

    @property
    def visible_text(self) -> str:
        return " ".join(" ".join(self.text).split())


def parse(html: str) -> FragmentParser:
    parser = FragmentParser()
    parser.feed(html)
    return parser


def icons(page: FragmentParser) -> list[Element]:
    return [e for e in page.elements if e.tag == "i" and "bi" in e.classes]


def assert_text_icon_color(html: str, text: str, color_class: str | None) -> FragmentParser:
    page = parse(html)
    assert text in page.visible_text
    found = icons(page)
    assert found, "every state needs an icon"
    for icon in found:
        assert icon.attrs.get("aria-hidden") == "true", "decorative icons are aria-hidden"
        assert any(c.startswith("bi-") for c in icon.classes)
    if color_class:
        assert any(color_class in e.classes for e in page.elements)
    return page


def render(template: str, **context: Any) -> str:
    return render_to_string(f"components/{template}", context)


def read_tokens() -> dict[str, str]:
    css = TOKENS_CSS.read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    return {
        name: value.lower()
        for name, value in re.findall(r"--sd-([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{6})\b", css)
    }


def relative_luminance(hex_color: str) -> float:
    """WCAG 2.1 relative luminance of an sRGB #rrggbb color."""
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(a: str, b: str) -> float:
    lighter, darker = sorted((relative_luminance(a), relative_luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def status_pairs() -> list[tuple[str, str]]:
    tokens = read_tokens()
    return [(name[:-3] + "-fg", name) for name in tokens if name.endswith("-bg")]


# --- Components -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "text", "css"),
    [
        (1, "P1 Crítica", "sd-badge--p1"),
        (2, "P2 Alta", "sd-badge--p2"),
        (3, "P3 Media", "sd-badge--p3"),
        (4, "P4 Baja", "sd-badge--p4"),
        ("1", "P1 Crítica", "sd-badge--p1"),
    ],
)
def test_fnd06_priority_badge_renders_text_and_icon(level: Any, text: str, css: str) -> None:
    assert_text_icon_color(render("priority_badge.html", level=level), text, css)


@pytest.mark.parametrize(
    ("state", "text", "css"),
    [
        ("ok", "A tiempo", "sd-badge--sla-ok"),
        ("warning", "Por vencer", "sd-badge--sla-warning"),
        ("breached", "Incumplido", "sd-badge--sla-breached"),
        ("paused", "Pausado", "sd-badge--sla-paused"),
    ],
)
def test_fnd06_sla_badge_renders_text_time_and_icon(state: str, text: str, css: str) -> None:
    html = render("sla_badge.html", state=state, remaining="Vence en 2 h")
    page = assert_text_icon_color(html, text, css)
    assert "Vence en 2 h" in page.visible_text


@pytest.mark.parametrize(
    ("health", "text", "css"),
    [
        ("green", "A tiempo", "sd-badge--task-green"),
        ("yellow", "En riesgo", "sd-badge--task-yellow"),
        ("red", "Atrasada", "sd-badge--task-red"),
    ],
)
def test_fnd06_task_health_badge_renders_text_and_icon(health: str, text: str, css: str) -> None:
    assert_text_icon_color(render("task_health_badge.html", health=health), text, css)


@pytest.mark.parametrize(
    ("template", "context"),
    [
        ("priority_badge.html", {"level": 7}),
        ("sla_badge.html", {"state": "unknown", "remaining": "x"}),
        ("task_health_badge.html", {"health": "blue"}),
    ],
)
def test_fnd06_badges_render_nothing_for_unknown_values(
    template: str, context: dict[str, Any]
) -> None:
    assert render(template, **context).strip() == ""


@pytest.mark.parametrize(
    ("level", "kind", "css", "role"),
    [
        ("success", "Éxito", "sd-alert--success", "status"),
        ("warning", "Aviso", "sd-alert--warning", "alert"),
        ("error", "Error", "sd-alert--error", "alert"),
        ("danger", "Error", "sd-alert--error", "alert"),
        ("info", "Información", "sd-alert--info", "status"),
        ("debug", "Información", "sd-alert--info", "status"),
    ],
)
def test_fnd06_message_renders_text_and_icon(level: str, kind: str, css: str, role: str) -> None:
    html = render("message.html", level=level, text="Guardado.")
    page = assert_text_icon_color(html, "Guardado.", css)
    assert f"{kind}:" in page.visible_text  # the level is also given in words
    assert any(e.attrs.get("role") == role for e in page.elements)


def test_fnd06_message_dismissible_and_action() -> None:
    html = render(
        "message.html",
        level="error",
        text="No se pudo enviar.",
        dismissible=True,
        action_url="/reintentar/",
        action_label="Reintentar",
    )
    page = parse(html)
    assert any(e.attrs.get("aria-label") == "Cerrar" for e in page.elements)
    assert any(e.tag == "a" and e.attrs.get("href") == "/reintentar/" for e in page.elements)
    assert "Reintentar" in page.visible_text


@pytest.mark.parametrize(
    ("variant", "css"), [("primary", "btn-primary"), ("secondary", "btn-outline-secondary")]
)
def test_fnd06_button_renders_text_and_icon(variant: str, css: str) -> None:
    html = render("button.html", label="Nuevo ticket", variant=variant, icon="plus-lg")
    page = assert_text_icon_color(html, "Nuevo ticket", css)
    button = next(e for e in page.elements if e.tag == "button")
    assert button.attrs.get("type") == "submit"


def test_fnd06_button_defaults_to_primary_and_can_be_a_link() -> None:
    page = parse(render("button.html", label="Ir a Inicio", href="/"))
    link = next(e for e in page.elements if e.tag == "a")
    assert link.attrs.get("href") == "/"
    assert "btn-primary" in link.classes
    assert "Ir a Inicio" in page.visible_text


def test_fnd06_empty_state_with_action() -> None:
    html = render(
        "empty_state.html",
        title="No tiene tickets asignados",
        text="Cuando tome un ticket, aparecerá aquí.",
        action_label="Ver sin asignar",
        action_url="/tickets/sin-asignar/",
    )
    page = assert_text_icon_color(html, "No tiene tickets asignados", "sd-empty-state")
    assert "Cuando tome un ticket, aparecerá aquí." in page.visible_text
    assert "Ver sin asignar" in page.visible_text
    assert any(e.attrs.get("href") == "/tickets/sin-asignar/" for e in page.elements)


def test_fnd06_empty_state_action_is_optional() -> None:
    html = render("empty_state.html", title="Sin eventos", text="No hay fechas esta semana.")
    page = assert_text_icon_color(html, "Sin eventos", "sd-empty-state")
    assert "No hay fechas esta semana." in page.visible_text
    assert not any(e.tag in ("a", "button") for e in page.elements)


def test_fnd06_error_message_fragment_uses_message_component() -> None:
    html = render_to_string("components/error_message.html", {"message": "No se pudo."})
    assert_text_icon_color(html, "No se pudo.", "sd-alert--error")


# --- Tokens and contrast --------------------------------------------------------------------


def test_fnd06_tokens_define_every_state_of_spec_6_5() -> None:
    tokens = read_tokens()
    states = [
        *(f"priority-p{n}" for n in range(1, 5)),
        *(f"sla-{s}" for s in ("ok", "warning", "breached", "paused")),
        *(f"task-{s}" for s in ("green", "yellow", "red")),
        *(f"message-{s}" for s in ("success", "warning", "error", "info")),
    ]
    for state in states:
        assert f"{state}-bg" in tokens, state
        assert f"{state}-fg" in tokens, state


def test_fnd06_every_bg_token_has_fg_pair() -> None:
    tokens = read_tokens()
    missing = [fg for fg, _bg in status_pairs() if fg not in tokens]
    assert missing == []


@pytest.mark.parametrize(("fg", "bg"), BASE_PAIRS + status_pairs())
def test_fnd06_rnf09_token_pair_contrast_is_at_least_4_5(fg: str, bg: str) -> None:
    tokens = read_tokens()
    ratio = contrast_ratio(tokens[fg], tokens[bg])
    assert ratio >= AA_MIN_RATIO, f"--sd-{fg} on --sd-{bg}: {ratio:.2f}:1"


def test_fnd06_contrast_formula_matches_wcag_reference_values() -> None:
    assert contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast_ratio("#ffffff", "#ffffff") == pytest.approx(1.0)
    assert contrast_ratio("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)


# --- Bootstrap Icons ------------------------------------------------------------------------


def test_fnd06_bootstrap_icons_are_vendored_with_fonts() -> None:
    for path in (
        "vendor/bootstrap-icons/bootstrap-icons.min.css",
        "vendor/bootstrap-icons/fonts/bootstrap-icons.woff2",
        "vendor/bootstrap-icons/fonts/bootstrap-icons.woff",
    ):
        assert finders.find(path), path
    readme = (Path(django_settings.BASE_DIR) / "static" / "vendor" / "README.md").read_text()
    assert "bootstrap-icons 1.13.2" in readme


# --- Error pages ----------------------------------------------------------------------------


@pytest.fixture
def anon_client() -> Client:
    return Client(raise_request_exception=False)


@pytest.mark.django_db
def test_fnd06_404_without_session_uses_base_without_user_menu(anon_client: Client) -> None:
    response = anon_client.get("/no-existe/")
    body = response.content.decode()
    assert response.status_code == 404
    assert "base.html" in [t.name for t in response.templates]
    assert "Página no encontrada" in body
    assert 'href="/"' in body
    assert "Ir a Inicio" in body
    for absent in ("Cerrar sesión", "barra-lateral", 'role="search"', "Notificaciones"):
        assert absent not in body
    assert "sd-main--full" in body


@pytest.mark.django_db
def test_fnd06_404_with_session_shows_user_menu(anon_client: Client, make_user: Any) -> None:
    user = make_user(full_name="Ana Pérez")
    login_verified(anon_client, user)
    response = anon_client.get("/no-existe/", headers={"X-Request-ID": "rid-404"})
    body = response.content.decode()
    assert response.status_code == 404
    assert "Página no encontrada" in body
    for present in ("Cerrar sesión", user.email, "barra-lateral", 'role="search"'):
        assert present in body
    assert "rid-404" in body  # spec 12.3: request ID on every error page


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("view", "text"),
    [
        (error_views.bad_request, "Solicitud no válida"),
        (error_views.permission_denied, "Acceso denegado"),
    ],
)
def test_fnd06_400_and_403_extend_base(anon_client: Client, view: Any, text: str) -> None:
    request = anon_client.get("/no-existe/").wsgi_request
    body = view(request).content.decode()
    assert text in body
    assert "vendor/bootstrap-icons/bootstrap-icons.min.css" in body  # from base.html
    assert "<style>" not in body


def test_fnd06_500_stays_standalone_without_database_queries() -> None:
    """Without the ``db`` fixture pytest-django blocks the database: any query would raise."""
    response = error_views.server_error(RequestFactory().get("/"))
    body = response.content.decode()
    assert response.status_code == 500
    assert "Error del servidor" in body
    assert "<style>" in body  # its own styles: it does not extend base.html
    assert "bootstrap.min.css" not in body


# --- Component catalog ----------------------------------------------------------------------


@pytest.mark.django_db
def test_fnd06_component_catalog_absent_when_debug_false(
    settings: Any, anon_client: Client
) -> None:
    module = reload_root_urls(settings, debug=False)
    try:
        assert not any("__componentes__" in str(p.pattern) for p in module.urlpatterns)
        assert anon_client.get("/__componentes__/").status_code == 404
    finally:
        clear_url_caches()


@pytest.mark.django_db
def test_fnd06_component_catalog_present_when_debug_true(
    settings: Any, anon_client: Client
) -> None:
    reload_root_urls(settings, debug=True)
    try:
        response = anon_client.get("/__componentes__/")
        body = response.content.decode()
        assert response.status_code == 200
        for text in ("P1 Crítica", "Incumplido", "Atrasada", "Guardado.", "Nuevo ticket"):
            assert text in body
    finally:
        reload_root_urls(settings, debug=False)
