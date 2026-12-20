"""PER-04 with TKT-03: the open tickets of a person being retired.

Tickets registers its pending-work provider in its AppConfig (``apps.core.pending_work``);
each open ticket links to ``tickets:handover``, which hands it over with the assignment
services of T45: ``assign_ticket`` (kind assign) or ``release_ticket`` (kind release).
Dates: Monday 2027-03-08 in Bogotá, business hours.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.mfa import login_verified
from apps.core import pending_work
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent, Notification, NotificationEvent
from apps.core.pending_work import PendingItem, collect_pending_work
from apps.staff.models import StaffMember, StaffStatus
from apps.staff.selectors import available_members
from apps.staff.services import retire_staff_member
from apps.staff.tests.factories import AbsenceFactory
from apps.tickets.models import AssignmentKind, Ticket, TicketAssignment, TicketStatus
from apps.tickets.selectors import (
    assignable_agents,
    is_assignable,
    pending_tickets_of,
    ticket_timeline,
)
from apps.tickets.services import assign_ticket, release_ticket
from apps.tickets.tests.factories import Desk

S = TicketStatus
NOW = dt.datetime(2027, 3, 8, 10, 0, tzinfo=ZoneInfo("America/Bogota"))
HTMX = {"HX-Request": "true"}
REASON = "Terminación del contrato"


@pytest.fixture(autouse=True)
def monday() -> Iterator[None]:
    """Every check stays inside the time travel (sessions, SLA, retirement date)."""
    with time_machine.travel(NOW, tick=False):
        yield


def fresh(ticket: Ticket) -> Ticket:
    return Ticket.objects.get(pk=ticket.pk)


def handover_url(ticket: Ticket) -> str:
    return f"/tickets/{ticket.number}/traspaso/"


def member_of(user: User) -> StaffMember:
    return StaffMember.objects.get(user=user)


def handover(client: Client, ticket: Ticket, target: str, **extra: str) -> object:
    data = {"target": target, "version": str(fresh(ticket).version), **extra}
    return client.post(handover_url(ticket), data, headers=HTMX)


# --- Provider ----------------------------------------------------------------------------------


def test_per04_tickets_provider_lists_open_assigned_tickets(desk: Desk) -> None:
    assert pending_work._PROVIDERS["tickets"].func is pending_tickets_of
    on_hold = desk.ticket_in(S.ON_HOLD)
    assigned = desk.ticket_in(S.ASSIGNED)
    desk.ticket_in(S.RESOLVED)  # not open
    desk.ticket_in(S.CANCELLED)
    desk.ticket_in(S.IN_PROGRESS, assignee=desk.peer)  # someone else's
    desk.new_ticket()  # unassigned

    expected = sorted((on_hold, assigned), key=lambda t: t.number)
    assert pending_tickets_of(desk.agent) == [
        PendingItem(id=t.pk, label=f"{t.number} · {t.subject}", url=handover_url(t))
        for t in expected
    ]
    [work] = collect_pending_work(desk.agent)
    assert (work.name, str(work.label), len(work.items)) == ("tickets", "Tickets abiertos", 2)
    assert collect_pending_work(desk.expert) == []


# --- Handover action ---------------------------------------------------------------------------


def test_per04_handover_offers_available_people_of_the_group_or_its_queue(
    client: Client, desk: Desk
) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    login_verified(client, desk.coordinator)
    html = client.get(handover_url(ticket), headers=HTMX).content.decode()
    assert "Devolver a la cola del grupo «Mesa N1»" in html
    assert f'<option value="{desk.peer.pk}">Pedro Par</option>' in html
    assert "Ana Agente" not in html  # the person being retired
    assert "Elena Experta" not in html  # another group
    assert 'hx-post="' in html and "<html" not in html  # fragment for the wizard

    AbsenceFactory.create(staff_member=member_of(desk.peer))
    html = client.get(handover_url(ticket), headers=HTMX).content.decode()
    assert "Pedro Par" not in html  # absent today (PER-02)


def test_per04_handover_to_a_person_uses_assign_and_stays_in_history(
    client: Client, desk: Desk
) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    login_verified(client, desk.coordinator)
    response = handover(client, ticket, str(desk.peer.pk))
    assert response.status_code == 204  # type: ignore[attr-defined]
    assert response["HX-Trigger"] == "pendingWorkChanged"  # type: ignore[index]

    moved = fresh(ticket)
    assert (moved.status, moved.group, moved.assignee) == (S.IN_PROGRESS, desk.n1, desk.peer)
    row = TicketAssignment.objects.get(ticket=ticket, kind=AssignmentKind.ASSIGN)
    assert (row.from_user, row.to_user, row.by) == (desk.agent, desk.peer, desk.coordinator)
    assert AuditEvent.objects.filter(
        action=AuditAction.TICKET_ASSIGNED, object_id=str(ticket.pk)
    ).exists()
    timeline = ticket_timeline(desk.coordinator, moved)
    assert row in [item.obj for item in timeline if item.kind == "assignment"]


def test_per04_handover_to_the_queue_uses_release_and_tells_the_group(
    client: Client, desk: Desk
) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    login_verified(client, desk.coordinator)
    assert handover(client, ticket, "cola").status_code == 204  # type: ignore[attr-defined]

    released = fresh(ticket)
    assert (released.status, released.group, released.assignee) == (S.NEW, desk.n1, None)
    row = TicketAssignment.objects.get(ticket=ticket, kind=AssignmentKind.RELEASE)
    assert (row.from_user, row.to_user, row.by, row.reason) == (
        desk.agent,
        None,
        desk.coordinator,
        "Retiro de personal",
    )
    assert AuditEvent.objects.filter(action=AuditAction.TICKET_RELEASED).count() == 1
    recipients = set(
        Notification.objects.filter(event=NotificationEvent.TICKET_GROUP_ASSIGNED).values_list(
            "recipient", flat=True
        )
    )
    assert recipients == {desk.agent.pk, desk.peer.pk}  # both still available in N1


def test_per04_release_ticket_rejects_a_ticket_without_agent(desk: Desk) -> None:
    with pytest.raises(BusinessRuleViolation) as exc_info:
        release_ticket(desk.new_ticket(), by=desk.coordinator, reason="Retiro de personal")
    assert exc_info.value.code == "release_unassigned"


def test_per04_handover_page_without_htmx_goes_back_to_next(client: Client, desk: Desk) -> None:
    ticket = desk.ticket_in(S.ASSIGNED)
    login_verified(client, desk.coordinator)
    page = client.get(handover_url(ticket), {"next": "/personal/1/retiro/"}).content.decode()
    assert "<html" in page and 'hx-post="' not in page
    assert 'name="next" value="/personal/1/retiro/"' in page

    data = {"target": "cola", "version": fresh(ticket).version, "next": "/personal/1/retiro/"}
    response = client.post(handover_url(ticket), data)
    assert response["Location"] == "/personal/1/retiro/"

    other = desk.ticket_in(S.ASSIGNED)
    data = {"target": "cola", "version": fresh(other).version, "next": "https://evil.example/"}
    response = client.post(handover_url(other), data)
    assert response["Location"] == f"/tickets/{other.number}/"


def test_per04_handover_stale_version_changes_nothing(client: Client, desk: Desk) -> None:
    ticket = desk.ticket_in(S.ASSIGNED)
    login_verified(client, desk.coordinator)
    response = handover(client, ticket, "cola", version=str(ticket.version - 1))
    assert response.status_code == 422  # type: ignore[attr-defined]
    assert "Otra persona modificó este ticket" in response.content.decode()  # type: ignore[attr-defined]
    assert fresh(ticket).assignee == desk.agent


def test_per04_handover_rejects_a_person_outside_the_options(client: Client, desk: Desk) -> None:
    ticket = desk.ticket_in(S.ASSIGNED)
    login_verified(client, desk.coordinator)
    response = handover(client, ticket, str(desk.expert.pk))  # N2, not of the ticket's group
    assert response.status_code == 200  # type: ignore[attr-defined]
    assert "Escoja una opción válida" in response.content.decode()  # type: ignore[attr-defined]
    assert fresh(ticket).assignee == desk.agent


def test_per04_agents_cannot_hand_over(client: Client, desk: Desk) -> None:
    ticket = desk.ticket_in(S.ASSIGNED)
    login_verified(client, desk.peer)
    assert client.get(handover_url(ticket), headers=HTMX).status_code == 403
    assert handover(client, ticket, str(desk.peer.pk)).status_code == 403  # type: ignore[attr-defined]
    assert fresh(ticket).assignee == desk.agent


# --- Retirement with real tickets ---------------------------------------------------------------


def wizard_data(action: str) -> dict[str, str]:
    return {"retired_on": NOW.date().isoformat(), "reason": REASON, "accion": action}


def test_per04_wizard_hands_over_every_ticket_then_administrador_confirms(
    client: Client, desk: Desk
) -> None:
    first = desk.ticket_in(S.IN_PROGRESS)
    second = desk.ticket_in(S.ON_HOLD)
    member = member_of(desk.agent)
    wizard = f"/personal/{member.pk}/retiro/"

    login_verified(client, desk.coordinator)
    html = client.post(wizard, wizard_data("revisar")).content.decode()
    assert "Tickets abiertos (2)" in html
    assert f'hx-get="{handover_url(first)}"' in html and f'hx-get="{handover_url(second)}"' in html

    handover(client, first, str(desk.peer.pk))
    handover(client, second, "cola")
    html = client.get(f"{wizard}pendiente/", headers=HTMX).content.decode()
    assert "No hay trabajo pendiente" in html
    assert collect_pending_work(desk.agent) == []

    client.logout()
    login_verified(client, desk.admin)
    assert "Resumen" in client.post(wizard, wizard_data("continuar")).content.decode()
    response = client.post(wizard, wizard_data("confirmar"))
    assert response.status_code == 302

    member.refresh_from_db()
    desk.agent.refresh_from_db()
    assert member.status == StaffStatus.RETIRED and not desk.agent.is_active
    assert (fresh(first).assignee, fresh(second).assignee) == (desk.peer, None)


def test_per04_ticket_assigned_between_step2_and_confirmation_blocks(
    client: Client, desk: Desk
) -> None:
    member = member_of(desk.agent)
    wizard = f"/personal/{member.pk}/retiro/"
    login_verified(client, desk.admin)
    assert (
        "No hay trabajo pendiente" in client.post(wizard, wizard_data("revisar")).content.decode()
    )
    assert "Resumen" in client.post(wizard, wizard_data("continuar")).content.decode()

    late = desk.ticket_in(S.ASSIGNED)  # assigned while the summary was on screen
    html = client.post(wizard, wizard_data("confirmar")).content.decode()
    assert "Todavía hay trabajo pendiente" in html and late.number in html
    member.refresh_from_db()
    assert member.status == StaffStatus.ACTIVE

    # The service checks again inside its transaction, whatever the page showed.
    with pytest.raises(BusinessRuleViolation) as exc_info:
        retire_staff_member(member, by=desk.admin, retired_on=NOW.date(), reason=REASON)
    assert exc_info.value.code == "pending_work"
    assert "Tickets abiertos: 1" in exc_info.value.user_message
    assert fresh(late).assignee == desk.agent


def test_per04_retired_with_memberships_is_neither_assignable_nor_notified(desk: Desk) -> None:
    member = member_of(desk.agent)
    retire_staff_member(member, by=desk.admin, retired_on=NOW.date(), reason=REASON)
    assert desk.n1 in member.groups.all()  # membership kept

    assert member not in available_members(desk.n1)
    assert desk.agent not in assignable_agents(desk.n1)
    assert not is_assignable(desk.agent, desk.n1)
    with pytest.raises(BusinessRuleViolation):
        assign_ticket(desk.new_ticket(), desk.n1, desk.agent, by=desk.coordinator)

    # A ticket left in the N1 queue tells the group's available members: not the retired.
    ticket = desk.ticket_in(S.IN_PROGRESS, assignee=desk.peer)
    release_ticket(ticket, by=desk.coordinator, reason="Prueba")
    recipients = set(
        Notification.objects.filter(event=NotificationEvent.TICKET_GROUP_ASSIGNED).values_list(
            "recipient", flat=True
        )
    )
    assert desk.agent.pk not in recipients
    assert desk.peer.pk in recipients
