"""TKT-03: take, assign and escalate tickets (spec 2.5 rule 5, 3, 4.2, PER-02, TKT-11).

Every check with dates runs at Monday 2027-03-08 10:00 in Bogotá (business hours).
"""

from __future__ import annotations

import datetime as dt
import threading
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.db import connection

from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role, can
from apps.staff.models import SupportLevel
from apps.staff.tests.factories import AbsenceFactory, SupportGroupFactory
from apps.tickets.models import AssignmentKind, Ticket, TicketAssignment, TicketStatus
from apps.tickets.rules import ASSIGN_TICKET, ESCALATE_TICKET, TAKE_TICKET
from apps.tickets.selectors import assignable_agents, escalation_groups, is_assignable
from apps.tickets.services import assign_ticket, escalate_ticket, take_ticket
from apps.tickets.tests.factories import Desk, user_with_role

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
NOW = dt.datetime(2027, 3, 8, 10, 0, tzinfo=BOGOTA)
TODAY = NOW.date()


@pytest.fixture(autouse=True)
def _monday_morning() -> object:
    with time_machine.travel(NOW, tick=False) as clock:
        yield clock


def fresh(ticket: Ticket) -> Ticket:
    return Ticket.objects.get(pk=ticket.pk)


def sla_fields(ticket: Ticket) -> tuple[dt.datetime, ...]:
    t = fresh(ticket)
    return (t.response_due, t.resolution_due, t.response_warn_at, t.resolution_warn_at)


# --- Permissions by role (spec 3) -------------------------------------------------------------
ROLE_MATRIX = [
    # role, take, assign, escalate (without object)
    (Role.ADMINISTRADOR, True, True, True),
    (Role.COORDINADOR, True, True, True),
    (Role.AGENTE, True, False, True),
    (Role.SOLICITANTE, False, False, False),
    (Role.CONSULTA, False, False, False),
]


@pytest.mark.parametrize(("role", "take", "assign", "escalate"), ROLE_MATRIX)
def test_tkt03_permissions_by_role(
    desk: Desk, role: str, take: bool, assign: bool, escalate: bool
) -> None:
    user = user_with_role(role)
    assert can(user, TAKE_TICKET) is take
    assert can(user, ASSIGN_TICKET) is assign
    assert can(user, ESCALATE_TICKET) is escalate


def test_tkt03_object_rules_follow_group_membership(desk: Desk) -> None:
    ticket = desk.new_ticket()
    assert can(desk.agent, TAKE_TICKET, ticket)
    assert not can(desk.expert, TAKE_TICKET, ticket)  # N2: not of the ticket's group
    assert can(desk.agent, ESCALATE_TICKET, ticket)
    assert not can(desk.expert, ESCALATE_TICKET, ticket)
    assert can(desk.coordinator, ASSIGN_TICKET, ticket)
    assert not can(desk.agent, ASSIGN_TICKET, ticket)


def test_tkt03_closed_ticket_cannot_be_taken_assigned_or_escalated(desk: Desk) -> None:
    ticket = desk.ticket_in(S.CANCELLED)
    assert not can(desk.agent, TAKE_TICKET, ticket)
    assert not can(desk.coordinator, ASSIGN_TICKET, ticket)
    assert not can(desk.coordinator, ESCALATE_TICKET, ticket)


@pytest.mark.parametrize("role", [Role.SOLICITANTE, Role.CONSULTA])
def test_tkt03_requester_and_consult_cannot_use_services(desk: Desk, role: str) -> None:
    user = user_with_role(role)
    ticket = desk.new_ticket()
    with pytest.raises(PermissionDenied):
        take_ticket(ticket, user)
    with pytest.raises(PermissionDenied):
        assign_ticket(ticket, desk.n2, by=user)
    with pytest.raises(PermissionDenied):
        escalate_ticket(ticket, desk.n2, "Requiere N2", by=user)


def test_tkt03_agent_cannot_assign(desk: Desk) -> None:
    with pytest.raises(PermissionDenied):
        assign_ticket(desk.new_ticket(), desk.n1, desk.peer, by=desk.agent)


# --- Take -------------------------------------------------------------------------------------
def test_tkt03_member_takes_ticket_and_it_becomes_assigned(desk: Desk) -> None:
    ticket = desk.new_ticket()
    taken = take_ticket(ticket, desk.agent)

    assert (taken.status, taken.group, taken.assignee) == (S.ASSIGNED, desk.n1, desk.agent)
    assert taken.version == ticket.version + 1
    row = TicketAssignment.objects.get(ticket=ticket)
    assert (row.kind, row.from_user, row.to_user, row.to_group, row.by) == (
        AssignmentKind.TAKE,
        None,
        desk.agent,
        desk.n1,
        desk.agent,
    )
    event = AuditEvent.objects.get(action=AuditAction.TICKET_TAKEN)
    assert event.object_id == str(ticket.pk)
    assert event.detail["to_user"] == desk.agent.pk


def test_tkt03_non_member_cannot_take(desk: Desk) -> None:
    ticket = desk.new_ticket()
    with pytest.raises(PermissionDenied):
        take_ticket(ticket, desk.expert)
    assert fresh(ticket).assignee is None


def test_tkt03_coordinator_without_staff_record_cannot_take(desk: Desk) -> None:
    with pytest.raises(PermissionDenied):
        take_ticket(desk.new_ticket(), desk.coordinator)


def test_tkt03_absent_today_cannot_take(desk: Desk) -> None:
    AbsenceFactory.create(staff_member=desk.agent.staff_member, start_date=TODAY, end_date=TODAY)
    ticket = desk.new_ticket()
    with pytest.raises(BusinessRuleViolation) as exc:
        take_ticket(ticket, desk.agent)
    assert exc.value.code == "cannot_take"
    assert fresh(ticket).status == S.NEW


def test_tkt03_absence_ending_yesterday_allows_taking(desk: Desk) -> None:
    AbsenceFactory.create(
        staff_member=desk.agent.staff_member,
        start_date=TODAY - dt.timedelta(days=3),
        end_date=TODAY - dt.timedelta(days=1),
    )
    assert take_ticket(desk.new_ticket(), desk.agent).assignee == desk.agent


def test_tkt03_two_takes_with_same_version_second_gets_conflict(desk: Desk) -> None:
    ticket = desk.new_ticket()
    stale = fresh(ticket)  # the second agent loaded the same version
    take_ticket(ticket, desk.agent)
    with pytest.raises(ConcurrencyConflict) as exc:
        take_ticket(stale, desk.peer)
    assert "Otra persona modificó este ticket" in exc.value.user_message
    assert fresh(ticket).assignee == desk.agent
    assert TicketAssignment.objects.filter(ticket=ticket).count() == 1


@pytest.mark.django_db(transaction=True)
def test_tkt03_two_simultaneous_takes_only_one_wins(desk: Desk) -> None:
    """Two threads take the same version at once: select_for_update serializes them and the
    second one finds a newer version (TKT-11)."""
    ticket = desk.new_ticket()
    barrier = threading.Barrier(2)
    outcomes: dict[str, str] = {}

    def attempt(name: str, user: object) -> None:
        copy = Ticket.objects.get(pk=ticket.pk)
        barrier.wait()
        try:
            take_ticket(copy, user)  # type: ignore[arg-type]
            outcomes[name] = "ok"
        except ConcurrencyConflict:
            outcomes[name] = "conflict"
        finally:
            connection.close()

    threads = [
        threading.Thread(target=attempt, args=("a", desk.agent)),
        threading.Thread(target=attempt, args=("b", desk.peer)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes.values()) == ["conflict", "ok"]
    assert TicketAssignment.objects.filter(ticket=ticket, kind=AssignmentKind.TAKE).count() == 1


def test_tkt03_assigned_ticket_cannot_be_taken(desk: Desk) -> None:
    ticket = take_ticket(desk.new_ticket(), desk.agent)
    with pytest.raises(PermissionDenied):
        take_ticket(ticket, desk.peer)


# --- Assign -----------------------------------------------------------------------------------
@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.ADMINISTRADOR])
def test_tkt03_manager_assigns_group_and_available_agent(desk: Desk, role: str) -> None:
    manager = desk.coordinator if role == Role.COORDINADOR else desk.admin
    ticket = assign_ticket(desk.new_ticket(), desk.n2, desk.expert, by=manager)
    assert (ticket.status, ticket.group, ticket.assignee) == (S.ASSIGNED, desk.n2, desk.expert)
    row = TicketAssignment.objects.get(ticket=ticket)
    assert (row.kind, row.from_group, row.to_group, row.by) == (
        AssignmentKind.ASSIGN,
        desk.n1,
        desk.n2,
        manager,
    )
    assert AuditEvent.objects.filter(action=AuditAction.TICKET_ASSIGNED).count() == 1


def test_tkt03_assign_without_agent_leaves_ticket_new_in_group_queue(desk: Desk) -> None:
    ticket = assign_ticket(desk.new_ticket(), desk.n2, by=desk.coordinator)
    assert (ticket.status, ticket.group, ticket.assignee) == (S.NEW, desk.n2, None)


def test_tkt03_assign_without_agent_returns_in_progress_ticket_to_new(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    moved = assign_ticket(ticket, desk.n2, by=desk.coordinator)
    assert (moved.status, moved.group, moved.assignee) == (S.NEW, desk.n2, None)
    assert moved.status_changes.order_by("-id").first().to_status == S.NEW  # type: ignore[union-attr]


def test_tkt03_reassign_in_progress_ticket_keeps_state(desk: Desk) -> None:
    moved = assign_ticket(desk.ticket_in(S.IN_PROGRESS), desk.n1, desk.peer, by=desk.coordinator)
    assert (moved.status, moved.assignee) == (S.IN_PROGRESS, desk.peer)


def test_tkt03_absent_person_is_not_assignable(desk: Desk) -> None:
    AbsenceFactory.create(
        staff_member=desk.expert.staff_member,
        start_date=TODAY - dt.timedelta(days=1),
        end_date=TODAY + dt.timedelta(days=1),
    )
    assert desk.expert not in assignable_agents(desk.n2)
    assert not is_assignable(desk.expert, desk.n2)
    ticket = desk.new_ticket()
    with pytest.raises(BusinessRuleViolation) as exc:
        assign_ticket(ticket, desk.n2, desk.expert, by=desk.coordinator)
    assert exc.value.code == "user_not_assignable"
    assert fresh(ticket).group == desk.n1


def test_tkt03_absence_starting_tomorrow_still_assignable_today(desk: Desk) -> None:
    AbsenceFactory.create(
        staff_member=desk.expert.staff_member,
        start_date=TODAY + dt.timedelta(days=1),
        end_date=TODAY + dt.timedelta(days=5),
    )
    assert is_assignable(desk.expert, desk.n2)


def test_tkt03_only_members_of_the_group_are_assignable(desk: Desk) -> None:
    with pytest.raises(BusinessRuleViolation):
        assign_ticket(desk.new_ticket(), desk.n2, desk.agent, by=desk.coordinator)


def test_tkt03_inactive_user_is_not_assignable(desk: Desk) -> None:
    desk.expert.is_active = False
    desk.expert.save(update_fields=["is_active"])
    assert desk.expert not in assignable_agents(desk.n2)


def test_tkt03_inactive_group_is_rejected(desk: Desk) -> None:
    desk.n2.is_active = False
    desk.n2.save(update_fields=["is_active"])
    with pytest.raises(BusinessRuleViolation) as exc:
        assign_ticket(desk.new_ticket(), desk.n2, by=desk.coordinator)
    assert exc.value.code == "group_inactive"


def test_tkt03_assign_with_stale_version_is_a_conflict(desk: Desk) -> None:
    ticket = desk.new_ticket()
    with pytest.raises(ConcurrencyConflict):
        assign_ticket(ticket, desk.n2, by=desk.coordinator, expected_version=ticket.version + 1)


# --- Escalate ---------------------------------------------------------------------------------
def test_tkt03_escalate_with_agent_keeps_in_progress_state(desk: Desk) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    moved = escalate_ticket(ticket, desk.n2, "Falla de la aplicación", desk.expert, by=desk.agent)
    assert (moved.status, moved.group, moved.assignee) == (S.IN_PROGRESS, desk.n2, desk.expert)
    row = TicketAssignment.objects.get(ticket=ticket)
    assert (row.kind, row.reason, row.from_user, row.to_user) == (
        AssignmentKind.ESCALATE,
        "Falla de la aplicación",
        desk.agent,
        desk.expert,
    )
    assert AuditEvent.objects.get(action=AuditAction.TICKET_ESCALATED).detail["reason"] == (
        "Falla de la aplicación"
    )


def test_tkt03_escalate_new_ticket_with_agent_becomes_assigned(desk: Desk) -> None:
    moved = escalate_ticket(desk.new_ticket(), desk.n2, "Requiere N2", desk.expert, by=desk.agent)
    assert (moved.status, moved.assignee) == (S.ASSIGNED, desk.expert)


@pytest.mark.parametrize("source", [S.ASSIGNED, S.IN_PROGRESS, S.ON_HOLD])
def test_tkt03_escalate_without_agent_returns_to_new(desk: Desk, source: str) -> None:
    moved = escalate_ticket(desk.ticket_in(source), desk.n2, "Requiere N2", by=desk.agent)
    assert (moved.status, moved.group, moved.assignee) == (S.NEW, desk.n2, None)
    assert moved.sla_paused_at is None
    change = moved.status_changes.order_by("-id").first()
    assert change is not None and change.reason == "Requiere N2"


@pytest.mark.parametrize("reason", ["", "   "])
def test_tkt03_escalate_requires_reason(desk: Desk, reason: str) -> None:
    ticket = desk.new_ticket()
    with pytest.raises(BusinessRuleViolation) as exc:
        escalate_ticket(ticket, desk.n2, reason, by=desk.agent)
    assert exc.value.code == "escalation_reason_required"
    assert fresh(ticket).group == desk.n1


def test_tkt03_agent_cannot_escalate_to_same_or_lower_level(desk: Desk) -> None:
    other_n1 = SupportGroupFactory.create(name="Mesa N1 bis", level=SupportLevel.N1)
    ticket = desk.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as exc:
        escalate_ticket(ticket, other_n1, "Otro grupo", by=desk.agent)
    assert exc.value.code == "escalation_level"

    on_n2 = escalate_ticket(ticket, desk.n2, "Requiere N2", desk.expert, by=desk.agent)
    with pytest.raises(BusinessRuleViolation) as exc:
        escalate_ticket(on_n2, desk.n1, "Devolver", by=desk.expert)
    assert exc.value.code == "escalation_level"
    assert fresh(ticket).group == desk.n2


def test_tkt03_agent_escalation_groups_are_higher_levels_only(desk: Desk) -> None:
    ticket = desk.new_ticket()
    assert escalation_groups(desk.agent, ticket) == [desk.n2, desk.n3]
    groups = escalation_groups(desk.coordinator, ticket)
    assert desk.n1 not in groups and {desk.n2, desk.n3} <= set(groups)


def test_tkt03_coordinator_escalates_to_any_group(desk: Desk) -> None:
    ticket = escalate_ticket(desk.new_ticket(), desk.n3, "Infraestructura", by=desk.coordinator)
    moved = escalate_ticket(ticket, desk.n1, "Vuelve a primer nivel", by=desk.coordinator)
    assert moved.group == desk.n1


def test_tkt03_escalate_to_same_group_is_rejected(desk: Desk) -> None:
    with pytest.raises(BusinessRuleViolation) as exc:
        escalate_ticket(desk.new_ticket(), desk.n1, "Mismo", by=desk.coordinator)
    assert exc.value.code == "escalation_same_group"


def test_tkt03_escalate_to_absent_agent_is_rejected(desk: Desk) -> None:
    AbsenceFactory.create(staff_member=desk.expert.staff_member, start_date=TODAY, end_date=TODAY)
    with pytest.raises(BusinessRuleViolation):
        escalate_ticket(desk.new_ticket(), desk.n2, "Requiere N2", desk.expert, by=desk.agent)


@pytest.mark.parametrize("with_agent", [True, False])
def test_tkt03_escalation_never_restarts_sla_or_warnings(
    desk: Desk, with_agent: bool, _monday_morning: time_machine.Traveller
) -> None:
    ticket = desk.ticket_in(S.IN_PROGRESS)
    before = sla_fields(ticket)
    _monday_morning.move_to(NOW + dt.timedelta(hours=3))
    escalate_ticket(
        ticket, desk.n2, "Requiere N2", desk.expert if with_agent else None, by=desk.agent
    )
    assert sla_fields(ticket) == before


def test_tkt03_reassignment_never_restarts_sla(
    desk: Desk, _monday_morning: time_machine.Traveller
) -> None:
    ticket = desk.ticket_in(S.ASSIGNED)
    before = sla_fields(ticket)
    _monday_morning.move_to(NOW + dt.timedelta(hours=2))
    assign_ticket(ticket, desk.n1, desk.peer, by=desk.coordinator)
    assert sla_fields(ticket) == before
