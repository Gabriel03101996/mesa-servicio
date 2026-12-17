"""TKT-06 with spec 10.3 rules 3 and 5: the resolution clock pauses in En espera and Resuelto.

Calendar: "Horario hábil", Monday to Friday 07:00-17:00, no holidays loaded. Ticket P4
(low impact, medium urgency): 40 business hours to resolve.
Created Wednesday 2027-03-03 09:00 -> due Tuesday 2027-03-09 09:00.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import time_machine

from apps.catalog.models import Priority
from apps.tickets.models import TicketStatus
from apps.tickets.tests.factories import TicketWorld

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
HOUR = 3600


def bogota(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=BOGOTA)


def test_tkt06_pause_across_weekend_moves_resolution_due(world: TicketWorld) -> None:
    """On hold Friday 16:00 -> back Monday 08:00: 2 business hours paused (Fri 16-17, Mon 7-8)."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = world.new_ticket()
        assert ticket.priority == Priority.P4
        assert ticket.resolution_due == bogota(2027, 3, 9, 9, 0)
        response_due = ticket.response_due

        clock.move_to(bogota(2027, 3, 3, 10, 0))
        ticket = world.move(world.move(ticket, S.ASSIGNED), S.IN_PROGRESS)

        clock.move_to(bogota(2027, 3, 5, 16, 0))
        ticket = world.move(ticket, S.ON_HOLD)
        assert ticket.sla_paused_at == bogota(2027, 3, 5, 16, 0)
        assert ticket.resolution_due == bogota(2027, 3, 9, 9, 0)  # unchanged while paused

        clock.move_to(bogota(2027, 3, 8, 8, 0))
        ticket = world.move(ticket, S.IN_PROGRESS)
        assert ticket.sla_paused_at is None
        assert ticket.paused_seconds == 2 * HOUR
        assert ticket.resolution_due == bogota(2027, 3, 9, 11, 0)
        assert ticket.response_due == response_due  # first response never pauses


def test_tkt06_several_pauses_add_up(world: TicketWorld) -> None:
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = world.ticket_in(S.IN_PROGRESS)
        for start, end in (((3, 10), (3, 11)), ((4, 16), (5, 8))):  # 1 h + 2 h
            clock.move_to(bogota(2027, 3, start[0], start[1], 0))
            ticket = world.move(ticket, S.ON_HOLD)
            clock.move_to(bogota(2027, 3, end[0], end[1], 0))
            ticket = world.move(ticket, S.IN_PROGRESS)
        assert ticket.paused_seconds == 3 * HOUR
        assert ticket.resolution_due == bogota(2027, 3, 9, 12, 0)


def test_tkt06_time_in_resolved_counts_as_pause_on_reopening(world: TicketWorld) -> None:
    """Rule 5: resolved Thursday 10:00, reopened Thursday 15:00 -> 5 h paused."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = world.ticket_in(S.IN_PROGRESS)
        clock.move_to(bogota(2027, 3, 4, 10, 0))
        ticket = world.move(ticket, S.RESOLVED)
        assert ticket.sla_paused_at == bogota(2027, 3, 4, 10, 0)

        clock.move_to(bogota(2027, 3, 4, 15, 0))
        ticket = world.move(ticket, S.IN_PROGRESS)
        assert ticket.paused_seconds == 5 * HOUR
        assert ticket.resolution_due == bogota(2027, 3, 9, 14, 0)


def test_tkt06_closing_from_resolved_accumulates_pause(world: TicketWorld) -> None:
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = world.ticket_in(S.RESOLVED)
        due = ticket.resolution_due
        clock.move_to(bogota(2027, 3, 3, 12, 0))
        ticket = world.move(ticket, S.CLOSED)
        assert ticket.paused_seconds == 3 * HOUR
        assert ticket.closed_at == bogota(2027, 3, 3, 12, 0)
        assert ticket.resolution_due == due  # not recomputed for a final state
