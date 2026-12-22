from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import TicketType
from apps.catalog.tests.factories import TicketTypeFactory
from apps.core.permissions import Role
from apps.core.tests.test_locks import FakeRedis
from apps.mailintake.models import Mailbox
from apps.mailintake.tests.fakes import FakeImapServer

PASSWORD = "Clave-De-Aplicacion-9f3K!"


@pytest.fixture(autouse=True)
def private_storage(settings: Settings, tmp_path: Path) -> Path:
    """The private storage of the .eml in a fresh directory per test."""
    location = tmp_path / "attachments"
    settings.STORAGES = {
        **settings.STORAGES,
        "attachments": {
            "BACKEND": "apps.core.storage.PrivateFileSystemStorage",
            "OPTIONS": {"location": str(location)},
        },
    }
    return location


@pytest.fixture(autouse=True)
def mocked_notification_email() -> Iterator[MagicMock]:
    """The Celery task of notification emails (NOT-01), so ``.delay`` never needs a broker."""
    with patch("apps.core.services.send_notification_email") as task:
        yield task


@pytest.fixture
def fake_redis() -> Iterator[FakeRedis]:
    fake = FakeRedis()
    with patch("apps.core.locks._default_client", return_value=fake):
        yield fake


@pytest.fixture
def ticket_type(db: None) -> TicketType:
    return TicketTypeFactory.create(name="Incidente")


@pytest.fixture
def mailbox(ticket_type: TicketType) -> Mailbox:
    return Mailbox.objects.create(
        address="soporte@mesa.local",
        host="imap.mesa.local",
        port=993,
        username="soporte",
        credentials=PASSWORD,
        default_ticket_type=ticket_type,
    )


@pytest.fixture
def server() -> Iterator[FakeImapServer]:
    """The IMAP double, used by the services instead of the real client."""
    fake = FakeImapServer()
    with patch("apps.mailintake.services.open_client", side_effect=fake.factory):
        yield fake


@pytest.fixture
def admin(db: None) -> User:
    return UserFactory.create(role=Role.ADMINISTRADOR, email="admin@mesa.local")


@pytest.fixture
def coordinator(db: None) -> User:
    return UserFactory.create(role=Role.COORDINADOR)


@pytest.fixture
def agent(db: None) -> User:
    return UserFactory.create(role=Role.AGENTE)


@pytest.fixture
def admin_client(client: Client, admin: User) -> Client:
    return login_verified(client, admin)
