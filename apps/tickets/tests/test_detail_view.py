"""TKT-02, TKT-07: the read-only ticket record and its SLA indicators (spec 6.3, 6.5)."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import time_machine
from django.test import Client

from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import Impact, Urgency
from apps.core.permissions import Role
from apps.staff.tests.factories import CategoryRoutingFactory
from apps.tickets.models import TicketStatus
from apps.tickets.selectors import sla_indicator
from apps.tickets.tests.factories import TicketWorld, user_with_role

BOGOTA = ZoneInfo("America/Bogota")
S = TicketStatus


def bogota(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 11, day, hour, minute, tzinfo=BOGOTA)


def test_tkt02_record_shows_data_priority_sla_and_history(
    world: TicketWorld, client: Client
) -> None:
    routing = CategoryRoutingFactory.create(group=world.group)
    with time_machine.travel(bogota(20, 16, 30), tick=False):
        ticket = world.new_ticket(
            impact=Impact.MEDIUM, urgency=Urgency.MEDIUM, category=routing.category
        )
        login_verified(client, user_with_role(Role.COORDINADOR))
        page = client.get(f"/tickets/{ticket.number}/").content.decode()

    assert ticket.number in page
    assert ticket.subject in page
    assert "P3 Media" in page
    assert "Nuevo" in page
    assert world.group.name in page
    assert world.requester.entity.name in page
    assert "A tiempo" in page
    assert "Vence en 4 h" in page  # response: 4 business hours
    assert "23/11/2026 10:30" in page
    assert "25/11/2026 10:30" in page
    assert "Creación → Nuevo" in page


def test_tkt07_sla_indicator_states(world: TicketWorld) -> None:
    """P3: 4 h to respond, 24 h to resolve. Created Friday 2026-11-20 16:30."""
    with time_machine.travel(bogota(20, 16, 30), tick=False):
        ticket = world.new_ticket(impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)

    ok = sla_indicator(ticket, "response", now=bogota(20, 16, 30))
    assert ok is not None and (ok.state, ok.remaining) == ("ok", "Vence en 4 h")

    # Monday 09:45: 45 min of 240 left (<= 25 %).
    warning = sla_indicator(ticket, "response", now=bogota(23, 9, 45))
    assert warning is not None and (warning.state, warning.remaining) == (
        "warning",
        "Vence en 45 min",
    )

    breached = sla_indicator(ticket, "response", now=bogota(23, 11, 0))
    assert breached is not None and breached.state == "breached"
    assert breached.remaining == "Venció el 23/11/2026 10:30"

    resolution = sla_indicator(ticket, "resolution", now=bogota(23, 7, 0))
    assert resolution is not None
    assert (resolution.state, resolution.remaining) == ("ok", "Vence en 23 h 30 min")


def test_tkt07_sla_indicator_paused_and_finished(world: TicketWorld) -> None:
    """Created and put on hold Monday 2026-11-23 08:00: the 24 h stay untouched."""
    with time_machine.travel(bogota(23, 8, 0), tick=False):
        ticket = world.ticket_in(S.ON_HOLD, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        paused = sla_indicator(ticket, "resolution", now=bogota(24, 8, 0))
        assert paused is not None and paused.state == "paused"
        assert paused.remaining == "Quedan 24 h"

        cancelled = world.ticket_in(S.CANCELLED)
    assert sla_indicator(cancelled, "resolution") is None
    assert sla_indicator(cancelled, "response") is None
