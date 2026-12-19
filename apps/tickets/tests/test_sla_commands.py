"""SLA-01: management commands, Celery tasks and periodic-task bootstrap of the SLA control.

Every check runs inside ``time_machine``.
"""

from __future__ import annotations

import datetime as dt
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django_celery_beat.models import IntervalSchedule, PeriodicTask

from apps.core.bootstrap import get_bootstrap_steps
from apps.core.tests.test_locks import FakeRedis
from apps.tickets import tasks
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import (
    AUTO_CLOSE_TASK_NAME,
    SLA_TASK_NAME,
    ensure_sla_periodic_tasks,
    run_check_sla,
)
from apps.tickets.tests.factories import Desk

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
START = dt.datetime(2027, 3, 3, 9, 0, tzinfo=BOGOTA)  # Wednesday; P4 due Tuesday 03-09 09:00


def run(command: str, *args: str) -> str:
    out = StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


# --- --as-of ----------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["check_sla", "auto_close_resolved"])
@override_settings(DEBUG=False)
def test_sla01_as_of_is_rejected_without_debug(command: str, desk: Desk) -> None:
    with (
        time_machine.travel(START, tick=False),
        pytest.raises(CommandError, match=r"--as-of solo se permite con DEBUG=True"),
    ):
        run(command, "--as-of", "2027-03-09 10:00")


@pytest.mark.parametrize("command", ["check_sla", "auto_close_resolved"])
@override_settings(DEBUG=True)
def test_sla01_as_of_with_a_bad_format_is_rejected(command: str, desk: Desk) -> None:
    with (
        time_machine.travel(START, tick=False),
        pytest.raises(CommandError, match="AAAA-MM-DD HH:MM"),
    ):
        run(command, "--as-of", "09/03/2027 10:00")


@override_settings(DEBUG=True)
def test_sla01_check_sla_as_of_runs_at_that_instant(desk: Desk, fake_redis: FakeRedis) -> None:
    with time_machine.travel(START, tick=False):
        ticket = desk.ticket_in(S.IN_PROGRESS)
        out = run("check_sla", "--as-of", "2027-03-09 10:00")
        assert "Incumplimientos: 2." in out  # response and resolution of the P4
        stored = Ticket.objects.get(pk=ticket.pk)
        assert stored.resolution_breached_at == dt.datetime(2027, 3, 9, 9, 0, tzinfo=BOGOTA)


@override_settings(DEBUG=True)
def test_sla01_auto_close_as_of_runs_at_that_instant(desk: Desk, fake_redis: FakeRedis) -> None:
    with time_machine.travel(START, tick=False):
        ticket = desk.world.move(desk.ticket_in(S.IN_PROGRESS), S.RESOLVED)
        assert "cerrados automáticamente: 0." in run(
            "auto_close_resolved", "--as-of", "2027-03-06 09:00"
        )
        assert "cerrados automáticamente: 1." in run(
            "auto_close_resolved", "--as-of", "2027-03-08 09:00"
        )
        assert Ticket.objects.get(pk=ticket.pk).status == S.CLOSED


@override_settings(DEBUG=False)
def test_sla01_commands_without_as_of_use_the_real_clock(desk: Desk, fake_redis: FakeRedis) -> None:
    with time_machine.travel(START, tick=False) as clock:
        desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(dt.datetime(2027, 3, 9, 10, 0, tzinfo=BOGOTA))
        assert "Incumplimientos: 2." in run("check_sla")


# --- Tasks and lock (spec 10.1) ---------------------------------------------------------------


def test_sla01_check_sla_task_returns_its_counts(desk: Desk, fake_redis: FakeRedis) -> None:
    with time_machine.travel(START, tick=False) as clock:
        desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(dt.datetime(2027, 3, 9, 10, 0, tzinfo=BOGOTA))
        assert tasks.check_sla() == {"warnings": 0, "breaches": 2}
        assert tasks.check_sla() == {"warnings": 0, "breaches": 0}


def test_sla01_check_sla_skips_while_another_run_holds_the_lock(
    desk: Desk, fake_redis: FakeRedis
) -> None:
    with time_machine.travel(START, tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(dt.datetime(2027, 3, 9, 10, 0, tzinfo=BOGOTA))
        fake_redis.set("servicedesk:lock:check_sla", "other", nx=True, ex=600)
        assert run_check_sla() is None
        assert tasks.check_sla() is None
        assert "en curso" in run("check_sla")
        assert Ticket.objects.get(pk=ticket.pk).resolution_breached is False


# --- Bootstrap (spec 10.2, 14.3) --------------------------------------------------------------


def test_sla01_bootstrap_registers_the_periodic_tasks_once(db: None) -> None:
    with time_machine.travel(START, tick=False):
        first = ensure_sla_periodic_tasks()
        second = ensure_sla_periodic_tasks()
        assert (first.created, first.existing) == (2, 0)
        assert (second.created, second.existing) == (0, 2)

        sla = PeriodicTask.objects.select_related("interval").get(name=SLA_TASK_NAME)
        assert sla.task == "apps.tickets.tasks.check_sla"
        assert (sla.interval.every, sla.interval.period) == (60, IntervalSchedule.SECONDS)
        close = PeriodicTask.objects.select_related("interval").get(name=AUTO_CLOSE_TASK_NAME)
        assert close.task == "apps.tickets.tasks.auto_close_resolved"
        assert (close.interval.every, close.interval.period) == (1, IntervalSchedule.HOURS)
        assert "Tareas periódicas de SLA" in [str(label) for label, _step in get_bootstrap_steps()]


def test_sla01_bootstrap_keeps_an_adjusted_entry(db: None) -> None:
    with time_machine.travel(START, tick=False):
        ensure_sla_periodic_tasks()
        PeriodicTask.objects.filter(name=SLA_TASK_NAME).update(enabled=False)
        ensure_sla_periodic_tasks()
        assert PeriodicTask.objects.get(name=SLA_TASK_NAME).enabled is False
