"""TKT-08: work views, combinable filters and search of the ticket list (spec 6.3, 8.3).

Timeline (P4, 40 business hours; calendar Monday to Friday 07:00-17:00, no holidays):
created Wednesday 2027-03-03 09:00 -> resolution warning (75 %) Monday 2027-03-08 09:00
-> resolution due Tuesday 2027-03-09 09:00. Every check runs inside the time-travel block.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import time_machine

from apps.accounts.models import User
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.catalog.models import Impact, Priority, TicketType, Urgency
from apps.core.permissions import Role
from apps.staff.models import SupportGroup
from apps.staff.tests.factories import CategoryRoutingFactory, SupportGroupFactory
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.selectors import (
    TicketFilters,
    TicketView,
    available_views,
    list_tickets,
)
from apps.tickets.tests.factories import TicketWorld, user_with_role

S = TicketStatus
V = TicketView
BOGOTA = ZoneInfo("America/Bogota")
CREATED = dt.datetime(2027, 3, 3, 9, 0, tzinfo=BOGOTA)
WARN = dt.datetime(2027, 3, 8, 9, 0, tzinfo=BOGOTA)
DUE = dt.datetime(2027, 3, 9, 9, 0, tzinfo=BOGOTA)
BEFORE_WARN = dt.datetime(2027, 3, 5, 12, 0, tzinfo=BOGOTA)


def numbers(tickets: Any) -> set[str]:
    return {ticket.number for ticket in tickets}


def routed(world: TicketWorld, group: SupportGroup, **extra: Any) -> Ticket:
    """A new ticket whose category routes it to ``group`` (no agent)."""
    routing = CategoryRoutingFactory.create(group=group)
    return world.new_ticket(category=routing.category, **extra)


def assigned(world: TicketWorld, ticket: Ticket, group: SupportGroup, agent: User) -> Ticket:
    return world.move(ticket, S.ASSIGNED, group=group, assignee=agent)


@pytest.fixture
def board(world: TicketWorld) -> dict[str, Any]:
    """Tickets in every situation, all created at ``CREATED`` (outside any time travel the
    instants would be the real ones). Returns the tickets and the people."""
    group = SupportGroupFactory.create(name="Mesa N1")
    other_group = SupportGroupFactory.create(name="Redes N2")
    me = user_with_role(Role.AGENTE, groups=(group,))
    with time_machine.travel(CREATED, tick=False):
        mine = world.move(assigned(world, routed(world, group), group, me), S.IN_PROGRESS)
        on_hold = world.move(
            world.move(assigned(world, routed(world, group), group, me), S.IN_PROGRESS),
            S.ON_HOLD,
        )
        resolved = world.move(
            world.move(assigned(world, routed(world, group), group, me), S.IN_PROGRESS),
            S.RESOLVED,
        )
        unassigned_mine = routed(world, group)
        unassigned_other = routed(world, other_group)
        cancelled = world.move(routed(world, group), S.CANCELLED)
    return {
        "group": group,
        "me": me,
        "mine": mine,
        "on_hold": on_hold,
        "resolved": resolved,
        "unassigned_mine": unassigned_mine,
        "unassigned_other": unassigned_other,
        "cancelled": cancelled,
    }


def test_tkt08_mine_has_my_open_tickets_only(board: dict[str, Any]) -> None:
    with time_machine.travel(BEFORE_WARN, tick=False):
        result = numbers(list_tickets(board["me"], V.MINE))
        assert result == {board["mine"].number, board["on_hold"].number}


def test_tkt08_unassigned_agent_sees_only_their_groups(board: dict[str, Any]) -> None:
    with time_machine.travel(BEFORE_WARN, tick=False):
        assert numbers(list_tickets(board["me"], V.UNASSIGNED)) == {board["unassigned_mine"].number}


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
def test_tkt08_unassigned_admin_and_coordinator_see_all(board: dict[str, Any], role: str) -> None:
    with time_machine.travel(BEFORE_WARN, tick=False):
        assert numbers(list_tickets(user_with_role(role), V.UNASSIGNED)) == {
            board["unassigned_mine"].number,
            board["unassigned_other"].number,
        }


def test_tkt08_nothing_due_or_breached_before_the_warning(board: dict[str, Any]) -> None:
    coordinator = user_with_role(Role.COORDINADOR)
    with time_machine.travel(WARN - dt.timedelta(minutes=1), tick=False):
        assert not list_tickets(coordinator, V.DUE).exists()
        assert not list_tickets(coordinator, V.BREACHED).exists()


def test_tkt08_due_from_the_warning_until_the_deadline(board: dict[str, Any]) -> None:
    """Open and running: warn_at <= now < due. En espera, Resuelto and Cancelado are out."""
    coordinator = user_with_role(Role.COORDINADOR)
    running = {
        board["mine"].number,
        board["unassigned_mine"].number,
        board["unassigned_other"].number,
    }
    with time_machine.travel(WARN, tick=False) as clock:
        assert numbers(list_tickets(coordinator, V.DUE)) == running
        assert not list_tickets(coordinator, V.BREACHED).exists()
        assert numbers(list_tickets(board["me"], V.DUE)) == {
            board["mine"].number,
            board["unassigned_mine"].number,
        }
        clock.move_to(DUE - dt.timedelta(minutes=1))
        assert numbers(list_tickets(coordinator, V.DUE)) == running


def test_tkt08_breached_from_the_deadline(board: dict[str, Any]) -> None:
    coordinator = user_with_role(Role.COORDINADOR)
    with time_machine.travel(DUE, tick=False):
        assert not list_tickets(coordinator, V.DUE).exists()
        assert numbers(list_tickets(coordinator, V.BREACHED)) == {
            board["mine"].number,
            board["unassigned_mine"].number,
            board["unassigned_other"].number,
        }


def test_tkt08_on_hold_is_never_due_nor_breached(board: dict[str, Any]) -> None:
    """Its clock is stopped: resolution_due stays at DUE while paused, yet it is excluded."""
    coordinator = user_with_role(Role.COORDINADOR)
    on_hold = board["on_hold"]
    assert on_hold.resolution_due == DUE
    for moment in (WARN, DUE, DUE + dt.timedelta(days=3)):
        with time_machine.travel(moment, tick=False):
            assert on_hold not in list_tickets(coordinator, V.DUE)
            assert on_hold not in list_tickets(coordinator, V.BREACHED)
            assert on_hold in list_tickets(board["me"], V.MINE)


def test_tkt08_due_and_breached_go_by_deadline(world: TicketWorld) -> None:
    coordinator = user_with_role(Role.COORDINADOR)
    with time_machine.travel(CREATED, tick=False) as clock:
        later = world.new_ticket()
        clock.move_to(CREATED - dt.timedelta(hours=2))
        earlier = world.new_ticket()
        clock.move_to(DUE + dt.timedelta(days=1))
        assert list(list_tickets(coordinator, V.BREACHED)) == [earlier, later]


def test_tkt08_all_lists_every_visible_ticket_newest_first(board: dict[str, Any]) -> None:
    with time_machine.travel(BEFORE_WARN, tick=False):
        result = list(list_tickets(user_with_role(Role.COORDINADOR), V.ALL))
        assert len(result) == 6
        assert board["resolved"] in result and board["cancelled"] in result
        assert [t.created_at for t in result] == sorted(
            (t.created_at for t in result), reverse=True
        )


# --- Views per role -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (Role.ADMINISTRADOR, (V.MINE, V.UNASSIGNED, V.DUE, V.BREACHED, V.ALL)),
        (Role.COORDINADOR, (V.MINE, V.UNASSIGNED, V.DUE, V.BREACHED, V.ALL)),
        (Role.AGENTE, (V.MINE, V.UNASSIGNED, V.DUE, V.BREACHED, V.ALL)),
        (Role.CONSULTA, (V.ALL, V.DUE, V.BREACHED)),
        (Role.SOLICITANTE, (V.REQUESTS,)),
    ],
)
def test_tkt08_available_views_by_role(
    world: TicketWorld, role: str, expected: tuple[TicketView, ...]
) -> None:
    assert available_views(user_with_role(role)) == expected


def test_tkt08_view_not_available_gives_nothing(world: TicketWorld) -> None:
    requester = UserFactory.create(role=Role.SOLICITANTE)
    ContactFactory.create(user=requester, entity=requester.entity, email=requester.email)
    world.new_ticket(requester=requester.contacts.get())
    assert list_tickets(requester, V.REQUESTS).count() == 1
    assert not list_tickets(requester, V.ALL).exists()
    assert not list_tickets(requester, "nonsense").exists()


# --- Filters --------------------------------------------------------------------------------


def test_tkt08_filters_combine(world: TicketWorld) -> None:
    group = SupportGroupFactory.create()
    agent = user_with_role(Role.AGENTE, groups=(group,))
    target = world.move(
        assigned(
            world, routed(world, group, impact=Impact.HIGH, urgency=Urgency.HIGH), group, agent
        ),
        S.IN_PROGRESS,
    )
    routed(world, group, impact=Impact.HIGH, urgency=Urgency.HIGH)  # same group, no agent
    world.move(assigned(world, routed(world, group), group, agent), S.IN_PROGRESS)  # P4
    other = ContactFactory.create()
    world.new_ticket(requester=other, impact=Impact.HIGH, urgency=Urgency.HIGH)  # other entity
    coordinator = user_with_role(Role.COORDINADOR)

    filters = TicketFilters(
        status=S.IN_PROGRESS,
        priority=Priority.P1,
        ticket_type=TicketType.objects.get(prefix="INC").pk,
        group=group.pk,
        entity=target.entity_id,
        assignee=agent.pk,
    )
    assert list(list_tickets(coordinator, V.ALL, filters)) == [target]
    assert list_tickets(coordinator, V.ALL, TicketFilters(priority=Priority.P1)).count() == 3
    assert list_tickets(coordinator, V.ALL, TicketFilters(entity=other.entity_id)).count() == 1
    assert list_tickets(coordinator, V.ALL, TicketFilters(group=group.pk)).count() == 3


# --- Search (spec 8.3) ----------------------------------------------------------------------


@pytest.mark.parametrize("term", ["conexión", "conexion", "CONEXION", "Conexiones", "sede"])
def test_tkt08_full_text_search_ignores_accents_and_case(world: TicketWorld, term: str) -> None:
    hit = world.new_ticket(subject="Falla de conexión en la sede norte")
    world.new_ticket()  # "No carga el módulo de nómina"
    coordinator = user_with_role(Role.COORDINADOR)
    assert list(list_tickets(coordinator, V.ALL, TicketFilters(search=term))) == [hit]


@pytest.mark.parametrize("term", ["nomina", "nómina", "modulo"])
def test_tkt08_search_without_accents_finds_accented_subject(world: TicketWorld, term: str) -> None:
    hit = world.new_ticket()
    world.new_ticket(subject="Impresora sin tóner")
    coordinator = user_with_role(Role.COORDINADOR)
    assert list(list_tickets(coordinator, V.ALL, TicketFilters(search=term))) == [hit]


@pytest.mark.parametrize(
    ("subject", "term"),
    [
        ("Error al autorizar comprobante", "Autorización"),
        ("Autorización de egreso", "autorizar"),
        ("Autorización de egreso", "autorizacion"),
        ("Autorización de egreso", "autorización egreso"),
    ],
)
def test_tkt08_search_matches_related_word_forms(
    world: TicketWorld, subject: str, term: str
) -> None:
    """Migration 0005: spanish stems "autorización" and "autorizar" alike; es_unaccent keeps
    the match without accents."""
    hit = world.new_ticket(subject=subject)
    world.new_ticket(subject="Impresora sin tóner")
    coordinator = user_with_role(Role.COORDINADOR)
    assert list(list_tickets(coordinator, V.ALL, TicketFilters(search=term))) == [hit]


def test_tkt08_search_in_description(world: TicketWorld) -> None:
    hit = world.new_ticket(description="El certificado de firma digital venció ayer.")
    world.new_ticket()
    coordinator = user_with_role(Role.COORDINADOR)
    assert list(list_tickets(coordinator, V.ALL, TicketFilters(search="certificado"))) == [hit]


def test_tkt08_search_by_exact_number(world: TicketWorld) -> None:
    first = world.new_ticket()
    world.new_ticket()
    coordinator = user_with_role(Role.COORDINADOR)
    for term in (first.number, first.number.lower(), f"  {first.number} "):
        assert list(list_tickets(coordinator, V.ALL, TicketFilters(search=term))) == [first]


@pytest.mark.parametrize("term", ["martinez", "Martínez", "ana.martinez@", "ENTIDAD-X.GOV"])
def test_tkt08_search_by_requester_name_or_email(world: TicketWorld, term: str) -> None:
    contact = ContactFactory.create(name="Ana Martínez", email="ana.martinez@entidad-x.gov.co")
    hit = world.new_ticket(requester=contact)
    world.new_ticket()
    coordinator = user_with_role(Role.COORDINADOR)
    assert list(list_tickets(coordinator, V.ALL, TicketFilters(search=term))) == [hit]


def test_tkt08_search_vector_follows_edits(world: TicketWorld) -> None:
    """Spec 8.3: the trigger fills the vector on insert and refreshes it on update."""
    ticket = world.new_ticket()
    ticket.refresh_from_db()
    assert ticket.search_vector
    Ticket.objects.filter(pk=ticket.pk).update(subject="Cambio de clave del portal")
    coordinator = user_with_role(Role.COORDINADOR)
    assert list(list_tickets(coordinator, V.ALL, TicketFilters(search="clave"))) == [ticket]
    assert not list_tickets(coordinator, V.ALL, TicketFilters(search="nomina")).exists()


# --- Isolation: no view and no search reaches another's ticket ------------------------------


def _requester_with_own_ticket(world: TicketWorld) -> User:
    user = UserFactory.create(role=Role.SOLICITANTE)
    contact = ContactFactory.create(user=user, entity=user.entity, email=user.email)
    world.new_ticket(requester=contact, subject="Zanahoria propia")
    return user


OUTSIDERS: dict[str, Callable[[TicketWorld], User]] = {
    "agente-de-otro-grupo": lambda w: user_with_role(
        Role.AGENTE, groups=(SupportGroupFactory.create(),)
    ),
    "agente-sin-ficha": lambda w: UserFactory.create(role=Role.AGENTE),
    "solicitante": _requester_with_own_ticket,
    "consulta-de-otra-entidad": lambda w: user_with_role(Role.CONSULTA),
}


@pytest.mark.parametrize("case", list(OUTSIDERS))
def test_tkt08_no_view_nor_search_shows_a_foreign_ticket(world: TicketWorld, case: str) -> None:
    group = SupportGroupFactory.create()
    with time_machine.travel(CREATED, tick=False) as clock:
        foreign = [
            routed(world, group, subject="Zanahoria ajena sin agente"),
            world.move(
                assigned(
                    world, routed(world, group, subject="Zanahoria ajena"), group, world.agent
                ),
                S.IN_PROGRESS,
            ),
        ]
        user = OUTSIDERS[case](world)
        for moment in (BEFORE_WARN, WARN, DUE):
            clock.move_to(moment)
            for view in available_views(user):
                for search in ("", "zanahoria", "ajena", foreign[0].number, "contacto"):
                    found = list_tickets(user, view, TicketFilters(search=search))
                    assert not set(foreign) & set(found), (view, search)
