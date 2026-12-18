"""TKT-04: the timeline joins messages, field events, state changes and assignments; the
Solicitante and Consulta never get internal notes nor internal events (in the query)."""

from __future__ import annotations

from unittest.mock import MagicMock

import time_machine
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog.models import Impact, Urgency
from apps.tickets.models import TicketStatus
from apps.tickets.selectors import ticket_timeline
from apps.tickets.services import add_internal_note, add_public_reply, update_classification
from apps.tickets.tests.conftest import Thread

S = TicketStatus


def _fill(thread: Thread) -> None:
    ticket = thread.ticket
    with time_machine.travel(ticket.updated_at, tick=False) as clock:
        clock.shift(60)
        add_internal_note(ticket, thread.desk.agent, "NOTA SECRETA")
        ticket.refresh_from_db()
        clock.shift(60)
        add_public_reply(ticket, thread.desk.agent, "Respuesta visible")
        ticket.refresh_from_db()
        clock.shift(60)
        update_classification(ticket, Impact.HIGH, Urgency.HIGH, thread.desk.agent)


def test_tkt04_staff_timeline_has_everything_in_order(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    _fill(thread)
    items = ticket_timeline(thread.desk.agent, thread.ticket)
    kinds = [item.kind for item in items]
    assert kinds.count("message") == 2
    assert kinds.count("assignment") == 1
    assert kinds.count("status") == 3  # creation, Asignado, En progreso
    assert {item.obj.field for item in items if item.kind == "event"} == {  # type: ignore[attr-defined]
        "impact",
        "urgency",
        "priority",
    }
    assert [item.at for item in items] == sorted(item.at for item in items)
    priority = next(i for i in items if i.kind == "event" and i.obj.field == "priority")  # type: ignore[attr-defined]
    assert (priority.old_label, priority.new_label) == ("P4 Baja", "P1 Crítica")


def test_tkt04_requester_and_consulta_never_get_internal_notes(
    thread: Thread, mocked_reply_email: MagicMock
) -> None:
    _fill(thread)
    for user in (thread.owner, thread.consulta):
        with CaptureQueriesContext(connection) as queries:
            items = ticket_timeline(user, thread.ticket)
        assert {item.kind for item in items} == {"message", "status"}
        bodies = [item.obj.body for item in items if item.kind == "message"]  # type: ignore[attr-defined]
        assert bodies == ["Respuesta visible"]
        assert not any(item.is_internal for item in items)
        # Filtered in the database: the internal note never leaves it.
        sql = " ".join(q["sql"] for q in queries.captured_queries)
        assert "is_internal" in sql
        assert "'public'" in sql or '"kind" = ' in sql


def test_tkt04_requester_and_consulta_html_has_no_internal_note(
    thread: Thread, mocked_reply_email: MagicMock, client: object
) -> None:
    from django.test import Client

    from apps.accounts.tests.mfa import login_verified

    _fill(thread)
    for user in (thread.owner, thread.consulta, thread.desk.agent):
        browser = Client()
        login_verified(browser, user)
        page = browser.get(f"/tickets/{thread.ticket.number}/").content.decode()
        assert "Respuesta visible" in page
        if user is thread.desk.agent:
            assert "NOTA SECRETA" in page
            assert "data-internal-label" in page
        else:
            assert "NOTA SECRETA" not in page
            assert "data-internal-label" not in page
            assert "data-assignment" not in page
            assert 'data-event="' not in page
