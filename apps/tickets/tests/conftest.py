from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.accounts.models import User
from apps.accounts.services import get_or_create_own_contact
from apps.core.antivirus import AntivirusUnavailable, ScanResult
from apps.core.permissions import Role
from apps.core.tests.test_locks import FakeRedis
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import take_ticket
from apps.tickets.tests.factories import Desk, TicketWorld, load_itil_defaults, user_with_role

SLA_THREAD_CREATED = dt.datetime(2027, 3, 3, 9, 0, tzinfo=ZoneInfo("America/Bogota"))


@pytest.fixture
def world(db: None) -> TicketWorld:
    load_itil_defaults()
    return TicketWorld.build()


@pytest.fixture
def desk(world: TicketWorld) -> Desk:
    """Support groups N1, N2 and N3 with their agents (TKT-03)."""
    return Desk.build(world)


@pytest.fixture
def mocked_reply_email() -> Iterator[MagicMock]:
    """The Celery task of public replies, so ``.delay`` never needs a broker (TKT-04)."""
    with patch("apps.tickets.services.send_public_reply_email") as task:
        yield task


@pytest.fixture(autouse=True)
def mocked_notification_email() -> Iterator[MagicMock]:
    """The Celery task of notification emails (NOT-01), so ``.delay`` never needs a broker."""
    with patch("apps.core.services.send_notification_email") as task:
        yield task


@pytest.fixture
def fake_redis() -> Iterator[FakeRedis]:
    """The Redis of the periodic-task locks (SLA-01), in memory."""
    fake = FakeRedis()
    with patch("apps.core.locks._default_client", return_value=fake):
        yield fake


@dataclass
class Thread:
    """A ticket of N1 in progress, assigned to ``desk.agent``, whose requester is the
    Solicitante ``owner``; ``consulta`` reads the owner's entity (TKT-04)."""

    desk: Desk
    owner: User
    consulta: User
    ticket: Ticket


@pytest.fixture
def thread(desk: Desk) -> Thread:
    return make_thread(desk)


@pytest.fixture
def sla_thread(desk: Desk) -> Thread:
    """``thread`` created on Wednesday 2027-03-03 09:00 (SLA-01: a fixed clock)."""
    with time_machine.travel(SLA_THREAD_CREATED, tick=False):
        return make_thread(desk)


def make_thread(desk: Desk) -> Thread:
    owner = user_with_role(Role.SOLICITANTE, full_name="Sofía Solicitante")
    contact = get_or_create_own_contact(owner)
    ticket = desk.new_ticket(requester=contact)
    ticket = take_ticket(ticket, desk.agent)  # TKT-03: leaves a TicketAssignment
    ticket = desk.world.move(ticket, TicketStatus.IN_PROGRESS)
    consulta = user_with_role(Role.CONSULTA, consult=(ticket.entity,))
    return Thread(desk=desk, owner=owner, consulta=consulta, ticket=ticket)


# --- Attachments (TKT-05) ---------------------------------------------------------------------

# Built at run time so that no file of the repository is itself flagged by an antivirus.
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
EICAR_SIGNATURE = "Win.Test.EICAR_HDB-1"
PDF_BYTES = (
    b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<<>>\n%%EOF\n"
)
PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478"
    "da63f8cfc0f01f0005000201a1ad2d6f0000000049454e44ae426082"
)
# The start of a Windows executable (DOS header "MZ"): what a renamed .exe looks like.
EXE_BYTES = (
    b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00"
    + b"\x00" * 44
    + (
        b"\x80\x00\x00\x00" + b"\x0e\x1f\xba\x0e\x00\xb4\x09\xcd\x21\xb8\x01\x4c\xcd\x21"
        b"This program cannot be run in DOS mode.\r\r\n$" + b"\x00" * 64 + b"PE\x00\x00"
    )
)


def pdf(name: str = "informe.pdf", content: bytes = PDF_BYTES) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content, content_type="application/pdf")


def upload(name: str, content: bytes, content_type: str = "application/octet-stream") -> Any:
    return SimpleUploadedFile(name, content, content_type=content_type)


@pytest.fixture(autouse=True)
def private_attachments(settings: Any, tmp_path: Path) -> Path:
    """A private attachments storage per test (TKT-05): nothing is shared between tests."""
    root = tmp_path / "attachments"
    root.mkdir()
    settings.STORAGES = {
        **settings.STORAGES,
        "attachments": {
            "BACKEND": "apps.core.storage.PrivateFileSystemStorage",
            "OPTIONS": {"location": str(root)},
        },
    }
    return root


@pytest.fixture(autouse=True)
def mocked_scan_task() -> Iterator[MagicMock]:
    """The Celery scan task of attachments, so ``.delay`` never needs a broker (TKT-05)."""
    with patch("apps.tickets.services.scan_attachment") as task:
        yield task


@dataclass
class FakeScanner:
    """Double of ClamAV (TKT-05): flags the EICAR test string; ``available = False`` behaves
    like a clamd that does not answer."""

    available: bool = True
    scanned: list[bytes] = field(default_factory=list)

    def scan(self, stream: BinaryIO) -> ScanResult:
        if not self.available:
            raise AntivirusUnavailable(code="antivirus_unreachable")
        data = stream.read()
        self.scanned.append(data)
        if EICAR in data:
            return ScanResult(infected=True, signature=EICAR_SIGNATURE)
        return ScanResult(infected=False)


@pytest.fixture
def fake_scanner() -> Iterator[FakeScanner]:
    scanner = FakeScanner()
    with patch("apps.tickets.services.get_scanner", return_value=scanner):
        yield scanner


def stored_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]
