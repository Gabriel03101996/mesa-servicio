"""TKT-11: optimistic locking of every write action of the record. Whoever saves over an old
version gets what changed since then (TicketEvent, state and new messages, from the
history) and keeps what they wrote in the form, ready to retry on the current version."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.test import Client

from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import Priority
from apps.tickets.models import Ticket, TicketMessage, TicketStatus
from apps.tickets.services import add_internal_note, change_status, update_ticket
from apps.tickets.tests.conftest import Thread
from apps.tickets.tests.test_edit_view import form_data

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
RETRY = "Reintentar con la versión actual"


def bogota(hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2027, 3, 3, hour, minute, tzinfo=BOGOTA)


@pytest.fixture
def clock(sla_thread: Thread) -> Iterator[Any]:
    """A fixed clock after ``sla_thread`` (created 2027-03-03 09:00)."""
    with time_machine.travel(bogota(10), tick=False) as traveller:
        yield traveller


def url(ticket: Ticket, action: str = "") -> str:
    return f"/tickets/{ticket.number}/{action}"


def conflict_panel(page: str) -> str:
    match = re.search(r"<section[^>]*data-conflict.*?</section>", page, re.S)
    assert match is not None, "no conflict panel"
    return match.group(0)


def other_person_renames(thread: Thread, clock: Any) -> int:
    """The coordinator saves a new subject; returns the version the agent had seen."""
    seen = thread.ticket.version
    clock.move_to(bogota(10, 5))
    update_ticket(thread.ticket, {"subject": "Asunto de Carla"}, thread.desk.coordinator, seen)
    clock.move_to(bogota(10, 10))
    return seen


def test_tkt11_edit_conflict_lists_changes_and_keeps_text(
    sla_thread: Thread, clock: Any, client: Client
) -> None:
    ticket = sla_thread.ticket
    login_verified(client, sla_thread.desk.agent)
    typed = form_data(ticket, description="Texto que escribió Ana")
    seen = other_person_renames(sla_thread, clock)

    response = client.post(url(ticket, "editar/"), typed | {"version": seen}, follow=True)
    page = response.content.decode()
    panel = conflict_panel(page)
    assert "Otra persona modificó este ticket" in panel
    assert "Asunto: No carga el módulo de nómina → <strong>Asunto de Carla</strong>" in panel
    form = re.search(r'<form[^>]*data-form="edit".*?</form>', page, re.S)
    assert form is not None
    # What Ana wrote is kept; what she did not touch shows Carla's value (no silent undo).
    assert "Texto que escribió Ana" in form.group(0)
    assert 'value="Asunto de Carla"' in form.group(0)
    ticket.refresh_from_db()
    assert f'name="version" value="{ticket.version}"' in form.group(0)
    assert RETRY in form.group(0)
    assert ticket.description != "Texto que escribió Ana"


def test_tkt11_retry_on_current_version_succeeds(
    sla_thread: Thread, clock: Any, client: Client
) -> None:
    ticket = sla_thread.ticket
    login_verified(client, sla_thread.desk.agent)
    typed = form_data(ticket, description="Texto que escribió Ana")
    seen = other_person_renames(sla_thread, clock)
    client.post(url(ticket, "editar/"), typed | {"version": seen})

    ticket.refresh_from_db()
    retry = form_data(ticket, description="Texto que escribió Ana")
    response = client.post(url(ticket, "editar/"), retry, follow=True)
    page = response.content.decode()
    assert "Datos del ticket guardados" in page and "data-conflict" not in page
    ticket.refresh_from_db()
    assert (ticket.subject, ticket.description) == ("Asunto de Carla", "Texto que escribió Ana")


def _action(thread: Thread, name: str) -> tuple[str, dict[str, Any], str]:
    """``(path, data, text the form must keep)`` of one write action of the record."""
    desk = thread.desk
    if name == "reply":
        return "mensajes/", {"kind": "public", "body": "Respuesta de Ana"}, "Respuesta de Ana"
    if name == "note":
        return "mensajes/", {"kind": "internal", "body": "Nota de Ana"}, "Nota de Ana"
    if name == "status":
        data = {"to_status": S.ON_HOLD, "reason": "Espera pedida por Ana"}
        return "estado/", data, "Espera pedida por Ana"
    if name == "assign":
        assign: dict[str, Any] = {"group": desk.n2.pk, "user": ""}
        return "asignar/", assign, f'value="{desk.n2.pk}" selected'
    if name == "escalate":
        escalate: dict[str, Any] = {
            "to_group": desk.n2.pk,
            "user": "",
            "reason": "Lo revisa aplicaciones",
        }
        return "escalar/", escalate, "Lo revisa aplicaciones"
    data = {"priority": Priority.P1, "justification": "Afecta a toda la entidad"}
    return "prioridad/", data, "Afecta a toda la entidad"


@pytest.mark.parametrize(
    ("name", "who"),
    [
        ("reply", "agent"),
        ("note", "agent"),
        ("status", "agent"),
        ("assign", "admin"),
        ("escalate", "agent"),
        ("force_priority", "admin"),
    ],
)
def test_tkt11_every_write_action_keeps_draft_on_conflict(
    sla_thread: Thread,
    clock: Any,
    client: Client,
    mocked_reply_email: MagicMock,
    name: str,
    who: str,
) -> None:
    ticket = sla_thread.ticket
    login_verified(client, getattr(sla_thread.desk, who))
    path, data, kept = _action(sla_thread, name)
    seen = other_person_renames(sla_thread, clock)
    before = Ticket.objects.get(pk=ticket.pk)

    response = client.post(url(ticket, path), data | {"version": seen}, follow=True)
    page = response.content.decode()
    assert "Asunto de Carla" in conflict_panel(page)
    assert kept in page
    assert RETRY in page
    after = Ticket.objects.get(pk=ticket.pk)
    assert (after.version, after.status, after.group_id, after.priority) == (
        before.version,
        before.status,
        before.group_id,
        before.priority,
    )
    assert not TicketMessage.objects.filter(body__in=["Respuesta de Ana", "Nota de Ana"]).exists()


def test_tkt11_conflict_lists_new_messages(
    sla_thread: Thread, clock: Any, client: Client, mocked_reply_email: MagicMock
) -> None:
    ticket = sla_thread.ticket
    login_verified(client, sla_thread.desk.agent)
    seen = ticket.version
    clock.move_to(bogota(10, 5))
    add_internal_note(ticket, sla_thread.desk.peer, "Revisé el servidor de nómina")
    clock.move_to(bogota(10, 10))
    data = {"kind": "internal", "body": "Mi nota", "version": seen}
    page = client.post(url(ticket, "mensajes/"), data, follow=True).content.decode()
    panel = conflict_panel(page)
    assert "Nueva nota interna" in panel and "Revisé el servidor de nómina" in panel
    assert "Pedro Par" in panel


def test_tkt11_requester_conflict_hides_internal_changes(
    sla_thread: Thread, clock: Any, client: Client, mocked_reply_email: MagicMock
) -> None:
    ticket = sla_thread.ticket
    login_verified(client, sla_thread.owner)
    seen = ticket.version
    clock.move_to(bogota(10, 5))
    ticket = update_ticket(
        ticket, {"subject": "Asunto interno"}, sla_thread.desk.coordinator, ticket.version
    )
    ticket = add_internal_note(ticket, sla_thread.desk.agent, "Nota secreta").ticket
    change_status(ticket, S.ON_HOLD, sla_thread.desk.agent, reason="Esperando al solicitante")
    clock.move_to(bogota(10, 10))

    data = {"kind": "public", "body": "Mi respuesta", "version": seen}
    page = client.post(url(ticket, "mensajes/"), data, follow=True).content.decode()
    panel = conflict_panel(page)
    assert "Estado: En progreso → <strong>En espera</strong>" in panel
    assert "Nota secreta" not in page
    assert "Asunto:" not in panel and "Grupo:" not in panel
    assert "Mi respuesta" in page
