"""TKT-08: seed_dev_tickets creates varied tickets through the services, only with DEBUG."""

from __future__ import annotations

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role
from apps.staff.tests.factories import SupportGroupFactory
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.selectors import TicketView, list_tickets
from apps.tickets.tests.factories import load_itil_defaults

pytestmark = pytest.mark.django_db


@pytest.fixture
def ready() -> None:
    load_itil_defaults()
    UserFactory.create(role=Role.ADMINISTRADOR)
    UserFactory.create(role=Role.AGENTE)
    SupportGroupFactory.create()
    EntityFactory.create()


@override_settings(DEBUG=False)
def test_tkt08_seed_refuses_without_debug(ready: None) -> None:
    with pytest.raises(CommandError, match="DEBUG=True"):
        call_command("seed_dev_tickets", "--count", "3")
    assert not Ticket.objects.exists()


@override_settings(DEBUG=True)
def test_tkt08_seed_rejects_count_below_one(ready: None) -> None:
    with pytest.raises(CommandError, match="--count"):
        call_command("seed_dev_tickets", "--count", "0")


@override_settings(DEBUG=True)
def test_tkt08_seed_requires_support_groups(db: None) -> None:
    load_itil_defaults()
    UserFactory.create(role=Role.ADMINISTRADOR)
    EntityFactory.create()
    with pytest.raises(CommandError, match="seed_dev_staff"):
        call_command("seed_dev_tickets", "--count", "3")
    assert not Ticket.objects.exists()


@override_settings(DEBUG=True)
def test_tkt08_seed_creates_varied_tickets_with_due_and_breached(ready: None) -> None:
    call_command("seed_dev_tickets", "--count", "18")
    tickets = Ticket.objects.all()
    assert tickets.count() == 18
    statuses = set(tickets.values_list("status", flat=True))
    assert {TicketStatus.NEW, TicketStatus.IN_PROGRESS, TicketStatus.ON_HOLD} <= statuses
    assert len({t.created_at.date() for t in tickets}) > 5  # spread over several days
    coordinator = UserFactory.create(role=Role.COORDINADOR)
    assert list_tickets(coordinator, TicketView.DUE).exists()
    assert list_tickets(coordinator, TicketView.BREACHED).exists()
    assert all(t.status_changes.exists() for t in tickets)  # through the workflow
    call_command("seed_dev_tickets", "--count", "2")  # runs again without clashes
    assert Ticket.objects.count() == 20
