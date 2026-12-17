"""TKT-01: ticket numbers PREFIX-YYYY-NNNNNN per year in Bogotá, without gaps or duplicates."""

from __future__ import annotations

import datetime as dt
import threading
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.db import connection, transaction

from apps.catalog.models import NumberingMode, TicketType
from apps.catalog.selectors import policy_is_locked
from apps.catalog.tests.factories import NumberingPolicyFactory
from apps.tickets.models import Ticket, TicketSequence
from apps.tickets.numbering import next_ticket_number
from apps.tickets.tests.factories import TicketWorld, load_itil_defaults

BOGOTA = ZoneInfo("America/Bogota")


def bogota(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=BOGOTA)


def test_tkt01_year_boundary_uses_bogota_time(world: TicketWorld) -> None:
    """2026-12-31 23:30 Bogotá is already 2027 in UTC, but the ticket belongs to 2026."""
    with time_machine.travel(bogota(2026, 12, 31, 23, 30), tick=False):
        last_of_2026 = world.new_ticket(prefix="SD")
        assert last_of_2026.number == "SD-2026-000001"
        assert policy_is_locked(2026) is True
        assert policy_is_locked(2027) is False

    with time_machine.travel(bogota(2027, 1, 1, 0, 10), tick=False):
        first_of_2027 = world.new_ticket(prefix="SD")
        assert first_of_2027.number == "SD-2027-000001"
        assert policy_is_locked(2027) is True
        assert policy_is_locked(2028) is False


def test_tkt01_by_type_mode_counts_each_prefix(world: TicketWorld) -> None:
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False):
        numbers = [world.new_ticket(prefix=p).number for p in ("INC", "SS", "INC", "SD")]
        assert numbers == ["INC-2027-000001", "SS-2027-000001", "INC-2027-000002", "SD-2027-000001"]


def test_tkt01_general_mode_shares_one_counter(world: TicketWorld) -> None:
    NumberingPolicyFactory.create(year=2027, mode=NumberingMode.GENERAL, digits=4)
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False):
        numbers = [world.new_ticket(prefix=p).number for p in ("INC", "SS", "INC")]
        assert numbers == ["INC-2027-0001", "SS-2027-0002", "INC-2027-0003"]
        assert TicketSequence.objects.get().scope == "GENERAL"


def test_tkt01_no_gap_after_rollback(world: TicketWorld) -> None:
    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False):
        with pytest.raises(RuntimeError), transaction.atomic():
            assert world.new_ticket().number == "INC-2027-000001"
            raise RuntimeError("falla después de numerar")
        assert not Ticket.objects.exists()
        assert world.new_ticket().number == "INC-2027-000001"


@pytest.mark.django_db(transaction=True)
def test_tkt01_numbering_requires_a_transaction() -> None:
    """Outside a transaction the row lock would end at once and could repeat numbers."""
    load_itil_defaults()
    with pytest.raises(RuntimeError):
        next_ticket_number(TicketType.objects.get(prefix="INC"), bogota(2027, 1, 1))


@pytest.mark.django_db(transaction=True)
def test_tkt01_concurrent_creation_has_no_duplicates() -> None:
    """Ten threads create the first tickets of the year at the same time."""
    load_itil_defaults()
    world = TicketWorld.build()
    workers = 10
    barrier = threading.Barrier(workers)
    numbers: list[str] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def create() -> None:
        try:
            barrier.wait(timeout=10)
            number = world.new_ticket().number
            with lock:
                numbers.append(number)
        except BaseException as exc:  # reported by the main thread
            with lock:
                errors.append(exc)
        finally:
            connection.close()

    with time_machine.travel(bogota(2027, 3, 3, 9, 0), tick=False):
        threads = [threading.Thread(target=create) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        assert errors == []
        assert sorted(numbers) == [f"INC-2027-{n:06d}" for n in range(1, workers + 1)]
        assert TicketSequence.objects.get(scope="INC", year=2027).last_number == workers
