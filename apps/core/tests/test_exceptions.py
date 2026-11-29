"""FND-04: business exceptions and their centralized handling (spec 12.1)."""

import logging
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.test import Client

from apps.core.exceptions import (
    BusinessRuleViolation,
    ConcurrencyConflict,
    DomainError,
    ExternalServiceError,
    InvalidTransition,
)

TEMPLATE = "components/error_message.html"
HTMX = {"HX-Request": "true"}
CASES = [
    ("domain", 422, "No se pudo completar"),
    ("transition", 422, "No se puede pasar de Cerrado a En progreso."),
    ("conflict", 422, "Otra persona modificó este ticket"),
    ("rule", 422, "Tiene tickets abiertos."),
    ("external", 503, "Intente de nuevo"),
]

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings: Any) -> None:
    settings.ROOT_URLCONF = "apps.core.tests.urls_exceptions"


@pytest.fixture
def client() -> Client:
    return Client(raise_request_exception=False)


@pytest.mark.parametrize(("name", "status", "text"), CASES)
def test_fnd04_htmx_returns_status_template_and_spanish_message(
    client: Client, name: str, status: int, text: str
) -> None:
    response = client.get(f"/{name}/", headers=HTMX)
    assert response.status_code == status
    assert TEMPLATE in [t.name for t in response.templates]
    assert text in response.content.decode()


@pytest.mark.parametrize(("name", "status", "text"), CASES)
def test_fnd04_normal_request_adds_message_and_redirects_back(
    client: Client, name: str, status: int, text: str
) -> None:
    response = client.get(f"/{name}/", headers={"Referer": "http://testserver/previous/"})
    assert response.status_code == 302
    assert response["Location"] == "http://testserver/previous/"
    assert any(text in str(m) for m in get_messages(response.wsgi_request))


@pytest.mark.parametrize("referer", [None, "https://evil.example/phish"])
def test_fnd04_redirect_falls_back_to_home_without_safe_referer(
    client: Client, referer: str | None
) -> None:
    headers = {"Referer": referer} if referer else {}
    response = client.get("/domain/", headers=headers)
    assert response.status_code == 302
    assert response["Location"] == "/"


def test_fnd04_hook_rerenders_form_instead_of_redirect(client: Client) -> None:
    response = client.post("/form/", {"name": "abc"})
    assert response.status_code == 200
    assert response.content.decode() == "FORM:abc:No se puede guardar."


def test_fnd04_htmx_wins_over_view_hook(client: Client) -> None:
    response = client.post("/form/", {"name": "abc"}, headers=HTMX)
    assert response.status_code == 422
    assert TEMPLATE in [t.name for t in response.templates]


def test_fnd04_internal_details_not_leaked(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="apps.core.middleware"):
        htmx = client.get("/leak/", headers=HTMX)
        normal = client.get("/leak/")
    body = htmx.content.decode()
    shown = body + " ".join(str(m) for m in get_messages(normal.wsgi_request))
    assert "secret_internal_code_42" not in shown
    assert "Traceback" not in shown
    warnings = [r for r in caplog.records if r.name == "apps.core.middleware"]
    assert len(warnings) == 2
    assert all("secret_internal_code_42" in r.getMessage() for r in warnings)
    assert all(r.exc_info is None for r in warnings)


def test_fnd04_log_does_not_contain_user_message(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="apps.core.middleware"):
        client.get("/transition/", headers=HTMX)
    assert "Cerrado" not in caplog.text
    assert "invalid_transition" in caplog.text


def test_fnd04_business_rule_violation_renders_action_link(client: Client) -> None:
    htmx = client.get("/rule/", headers=HTMX).content.decode()
    assert '<a href="/staff/1/" class="alert-link">Ver tickets</a>' in htmx
    normal = client.get("/rule/")
    message = str(next(iter(get_messages(normal.wsgi_request))))
    assert '<a href="/staff/1/">Ver tickets</a>' in message


def test_fnd04_business_rule_violation_rejects_external_action_url(client: Client) -> None:
    exc = BusinessRuleViolation(action_url="https://evil.example/x")
    assert exc.action_url is None
    assert BusinessRuleViolation(action_url="//evil.example/x").action_url is None
    body = client.get("/rule-external/", headers=HTMX).content.decode()
    assert "evil.example" not in body


def test_fnd04_non_domain_exception_is_not_swallowed(client: Client) -> None:
    assert client.get("/crash/", headers=HTMX).status_code == 500


def test_fnd04_codes_and_statuses() -> None:
    assert DomainError().code == "domain_error"
    assert InvalidTransition().code == "invalid_transition"
    assert ConcurrencyConflict().code == "concurrency_conflict"
    assert BusinessRuleViolation().code == "business_rule_violation"
    assert ExternalServiceError().code == "external_service_error"
    assert [e.http_status for e in (DomainError, ExternalServiceError)] == [422, 503]
    assert str(DomainError("texto para el usuario")) == "domain_error"
