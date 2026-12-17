"""TKT-07 with spec 2.4: the 75 % warning instants of each SLA target, in business time.

Calendar "Horario hábil": Monday to Friday 07:00-17:00, no holidays loaded.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
import time_machine

from apps.catalog.models import Impact, Priority, Urgency
from apps.catalog.selectors import warn_minutes
from apps.tickets.models import TicketStatus
from apps.tickets.selectors import sla_indicator
from apps.tickets.tests.factories import TicketWorld

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")


def bogota(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=BOGOTA)


def test_tkt07_oracle_p3_friday_afternoon(world: TicketWorld) -> None:
    """P3 created Friday 2026-11-20 16:30: 4 h -> warn at 3 h, 24 h -> warn at 18 h.

    Response: 30 min on Friday + 2 h 30 min on Monday -> Monday 09:30.
    Resolution: 30 min Friday + 10 h Monday + 7 h 30 min Tuesday -> Tuesday 14:30.
    """
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False):
        ticket = world.new_ticket(impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        assert ticket.priority == Priority.P3
        assert ticket.response_warn_at == bogota(2026, 11, 23, 9, 30)
        assert ticket.resolution_warn_at == bogota(2026, 11, 24, 14, 30)
        ticket.refresh_from_db()
        assert ticket.response_warn_at == bogota(2026, 11, 23, 9, 30)
        assert ticket.resolution_warn_at == bogota(2026, 11, 24, 14, 30)


@pytest.mark.parametrize(("total", "expected"), [(30, 23), (60, 45), (240, 180), (1, 1), (0, 0)])
def test_tkt07_warn_minutes_rounds_up(total: int, expected: int) -> None:
    assert warn_minutes(total) == expected


def test_tkt07_pause_moves_resolution_warning_not_response(world: TicketWorld) -> None:
    """P4 created Wed 2027-03-03 09:00: resolution warn (30 h of 40) Mon 03-08 09:00.

    On hold Friday 16:00 -> back Monday 08:00: 2 business hours paused, so the resolution
    warning moves to Monday 11:00; the response warning never moves (spec 10.3 rule 3).
    """
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = world.ticket_in(S.IN_PROGRESS)
        assert ticket.priority == Priority.P4
        assert ticket.resolution_warn_at == bogota(2027, 3, 8, 9, 0)
        response_warn_at = ticket.response_warn_at

        clock.move_to(bogota(2027, 3, 5, 16, 0))
        ticket = world.move(ticket, S.ON_HOLD)
        assert ticket.resolution_warn_at == bogota(2027, 3, 8, 9, 0)  # unchanged while paused

        clock.move_to(bogota(2027, 3, 8, 8, 0))
        ticket = world.move(ticket, S.IN_PROGRESS)
        assert ticket.resolution_warn_at == bogota(2027, 3, 8, 11, 0)
        assert ticket.resolution_due == bogota(2027, 3, 9, 11, 0)
        assert ticket.response_warn_at == response_warn_at


def test_tkt07_amber_badge_starts_exactly_at_the_warning(world: TicketWorld) -> None:
    """The list's "Por vencer" and the amber badge agree to the minute."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = world.ticket_in(S.IN_PROGRESS)
        warn = ticket.resolution_warn_at

        clock.move_to(warn - dt.timedelta(minutes=1))
        indicator = sla_indicator(ticket, "resolution")
        assert indicator is not None and indicator.state == "ok"

        clock.move_to(warn)
        indicator = sla_indicator(ticket, "resolution")
        assert indicator is not None and indicator.state == "warning"
