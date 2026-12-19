"""NOT-01: each ticket event reaches who it must and never its author (spec 10.4)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
import time_machine

from apps.accounts.models import User
from apps.accounts.services import get_or_create_own_contact
from apps.catalog.models import Impact, Priority, Urgency
from apps.core.models import Notification, NotificationEvent
from apps.core.permissions import Role
from apps.staff.tests.factories import AbsenceFactory
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.services import (
    add_public_reply,
    assign_ticket,
    change_status,
    escalate_ticket,
    force_priority,
    take_ticket,
    update_classification,
)
from apps.tickets.tests.conftest import Thread
from apps.tickets.tests.factories import Desk, user_with_role

BOGOTA = ZoneInfo("America/Bogota")
NOW = dt.datetime(2026, 12, 16, 10, 0, tzinfo=BOGOTA)  # a Wednesday
E = NotificationEvent
S = TicketStatus


def received(event: str) -> set[int]:
    return set(Notification.objects.filter(event=event).values_list("recipient_id", flat=True))


def ids(*users: User) -> set[int]:
    return {user.pk for user in users}


# --- Assignment (TKT-03) -----------------------------------------------------------------------


def test_not01_assigning_an_agent_tells_them_and_not_the_coordinator(desk: Desk) -> None:
    ticket = desk.new_ticket()
    with time_machine.travel(NOW, tick=False):
        assign_ticket(ticket, desk.n1, desk.peer, by=desk.coordinator)
        notification = Notification.objects.get(event=E.TICKET_ASSIGNED)
        assert notification.created_at == NOW
    assert notification.recipient == desk.peer
    assert notification.url == f"/tickets/{ticket.number}/"
    assert ticket.number in notification.title
    assert not Notification.objects.filter(recipient=desk.coordinator).exists()


def test_not01_taking_a_ticket_notifies_nobody(desk: Desk) -> None:
    take_ticket(desk.new_ticket(), desk.agent)
    assert not Notification.objects.exists()


def test_not01_assigning_to_a_group_without_agent_tells_its_available_members(
    desk: Desk,
) -> None:
    ticket = take_ticket(desk.new_ticket(), desk.agent)
    assign_ticket(ticket, desk.n2, by=desk.coordinator)
    assert received(E.TICKET_GROUP_ASSIGNED) == ids(desk.expert, desk.outsider)
    assert not received(E.TICKET_ASSIGNED)


def test_not01_escalation_without_agent_tells_available_members_not_the_absent_nor_author(
    desk: Desk,
) -> None:
    ticket = take_ticket(desk.new_ticket(), desk.agent)
    with time_machine.travel(NOW, tick=False):
        AbsenceFactory.create(staff_member=desk.outsider.staff_member)
        escalate_ticket(ticket, desk.n2, "Requiere revisar la base de datos", by=desk.agent)
    assert received(E.TICKET_ESCALATED) == ids(desk.expert)


def test_not01_escalation_to_an_agent_tells_only_that_agent(desk: Desk) -> None:
    ticket = take_ticket(desk.new_ticket(), desk.agent)
    escalate_ticket(ticket, desk.n2, "Error de la aplicación", desk.expert, by=desk.agent)
    assert received(E.TICKET_ESCALATED) == ids(desk.expert)


# --- Requester reply (TKT-04) ------------------------------------------------------------------


def test_not01_requester_reply_tells_the_assigned_agent(thread: Thread) -> None:
    add_public_reply(thread.ticket, thread.owner, "Sigue fallando")
    notification = Notification.objects.get(event=E.TICKET_REQUESTER_REPLY)
    assert notification.recipient == thread.desk.agent
    assert "Sofía Solicitante" in notification.title
    assert not Notification.objects.filter(recipient=thread.owner).exists()


def test_not01_requester_reply_without_agent_tells_the_group(desk: Desk) -> None:
    owner = user_with_role(Role.SOLICITANTE, full_name="Sofía Solicitante")
    ticket = desk.new_ticket(requester=get_or_create_own_contact(owner))
    add_public_reply(ticket, owner, "¿Hay novedades?")
    assert received(E.TICKET_REQUESTER_REPLY) == ids(desk.agent, desk.peer)


def test_not01_staff_public_reply_notifies_nobody(thread: Thread) -> None:
    add_public_reply(thread.ticket, thread.desk.agent, "Ya lo estamos revisando")
    assert not Notification.objects.exists()


def test_not01_inactive_agent_receives_nothing(thread: Thread) -> None:
    User.objects.filter(pk=thread.desk.agent.pk).update(is_active=False)
    ticket = Ticket.objects.get(pk=thread.ticket.pk)
    add_public_reply(ticket, thread.owner, "Sigue fallando")
    assert not Notification.objects.exists()


# --- Resolved (TKT-06) -------------------------------------------------------------------------


def test_not01_resolved_tells_the_requester_only_in_the_bell(
    thread: Thread,
    mocked_reply_email: MagicMock,
    mocked_notification_email: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    world = thread.desk.world
    with django_capture_on_commit_callbacks(execute=True):
        change_status(
            thread.ticket,
            S.RESOLVED,
            thread.desk.agent,
            category=world.category,
            closure_code=world.resolve_code,
            resolution_note="Se reinició el servicio.",
        )
    notification = Notification.objects.get(event=E.TICKET_RESOLVED)
    assert notification.recipient == thread.owner
    assert "grupo" not in notification.context  # no internal data for the requester
    # T46: the solution note is the only email; the notice does not send a second one.
    mocked_reply_email.delay.assert_called_once()
    mocked_notification_email.delay.assert_not_called()
    assert Notification.objects.count() == 1


def test_not01_resolved_without_requester_account_notifies_nobody(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    world = desk.world
    change_status(
        ticket,
        S.RESOLVED,
        desk.agent,
        category=world.category,
        closure_code=world.resolve_code,
        resolution_note="Listo.",
    )
    assert not Notification.objects.exists()


# --- Priority (TKT-02) and P1 (spec 10.4) ----------------------------------------------------


def test_not01_forced_priority_tells_the_agent(thread: Thread) -> None:
    force_priority(thread.ticket, Priority.P2, "Afecta a varias áreas", thread.desk.coordinator)
    assert received(E.TICKET_PRIORITY_FORCED) == ids(thread.desk.agent)
    assert not received(E.TICKET_P1)


def test_not01_forced_p1_tells_the_group_and_the_agent_once(
    thread: Thread, mocked_notification_email: MagicMock
) -> None:
    desk = thread.desk
    force_priority(thread.ticket, Priority.P1, "Servicio caído", desk.coordinator)
    assert received(E.TICKET_PRIORITY_FORCED) == ids(desk.agent)
    assert received(E.TICKET_P1) == ids(desk.n1.coordinator, desk.peer)
    assert not Notification.objects.filter(recipient=desk.coordinator).exists()


def test_not01_ticket_created_as_p1_tells_coordinator_and_group(desk: Desk) -> None:
    ticket = desk.new_ticket(impact=Impact.HIGH, urgency=Urgency.HIGH)
    assert ticket.priority == Priority.P1
    assert received(E.TICKET_P1) == ids(desk.n1.coordinator, desk.agent, desk.peer)
    assert not Notification.objects.filter(recipient=desk.world.agent).exists()  # the author


def test_not01_ticket_created_as_p1_by_a_group_member_skips_them(desk: Desk) -> None:
    desk.world.agent = desk.agent
    desk.new_ticket(impact=Impact.HIGH, urgency=Urgency.HIGH)
    assert received(E.TICKET_P1) == ids(desk.n1.coordinator, desk.peer)


def test_not01_p1_without_group_tells_every_active_coordinator(desk: Desk) -> None:
    ticket = desk.world.new_ticket(impact=Impact.HIGH, urgency=Urgency.HIGH)
    assert ticket.group is None
    coordinators = set(
        User.objects.filter(role=Role.COORDINADOR, is_active=True).values_list("pk", flat=True)
    )
    assert desk.coordinator.pk in coordinators
    assert received(E.TICKET_P1) == coordinators


def test_not01_ticket_not_p1_at_creation_notifies_nobody(desk: Desk) -> None:
    desk.new_ticket(impact=Impact.LOW, urgency=Urgency.MEDIUM)
    assert not Notification.objects.exists()


def test_not01_classification_that_becomes_p1_tells_the_group(desk: Desk) -> None:
    ticket = desk.new_ticket(impact=Impact.LOW, urgency=Urgency.MEDIUM)
    updated = update_classification(ticket, Impact.HIGH, Urgency.HIGH, desk.coordinator)
    assert updated.priority == Priority.P1
    assert received(E.TICKET_P1) == ids(desk.n1.coordinator, desk.agent, desk.peer)

    # Still P1 after another change: no second notice.
    Notification.objects.all().delete()
    update_classification(updated, Impact.HIGH, Urgency.MEDIUM, desk.coordinator)
    assert not received(E.TICKET_P1)


def test_not01_email_disabled_keeps_only_the_bell(
    desk: Desk,
    mocked_notification_email: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    User.objects.filter(pk=desk.peer.pk).update(email_notifications=False)
    ticket = desk.new_ticket()
    with django_capture_on_commit_callbacks(execute=True):
        ticket = assign_ticket(
            ticket, desk.n1, User.objects.get(pk=desk.peer.pk), by=desk.coordinator
        )
    notification = Notification.objects.get(recipient=desk.peer)
    assert notification.event == E.TICKET_ASSIGNED
    mocked_notification_email.delay.assert_not_called()

    with django_capture_on_commit_callbacks(execute=True):
        assign_ticket(ticket, desk.n1, desk.agent, by=desk.coordinator)
    emailed = Notification.objects.get(recipient=desk.agent)
    mocked_notification_email.delay.assert_called_once_with(emailed.pk)


@pytest.mark.parametrize("by_role", [Role.COORDINADOR, Role.ADMINISTRADOR])
def test_not01_author_is_never_notified_even_as_group_coordinator(desk: Desk, by_role: str) -> None:
    """The coordinator of N1 forces P1 on a ticket of N1: the rest are told, not them."""
    ticket = desk.ticket_in(S.IN_PROGRESS)
    coordinator = desk.n1.coordinator
    User.objects.filter(pk=coordinator.pk).update(role=by_role)
    coordinator.refresh_from_db()
    force_priority(ticket, Priority.P1, "Caída general", coordinator)
    assert received(E.TICKET_P1) == ids(desk.peer)
    assert not Notification.objects.filter(recipient=coordinator).exists()
