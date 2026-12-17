"""TKT-06 and TKT-11: ticket state machine (spec 2.5, 12.1, 13.2)."""

from __future__ import annotations

import itertools

import pytest

from apps.catalog.models import ClosureScope
from apps.catalog.tests.factories import ClosureCodeFactory
from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict, InvalidTransition
from apps.tickets.models import Ticket, TicketStatus, TicketStatusChange
from apps.tickets.tests.factories import TicketWorld
from apps.tickets.workflow import TRANSITIONS, allowed_targets, transition

S = TicketStatus
ALL_PAIRS = list(itertools.product(TicketStatus, repeat=2))


def snapshot(ticket: Ticket) -> tuple[str, int, int]:
    fresh = Ticket.objects.get(pk=ticket.pk)
    return fresh.status, fresh.version, fresh.status_changes.count()


# --- The table ------------------------------------------------------------------------------
def test_tkt06_table_matches_spec_2_5() -> None:
    assert set(TRANSITIONS) == {
        (S.NEW, S.ASSIGNED),
        (S.ASSIGNED, S.IN_PROGRESS),
        (S.IN_PROGRESS, S.ON_HOLD),
        (S.ON_HOLD, S.IN_PROGRESS),
        (S.IN_PROGRESS, S.RESOLVED),
        (S.RESOLVED, S.IN_PROGRESS),
        (S.RESOLVED, S.CLOSED),
        (S.NEW, S.CANCELLED),
        (S.ASSIGNED, S.CANCELLED),
        (S.IN_PROGRESS, S.CANCELLED),
        (S.ON_HOLD, S.CANCELLED),
        # Back to the queue (spec 2.5 rule 5, TKT-03).
        (S.ASSIGNED, S.NEW),
        (S.IN_PROGRESS, S.NEW),
        (S.ON_HOLD, S.NEW),
    }
    assert allowed_targets(S.CLOSED) == []
    assert allowed_targets(S.CANCELLED) == []
    assert len(ALL_PAIRS) == 49


@pytest.mark.parametrize(("source", "target"), ALL_PAIRS, ids=lambda s: str(s))
def test_tkt06_all_49_combinations(world: TicketWorld, source: S, target: S) -> None:
    """Allowed pairs pass with valid data; every other pair raises and saves nothing."""
    ticket = world.ticket_in(source)
    data = world.valid_data(source, target)
    if (source, target) in TRANSITIONS:
        moved = transition(ticket, target, world.agent, ticket.version, **data)
        assert moved.status == target
        assert moved.version == ticket.version + 1
        last = moved.status_changes.order_by("-id").first()
        assert last is not None
        assert (last.from_status, last.to_status, last.changed_by) == (
            source,
            target,
            world.agent,
        )
    else:
        before = snapshot(ticket)
        with pytest.raises(InvalidTransition):
            transition(ticket, target, world.agent, ticket.version, **data)
        assert snapshot(ticket) == before


def test_tkt06_closed_to_in_progress_message_suggests_new_ticket(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.CLOSED)
    with pytest.raises(InvalidTransition) as error:
        transition(ticket, S.IN_PROGRESS, world.agent, ticket.version)
    assert error.value.user_message == (
        "No se puede pasar de Cerrado a En progreso. Cree un ticket nuevo."
    )


def test_tkt06_unknown_status_is_invalid(world: TicketWorld) -> None:
    ticket = world.new_ticket()
    with pytest.raises(InvalidTransition):
        transition(ticket, "archived", world.agent, ticket.version)


def test_tkt06_unexpected_data_is_a_programming_error(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.ASSIGNED)
    with pytest.raises(TypeError):
        transition(ticket, S.IN_PROGRESS, world.agent, ticket.version, priority="P1")


# --- Requirements ---------------------------------------------------------------------------
@pytest.mark.parametrize("missing", ["group", "assignee"])
def test_tkt06_assign_requires_group_and_agent(world: TicketWorld, missing: str) -> None:
    ticket = world.new_ticket()
    data = world.valid_data(S.NEW, S.ASSIGNED)
    del data[missing]
    before = snapshot(ticket)
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.ASSIGNED, world.agent, ticket.version, **data)
    assert error.value.code == "assignment_incomplete"
    assert snapshot(ticket) == before


@pytest.mark.parametrize("reason", ["", "   "])
def test_tkt06_on_hold_requires_reason(world: TicketWorld, reason: str) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.ON_HOLD, world.agent, ticket.version, reason=reason)
    assert error.value.code == "reason_required"


def test_tkt06_on_hold_reason_is_recorded(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.ON_HOLD)
    change = ticket.status_changes.get(to_status=S.ON_HOLD)
    assert change.reason == "Esperando respuesta del solicitante"


def test_tkt06_resolve_requires_category(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED)
    del data["category"]
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert error.value.code == "category_required"


def test_tkt06_resolve_uses_category_already_on_ticket(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS, category=world.category)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED)
    del data["category"]
    resolved = transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert resolved.category == world.category


@pytest.mark.parametrize("note", ["", "  \n "])
def test_tkt06_resolve_requires_note(world: TicketWorld, note: str) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED) | {"resolution_note": note}
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert error.value.code == "resolution_note_required"


def test_tkt06_resolve_requires_closure_code(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED)
    del data["closure_code"]
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert error.value.code == "closure_code_required"


def test_tkt06_resolve_rejects_cancel_code(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED) | {"closure_code": world.cancel_code}
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert error.value.code == "closure_code_wrong_usage"


def test_tkt06_resolve_rejects_code_of_other_itil_class(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)  # INC: incident
    code = ClosureCodeFactory.create(applies_to=ClosureScope.SERVICE_REQUEST)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED) | {"closure_code": code}
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert error.value.code == "closure_code_wrong_class"


def test_tkt06_resolve_accepts_code_of_own_itil_class(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS, prefix="SS")  # service request
    code = ClosureCodeFactory.create(applies_to=ClosureScope.SERVICE_REQUEST)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED) | {"closure_code": code}
    assert transition(ticket, S.RESOLVED, world.agent, ticket.version, **data).status == (
        S.RESOLVED
    )


def test_tkt06_resolve_rejects_inactive_code(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.IN_PROGRESS)
    code = ClosureCodeFactory.create(is_active=False)
    data = world.valid_data(S.IN_PROGRESS, S.RESOLVED) | {"closure_code": code}
    with pytest.raises(BusinessRuleViolation) as error:
        transition(ticket, S.RESOLVED, world.agent, ticket.version, **data)
    assert error.value.code == "closure_code_inactive"


@pytest.mark.parametrize("source", [S.NEW, S.ASSIGNED, S.IN_PROGRESS, S.ON_HOLD])
def test_tkt06_cancel_requires_cancel_code(world: TicketWorld, source: S) -> None:
    ticket = world.ticket_in(source)
    with pytest.raises(BusinessRuleViolation) as missing:
        transition(ticket, S.CANCELLED, world.agent, ticket.version)
    assert missing.value.code == "closure_code_required"
    with pytest.raises(BusinessRuleViolation) as wrong:
        transition(
            ticket, S.CANCELLED, world.agent, ticket.version, closure_code=world.resolve_code
        )
    assert wrong.value.code == "closure_code_wrong_usage"


# --- Effects --------------------------------------------------------------------------------
def test_tkt06_resolve_and_close_set_timestamps(world: TicketWorld) -> None:
    resolved = world.ticket_in(S.RESOLVED)
    assert resolved.resolved_at is not None
    assert resolved.closed_at is None
    closed = world.move(resolved, S.CLOSED)
    assert closed.closed_at is not None
    assert closed.resolved_at == resolved.resolved_at
    assert closed.sla_paused_at is None


def test_tkt06_reopen_clears_resolved_at(world: TicketWorld) -> None:
    reopened = world.move(world.ticket_in(S.RESOLVED), S.IN_PROGRESS)
    assert reopened.resolved_at is None
    assert reopened.sla_paused_at is None


def test_tkt06_cancel_sets_closed_at_and_ends_pause(world: TicketWorld) -> None:
    cancelled = world.move(world.ticket_in(S.ON_HOLD), S.CANCELLED)
    assert cancelled.closed_at is not None
    assert cancelled.sla_paused_at is None
    assert cancelled.closure_code == world.cancel_code


def test_tkt06_history_records_every_change(world: TicketWorld) -> None:
    ticket = world.ticket_in(S.CLOSED)
    steps = list(
        TicketStatusChange.objects.filter(ticket=ticket)
        .order_by("id")
        .values_list("from_status", "to_status")
    )
    assert steps == [
        ("", S.NEW),
        (S.NEW, S.ASSIGNED),
        (S.ASSIGNED, S.IN_PROGRESS),
        (S.IN_PROGRESS, S.RESOLVED),
        (S.RESOLVED, S.CLOSED),
    ]
    assert ticket.history.count() == 5  # simple-history: creation + 4 transitions


# --- TKT-11: optimistic locking -------------------------------------------------------------
def test_tkt11_stale_version_raises_concurrency_conflict(world: TicketWorld) -> None:
    """Two users read version 1; the first saves, the second gets the conflict."""
    ticket = world.new_ticket()
    seen = ticket.version
    transition(ticket, S.ASSIGNED, world.agent, seen, **world.valid_data(S.NEW, S.ASSIGNED))
    before = snapshot(ticket)
    with pytest.raises(ConcurrencyConflict):
        transition(ticket, S.CANCELLED, world.agent, seen, closure_code=world.cancel_code)
    assert snapshot(ticket) == before
