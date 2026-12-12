"""USR-01, USR-04: activation link (48 h, single use), password policy and resend."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import time_machine
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts.models import User
from apps.accounts.services import resend_activation
from apps.accounts.tasks import activation_url
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.accounts.tokens import activation_token_generator
from apps.core.exceptions import BusinessRuleViolation
from apps.core.logging import MaskingFilter, RequestContextFilter, mask
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

PASSWORD = "Montaña-Azul-2026"
INVALID = "El enlace no es válido o ya venció"
LIST_URL = "/administracion/usuarios/"


def pending_user(**extra: Any) -> User:
    return UserFactory.create(password=None, full_name="Pedro Pendiente", **extra)


def link(user: User) -> str:
    """Path of a fresh activation link (the email carries SITE_URL + this path)."""
    url = activation_url(user)
    assert url.startswith(settings.SITE_URL)
    return url.removeprefix(settings.SITE_URL)


def activate(client: Client, path: str, password: str = PASSWORD) -> Any:
    return client.post(path, {"new_password1": password, "new_password2": password})


# --- Activation ----------------------------------------------------------------------------


def test_usr01_activation_succeeds(client: Client) -> None:
    user = pending_user()
    path = link(user)
    page = client.get(path)
    assert page.status_code == 200
    assert "Pedro Pendiente" in page.content.decode()
    assert page["Cache-Control"].startswith("max-age=0")

    response = activate(client, path)
    assert response.status_code == 302
    assert response["Location"] == "/ingresar/"
    user.refresh_from_db()
    assert user.check_password(PASSWORD)
    assert user.has_usable_password()


def test_usr01_activation_link_used_twice_is_rejected(client: Client) -> None:
    user = pending_user()
    path = link(user)
    activate(client, path)
    second_get = client.get(path)
    assert INVALID in second_get.content.decode()
    assert "new_password1" not in second_get.content.decode()
    activate(client, path, password="Otra-Clave-Distinta-99")
    user.refresh_from_db()
    assert user.check_password(PASSWORD)


def test_usr01_activation_link_expires_after_48h(client: Client) -> None:
    start = timezone.now()
    with time_machine.travel(start, tick=False):
        user = pending_user()
        path = link(user)
    with time_machine.travel(start + timedelta(hours=47, minutes=59), tick=False):
        assert activation_token_generator.check_token(user, path.split("/")[3])
    with time_machine.travel(start + timedelta(hours=48, minutes=1), tick=False):
        response = activate(client, path)
        assert INVALID in response.content.decode()
    user.refresh_from_db()
    assert not user.has_usable_password()


def test_usr04_short_password_rejected(client: Client) -> None:
    """Minimum 12 characters (AUTH_PASSWORD_VALIDATORS); the link stays usable."""
    user = pending_user()
    path = link(user)
    response = activate(client, path, password="Corta-12345")  # 11 characters
    assert response.status_code == 200
    assert "12 caracteres" in response.content.decode()
    user.refresh_from_db()
    assert not user.has_usable_password()
    assert activate(client, path).status_code == 302  # still pending: a later try works


def test_usr04_password_similar_to_name_or_email_rejected(client: Client) -> None:
    user = pending_user(email="pedro.pendiente@entidad.gov.co")
    response = activate(client, link(user), password="pedro.pendiente")
    assert response.status_code == 200
    user.refresh_from_db()
    assert not user.has_usable_password()


def test_usr01_invalid_links_get_the_same_page(client: Client) -> None:
    """Unknown user, tampered token, deactivated user, reset token: same answer for all."""
    user = pending_user()
    valid = link(user)
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    unknown = f"/activar/{urlsafe_base64_encode(force_bytes(999_999))}/{valid.split('/')[3]}/"
    tampered = valid[:-3] + "00/"
    garbage = "/activar/%%%/abc/"
    reset_token = f"/activar/{uid}/{default_token_generator.make_token(user)}/"
    pages = [client.get(path) for path in (unknown, tampered, garbage, reset_token)]
    inactive = pending_user(is_active=False)
    pages.append(client.get(link(inactive)))
    for page in pages:
        assert page.status_code == 200
        assert page.templates[0].name == "accounts/activate_invalid.html"
        assert INVALID in page.content.decode()


class _Records(logging.Handler):
    """Collects records after the same filters as the stdout handler (settings.LOGGING)."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []
        self.addFilter(RequestContextFilter())
        self.addFilter(MaskingFilter())

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_usr01_activation_token_is_masked_in_request_log(client: Client) -> None:
    """CLAUDE.md / spec 12.4: tokens never reach the logs, not even inside the path."""
    path = link(pending_user())
    uid, token = path.split("/")[2:4]
    handler = _Records()
    logger = logging.getLogger("apps.request")
    logger.addHandler(handler)
    try:
        client.get(path)
    finally:
        logger.removeHandler(handler)
    paths = [str(getattr(record, "path", "")) for record in handler.records]
    assert f"/activar/{uid}/***/" in paths
    assert not any(
        token in item or token in record.getMessage()
        for item, record in zip(paths, handler.records, strict=True)
    )
    assert mask(path) == f"/activar/{uid}/***/"


def test_mask_leaves_ticket_numbers_and_normal_paths_alone() -> None:
    assert mask("/tickets/SD-2026-000123/") == "/tickets/SD-2026-000123/"
    assert mask("/administracion/usuarios/12/editar/") == "/administracion/usuarios/12/editar/"


# --- Resend --------------------------------------------------------------------------------


@pytest.fixture
def mocked_send() -> Iterator[MagicMock]:
    with patch("apps.accounts.services.send_activation_email") as task:
        yield task


def resend_url(user: User) -> str:
    return f"/administracion/usuarios/{user.pk}/reenviar-enlace/"


def test_usr01_resend_link_only_pending_only_admin_with_audit(
    client: Client,
    mocked_send: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    admin = UserFactory.create(role=Role.ADMINISTRADOR)
    user = pending_user()
    old_path = link(user)
    login_verified(client, admin)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(resend_url(user))
    assert response.status_code == 302
    assert response["Location"] == LIST_URL
    mocked_send.delay.assert_called_once_with(user.pk)
    event = AuditEvent.objects.get(action=AuditAction.ACTIVATION_LINK_RESENT)
    assert event.actor == admin
    assert event.object_id == str(user.pk)
    user.refresh_from_db()
    assert not user.has_usable_password()
    assert INVALID in client.get(old_path).content.decode()  # the earlier link stops working
    assert "new_password1" in client.get(link(user)).content.decode()


@pytest.mark.parametrize("state", ["active", "inactive"])
def test_usr01_resend_rejected_when_not_pending(
    client: Client, mocked_send: MagicMock, state: str
) -> None:
    admin = UserFactory.create(role=Role.ADMINISTRADOR)
    user = UserFactory.create() if state == "active" else pending_user(is_active=False)
    with pytest.raises(BusinessRuleViolation):
        resend_activation(user, by=admin)
    login_verified(client, admin)
    response = client.post(resend_url(user), HTTP_REFERER=LIST_URL)
    assert response.status_code == 302
    assert not AuditEvent.objects.filter(action=AuditAction.ACTIVATION_LINK_RESENT).exists()
    mocked_send.delay.assert_not_called()


@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_usr01_resend_forbidden_for_other_roles(
    client: Client, mocked_send: MagicMock, role: Role
) -> None:
    other = UserFactory.create(role=role)
    user = pending_user()
    login_verified(client, other)
    assert client.post(resend_url(user)).status_code == 403
    with pytest.raises(PermissionDenied):
        resend_activation(user, by=other)
    mocked_send.delay.assert_not_called()


def test_usr01_resend_requires_post(client: Client) -> None:
    login_verified(client, UserFactory.create(role=Role.ADMINISTRADOR))
    assert client.get(resend_url(pending_user())).status_code == 405


def test_usr01_resend_button_only_for_pending_users(client: Client) -> None:
    login_verified(client, UserFactory.create(role=Role.ADMINISTRADOR))
    pending = pending_user()
    active = UserFactory.create()
    html = client.get(LIST_URL).content.decode()
    assert f'action="{resend_url(pending)}"' in html
    assert f'action="{resend_url(active)}"' not in html
