"""MAIL-01: failed readings, the alert to the Administradores and secrets never shown
(spec 9.1, 10.4, 12.2, 12.4)."""

from __future__ import annotations

import logging
import ssl

import pytest
from django.test import Client
from imap_tools.errors import MailboxLoginError
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core.models import Notification, NotificationEvent
from apps.core.permissions import Role
from apps.mailintake.models import Mailbox
from apps.mailintake.services import poll_mailbox_once
from apps.mailintake.tests.conftest import PASSWORD
from apps.mailintake.tests.fakes import FakeImapServer, make_raw

pytestmark = pytest.mark.django_db


def _fail_logins(server: FakeImapServer, times: int) -> None:
    server.fail("login", ConnectionRefusedError("rechazada"), times=times)


def test_mail01_failure_is_recorded(mailbox: Mailbox, server: FakeImapServer) -> None:
    _fail_logins(server, 1)

    result = poll_mailbox_once()

    mailbox.refresh_from_db()
    assert result.error == "No se pudo conectar con el servidor IMAP."
    assert mailbox.consecutive_failures == 1
    assert mailbox.last_error == result.error
    assert mailbox.last_polled_at is not None and mailbox.last_success_at is None


def test_mail01_third_consecutive_failure_notifies_admins_once(
    mailbox: Mailbox, server: FakeImapServer, admin: User, coordinator: User
) -> None:
    other_admin = UserFactory.create(role=Role.ADMINISTRADOR)
    UserFactory.create(role=Role.ADMINISTRADOR, is_active=False)
    _fail_logins(server, 5)

    poll_mailbox_once()
    poll_mailbox_once()
    assert Notification.objects.count() == 0

    poll_mailbox_once()  # third in a row
    notices = Notification.objects.filter(event=NotificationEvent.MAILBOX_POLL_FAILED)
    assert set(notices.values_list("recipient_id", flat=True)) == {admin.pk, other_admin.pk}
    title = notices.first().title  # type: ignore[union-attr]
    assert "soporte@mesa.local" in title and "3 veces seguidas" in title
    assert notices.first().url == "/administracion/buzon/"  # type: ignore[union-attr]

    poll_mailbox_once()
    poll_mailbox_once()
    mailbox.refresh_from_db()
    assert mailbox.consecutive_failures == 5
    assert Notification.objects.count() == 2  # one per Administrador, once per streak


def test_mail01_success_resets_streak(
    mailbox: Mailbox, server: FakeImapServer, admin: User
) -> None:
    _fail_logins(server, 3)
    for _ in range(3):
        poll_mailbox_once()
    mailbox.refresh_from_db()
    assert mailbox.alert_sent_at is not None

    assert poll_mailbox_once().ok
    mailbox.refresh_from_db()
    assert mailbox.consecutive_failures == 0
    assert mailbox.alert_sent_at is None and mailbox.last_error == ""
    assert mailbox.last_success_at == mailbox.last_polled_at

    _fail_logins(server, 3)  # a new streak alerts again
    for _ in range(3):
        poll_mailbox_once()
    assert Notification.objects.filter(recipient=admin).count() == 2


def test_mail01_password_not_in_html_logs_or_last_error(
    mailbox: Mailbox,
    server: FakeImapServer,
    admin: User,
    client: Client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The double's errors carry the password on purpose (a server could echo anything)."""
    server.deliver(make_raw())
    server.fail("login", MailboxLoginError(("NO", [PASSWORD.encode()]), "OK"))
    server.fail("login", RuntimeError(f"fallo raro {PASSWORD}"))
    server.fail("login", ssl.SSLCertVerificationError(f"certificado {PASSWORD}"))
    caplog.set_level(logging.DEBUG)

    errors = [poll_mailbox_once().error for _ in range(3)]

    assert errors == [
        "El servidor rechazó el usuario o la contraseña.",
        "Error inesperado (RuntimeError).",
        "El certificado TLS del servidor no es válido.",
    ]
    mailbox.refresh_from_db()
    assert PASSWORD not in mailbox.last_error
    assert PASSWORD not in caplog.text
    assert "Cuerpo del correo" not in caplog.text
    assert PASSWORD not in "".join(Notification.objects.values_list("title", flat=True))

    login_verified(client, admin)
    page = client.get("/administracion/buzon/").content.decode()
    assert PASSWORD not in page
    # A form that comes back with errors does not echo the typed password either.
    page = client.post(
        "/administracion/buzon/", {"address": "no-es-correo", "password": PASSWORD}
    ).content.decode()
    assert PASSWORD not in page
    test = client.post("/administracion/buzon/probar/", {"password": PASSWORD}).content.decode()
    assert PASSWORD not in test


def test_mail01_logs_never_carry_subject_sender_or_message_id(
    mailbox: Mailbox, server: FakeImapServer, caplog: pytest.LogCaptureFixture
) -> None:
    server.deliver(make_raw("<secreto-id@entidad.gov.co>", subject="Asunto privado"))
    caplog.set_level(logging.DEBUG, logger="apps.mailintake")

    poll_mailbox_once()

    assert "mailbox_poll_done" in caplog.text
    for value in ("secreto-id", "Asunto privado", "ana@entidad.gov.co", "Cuerpo del correo"):
        assert value not in caplog.text


def test_mail01_plaintext_poll_rejected_when_debug_false(
    mailbox: Mailbox, settings: Settings
) -> None:
    """With the real client: refused before connecting, and recorded as a failure."""
    settings.DEBUG = False
    Mailbox.objects.update(use_tls=False, port=143)

    result = poll_mailbox_once()

    mailbox.refresh_from_db()
    assert result.error == "La conexión sin TLS solo se permite en desarrollo."
    assert mailbox.last_error == result.error and mailbox.consecutive_failures == 1
