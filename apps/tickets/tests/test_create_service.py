"""TKT-01, TKT-02, TKT-07: services.create_ticket (priority, group, entity, deadlines, audit)."""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.exceptions import PermissionDenied

from apps.catalog.models import Impact, Priority, SLAPolicy, TicketType, Urgency
from apps.catalog.services import load_colombian_holidays
from apps.catalog.tests.factories import CategoryFactory
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role
from apps.staff.tests.factories import CategoryRoutingFactory, SupportGroupFactory
from apps.tickets.models import Channel, TicketStatus
from apps.tickets.services import create_ticket
from apps.tickets.tests.factories import TicketWorld, user_with_role

BOGOTA = ZoneInfo("America/Bogota")
H, M, L = "high", "medium", "low"

# Spec 2.3: impact x urgency.
MATRIX = [
    (H, H, Priority.P1),
    (H, M, Priority.P2),
    (H, L, Priority.P3),
    (M, H, Priority.P2),
    (M, M, Priority.P3),
    (M, L, Priority.P4),
    (L, H, Priority.P3),
    (L, M, Priority.P4),
    (L, L, Priority.P4),
]


@pytest.mark.parametrize(("impact", "urgency", "expected"), MATRIX)
def test_tkt02_incident_priority_follows_the_matrix(
    world: TicketWorld, impact: str, urgency: str, expected: Priority
) -> None:
    ticket = world.new_ticket(prefix="INC", impact=impact, urgency=urgency)
    assert ticket.priority == expected
    assert ticket.priority_overridden is False


def test_tkt02_request_uses_category_default_priority(world: TicketWorld) -> None:
    category = CategoryFactory.create(default_priority=Priority.P1)
    ticket = world.new_ticket(prefix="SS", impact=L, urgency=L, category=category)
    assert ticket.priority == Priority.P1


def test_tkt02_request_subcategory_inherits_parent_default_priority(world: TicketWorld) -> None:
    parent = CategoryFactory.create(default_priority=Priority.P2)
    sub = CategoryFactory.create(service=parent.service, parent=parent)
    ticket = world.new_ticket(prefix="SS", impact=L, urgency=L, category=sub)
    assert ticket.priority == Priority.P2


def test_tkt02_request_subcategory_own_default_wins(world: TicketWorld) -> None:
    parent = CategoryFactory.create(default_priority=Priority.P2)
    sub = CategoryFactory.create(
        service=parent.service, parent=parent, default_priority=Priority.P1
    )
    ticket = world.new_ticket(prefix="SD", impact=L, urgency=L, category=sub)
    assert ticket.priority == Priority.P1


def test_tkt02_request_without_default_priority_uses_matrix(world: TicketWorld) -> None:
    no_default = CategoryFactory.create()
    assert world.new_ticket(prefix="SS", impact=H, urgency=H).priority == Priority.P1
    with_category = world.new_ticket(prefix="SS", impact=H, urgency=H, category=no_default)
    assert with_category.priority == Priority.P1


def test_tkt02_incident_ignores_category_default_priority(world: TicketWorld) -> None:
    category = CategoryFactory.create(default_priority=Priority.P1)
    ticket = world.new_ticket(prefix="INC", impact=L, urgency=L, category=category)
    assert ticket.priority == Priority.P4


def test_tkt01_group_from_category_routing(world: TicketWorld) -> None:
    routing = CategoryRoutingFactory.create()
    ticket = world.new_ticket(category=routing.category)
    assert ticket.group == routing.group
    assert ticket.status == TicketStatus.NEW  # Asignado also needs an agent (spec 2.5)
    assert ticket.assignee is None


def test_tkt01_subcategory_inherits_parent_routing(world: TicketWorld) -> None:
    routing = CategoryRoutingFactory.create()
    sub = CategoryFactory.create(service=routing.category.service, parent=routing.category)
    assert world.new_ticket(category=sub).group == routing.group


def test_tkt01_subcategory_own_routing_wins(world: TicketWorld) -> None:
    parent_routing = CategoryRoutingFactory.create()
    sub = CategoryFactory.create(
        service=parent_routing.category.service, parent=parent_routing.category
    )
    own = CategoryRoutingFactory.create(category=sub, group=SupportGroupFactory.create())
    assert world.new_ticket(category=sub).group == own.group


def test_tkt01_without_routing_or_category_there_is_no_group(world: TicketWorld) -> None:
    assert world.new_ticket(category=CategoryFactory.create()).group is None
    assert world.new_ticket().group is None


def test_tkt01_entity_derives_from_requester(world: TicketWorld) -> None:
    ticket = world.new_ticket()
    assert ticket.entity_id == world.requester.entity_id


def test_tkt01_creation_is_audited_and_starts_history(world: TicketWorld) -> None:
    ticket = world.new_ticket()
    event = AuditEvent.objects.get(action=AuditAction.TICKET_CREATED)
    assert event.actor == world.agent
    assert event.object_type == "tickets.ticket"
    assert event.object_id == str(ticket.pk)
    assert event.detail == {"number": ticket.number, "priority": "P4", "channel": "web"}
    change = ticket.status_changes.get()
    assert (change.from_status, change.to_status) == ("", TicketStatus.NEW)


def test_tkt01_phone_channel_is_accepted(world: TicketWorld) -> None:
    assert world.new_ticket(channel=Channel.PHONE).channel == Channel.PHONE


def test_tkt01_email_channel_is_rejected(world: TicketWorld) -> None:
    with pytest.raises(BusinessRuleViolation):
        world.new_ticket(channel=Channel.EMAIL)


def test_mail02_only_the_system_uses_the_email_channel(world: TicketWorld) -> None:
    data: dict[str, Any] = {
        "ticket_type": TicketType.objects.get(prefix="INC"),
        "subject": "Correo",
        "description": "Texto",
        "requester": world.requester,
        "impact": Impact.MEDIUM,
        "urgency": Urgency.MEDIUM,
        "channel": Channel.EMAIL,
    }
    ticket = create_ticket(**data, by=None)
    assert ticket.channel == Channel.EMAIL and ticket.created_by is None
    with pytest.raises(BusinessRuleViolation) as error:
        create_ticket(**data, by=world.agent)
    assert error.value.code == "channel_not_manual"


def test_tkt01_inactive_type_or_category_is_rejected(world: TicketWorld) -> None:
    TicketType.objects.filter(prefix="SD").update(is_active=False)
    with pytest.raises(BusinessRuleViolation):
        world.new_ticket(prefix="SD")
    with pytest.raises(BusinessRuleViolation):
        world.new_ticket(category=CategoryFactory.create(is_active=False))


def test_tkt01_consulta_cannot_create(world: TicketWorld) -> None:
    world.agent = user_with_role(Role.CONSULTA)
    with pytest.raises(PermissionDenied):
        world.new_ticket()


def test_tkt07_p3_deadlines_friday_afternoon(world: TicketWorld) -> None:
    """P3 created Friday 2026-11-20 16:30 Bogotá: 4 h and 24 business hours (spec 2.4).

    Response: 30 min on Friday + 3 h 30 Monday -> Monday 2026-11-23 10:30.
    Resolution: 30 min Friday + 10 h Monday + 10 h Tuesday + 3 h 30 Wednesday
    -> Wednesday 2026-11-25 10:30.
    """
    calendar = SLAPolicy.objects.get(is_default=True).targets.get(priority="P3").calendar
    load_colombian_holidays(calendar, 2026)  # 2026-11-16 is a holiday; the 23rd-25th are not
    created = dt.datetime(2026, 11, 20, 16, 30, tzinfo=BOGOTA)
    with time_machine.travel(created, tick=False):
        ticket = world.new_ticket(impact=Impact.MEDIUM, urgency=Urgency.MEDIUM)
    assert ticket.priority == Priority.P3
    assert ticket.response_due == dt.datetime(2026, 11, 23, 10, 30, tzinfo=BOGOTA)
    assert ticket.resolution_due == dt.datetime(2026, 11, 25, 10, 30, tzinfo=BOGOTA)
