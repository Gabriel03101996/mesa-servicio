"""SLA-01: 75 % warnings and breaches of the SLA (spec 2.4, 10.2, 10.3 rules 3, 4 and 6, 10.4).

Calendar "Horario hábil": Monday to Friday 07:00-17:00; holidays only where a test loads
them. P3 (impact Medio, urgency Media): 4 h / 24 h hábiles. P4 (impact Bajo, urgency Media):
8 h / 40 h hábiles. P2: 1 h / 8 h hábiles. P1: 30 min / 4 h in calendar 24x7.
Every check runs inside ``time_machine``.
"""

from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import time_machine

from apps.accounts.models import User
from apps.catalog import services as catalog_services
from apps.catalog.models import BUSINESS_CALENDAR_NAME, BusinessCalendar, Impact, Priority, Urgency
from apps.core.models import Notification, NotificationEvent
from apps.core.permissions import Role
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.selectors import list_tickets
from apps.tickets.services import (
    add_public_reply,
    change_status,
    check_sla,
    force_priority,
    take_ticket,
    update_classification,
)
from apps.tickets.tests.factories import Desk

S = TicketStatus
E = NotificationEvent
BOGOTA = ZoneInfo("America/Bogota")


def bogota(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=BOGOTA)


def received(event: str) -> list[int]:
    """Recipients of ``event``, one entry per notification (repeats show up)."""
    return sorted(Notification.objects.filter(event=event).values_list("recipient_id", flat=True))


def ids(*users: User) -> list[int]:
    return sorted(user.pk for user in users)


def in_progress(desk: Desk, **extra: object) -> Ticket:
    """A ticket of N1 taken by ``desk.agent`` and in progress (no first response yet)."""
    ticket = take_ticket(desk.new_ticket(**extra), desk.agent)
    return desk.world.move(ticket, S.IN_PROGRESS)


def fresh(ticket: Ticket) -> Ticket:
    return Ticket.objects.get(pk=ticket.pk)


# --- Cases of spec 13.2 ------------------------------------------------------------------------


def test_sla01_p3_friday_1630_breaches_wednesday_1030(desk: Desk) -> None:
    """13.2: P3 created Friday 16:30 is due the next Wednesday at 10:30 (no holidays)."""
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        assert ticket.priority == Priority.P3
        assert ticket.resolution_due == bogota(2026, 11, 25, 10, 30)

        clock.move_to(bogota(2026, 11, 25, 10, 29))
        check_sla()
        assert fresh(ticket).resolution_breached is False

        clock.move_to(bogota(2026, 11, 25, 10, 30))
        check_sla()
        ticket = fresh(ticket)
        assert ticket.resolution_breached is True
        assert ticket.resolution_breached_at == bogota(2026, 11, 25, 10, 30)


def test_sla01_ticket_created_on_a_holiday_starts_the_next_business_day(desk: Desk) -> None:
    """13.2: created on Monday 2027-01-11 (Reyes Magos, moved holiday) at 09:00, P3: the
    clock starts Tuesday 07:00 -> resolution due Thursday 2027-01-14 11:00."""
    business = BusinessCalendar.objects.get(name=BUSINESS_CALENDAR_NAME)
    catalog_services.load_colombian_holidays(business, 2027)
    with time_machine.travel(bogota(2027, 1, 11, 9, 0), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        assert ticket.response_due == bogota(2027, 1, 12, 11, 0)
        assert ticket.resolution_due == bogota(2027, 1, 14, 11, 0)

        clock.move_to(bogota(2027, 1, 14, 10, 59))
        check_sla()
        assert fresh(ticket).resolution_breached is False
        clock.move_to(bogota(2027, 1, 14, 11, 0))
        check_sla()
        assert fresh(ticket).resolution_breached_at == bogota(2027, 1, 14, 11, 0)


def test_sla01_pause_across_weekend_does_not_breach_and_moves_the_deadline(desk: Desk) -> None:
    """13.2: P4 created Wednesday 2027-03-03 09:00 (due Tuesday 03-09 09:00). En espera from
    Friday 16:00 to Tuesday 10:00 (14 business hours): no breach while paused, then due
    Wednesday 03-10 13:00."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = in_progress(desk)
        assert ticket.resolution_due == bogota(2027, 3, 9, 9, 0)

        clock.move_to(bogota(2027, 3, 5, 16, 0))
        ticket = desk.world.move(ticket, S.ON_HOLD)

        clock.move_to(bogota(2027, 3, 9, 10, 0))  # past the old deadline, still paused
        check_sla()
        assert fresh(ticket).resolution_breached is False

        ticket = desk.world.move(fresh(ticket), S.IN_PROGRESS)
        assert ticket.resolution_due == bogota(2027, 3, 10, 13, 0)
        check_sla()
        assert fresh(ticket).resolution_breached is False

        clock.move_to(bogota(2027, 3, 10, 13, 0))
        check_sla()
        assert fresh(ticket).resolution_breached_at == bogota(2027, 3, 10, 13, 0)


def test_sla01_raising_priority_after_the_deadline_breaches_at_once(desk: Desk) -> None:
    """13.2 and spec 10.3 rule 4: P4 created Wednesday 09:00, forced to P2 on Friday: the
    new deadlines (response Wednesday 10:00, resolution Wednesday 17:00) already passed, so
    the ticket is breached inside ``force_priority``, with the instants of the deadlines."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = in_progress(desk)
        clock.move_to(bogota(2027, 3, 5, 10, 0))
        ticket = force_priority(ticket, Priority.P2, "Afecta la nómina", desk.coordinator)

        stored = fresh(ticket)
        assert (stored.response_breached, stored.resolution_breached) == (True, True)
        assert stored.response_breached_at == bogota(2027, 3, 3, 10, 0)
        assert stored.resolution_breached_at == bogota(2027, 3, 3, 17, 0)
        # Spec 10.4: the agent and the group's coordinator, once per target.
        assert received(E.SLA_BREACHED) == sorted(ids(desk.agent, desk.n1.coordinator) * 2)


def test_sla01_classification_that_raises_priority_breaches_at_once(desk: Desk) -> None:
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = in_progress(desk)
        clock.move_to(bogota(2027, 3, 3, 14, 0))
        ticket = update_classification(ticket, Impact.HIGH, Urgency.HIGH, desk.coordinator)
        assert ticket.priority == Priority.P1  # 24x7: 30 min / 4 h -> 09:30 / 13:00
        stored = fresh(ticket)
        assert stored.resolution_breached_at == bogota(2027, 3, 3, 13, 0)
        assert stored.response_breached_at == bogota(2027, 3, 3, 9, 30)


def test_sla01_lowering_priority_keeps_the_breach(desk: Desk) -> None:
    """Spec 10.3 rule 6: back to P4 the deadline is Tuesday again, but the breach stays and
    the ticket stays in "Incumplidos"."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = in_progress(desk)
        clock.move_to(bogota(2027, 3, 5, 10, 0))
        ticket = force_priority(ticket, Priority.P2, "Afecta la nómina", desk.coordinator)
        clock.move_to(bogota(2027, 3, 5, 10, 5))
        ticket = force_priority(ticket, Priority.P4, "Se aclaró el alcance", desk.coordinator)

        stored = fresh(ticket)
        assert stored.resolution_due == bogota(2027, 3, 9, 9, 0)
        assert stored.resolution_breached is True
        assert stored.resolution_breached_at == bogota(2027, 3, 3, 17, 0)
        check_sla()
        assert fresh(ticket).resolution_breached_at == bogota(2027, 3, 3, 17, 0)
        assert ticket in list_tickets(desk.coordinator, "breached")
        assert ticket not in list_tickets(desk.coordinator, "due")


def test_sla01_p1_runs_24x7_over_the_weekend(desk: Desk) -> None:
    """13.2: P1 created Saturday 10:00 -> resolution warning 13:00 and breach 14:00."""
    with time_machine.travel(bogota(2027, 3, 6, 10, 0), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.HIGH, urgency=Urgency.HIGH)
        assert ticket.priority == Priority.P1
        assert ticket.resolution_due == bogota(2027, 3, 6, 14, 0)

        clock.move_to(bogota(2027, 3, 6, 13, 0))
        check_sla()
        assert fresh(ticket).resolution_warned_at == bogota(2027, 3, 6, 13, 0)
        assert fresh(ticket).resolution_breached is False

        clock.move_to(bogota(2027, 3, 6, 14, 0))
        check_sla()
        assert fresh(ticket).resolution_breached_at == bogota(2027, 3, 6, 14, 0)


# --- Idempotence and recipients (spec 10.4) ----------------------------------------------------


def test_sla01_warnings_and_breaches_are_sent_once(desk: Desk) -> None:
    """P3 Friday 2026-11-20 16:30: response 75 % Monday 09:30, due 10:30; resolution 75 %
    Tuesday 14:30, due Wednesday 10:30. Each run twice: one notice per threshold."""
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        agent, coordinator = desk.agent, desk.n1.coordinator

        clock.move_to(bogota(2026, 11, 23, 9, 30))
        assert check_sla().warnings == 1
        assert check_sla().warnings == 0
        assert received(E.SLA_WARNING) == ids(agent)
        assert fresh(ticket).response_warned_at == bogota(2026, 11, 23, 9, 30)

        clock.move_to(bogota(2026, 11, 23, 10, 30))
        assert check_sla().breaches == 1
        assert check_sla().breaches == 0
        assert received(E.SLA_BREACHED) == ids(agent, coordinator)

        clock.move_to(bogota(2026, 11, 24, 14, 30))
        check_sla()
        check_sla()
        assert received(E.SLA_WARNING) == sorted(ids(agent) * 2)  # response + resolution

        clock.move_to(bogota(2026, 11, 25, 10, 30))
        check_sla()
        check_sla()
        assert received(E.SLA_BREACHED) == sorted(ids(agent, coordinator) * 2)
        titles = set(
            Notification.objects.filter(event=E.SLA_BREACHED).values_list("title", flat=True)
        )
        assert titles == {
            f"El ticket {ticket.number} incumplió su SLA de primera respuesta",
            f"El ticket {ticket.number} incumplió su SLA de resolución",
        }


def test_sla01_a_breach_found_late_gets_no_75_warning(desk: Desk) -> None:
    """The first run after the deadline breaches; it never sends a late 75 % warning."""
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        clock.move_to(bogota(2026, 11, 25, 12, 0))
        result = check_sla()
        assert (result.warnings, result.breaches) == (0, 2)
        assert received(E.SLA_WARNING) == []


def test_sla01_breach_keeps_the_deadline_instant_not_the_detection(desk: Desk) -> None:
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        clock.move_to(bogota(2026, 11, 27, 15, 0))  # two days late (worker was down)
        check_sla()
        stored = fresh(ticket)
        assert stored.response_breached_at == bogota(2026, 11, 23, 10, 30)
        assert stored.resolution_breached_at == bogota(2026, 11, 25, 10, 30)


def test_sla01_check_sla_does_not_change_the_version(desk: Desk) -> None:
    """TKT-11: a user editing the ticket does not get a conflict because of the system."""
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        version = fresh(ticket).version
        clock.move_to(bogota(2026, 11, 25, 12, 0))
        check_sla()
        assert fresh(ticket).version == version


def test_sla01_warning_without_agent_goes_to_the_group(desk: Desk) -> None:
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        desk.new_ticket(impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)  # N1 queue, no agent
        clock.move_to(bogota(2026, 11, 23, 9, 30))
        check_sla()
        assert received(E.SLA_WARNING) == ids(desk.agent, desk.peer)


def test_sla01_breach_without_group_goes_to_every_coordinator(desk: Desk) -> None:
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        desk.world.new_ticket(impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)  # no category
        clock.move_to(bogota(2026, 11, 23, 10, 30))
        check_sla()
        coordinators = User.objects.filter(role=Role.COORDINADOR, is_active=True)
        assert received(E.SLA_BREACHED) == ids(*coordinators)


# --- En espera (spec 10.3 rule 3) --------------------------------------------------------------


def test_sla01_on_hold_resolution_does_not_breach_but_response_does(desk: Desk) -> None:
    """En espera stops only the resolution clock; the first response keeps running."""
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False) as clock:
        ticket = desk.world.move(in_progress(desk), S.ON_HOLD)
        clock.move_to(bogota(2027, 3, 12, 9, 0))  # past both deadlines of P4
        check_sla()
        stored = fresh(ticket)
        assert stored.resolution_breached is False
        assert stored.resolution_warned_at is None
        assert stored.response_breached_at == bogota(2027, 3, 3, 17, 0)


# --- Breaches recorded by the services, without waiting for check_sla -------------------------


def test_sla01_late_resolution_is_breached_when_resolving(
    desk: Desk, mocked_reply_email: MagicMock
) -> None:
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        ticket = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        clock.move_to(bogota(2026, 11, 25, 10, 30) + dt.timedelta(seconds=30))
        change_status(
            ticket,
            S.RESOLVED,
            desk.agent,
            closure_code=desk.world.resolve_code,
            resolution_note="Se corrigió el parámetro de liquidación.",
        )
        stored = fresh(ticket)
        assert stored.resolution_breached_at == bogota(2026, 11, 25, 10, 30)
        assert received(E.SLA_BREACHED).count(desk.n1.coordinator.pk) == 2


def test_sla01_late_first_response_is_breached_and_on_time_is_not(
    desk: Desk, mocked_reply_email: MagicMock
) -> None:
    with time_machine.travel(bogota(2026, 11, 20, 16, 30), tick=False) as clock:
        late = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        on_time = in_progress(desk, impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
        clock.move_to(bogota(2026, 11, 23, 10, 0))
        add_public_reply(on_time, desk.agent, "Estamos revisando el caso.")
        clock.move_to(bogota(2026, 11, 23, 11, 0))
        add_public_reply(late, desk.agent, "Estamos revisando el caso.")

        assert fresh(late).response_breached_at == bogota(2026, 11, 23, 10, 30)
        check_sla()
        assert fresh(on_time).response_breached is False
