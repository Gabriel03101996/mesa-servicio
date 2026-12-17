"""USR-03 with TKT-03: deactivating a user returns their open tickets to their group queue.

The accounts app publishes ``user_deactivated`` (apps.core.events) and tickets subscribes in
its AppConfig; accounts never imports tickets (spec 7.3 rule 4). Dates: Monday 2027-03-08
in Bogotá, business hours.
"""

from __future__ import annotations

import ast
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.conf import settings

from apps.accounts.services import deactivate_user
from apps.core.events import _SUBSCRIBERS, USER_DEACTIVATED
from apps.core.models import AuditAction, AuditEvent
from apps.tickets.models import AssignmentKind, Ticket, TicketAssignment, TicketStatus
from apps.tickets.services import on_user_deactivated, release_user_tickets
from apps.tickets.tests.factories import Desk

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
NOW = dt.datetime(2027, 3, 8, 10, 0, tzinfo=BOGOTA)
HOUR = 3600


def fresh(ticket: Ticket) -> Ticket:
    return Ticket.objects.get(pk=ticket.pk)


def test_usr03_tickets_app_subscribes_to_user_deactivated() -> None:
    assert on_user_deactivated in _SUBSCRIBERS[USER_DEACTIVATED]


def test_usr03_deactivating_agent_releases_open_tickets(desk: Desk) -> None:
    with time_machine.travel(NOW, tick=False) as clock:
        assigned = desk.ticket_in(S.ASSIGNED)
        in_progress = desk.ticket_in(S.IN_PROGRESS)
        on_hold = desk.ticket_in(S.ON_HOLD)
        resolved = desk.ticket_in(S.RESOLVED)
        others = desk.ticket_in(S.IN_PROGRESS, assignee=desk.peer)
        due_before = on_hold.resolution_due
        assert on_hold.sla_paused_at == NOW

        clock.move_to(NOW + dt.timedelta(hours=2))
        deactivate_user(desk.agent, by=desk.admin, reason="Retiro")

    for ticket in (assigned, in_progress, on_hold):
        released = fresh(ticket)
        assert (released.status, released.group, released.assignee) == (S.NEW, desk.n1, None)
        row = TicketAssignment.objects.get(ticket=ticket, kind=AssignmentKind.RELEASE)
        assert (row.from_user, row.to_user, row.by) == (desk.agent, None, desk.admin)

    # En espera: the SLA pause is closed before going back to the queue (spec 10.3 rule 3).
    on_hold = fresh(on_hold)
    assert on_hold.sla_paused_at is None
    assert on_hold.paused_seconds == 2 * HOUR
    assert on_hold.resolution_due == due_before + dt.timedelta(hours=2)

    # Not open, or of someone else: untouched.
    assert (fresh(resolved).status, fresh(resolved).assignee) == (S.RESOLVED, desk.agent)
    assert fresh(others).assignee == desk.peer
    assert AuditEvent.objects.filter(action=AuditAction.TICKET_RELEASED).count() == 3


def test_usr03_release_without_tickets_changes_nothing(desk: Desk) -> None:
    with time_machine.travel(NOW, tick=False):
        assert release_user_tickets(desk.expert) == 0
    assert not TicketAssignment.objects.exists()


def test_usr03_release_returns_count_and_system_actor(desk: Desk) -> None:
    with time_machine.travel(NOW, tick=False):
        desk.ticket_in(S.ASSIGNED)
        desk.ticket_in(S.IN_PROGRESS)
        assert release_user_tickets(desk.agent) == 2
    assert set(TicketAssignment.objects.values_list("by", flat=True)) == {None}


def test_usr03_failed_release_rolls_back_deactivation(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Subscribers run inside the deactivation's transaction."""

    def boom(*args: object, **kwargs: object) -> int:
        raise RuntimeError("release failed")

    monkeypatch.setattr("apps.tickets.services.release_user_tickets", boom)
    with time_machine.travel(NOW, tick=False):
        ticket = desk.ticket_in(S.ASSIGNED)
        with pytest.raises(RuntimeError):
            deactivate_user(desk.agent, by=desk.admin)
    desk.agent.refresh_from_db()
    assert desk.agent.is_active
    assert fresh(ticket).assignee == desk.agent


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_usr03_accounts_never_imports_tickets() -> None:
    """Spec 7.3 rule 4: accounts is to the left of tickets. Its tests are excluded: they
    may build tickets as fixtures."""
    accounts = Path(settings.BASE_DIR) / "apps" / "accounts"
    offenders = {
        str(path.relative_to(accounts))
        for path in accounts.rglob("*.py")
        if "tests" not in path.parts
        and any(
            name == "apps.tickets" or name.startswith("apps.tickets.")
            for name in _imported_modules(path)
        )
    }
    assert offenders == set()
