"""USR-04 (part 2): lockout for 15 minutes after 5 failed logins (django-axes)."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
import time_machine
from django.contrib.auth import SESSION_KEY
from django.test import Client, RequestFactory

from apps.accounts.forms import INVALID_LOGIN_MESSAGE
from apps.accounts.lockout import LOCKOUT_MESSAGE, lockout_username
from apps.accounts.tests.factories import UserFactory
from apps.core.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

PASSWORD = "clave-segura-12345"  # UserFactory's password
WRONG = "clave-equivocada-123"
LOGIN_URL = "/ingresar/"
ADMIN_LOGIN_URL = "/admin/login/"
START = dt.datetime(2026, 12, 1, 15, 0, tzinfo=dt.UTC)


def log_in(client: Client, email: str, password: str = PASSWORD, url: str = LOGIN_URL) -> Any:
    return client.post(url, {"username": email, "password": password})


def fail(client: Client, email: str, times: int, url: str = LOGIN_URL) -> list[Any]:
    return [log_in(client, email, WRONG, url) for _ in range(times)]


def errors(response: Any) -> list[str]:
    return list(response.context["form"].non_field_errors())


def is_logged_in(client: Client) -> bool:
    return SESSION_KEY in client.session


def test_usr04_lockout_message_text() -> None:
    assert str(LOCKOUT_MESSAGE) == "Demasiados intentos. Intente de nuevo en 15 minutos."


def test_usr04_five_failures_lock_the_account(client: Client) -> None:
    user = UserFactory.create()
    *first_four, fifth = fail(client, user.email, 5)

    for response in first_four:
        assert response.status_code == 200
        assert errors(response) == [str(INVALID_LOGIN_MESSAGE)]
    assert fifth.status_code == 429
    assert errors(fifth) == [str(LOCKOUT_MESSAGE)]
    assert str(LOCKOUT_MESSAGE) in fifth.content.decode()


def test_usr04_sixth_attempt_rejected_even_with_correct_password(client: Client) -> None:
    user = UserFactory.create()
    fail(client, user.email, 5)

    response = log_in(client, user.email, PASSWORD)

    assert response.status_code == 429
    assert errors(response) == [str(LOCKOUT_MESSAGE)]
    assert not is_logged_in(client)


def test_usr04_can_log_in_after_15_minutes_and_one_second(client: Client) -> None:
    user = UserFactory.create()
    with time_machine.travel(START, tick=False) as traveller:
        fail(client, user.email, 5)

        traveller.shift(dt.timedelta(minutes=14, seconds=59))
        assert log_in(client, user.email).status_code == 429
        assert not is_logged_in(client)

        traveller.move_to(START + dt.timedelta(minutes=15, seconds=1))
        response = log_in(client, user.email)

        # Inside the travel: the cache session expires 14 days after START on the fake clock.
        assert response.status_code == 302
        assert client.session[SESSION_KEY] == str(user.pk)


def test_usr04_successful_login_resets_counter(client: Client) -> None:
    user = UserFactory.create()
    fail(client, user.email, 4)
    assert log_in(client, user.email).status_code == 302
    client.post("/salir/")

    responses = fail(client, user.email, 4)

    assert [r.status_code for r in responses] == [200] * 4
    assert log_in(client, user.email).status_code == 302


def test_usr04_uppercase_email_counts_as_same_user(client: Client) -> None:
    user = UserFactory.create(email="ana.ruiz@entidad.gov.co")
    variants = [
        "ANA.RUIZ@ENTIDAD.GOV.CO",
        "ana.ruiz@entidad.gov.co",
        "Ana.Ruiz@Entidad.Gov.Co",
        " ana.ruiz@ENTIDAD.gov.co ",
        "aNa.rUiZ@entidad.GOV.co",
    ]
    responses = [log_in(client, email, WRONG) for email in variants]

    assert [r.status_code for r in responses] == [200, 200, 200, 200, 429]
    assert log_in(client, user.email).status_code == 429


def test_usr04_unknown_email_gets_same_lockout_message(client: Client) -> None:
    known = UserFactory.create(email="conocido@entidad.gov.co")
    known_last = fail(client, known.email, 5)[-1]
    unknown_last = fail(client, "noexiste@entidad.gov.co", 5)[-1]
    unknown_again = log_in(client, "noexiste@entidad.gov.co", PASSWORD)

    assert known_last.status_code == unknown_last.status_code == unknown_again.status_code == 429
    assert errors(known_last) == errors(unknown_last) == errors(unknown_again)
    assert errors(unknown_last) == [str(LOCKOUT_MESSAGE)]


def test_usr04_lockout_is_audited_once_with_ip_and_without_password(client: Client) -> None:
    user = UserFactory.create()
    fail(client, user.email, 5)
    log_in(client, user.email, PASSWORD)  # blocked attempts are not new lockouts
    log_in(client, user.email, WRONG)

    events = AuditEvent.objects.filter(action=AuditAction.LOCKOUT)
    assert events.count() == 1
    event = events.get()
    assert event.ip == "127.0.0.1"
    assert event.object_type == "accounts.user"
    assert event.object_id == str(user.pk)
    assert event.actor is None
    assert event.detail == {"failures": 5, "known_account": True}
    stored = json.dumps(event.detail) + event.user_agent
    assert PASSWORD not in stored
    assert WRONG not in stored


def test_usr04_lockout_of_unknown_email_is_audited_without_the_email(client: Client) -> None:
    fail(client, "noexiste@entidad.gov.co", 5)

    event = AuditEvent.objects.get(action=AuditAction.LOCKOUT)
    assert event.ip == "127.0.0.1"
    assert event.object_id == ""
    assert event.detail == {"failures": 5, "known_account": False}
    assert "noexiste" not in json.dumps(event.detail)


def test_usr04_admin_login_is_locked_too(client: Client) -> None:
    user = UserFactory.create(is_staff=True)
    *first_four, fifth = fail(client, user.email.upper(), 5, url=ADMIN_LOGIN_URL)

    assert [r.status_code for r in first_four] == [200] * 4
    assert fifth.status_code == 429
    assert str(LOCKOUT_MESSAGE) in fifth.content.decode()
    # The lock is per user, shared by both login pages.
    assert log_in(client, user.email, PASSWORD).status_code == 429
    assert log_in(client, user.email, PASSWORD, url=ADMIN_LOGIN_URL).status_code == 429
    assert not is_logged_in(client)


def test_usr04_failures_on_both_login_pages_add_up(client: Client) -> None:
    user = UserFactory.create()
    fail(client, user.email, 3)
    fail(client, user.email, 1, url=ADMIN_LOGIN_URL)

    assert log_in(client, user.email, WRONG).status_code == 429


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"username": "  Ana@Entidad.GOV.co "}, "ana@entidad.gov.co"),
        ({"username": ""}, None),
        ({}, None),
    ],
)
def test_usr04_lockout_username_normalizes_email(
    data: dict[str, str], expected: str | None
) -> None:
    request = RequestFactory().post(LOGIN_URL, data)
    assert lockout_username(request, None) == expected
    assert lockout_username(RequestFactory().post(LOGIN_URL), data or None) == expected
