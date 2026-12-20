"""TKT-12: edition of the ticket's data (``services.update_ticket``), with TKT-11.

Calendar "Horario hábil": Monday to Friday 07:00-17:00, no holidays loaded. Tickets are
created Wednesday 2027-03-03 09:00 with impact Bajo and urgency Media (P4: 8 h / 40 h).
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.exceptions import PermissionDenied

from apps.accounts.services import get_or_create_own_contact
from apps.accounts.tests.factories import ContactFactory
from apps.catalog.models import Category, Impact, Priority, TicketType, Urgency
from apps.catalog.tests.factories import CategoryFactory, ServiceFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role, can
from apps.staff.tests.factories import CategoryRoutingFactory
from apps.tickets.models import Channel, EventField, EventKind, Ticket, TicketEvent, TicketStatus
from apps.tickets.rules import EDIT_TICKET
from apps.tickets.selectors import TicketFilters, TicketView, list_tickets
from apps.tickets.services import force_priority, update_ticket
from apps.tickets.tests.factories import Desk, user_with_role

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")


def bogota(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2027, 3, day, hour, minute, tzinfo=BOGOTA)


def edit(ticket: Ticket, by: Any, **changes: Any) -> Ticket:
    return update_ticket(ticket, changes, by, ticket.version)


def fresh(ticket: Ticket) -> Ticket:
    return Ticket.objects.get(pk=ticket.pk)


def events(ticket: Ticket, field: str) -> list[tuple[str, str]]:
    found = TicketEvent.objects.filter(ticket=ticket, field=field, kind=EventKind.FIELD_CHANGED)
    return [(event.old_value, event.new_value) for event in found]


# --- Permissions by role (TKT-12, spec 3) -----------------------------------------------------


@pytest.mark.parametrize(
    ("who", "allowed"),
    [
        ("admin", True),
        ("coordinator", True),
        ("peer", True),  # Agente of the ticket's group
        ("assigned_elsewhere", True),  # Agente assigned, no longer in the group
        ("outsider", False),  # Agente of another group
        ("requester", False),
        ("consulta", False),
    ],
)
def test_tkt12_roles_that_edit(desk: Desk, who: str, allowed: bool) -> None:
    owner = user_with_role(Role.SOLICITANTE)
    ticket = desk.world.ticket_in(S.NEW, requester=get_or_create_own_contact(owner))
    ticket = desk.world.move(
        desk.world.move(ticket, S.ASSIGNED, group=desk.n1, assignee=desk.agent), S.IN_PROGRESS
    )
    users: dict[str, Any] = {
        "admin": desk.admin,
        "coordinator": desk.coordinator,
        "peer": desk.peer,
        "outsider": desk.outsider,
        "assigned_elsewhere": desk.agent,
        "requester": owner,
        "consulta": user_with_role(Role.CONSULTA, consult=(ticket.entity,)),
    }
    if who == "assigned_elsewhere":
        desk.agent.staff_member.groups.clear()
    user = users[who]
    assert can(user, EDIT_TICKET, ticket) is allowed
    if allowed:
        assert edit(ticket, user, subject="Asunto corregido").subject == "Asunto corregido"
    else:
        with pytest.raises(PermissionDenied):
            edit(ticket, user, subject="Asunto corregido")
        assert fresh(ticket).subject == ticket.subject


# --- Permissions by field ---------------------------------------------------------------------


def _changes_for(desk: Desk, ticket: Ticket, field: str) -> tuple[dict[str, Any], str, str]:
    """``(changes, old value, new value)`` that edit ``field`` of ``ticket``."""
    if field == "subject":
        return {"subject": "Otro asunto"}, ticket.subject, "Otro asunto"
    if field == "description":
        return {"description": "Otra descripción"}, ticket.description, "Otra descripción"
    if field == "ticket_type":
        service_request = TicketType.objects.get(prefix="SS")
        return {"ticket_type": service_request}, str(ticket.ticket_type_id), str(service_request.pk)
    if field == "category":
        service = desk.routed.service
        other = CategoryFactory.create(service=service, name="Firma digital")
        changes = {"service": service, "category": other}
        return changes, str(ticket.category_id), str(other.pk)
    if field == "impact":
        return {"impact": Impact.MEDIUM}, Impact.LOW, Impact.MEDIUM
    if field == "urgency":
        return {"urgency": Urgency.LOW}, Urgency.MEDIUM, Urgency.LOW
    if field == "channel":
        return {"channel": Channel.EMAIL}, Channel.WEB, Channel.EMAIL
    other_contact = ContactFactory.create(entity=ticket.entity)
    return {"requester": other_contact}, str(ticket.requester_id), str(other_contact.pk)


@pytest.mark.parametrize(
    "field",
    [
        "subject",
        "description",
        "ticket_type",
        "category",
        "impact",
        "urgency",
        "channel",
        "requester",
    ],
)
@pytest.mark.parametrize("who", ["admin", "coordinator", "agent"])
def test_tkt12_each_editable_field_records_event(desk: Desk, field: str, who: str) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    changes, old, new = _changes_for(desk, ticket, field)
    by = getattr(desk, who)
    updated = edit(ticket, by, **changes)
    assert events(updated, field) == [(old, new)]
    event = TicketEvent.objects.get(ticket=ticket, field=field)
    assert event.by == by and event.is_internal
    assert updated.version == ticket.version + 1
    assert fresh(ticket).number == ticket.number


@pytest.mark.parametrize("field", ["number", "entity", "priority", "status", "group", "assignee"])
def test_tkt12_non_editable_fields_rejected(desk: Desk, field: str) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.admin, **{field: "x"})
    assert error.value.code == "field_not_editable"
    assert fresh(ticket).version == ticket.version


def test_tkt12_unchanged_rejected(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.agent, subject=ticket.subject, impact=ticket.impact)
    assert error.value.code == "ticket_unchanged"


def test_tkt12_type_change_keeps_number(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    assert ticket.number.startswith("INC-")
    updated = edit(ticket, desk.agent, ticket_type=TicketType.objects.get(prefix="SS"))
    stored = fresh(updated)
    assert stored.ticket_type.prefix == "SS"
    assert stored.number == ticket.number


# --- Priority and SLA (spec 2.3, 2.4, 10.3 rule 4) ---------------------------------------------


def test_tkt12_impact_change_recalculates_priority_and_deadlines(desk: Desk) -> None:
    with time_machine.travel(bogota(3, 9), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        assert ticket.priority == Priority.P4
        clock.move_to(bogota(3, 9, 30))
        updated = edit(ticket, desk.agent, impact=Impact.HIGH)  # Alto x Media -> P2

    stored = fresh(updated)
    assert stored.priority == Priority.P2
    # P2: 1 h to respond and 8 business hours to resolve, from the creation.
    assert stored.response_due == bogota(3, 10)
    assert stored.resolution_due == bogota(3, 17)
    assert stored.response_warn_at == bogota(3, 9, 45)
    assert stored.resolution_warn_at == bogota(3, 15)
    assert (stored.response_breached, stored.resolution_breached) == (False, False)
    assert events(stored, EventField.PRIORITY) == [(Priority.P4, Priority.P2)]


def test_tkt12_new_deadline_already_past_is_breached(desk: Desk) -> None:
    with time_machine.travel(bogota(3, 9), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(bogota(3, 14))
        updated = edit(ticket, desk.agent, impact=Impact.HIGH, urgency=Urgency.HIGH)

    stored = fresh(updated)
    assert stored.priority == Priority.P1  # 24x7: 30 min / 4 h -> 09:30 / 13:00
    assert (stored.response_breached, stored.resolution_breached) == (True, True)
    assert stored.response_breached_at == bogota(3, 9, 30)
    assert stored.resolution_breached_at == bogota(3, 13)


def test_tkt12_forced_priority_not_recalculated(desk: Desk) -> None:
    with time_machine.travel(bogota(3, 9), tick=False) as clock:
        ticket = desk.ticket_in(S.IN_PROGRESS)
        clock.move_to(bogota(3, 9, 10))
        ticket = force_priority(ticket, Priority.P3, "Acordado con la entidad", desk.coordinator)
        due = ticket.resolution_due
        clock.move_to(bogota(3, 9, 20))
        updated = edit(ticket, desk.agent, impact=Impact.HIGH, urgency=Urgency.HIGH)

    stored = fresh(updated)
    assert (stored.priority, stored.priority_overridden) == (Priority.P3, True)
    assert stored.resolution_due == due
    assert events(stored, EventField.PRIORITY) == []


def test_tkt12_service_request_category_change_reprioritizes(desk: Desk) -> None:
    """Spec 2.1: a service request takes the default priority of its category."""
    service = desk.routed.service
    urgent = CategoryFactory.create(service=service, default_priority=Priority.P2)
    with time_machine.travel(bogota(3, 9), tick=False):
        ticket = desk.world.new_ticket(prefix="SS", category=desk.routed)
        assert ticket.priority == Priority.P4
        updated = edit(ticket, desk.coordinator, service=service, category=urgent)
    stored = fresh(updated)
    assert stored.priority == Priority.P2
    assert stored.resolution_due == bogota(3, 17)


# --- Catalog and requester checks --------------------------------------------------------------


def test_tkt12_category_of_other_service_fails(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    elsewhere = CategoryFactory.create()  # another service
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.agent, service=desk.routed.service, category=elsewhere)
    assert error.value.code == "category_other_service"
    assert fresh(ticket).category_id == desk.routed.pk


def _inactive(desk: Desk, what: str) -> dict[str, Any]:
    if what == "ticket_type":
        other = TicketType.objects.get(prefix="SD")
        other.is_active = False
        other.save()
        return {"ticket_type": other}
    if what == "category":
        category = CategoryFactory.create(service=desk.routed.service, is_active=False)
        return {"service": desk.routed.service, "category": category}
    if what == "service":
        service = ServiceFactory.create(is_active=False)
        return {"service": service, "category": CategoryFactory.create(service=service)}
    return {"requester": ContactFactory.create(is_active=False)}


@pytest.mark.parametrize(
    ("what", "code"),
    [
        ("ticket_type", "ticket_type_inactive"),
        ("category", "category_inactive"),
        ("service", "service_inactive"),
        ("requester", "requester_inactive"),
    ],
)
def test_tkt12_inactive_type_category_service_or_requester_fail(
    desk: Desk, what: str, code: str
) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.agent, **_inactive(desk, what))
    assert error.value.code == code
    assert fresh(ticket).version == ticket.version


def test_tkt12_unchanged_inactive_category_does_not_block_other_edits(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    Category.objects.filter(pk=desk.routed.pk).update(is_active=False)
    updated = edit(
        ticket,
        desk.agent,
        subject="Asunto corregido",
        service=desk.routed.service,
        category=fresh(ticket).category,
    )
    assert updated.subject == "Asunto corregido"


def test_tkt12_unchanged_inactive_type_does_not_block_a_category_change(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    TicketType.objects.filter(pk=ticket.ticket_type_id).update(is_active=False)
    other = CategoryFactory.create(service=desk.routed.service)
    updated = edit(ticket, desk.agent, service=desk.routed.service, category=other)
    assert updated.category_id == other.pk


def test_tkt12_category_change_keeps_group(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    routed_to_n2 = CategoryRoutingFactory.create(
        group=desk.n2, category=CategoryFactory.create(service=desk.routed.service)
    ).category
    updated = edit(ticket, desk.agent, service=desk.routed.service, category=routed_to_n2)
    stored = fresh(updated)
    assert stored.category_id == routed_to_n2.pk
    assert (stored.group_id, stored.assignee_id) == (desk.n1.pk, desk.agent.pk)


def test_tkt12_requester_change_derives_entity(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    other_entity = EntityFactory.create()
    contact = ContactFactory.create(entity=other_entity)
    updated = edit(ticket, desk.agent, requester=contact)
    stored = fresh(updated)
    assert (stored.requester_id, stored.entity_id) == (contact.pk, other_entity.pk)
    assert events(stored, EventField.REQUESTER) == [(str(ticket.requester_id), str(contact.pk))]
    assert events(stored, EventField.ENTITY) == [(str(ticket.entity_id), str(other_entity.pk))]


# --- States (spec 2.1, 2.5) --------------------------------------------------------------------


@pytest.mark.parametrize("status", [S.CLOSED, S.CANCELLED])
def test_tkt12_closed_and_cancelled_not_editable(
    desk: Desk, mocked_reply_email: MagicMock, status: str
) -> None:
    ticket = desk.ticket_in(status)
    assert can(desk.admin, EDIT_TICKET, ticket) is False
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.admin, subject="Asunto corregido")
    assert error.value.code == "ticket_final_not_editable"
    assert fresh(ticket).subject == ticket.subject


def test_tkt12_resolved_editable_except_type(desk: Desk, mocked_reply_email: MagicMock) -> None:
    ticket = desk.ticket_in(S.RESOLVED)
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.agent, ticket_type=TicketType.objects.get(prefix="SS"))
    assert error.value.code == "resolved_type_locked"
    with pytest.raises(BusinessRuleViolation) as error:
        edit(ticket, desk.agent, category=None)
    assert error.value.code == "category_required"
    updated = edit(ticket, desk.agent, subject="Asunto corregido", impact=Impact.HIGH)
    assert (updated.status, updated.subject) == (S.RESOLVED, "Asunto corregido")


# --- Timeline, audit, search and concurrency ---------------------------------------------------


def test_tkt12_previous_description_kept_whole(desk: Desk) -> None:
    long_text = "Detalle del error en la liquidación. " * 200  # > 5 000 characters
    ticket = desk.world.new_ticket(category=desk.routed, description=long_text)
    assert len(ticket.description) > 5_000
    edit(ticket, desk.coordinator, description="Resumen nuevo")
    event = TicketEvent.objects.get(ticket=ticket, field=EventField.DESCRIPTION)
    assert event.old_value == ticket.description
    assert event.new_value == "Resumen nuevo"


def test_tkt12_audit_event_without_description_text(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    edit(ticket, desk.agent, subject="Asunto nuevo", description="Texto confidencial nuevo")
    audit = AuditEvent.objects.get(action=AuditAction.TICKET_UPDATED)
    assert audit.actor == desk.agent and audit.object_id == str(ticket.pk)
    changes = audit.detail["changes"]
    assert changes["description"] == {"edited": True}
    assert changes["subject"] == {"from": ticket.subject, "to": "Asunto nuevo"}
    serialized = json.dumps(audit.detail)
    assert "confidencial" not in serialized and "Desde esta mañana" not in serialized


def test_tkt12_search_finds_new_subject(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    edit(ticket, desk.agent, subject="Impresora averiada en contabilidad")

    def found(term: str) -> list[Ticket]:
        return list(list_tickets(desk.coordinator, TicketView.ALL, TicketFilters(search=term)))

    assert found("impresora") == [ticket]
    assert found("nómina") == []


def test_tkt11_second_simultaneous_edit_gets_conflict(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    seen = ticket.version
    update_ticket(ticket, {"subject": "Primero"}, desk.agent, seen)
    with pytest.raises(ConcurrencyConflict):
        update_ticket(ticket, {"description": "Segundo"}, desk.peer, seen)
    stored = fresh(ticket)
    assert (stored.subject, stored.description) == ("Primero", ticket.description)
