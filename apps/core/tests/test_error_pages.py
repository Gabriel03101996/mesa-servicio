"""FND-04: error pages, CSRF failure view, preview routes and Sentry (spec 12.3, 12.4)."""

import importlib
from typing import Any
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.urls import clear_url_caches, path

from apps.core import error_views, observability
from apps.core.logging import LogContext, reset_context, set_context

TECHNICAL = ("Traceback", "RuntimeError", "Django", "boom", ".py", "settings")
CSRF_TEXT = "La página expiró por seguridad. Recárguela e intente de nuevo."


def _raise(exc: Exception) -> Any:
    def view(request: HttpRequest) -> HttpResponse:
        raise exc

    return view


urlpatterns = [
    path("bad/", _raise(SuspiciousOperation("boom"))),
    path("denied/", _raise(PermissionDenied("boom"))),
    path("crash/", _raise(RuntimeError("boom"))),
    path("post/", lambda request: HttpResponse("ok")),
]
handler400 = "apps.core.error_views.bad_request"
handler403 = "apps.core.error_views.permission_denied"
handler404 = "apps.core.error_views.page_not_found"
handler500 = "apps.core.error_views.server_error"


@pytest.fixture(autouse=True)
def _urlconf(settings: Any) -> None:
    settings.ROOT_URLCONF = __name__
    settings.DEBUG = False


@pytest.fixture
def client() -> Client:
    return Client(raise_request_exception=False)


def _assert_clean(response: Any, status: int, text: str) -> str:
    body: str = response.content.decode()
    assert response.status_code == status
    assert text in body
    assert 'href="/"' in body
    assert 'lang="es-CO"' in body
    for fragment in TECHNICAL:
        assert fragment not in body
    return body


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "status", "text"),
    [
        ("/missing/", 404, "Página no encontrada"),
        ("/bad/", 400, "Solicitud no válida"),
        ("/denied/", 403, "Acceso denegado"),
        ("/crash/", 500, "Error del servidor"),
    ],
)
def test_fnd04_error_pages_are_spanish_without_technical_details(
    client: Client, url: str, status: int, text: str
) -> None:
    _assert_clean(client.get(url), status, text)


@pytest.mark.django_db
def test_fnd04_500_shows_request_id_from_header(client: Client) -> None:
    response = client.get("/crash/", headers={"X-Request-ID": "abc-123"})
    assert "abc-123" in response.content.decode()


@pytest.mark.django_db
def test_fnd04_500_shows_generated_request_id(client: Client) -> None:
    response = client.get("/crash/")
    assert response["X-Request-ID"] in response.content.decode()


def test_fnd04_500_makes_no_database_queries() -> None:
    """Without the ``db`` fixture pytest-django blocks the database: any query would raise."""
    request = RequestFactory().get("/")
    token = set_context(LogContext(request_id="rid-1"))
    try:
        response = error_views.server_error(request)
    finally:
        reset_context(token)
    assert response.status_code == 500
    assert "rid-1" in response.content.decode()


def test_fnd04_500_without_request_id_omits_the_line() -> None:
    response = error_views.server_error(RequestFactory().get("/"))
    assert "ID de petición" not in response.content.decode()


@pytest.mark.django_db
def test_fnd04_csrf_failure_view() -> None:
    client = Client(enforce_csrf_checks=True)
    response = client.post("/post/")
    assert response.status_code == 403
    assert CSRF_TEXT in response.content.decode()
    assert 'href="/"' in response.content.decode()


def test_fnd04_csrf_failure_view_is_configured(settings: Any) -> None:
    assert settings.CSRF_FAILURE_VIEW == "apps.core.error_views.csrf_failure"


def _reload_urls(settings: Any, debug: bool) -> Any:
    settings.ROOT_URLCONF = "config.urls"
    settings.DEBUG = debug
    import config.urls

    clear_url_caches()
    return importlib.reload(config.urls)


@pytest.mark.django_db
def test_fnd04_preview_routes_absent_when_debug_false(settings: Any, client: Client) -> None:
    module = _reload_urls(settings, debug=False)
    try:
        assert not any("__errores__" in str(p.pattern) for p in module.urlpatterns)
        assert client.get("/__errores__/500/").status_code == 404
    finally:
        clear_url_caches()


@pytest.mark.django_db
@pytest.mark.parametrize("code", [400, 403, 404, 500])
def test_fnd04_preview_routes_present_when_debug_true(
    settings: Any, client: Client, code: int
) -> None:
    _reload_urls(settings, debug=True)
    try:
        assert client.get(f"/__errores__/{code}/").status_code == code
        assert client.get("/__errores__/418/").status_code == 404
    finally:
        _reload_urls(settings, debug=False)


def test_fnd04_sentry_inactive_without_dsn() -> None:
    with mock.patch("sentry_sdk.init") as init:
        assert observability.init_sentry("", "test") is False
    init.assert_not_called()


def test_fnd04_sentry_init_with_dsn_uses_integrations_and_no_pii() -> None:
    with mock.patch("sentry_sdk.init") as init:
        assert observability.init_sentry("https://k@o0.ingest.sentry.io/1", "production") is True
    kwargs = init.call_args.kwargs
    names = {type(i).__name__ for i in kwargs["integrations"]}
    assert names == {"DjangoIntegration", "CeleryIntegration"}
    assert kwargs["data_collection"]["user_info"] is False
    assert kwargs["before_send"] is observability.add_request_id_tag


def test_fnd04_sentry_events_carry_request_id_tag() -> None:
    token = set_context(LogContext(request_id="rid-9"))
    try:
        event = observability.add_request_id_tag({}, {})
    finally:
        reset_context(token)
    assert event["tags"]["request_id"] == "rid-9"
    assert observability.add_request_id_tag({}, {}) == {}
