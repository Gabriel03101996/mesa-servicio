"""MAIL-01: Administración → Buzón de soporte (spec 3, 9.1, 12.5)."""

from __future__ import annotations

from typing import Any

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import TicketType
from apps.catalog.tests.factories import TicketTypeFactory
from apps.core.models import AuditAction, AuditEvent
from apps.mailintake.models import Mailbox
from apps.mailintake.tests.conftest import PASSWORD
from apps.mailintake.tests.fakes import FakeImapServer, make_raw

pytestmark = pytest.mark.django_db

URL = "/administracion/buzon/"
TEST_URL = "/administracion/buzon/probar/"


def _data(ticket_type: TicketType, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "address": "Soporte@Empresa.com.co",
        "host": "imap.empresa.com.co",
        "port": "993",
        "username": "soporte@empresa.com.co",
        "password": PASSWORD,
        "folder": "INBOX",
        "processed_folder": "Procesados",
        "use_tls": "on",
        "default_ticket_type": str(ticket_type.pk),
        "is_active": "on",
    }
    data.update(overrides)
    return {key: value for key, value in data.items() if value is not None}


def test_mail01_admin_creates_mailbox_with_encrypted_password(
    admin_client: Client, ticket_type: TicketType, admin: User
) -> None:
    response = admin_client.post(URL, _data(ticket_type))

    assert response.status_code == 302 and response["Location"] == URL
    mailbox = Mailbox.objects.get()
    assert mailbox.address == "soporte@empresa.com.co"
    assert mailbox.credentials == PASSWORD and mailbox.created_by == admin
    event = AuditEvent.objects.get(action=AuditAction.CONFIG_CHANGED)
    assert event.detail["section"] == "mailbox" and event.detail["created"] is True
    assert "credentials" in event.detail["fields"]
    assert PASSWORD not in str(event.detail)


def test_mail01_blank_password_keeps_the_stored_one(
    admin_client: Client, mailbox: Mailbox, ticket_type: TicketType
) -> None:
    response = admin_client.post(URL, _data(ticket_type, password="", host="otro.mesa.local"))

    assert response.status_code == 302
    mailbox.refresh_from_db()
    assert mailbox.credentials == PASSWORD and mailbox.host == "otro.mesa.local"
    event = AuditEvent.objects.get(action=AuditAction.CONFIG_CHANGED)
    assert "credentials" not in event.detail["fields"] and "host" in event.detail["fields"]


def test_mail01_password_required_for_a_new_mailbox(
    admin_client: Client, ticket_type: TicketType
) -> None:
    response = admin_client.post(URL, _data(ticket_type, password=""))
    assert response.status_code == 200
    assert not Mailbox.objects.exists()
    assert response.context["form"].errors["password"]


def test_mail01_password_never_rendered(admin_client: Client, mailbox: Mailbox) -> None:
    page = admin_client.get(URL).content.decode()
    assert 'name="password"' in page
    assert PASSWORD not in page
    assert "Déjela en blanco para conservar la contraseña guardada." in page


def test_mail01_plaintext_rejected_in_form_when_debug_false(
    admin_client: Client, ticket_type: TicketType, settings: Settings
) -> None:
    settings.DEBUG = False
    response = admin_client.post(URL, _data(ticket_type, use_tls=None, port="143"))
    assert response.status_code == 200
    assert response.context["form"].errors["use_tls"] == [
        "La conexión sin TLS solo se permite en desarrollo."
    ]
    assert not Mailbox.objects.exists()


def test_mail01_plaintext_allowed_in_form_with_debug(
    admin_client: Client, ticket_type: TicketType, settings: Settings
) -> None:
    settings.DEBUG = True
    response = admin_client.post(URL, _data(ticket_type, use_tls=None, port="3143"))
    assert response.status_code == 302
    assert Mailbox.objects.get().use_tls is False


def test_mail01_form_rules(admin_client: Client, ticket_type: TicketType) -> None:
    inactive = TicketTypeFactory.create(is_active=False)
    response = admin_client.post(
        URL,
        _data(ticket_type, processed_folder="INBOX", default_ticket_type=str(inactive.pk)),
    )
    errors = response.context["form"].errors
    assert "processed_folder" in errors and "default_ticket_type" in errors
    response = admin_client.post(URL, _data(ticket_type, default_ticket_type=None))
    assert "default_ticket_type" in response.context["form"].errors


def test_mail01_only_admin_configures(
    client: Client, coordinator: User, agent: User, mailbox: Mailbox, ticket_type: TicketType
) -> None:
    login_verified(client, coordinator)
    page = client.get(URL)
    assert page.status_code == 200
    html = page.content.decode()
    assert "imap.mesa.local" in html and 'id="form-buzon"' not in html
    assert 'name="password"' not in html and PASSWORD not in html
    assert client.post(URL, _data(ticket_type, host="hack")).status_code == 403
    assert client.post(TEST_URL, _data(ticket_type)).status_code == 403
    mailbox.refresh_from_db()
    assert mailbox.host == "imap.mesa.local"

    login_verified(client, agent)
    assert client.get(URL).status_code == 403
    assert client.post(URL, _data(ticket_type)).status_code == 403


def test_mail01_status_panel(admin_client: Client, mailbox: Mailbox) -> None:
    page = admin_client.get(URL).content.decode()
    assert "Última lectura" in page and "Último éxito" in page and "Fallos seguidos" in page
    assert 'data-mailbox-status="ok"' in page

    Mailbox.objects.update(
        consecutive_failures=3, last_error="No se pudo conectar con el servidor IMAP."
    )
    page = admin_client.get(URL).content.decode()
    assert 'data-mailbox-status="alert"' in page
    assert "No se pudo conectar con el servidor IMAP." in page


def test_mail01_connection_test_counts_messages_without_reading(
    admin_client: Client, mailbox: Mailbox, ticket_type: TicketType, server: FakeImapServer
) -> None:
    server.deliver(make_raw("<a@b>"))
    server.deliver(make_raw("<c@d>"))

    response = admin_client.post(TEST_URL, _data(ticket_type, password=""), HTTP_HX_REQUEST="true")

    page = response.content.decode()
    assert "Conexión correcta: 2 mensajes en «INBOX»." in page
    assert "se creará en la primera lectura" in page
    assert server.fetch_calls == [] and "move" not in "".join(server.events)
    (config,) = server.configs
    assert config.password == PASSWORD  # blank: the stored one
    assert config.host == "imap.empresa.com.co"  # the typed data, unsaved
    mailbox.refresh_from_db()
    assert mailbox.host == "imap.mesa.local" and mailbox.last_polled_at is None


def test_mail01_connection_test_shows_safe_error(
    admin_client: Client, mailbox: Mailbox, ticket_type: TicketType, server: FakeImapServer
) -> None:
    server.fail("login", ConnectionRefusedError(PASSWORD))
    page = admin_client.post(TEST_URL, _data(ticket_type)).content.decode()
    assert "No se pudo conectar: No se pudo conectar con el servidor IMAP." in page
    assert PASSWORD not in page


def test_mail01_admin_tabs(admin_client: Client, mailbox: Mailbox) -> None:
    page = admin_client.get(URL).content.decode()
    assert 'href="/administracion/usuarios/"' in page
    assert 'href="/administracion/buzon/" aria-current="page"' in page
    users = admin_client.get("/administracion/usuarios/").content.decode()
    assert 'href="/administracion/buzon/"' in users
