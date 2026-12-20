"""TKT-05: integration with the real ClamAV container (not run by plain ``pytest``).

Run with ``docker compose run --rm web pytest -m clamav --no-cov`` once the clamav service
is healthy. ``CLAMAV_TEST_HOST`` (default ``clamav``, the compose service) points to it,
because the test settings force ``CLAMD_HOST=localhost`` so no other test reaches it.
"""

from __future__ import annotations

import io
import os
from typing import Any

import pytest

from apps.core.antivirus import ClamdScanner
from apps.tickets.models import AttachmentScanStatus
from apps.tickets.services import add_internal_note, scan_attachment_now
from apps.tickets.tests.conftest import EICAR, Thread, pdf, upload

pytestmark = pytest.mark.clamav

HOST = os.environ.get("CLAMAV_TEST_HOST", "clamav")
PORT = int(os.environ.get("CLAMAV_TEST_PORT", "3310"))


def test_tkt05_real_clamav_flags_eicar_and_passes_a_clean_file() -> None:
    scanner = ClamdScanner(HOST, PORT, 30)
    infected = scanner.scan(io.BytesIO(EICAR))
    assert infected.infected
    assert "EICAR" in infected.signature.upper()
    assert not scanner.scan(io.BytesIO(b"documento normal\n")).infected


def test_tkt05_real_clamav_through_the_service(thread: Thread, settings: Any) -> None:
    settings.CLAMD_HOST, settings.CLAMD_PORT = HOST, PORT
    note = add_internal_note(
        thread.ticket,
        thread.desk.agent,
        "Integración",
        attachments=[pdf(), upload("eicar.txt", EICAR)],
    )
    clean, infected = note.attachments.order_by("id")
    assert scan_attachment_now(clean.pk) == AttachmentScanStatus.CLEAN
    assert scan_attachment_now(infected.pk) == AttachmentScanStatus.INFECTED
