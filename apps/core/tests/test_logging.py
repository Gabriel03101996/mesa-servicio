"""FND-04: structured logging, request id and masking (spec 12.4, RNF-12)."""

from __future__ import annotations

import io
import json
import logging
import logging.config
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from celery import shared_task
from celery.contrib.testing.worker import start_worker
from django.http import HttpRequest, HttpResponse
from django.test import Client
from django.urls import path

from apps.accounts.tests.mfa import login_verified
from apps.core.logging import (
    ContextJsonFormatter,
    MaskingFilter,
    RequestContextFilter,
    get_request_id,
    mask,
)
from apps.core.tests.test_settings import run_python, valid_env
from config.celery import app

view_logger = logging.getLogger("tests.view")
task_logger = logging.getLogger("tests.task")
Lines = Callable[[], list[dict[str, Any]]]


def _log_view(request: HttpRequest) -> HttpResponse:
    view_logger.info("inside view")
    return HttpResponse("ok")


def _failing_view(request: HttpRequest) -> HttpResponse:
    raise RuntimeError("boom")


urlpatterns = [path("ping/", _log_view), path("boom/", _failing_view)]


SEEN: list[str | None] = []  # the worker runs in a thread of this process


@shared_task(name="tests.core.report_request_id")
def report_request_id() -> None:
    task_logger.info("inside task")
    SEEN.append(get_request_id())


def run_task() -> str | None:
    """Enqueue the task and wait for the worker thread to record its request id."""
    before = len(SEEN)
    report_request_id.delay()
    deadline = time.monotonic() + 10
    while len(SEEN) == before:
        assert time.monotonic() < deadline, "the worker did not run the task"
        time.sleep(0.05)
    return SEEN[-1]


@pytest.fixture
def lines() -> Iterator[Lines]:
    """A JSON handler built like the one in settings.LOGGING; returns the parsed lines."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RequestContextFilter())
    handler.addFilter(MaskingFilter())
    handler.setFormatter(ContextJsonFormatter())
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield lambda: [json.loads(x) for x in stream.getvalue().splitlines() if x]
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)


@pytest.fixture
def client(settings: Any) -> Client:
    settings.ROOT_URLCONF = __name__
    return Client()


def _by_logger(lines: Lines, name: str) -> dict[str, Any]:
    return next(x for x in lines() if x["logger"] == name)


# --- Request id ------------------------------------------------------------------------------
@pytest.mark.django_db
def test_fnd04_request_id_is_generated_when_header_is_missing(client: Client, lines: Lines) -> None:
    response = client.get("/ping/")
    rid = response["X-Request-ID"]
    assert len(rid) == 32
    assert _by_logger(lines, "tests.view")["request_id"] == rid
    line = _by_logger(lines, "apps.request")
    assert line["request_id"] == rid
    assert line["level"] == "INFO"
    assert line["path"] == "/ping/"
    assert line["status"] == 200
    assert line["duration_ms"] >= 0


@pytest.mark.django_db
def test_fnd04_incoming_request_id_is_kept(client: Client, lines: Lines) -> None:
    response = client.get("/ping/", headers={"X-Request-ID": "abc-123-DEF"})
    assert response["X-Request-ID"] == "abc-123-DEF"
    assert _by_logger(lines, "apps.request")["request_id"] == "abc-123-DEF"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "value", ["has space", "semi;colon", "a" * 65, "", "ñandú", "<script>", "a_b"]
)
def test_fnd04_invalid_request_id_is_replaced(client: Client, lines: Lines, value: str) -> None:
    response = client.get("/ping/", headers={"X-Request-ID": value})
    assert response["X-Request-ID"] != value
    assert len(response["X-Request-ID"]) == 32


@pytest.mark.django_db
def test_fnd04_max_length_request_id_is_accepted(client: Client) -> None:
    rid = "a" * 64
    assert client.get("/ping/", headers={"X-Request-ID": rid})["X-Request-ID"] == rid


@pytest.mark.django_db
def test_fnd04_request_id_is_cleared_after_the_request(client: Client) -> None:
    client.get("/ping/")
    assert get_request_id() is None


@pytest.mark.django_db
def test_fnd04_request_line_carries_the_authenticated_user_id(
    client: Client, lines: Lines, make_user: Callable[..., Any]
) -> None:
    user = make_user()
    login_verified(client, user)
    client.get("/ping/")
    assert _by_logger(lines, "apps.request")["user_id"] == user.pk
    assert _by_logger(lines, "tests.view")["user_id"] == user.pk


@pytest.mark.django_db
def test_fnd04_django_request_404_line_has_the_response_request_id(
    client: Client, lines: Lines
) -> None:
    """django.request logs 4xx after the middleware reset the context."""
    response = client.get("/missing/")
    assert response.status_code == 404
    line = _by_logger(lines, "django.request")
    assert line["level"] == "WARNING"
    assert line["request_id"] == response["X-Request-ID"]


@pytest.mark.django_db
def test_fnd04_django_request_500_line_has_the_response_request_id(
    settings: Any, lines: Lines
) -> None:
    settings.ROOT_URLCONF = __name__
    response = Client(raise_request_exception=False).get("/boom/")
    assert response.status_code == 500
    line = _by_logger(lines, "django.request")
    assert line["level"] == "ERROR"
    assert line["request_id"] == response["X-Request-ID"]


def test_fnd04_filter_prefers_the_request_attached_to_the_record() -> None:
    record = logging.makeLogRecord({"request": type("R", (), {"request_id": "from-request"})()})
    RequestContextFilter().filter(record)
    assert getattr(record, "request_id", None) == "from-request"


# --- Celery ----------------------------------------------------------------------------------
@pytest.fixture
def worker() -> Iterator[None]:
    saved = {k: app.conf[k] for k in ("broker_url", "task_always_eager")}
    app.conf.update(broker_url="memory://", task_always_eager=False)
    app.loader.import_default_modules()
    try:
        with start_worker(app, pool="solo", perform_ping_check=False, loglevel="WARNING"):
            yield
    finally:
        app.conf.update(saved)


def test_fnd04_request_id_travels_to_the_task_and_is_cleared_after(
    worker: None, lines: Lines
) -> None:
    from apps.core.logging import LogContext, reset_context, set_context

    token = set_context(LogContext(request_id="req-from-web-1"))
    try:
        result = run_task()
    finally:
        reset_context(token)
    assert result == "req-from-web-1"
    assert _by_logger(lines, "tests.task")["request_id"] == "req-from-web-1"
    # The worker thread restored its own context; the caller's was never touched.
    assert get_request_id() is None


def test_fnd04_task_without_request_id_generates_its_own(worker: None) -> None:
    first = run_task()
    second = run_task()
    assert first and second and first != second
    assert len(first) == 32


def test_fnd04_worker_context_is_cleaned_between_tasks(worker: None) -> None:
    from apps.core.logging import LogContext, reset_context, set_context

    token = set_context(LogContext(request_id="req-from-web-2"))
    try:
        assert run_task() == "req-from-web-2"
    finally:
        reset_context(token)
    # A following task enqueued without context must not inherit the previous id.
    assert run_task() != "req-from-web-2"


# --- Masking ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("user juan@entidad.gov.co failed", "user j***@entidad.gov.co failed"),
        ("a: Maria.Lopez+x@mail.example.com.co.", "a: M***@mail.example.com.co."),
    ],
)
def test_fnd04_emails_are_masked(raw: str, expected: str) -> None:
    assert mask(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cédula 1234567890 no válida", "cédula *** no válida"),
        ("documento: 12.345.678", "documento: ***"),
        ("CC=79123456", "CC=***"),
        ("NIT 900.123.456-7 registrado", "NIT *** registrado"),
        ("proveedor 900123456-7", "proveedor ***"),
        ("documento de identidad número 1020304050", "documento de identidad número ***"),
    ],
)
def test_fnd04_document_numbers_are_masked(raw: str, expected: str) -> None:
    assert mask(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("login password=hunter2 ok", "login password=*** ok"),
        ("password: 'my pass'", "password: ***"),
        ("token=abc.def.ghi&x=1", "token=***&x=1"),
        ("access_token: xyz", "access_token: ***"),
        ("client_secret=s3cr3t", "client_secret=***"),
        ("Authorization: Bearer eyJ.abc.def", "Authorization: ***"),
        ("Authorization: Basic dXNlcjpwYXNz", "Authorization: ***"),
        ('{"password": "p@ss"}', '{"password": ***}'),
        ("sent Bearer abc123 here", "sent Bearer *** here"),
    ],
)
def test_fnd04_credentials_are_masked(raw: str, expected: str) -> None:
    assert mask(raw) == expected


def test_fnd04_ticket_number_is_not_masked() -> None:
    msg = "ticket SD-2026-000123 updated by juan@entidad.gov.co (doc_id=1234567, port 5432)"
    assert mask(msg) == (
        "ticket SD-2026-000123 updated by j***@entidad.gov.co (doc_id=1234567, port 5432)"
    )
    assert mask("documento SD-2026-000123") == "documento SD-2026-000123"


def test_fnd04_filter_masks_formatted_messages_and_exceptions(lines: Lines) -> None:
    log = logging.getLogger("tests.mask")
    try:
        raise ValueError("bad " + "token=" + "abc" + " for ana@x.co")
    except ValueError:
        log.error("failed for %s", "ana@x.co", exc_info=True)
    line = _by_logger(lines, "tests.mask")
    assert line["message"] == "failed for a***@x.co"
    assert "abc" not in line["exc_info"].split("ValueError:")[-1]
    assert "a***@x.co" in line["exc_info"]


# --- Format ----------------------------------------------------------------------------------
def test_fnd04_json_line_has_the_required_fields(lines: Lines) -> None:
    logging.getLogger("tests.fields").warning("hello")
    line = _by_logger(lines, "tests.fields")
    assert list(line)[:8] == [
        "timestamp",
        "level",
        "logger",
        "request_id",
        "user_id",
        "path",
        "duration_ms",
        "message",
    ]
    assert line["level"] == "WARNING"
    assert line["request_id"] is None
    assert line["timestamp"].endswith("+00:00")


@pytest.mark.django_db
def test_fnd04_text_request_line_has_path_status_and_duration(
    client: Client, settings: Any, make_user: Callable[..., Any]
) -> None:
    """LOG_FORMAT=text: the request line shows the same fields as the JSON one."""
    # The formatter is built from settings.LOGGING, so the test also covers the wiring.
    config = dict(settings.LOGGING["formatters"]["text"])
    formatter = logging.config.DictConfigurator({}).configure_custom(config)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RequestContextFilter())
    handler.addFilter(MaskingFilter())
    handler.setFormatter(formatter)
    request_logger = logging.getLogger("apps.request")
    old_level = request_logger.level
    request_logger.addHandler(handler)
    request_logger.setLevel(logging.INFO)
    user = make_user()
    login_verified(client, user)
    try:
        rid = client.get("/ping/")["X-Request-ID"]
    finally:
        request_logger.removeHandler(handler)
        request_logger.setLevel(old_level)
    line = stream.getvalue().strip()
    assert re.search(
        rf" INFO apps\.request \[{rid}\] GET /ping/ 200 \d+ms user={user.pk}$", line
    ), line


@pytest.mark.parametrize(
    ("module", "extra", "expected"),
    [
        ("config.settings.prod", {}, "json"),
        ("config.settings.test", {}, "json"),
        ("config.settings.dev", {}, "text"),
        ("config.settings.dev", {"LOG_FORMAT": "json"}, "json"),
        ("config.settings.prod", {"LOG_FORMAT": "text"}, "text"),
    ],
)
def test_fnd04_log_format_defaults_and_override(
    module: str, extra: dict[str, str], expected: str
) -> None:
    """json in prod and test, text in dev; LOG_FORMAT wins everywhere."""
    code = (
        f"import {module} as s; h = s.LOGGING['handlers']['stdout']; "
        "print(s.LOG_FORMAT, h['formatter'], h['stream'], h['filters'], s.MIDDLEWARE[0])"
    )
    result = run_python(code, valid_env(**extra), settings_module=module)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        expected,
        expected,
        "ext://sys.stdout",
        "['context',",
        "'masking']",
        "apps.core.middleware.RequestIdMiddleware",
    ]
