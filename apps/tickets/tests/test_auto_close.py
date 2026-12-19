"""SLA-01, spec 2.5 rule 2: Resuelto -> Cerrado after 3 business days without an answer.

Calendar "Horario hábil" (Monday to Friday 07:00-17:00): 3 business days = 30 business hours.
Every check runs inside ``time_machine``.
"""

from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import time_machine

from apps.catalog import services as catalog_services
from apps.catalog.models import BUSINESS_CALENDAR_NAME, BusinessCalendar
from apps.catalog.selectors import get_business_schedule
from apps.core.models import AuditAction, AuditEvent
from apps.core.tests.test_locks import FakeRedis
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import (
    add_public_reply,
    auto_close_resolved,
    business_day_minutes,
    run_auto_close_resolved,
)
from apps.tickets.tests.conftest import Thread
from apps.tickets.tests.factories import Desk

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")


def bogota(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=BOGOTA)


def resolved_at(desk: Desk, moment: dt.datetime) -> Ticket:
    """A ticket of N1 resolved at ``moment`` (created two hours before)."""
    with time_machine.travel(moment - dt.timedelta(hours=2), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(moment)
        return desk.world.move(ticket, S.RESOLVED)


def test_sla01_business_day_is_the_longest_working_day(desk: Desk) -> None:
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False):
        assert business_day_minutes(get_business_schedule()) == 600


def test_sla01_closes_exactly_after_three_business_days(desk: Desk) -> None:
    """Resolved Friday 2027-03-05 16:30 -> closed Wednesday 2027-03-10 16:30, not before."""
    ticket = resolved_at(desk, bogota(2027, 3, 5, 16, 30))
    with time_machine.travel(bogota(2027, 3, 10, 16, 29), tick=False) as clock:
        assert auto_close_resolved() == 0
        assert Ticket.objects.get(pk=ticket.pk).status == S.RESOLVED

        clock.move_to(bogota(2027, 3, 10, 16, 30))
        assert auto_close_resolved() == 1
        closed = Ticket.objects.get(pk=ticket.pk)
        assert closed.status == S.CLOSED
        assert closed.closed_at == bogota(2027, 3, 10, 16, 30)

        change = closed.status_changes.order_by("changed_at", "id").last()
        assert change is not None
        assert (change.from_status, change.to_status) == (S.RESOLVED, S.CLOSED)
        assert change.changed_by is None  # shown as "Sistema" in the timeline
        assert change.reason == "Cierre automático: 3 días hábiles sin respuesta del solicitante"

        event = AuditEvent.objects.filter(action=AuditAction.TICKET_STATUS_CHANGED).latest("id")
        assert event.actor is None
        assert event.detail["automatic"] is True
        assert event.detail["to"] == S.CLOSED

        assert auto_close_resolved() == 0  # idempotent
        assert closed.status_changes.filter(to_status=S.CLOSED).count() == 1


def test_sla01_holiday_does_not_count_as_business_day(desk: Desk) -> None:
    """Resolved Friday 2027-01-08 10:00; Monday 01-11 is a holiday -> Thursday 01-14 10:00."""
    business = BusinessCalendar.objects.get(name=BUSINESS_CALENDAR_NAME)
    catalog_services.load_colombian_holidays(business, 2027)
    ticket = resolved_at(desk, bogota(2027, 1, 8, 10, 0))
    with time_machine.travel(bogota(2027, 1, 14, 9, 59), tick=False) as clock:
        assert auto_close_resolved() == 0
        clock.move_to(bogota(2027, 1, 14, 10, 0))
        assert auto_close_resolved() == 1
        assert Ticket.objects.get(pk=ticket.pk).status == S.CLOSED


def test_sla01_reopened_ticket_is_not_closed(
    sla_thread: Thread, mocked_reply_email: MagicMock
) -> None:
    """The requester answered within the 3 days: the ticket is in progress, not closed."""
    with time_machine.travel(bogota(2027, 3, 5, 16, 30), tick=False) as clock:
        ticket = sla_thread.desk.world.move(Ticket.objects.get(pk=sla_thread.ticket.pk), S.RESOLVED)
        clock.move_to(bogota(2027, 3, 8, 9, 0))
        add_public_reply(ticket, sla_thread.owner, "Sigue fallando.")
        clock.move_to(bogota(2027, 3, 15, 9, 0))
        assert auto_close_resolved() == 0
        assert Ticket.objects.get(pk=ticket.pk).status == S.IN_PROGRESS


def test_sla01_auto_close_skips_when_another_run_holds_the_lock(
    desk: Desk, fake_redis: FakeRedis
) -> None:
    ticket = resolved_at(desk, bogota(2027, 3, 5, 16, 30))
    with time_machine.travel(bogota(2027, 3, 11, 9, 0), tick=False):
        fake_redis.set("servicedesk:lock:auto_close_resolved", "other", nx=True, ex=600)
        assert run_auto_close_resolved() is None
        assert Ticket.objects.get(pk=ticket.pk).status == S.RESOLVED
