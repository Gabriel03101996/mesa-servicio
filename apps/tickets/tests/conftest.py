from __future__ import annotations

import pytest

from apps.tickets.tests.factories import Desk, TicketWorld, load_itil_defaults


@pytest.fixture
def world(db: None) -> TicketWorld:
    load_itil_defaults()
    return TicketWorld.build()


@pytest.fixture
def desk(world: TicketWorld) -> Desk:
    """Support groups N1, N2 and N3 with their agents (TKT-03)."""
    return Desk.build(world)
