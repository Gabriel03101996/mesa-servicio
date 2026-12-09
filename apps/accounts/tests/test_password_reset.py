"""USR-05: password reset (link valid 1 h, single use; same answer whether or not the email
exists)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import time_machine
from django.conf import settings
from django.core import mail
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services import request_password_reset, reset_password
from apps.accounts.tasks import activation_url, password_reset_url, send_password_reset_email
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tokens import activation_token_generator, password_reset_token_generator
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent

pytestmark = pytest.mark.django_db

URL = "/recuperar/"
DONE_URL = "/recuperar/enviado/"
COMPLETE_URL = "/recuperar/listo/"
OLD_PASSWORD = "clave-segura-12345"  # UserFactory
NEW_PASSWORD = "Laguna-Verde-2026"
INVALID = "El enlace no es válido o ya venció"
CSRF_RE = re.compile(r'"X-CSRFToken": "[^"]+"')  # masked differently in every response


@pytest.fixture
def mocked_send() -> Iterator[MagicMock]:
    with patch("apps.accounts.services.send_password_reset_email") as task:
        yield task


def reset_link(user: User) -> str:
    """Path of a fresh reset link (the email carries SITE_URL + this path)."""
    url = password_reset_url(user)
    assert url.startswith(settings.SITE_URL)
    return url.removeprefix(settings.SITE_URL)


def open_link(client: Client, path: str) -> str:
    """Follow the emailed link: Django moves the token to the session and redirects."""
    response = client.get(path)
    assert response.status_code == 302, "el enlace debería ser válido"
    location: str = response["Location"]
    assert location.endswith("/set-password/")
    return location


def choose(client: Client, set_path: str, password: str = NEW_PASSWORD) -> Any:
    return client.post(set_path, {"new_password1": password, "new_password2": password})


# --- Request ------------------------------------------------------------------------------


def test_usr05_same_response_for_existing_missing_and_deactivated_email(
    client: Client,
    mocked_send: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    """Same status, redirect and page for the three cases; the task is queued only for the first."""
    existing = UserFactory.create(email="existe@entidad.gov.co")
    UserFactory.create(email="inactivo@entidad.gov.co", is_active=False)
    outcomes: list[tuple[tuple[int, str, int, str], int]] = []
    for email in ("Existe@Entidad.gov.co", "noexiste@entidad.gov.co", "inactivo@entidad.gov.co"):
        mocked_send.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(URL, {"email": email})
        if mocked_send.delay.called:
            mocked_send.delay.assert_called_once_with(existing.pk)
        page = client.get(response["Location"])
        outcomes.append(
            (
                (
                    response.status_code,
                    response["Location"],
                    page.status_code,
                    CSRF_RE.sub("", page.content.decode()),
                ),
                mocked_send.delay.call_count,
            )
        )
    responses = [response for response, _count in outcomes]
    assert responses[0] == responses[1] == responses[2]
    assert responses[0][:2] == (302, DONE_URL)
    assert [count for _response, count in outcomes] == [1, 0, 0]
    assert "Revise su correo" in responses[0][3]
    assert mail.outbox == []  # nothing is sent inside the request


def test_usr05_queued_for_existing_user_after_commit(
    mocked_send: MagicMock, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    user = UserFactory.create()
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        request_password_reset(user.email)
        mocked_send.delay.assert_not_called()  # not inside the transaction
    for callback in callbacks:
        callback()
    mocked_send.delay.assert_called_once_with(user.pk)


def test_usr05_pending_user_receives_link(
    mocked_send: MagicMock, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    user = UserFactory.create(password=None)
    with django_capture_on_commit_callbacks(execute=True):
        request_password_reset(user.email)
    mocked_send.delay.assert_called_once_with(user.pk)


def test_usr05_superuser_without_usable_password_gets_no_link(
    mocked_send: MagicMock, django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    user = User.objects.create_superuser("root@example.co", None, full_name="Root")
    with django_capture_on_commit_callbacks(execute=True):
        request_password_reset(user.email)
    mocked_send.delay.assert_not_called()
    assert not password_reset_token_generator.check_token(
        user, password_reset_token_generator.make_token(user)
    )


def test_usr05_request_is_audited_only_for_existing_users(
    client: Client, mocked_send: MagicMock
) -> None:
    user = UserFactory.create(email="existe@entidad.gov.co")
    inactive = UserFactory.create(email="inactivo@entidad.gov.co", is_active=False)
    client.post(URL, {"email": "noexiste@entidad.gov.co"})
    assert not AuditEvent.objects.filter(action=AuditAction.PASSWORD_RESET_REQUESTED).exists()

    client.post(URL, {"email": user.email})
    client.post(URL, {"email": inactive.email})
    events = AuditEvent.objects.filter(action=AuditAction.PASSWORD_RESET_REQUESTED).order_by("pk")
    assert [(e.object_id, e.detail) for e in events] == [
        (str(user.pk), {"sent": True}),
        (str(inactive.pk), {"sent": False}),
    ]
    assert all("@" not in str(e.detail) for e in events)  # the typed email is never stored


def test_usr05_login_page_links_to_reset(client: Client) -> None:
    assert 'href="/recuperar/"' in client.get("/ingresar/").content.decode()


# --- Email task ---------------------------------------------------------------------------


def test_usr05_task_sends_spanish_html_and_text_email_with_site_url_link() -> None:
    user = UserFactory.create(full_name="Ana Restrepo")
    assert send_password_reset_email(user.pk) is True
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [user.email]
    assert message.subject == "Recupere su contraseña de la Mesa de servicio"
    assert f"{settings.SITE_URL}/recuperar/" in message.body
    assert "60 minutos" in message.body
    html, mimetype = message.alternatives[0]  # type: ignore[attr-defined]
    assert mimetype == "text/html"
    assert "Elegir contraseña nueva" in html
    assert message.extra_headers["Auto-Submitted"] == "auto-generated"


def test_usr05_task_routed_to_mail_queue() -> None:
    routes = settings.CELERY_TASK_ROUTES
    assert routes["apps.accounts.tasks.send_password_reset_email"] == {"queue": "mail"}


def test_usr05_task_skips_user_deactivated_after_request() -> None:
    user = UserFactory.create(is_active=False)
    assert send_password_reset_email(user.pk) is False
    assert send_password_reset_email(999_999) is False
    assert mail.outbox == []


# --- Choosing the new password ------------------------------------------------------------


def test_usr05_reset_sets_password_and_is_audited(client: Client) -> None:
    user = UserFactory.create()
    set_path = open_link(client, reset_link(user))
    page = client.get(set_path)
    assert page.status_code == 200
    assert "new_password1" in page.content.decode()

    response = choose(client, set_path)
    assert response.status_code == 302
    assert response["Location"] == COMPLETE_URL
    done = client.get(COMPLETE_URL).content.decode()
    assert 'href="/ingresar/"' in done
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    event = AuditEvent.objects.get(action=AuditAction.PASSWORD_RESET_COMPLETED)
    assert event.actor == user
    assert event.object_id == str(user.pk)


def test_usr05_pending_user_becomes_active_after_reset(client: Client) -> None:
    user = UserFactory.create(password=None)
    choose(client, open_link(client, reset_link(user)))
    user.refresh_from_db()
    assert user.has_usable_password()


def test_usr05_link_expires_after_1h(client: Client) -> None:
    start = timezone.now()
    with time_machine.travel(start, tick=False):
        user = UserFactory.create()
        path = reset_link(user)
    with time_machine.travel(start + timedelta(minutes=59), tick=False):
        assert password_reset_token_generator.check_token(user, path.split("/")[3])
    with time_machine.travel(start + timedelta(hours=1, minutes=1), tick=False):
        response = client.get(path)
        assert response.status_code == 200
        assert INVALID in response.content.decode()
        assert "new_password1" not in response.content.decode()
    user.refresh_from_db()
    assert user.check_password(OLD_PASSWORD)


def test_usr05_link_single_use(client: Client) -> None:
    user = UserFactory.create()
    path = reset_link(user)
    choose(client, open_link(client, path))

    other = Client()
    second = other.get(path)
    assert second.status_code == 200
    assert INVALID in second.content.decode()
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)


def test_usr05_service_rechecks_token_under_lock() -> None:
    """A link used by a parallel request is rejected by the service, not only by the view."""
    user = UserFactory.create()
    token = password_reset_token_generator.make_token(user)
    reset_password(user, token, NEW_PASSWORD)
    with pytest.raises(BusinessRuleViolation):
        reset_password(user, token, "Otra-Clave-Distinta-99")
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)


def test_usr05_link_invalid_after_user_deactivated(client: Client) -> None:
    user = UserFactory.create()
    path = reset_link(user)
    user.is_active = False
    user.save(update_fields=["is_active"])
    assert INVALID in client.get(path).content.decode()


def test_usr05_short_password_rejected(client: Client) -> None:
    """USR-04 validators apply: fewer than 12 characters is rejected and the link stays usable."""
    user = UserFactory.create()
    set_path = open_link(client, reset_link(user))
    response = choose(client, set_path, password="Corta-12")
    assert response.status_code == 200
    assert "12 caracteres" in response.content.decode()
    user.refresh_from_db()
    assert user.check_password(OLD_PASSWORD)
    assert choose(client, set_path)["Location"] == COMPLETE_URL


def test_usr05_reset_invalidates_session_opened_before(client: Client) -> None:
    user = UserFactory.create()
    other_device = Client()
    other_device.force_login(user)
    assert other_device.get("/").status_code == 200

    choose(client, open_link(client, reset_link(user)))

    response = other_device.get("/")
    assert response.status_code == 302
    assert response["Location"].startswith("/ingresar/")


def test_usr05_tokens_are_not_interchangeable_with_activation() -> None:
    pending = UserFactory.create(password=None)
    assert not activation_token_generator.check_token(
        pending, password_reset_token_generator.make_token(pending)
    )
    assert not password_reset_token_generator.check_token(
        pending, activation_token_generator.make_token(pending)
    )


def test_usr05_activation_link_still_valid_48h() -> None:
    """USR-01 keeps its 48 h although PASSWORD_RESET_TIMEOUT is 1 h."""
    assert settings.PASSWORD_RESET_TIMEOUT == 3600
    start = timezone.now()
    with time_machine.travel(start, tick=False):
        user = UserFactory.create(password=None)
        token = activation_url(user).rstrip("/").split("/")[-1]
    with time_machine.travel(start + timedelta(hours=47), tick=False):
        assert activation_token_generator.check_token(user, token)
    with time_machine.travel(start + timedelta(hours=48, minutes=1), tick=False):
        assert not activation_token_generator.check_token(user, token)
