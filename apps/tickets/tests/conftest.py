from __future__ import annotations

import pytest

from apps.tickets.tests.factories import TicketWorld, load_itil_defaults


@pytest.fixture
def world(db: None) -> TicketWorld:
    load_itil_defaults()
    return TicketWorld.build()
