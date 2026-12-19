from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest

from apps.accounts.models import User
from apps.accounts.services import get_or_create_own_contact
from apps.core.permissions import Role
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import take_ticket
from apps.tickets.tests.factories import Desk, TicketWorld, load_itil_defaults, user_with_role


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
    owner = user_with_role(Role.SOLICITANTE, full_name="Sofía Solicitante")
    contact = get_or_create_own_contact(owner)
    ticket = desk.new_ticket(requester=contact)
    ticket = take_ticket(ticket, desk.agent)  # TKT-03: leaves a TicketAssignment
    ticket = desk.world.move(ticket, TicketStatus.IN_PROGRESS)
    consulta = user_with_role(Role.CONSULTA, consult=(ticket.entity,))
    return Thread(desk=desk, owner=owner, consulta=consulta, ticket=ticket)
