"""TKT-01, TKT-02: who creates tickets and who reads each one (spec 3); IDOR answers 404."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role, can
from apps.staff.tests.factories import CategoryRoutingFactory, SupportGroupFactory
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.rules import CREATE_TICKET, VIEW_TICKET
from apps.tickets.selectors import visible_tickets
from apps.tickets.tests.factories import TicketWorld, user_with_role

NEW_URL = "/tickets/nuevo/"


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.ADMINISTRADOR, True),
        (Role.COORDINADOR, True),
        (Role.AGENTE, True),
        (Role.SOLICITANTE, True),
        (Role.CONSULTA, False),
    ],
)
def test_tkt01_create_permission_by_role(
    world: TicketWorld, client: Client, role: str, allowed: bool
) -> None:
    user = user_with_role(role)
    assert can(user, CREATE_TICKET) is allowed
    login_verified(client, user)
    assert client.get(NEW_URL).status_code == (200 if allowed else 403)


def test_tkt01_anonymous_is_sent_to_login(world: TicketWorld, client: Client) -> None:
    response = client.get(NEW_URL)
    assert response.status_code == 302
    assert response["Location"].startswith("/ingresar/")


def test_tkt01_superuser_may_create(world: TicketWorld, client: Client) -> None:
    root = UserFactory.create(role="", is_superuser=True, is_staff=True)
    assert can(root, CREATE_TICKET)


# --- Visibility ---------------------------------------------------------------------------------


@pytest.fixture
def scenario(world: TicketWorld) -> dict[str, Any]:
    """A ticket routed to ``group`` for ``world.requester``'s entity, created by ``world.agent``."""
    routing = CategoryRoutingFactory.create(group=world.group)
    ticket = world.new_ticket(category=routing.category)
    return {"ticket": ticket, "group": world.group, "entity": ticket.entity}


def _requester_of(ticket: Ticket) -> User:
    user = UserFactory.create(role=Role.SOLICITANTE, entity=ticket.entity)
    ticket.requester.user = user
    ticket.requester.save(update_fields=["user"])
    return user


def _requester_elsewhere(ticket: Ticket) -> User:
    user = UserFactory.create(role=Role.SOLICITANTE, entity=ticket.entity)
    ContactFactory.create(user=user, entity=ticket.entity, email=user.email)
    return user


# Each case builds a user from the scenario; True when they must see the ticket.
CASES: dict[str, tuple[Callable[[dict[str, Any], TicketWorld], User], bool]] = {
    "administrador": (lambda s, w: user_with_role(Role.ADMINISTRADOR), True),
    "coordinador": (lambda s, w: user_with_role(Role.COORDINADOR), True),
    "agente-del-grupo": (lambda s, w: user_with_role(Role.AGENTE, groups=(s["group"],)), True),
    "agente-creador": (lambda s, w: w.agent, True),
    "agente-de-otro-grupo": (
        lambda s, w: user_with_role(Role.AGENTE, groups=(SupportGroupFactory.create(),)),
        False,
    ),
    "agente-sin-ficha": (lambda s, w: UserFactory.create(role=Role.AGENTE), False),
    "solicitante-del-ticket": (lambda s, w: _requester_of(s["ticket"]), True),
    "solicitante-de-la-misma-entidad": (lambda s, w: _requester_elsewhere(s["ticket"]), False),
    "consulta-de-la-entidad": (
        lambda s, w: user_with_role(Role.CONSULTA, consult=(s["entity"],)),
        True,
    ),
    "consulta-de-otra-entidad": (lambda s, w: user_with_role(Role.CONSULTA), False),
}


@pytest.mark.parametrize("case", list(CASES))
def test_tkt02_ticket_visibility_by_role(
    world: TicketWorld, scenario: dict[str, Any], client: Client, case: str
) -> None:
    """IDOR: a ticket the user may not see answers 404, exactly like a missing one."""
    build, sees = CASES[case]
    user = build(scenario, world)
    ticket = scenario["ticket"]

    assert can(user, VIEW_TICKET, ticket) is sees
    assert (ticket in visible_tickets(user)) is sees
    login_verified(client, user)
    response = client.get(f"/tickets/{ticket.number}/")
    assert response.status_code == (200 if sees else 404)


def test_tkt02_agent_sees_tickets_assigned_to_them(world: TicketWorld) -> None:
    ticket = world.new_ticket()
    assignee = user_with_role(Role.AGENTE)
    world.move(ticket, TicketStatus.ASSIGNED, assignee=assignee)
    assert can(assignee, VIEW_TICKET, ticket)


def test_tkt02_missing_number_is_404(world: TicketWorld, client: Client) -> None:
    login_verified(client, user_with_role(Role.ADMINISTRADOR))
    assert client.get("/tickets/INC-2026-999999/").status_code == 404


def test_tkt02_anonymous_and_roleless_see_nothing(world: TicketWorld) -> None:
    ticket = world.new_ticket()
    assert not visible_tickets(AnonymousUser()).exists()
    assert not can(AnonymousUser(), VIEW_TICKET, ticket)
    inactive = user_with_role(Role.ADMINISTRADOR, is_active=False)
    assert not visible_tickets(inactive).exists()


def test_tkt02_view_rule_without_object_needs_a_role(world: TicketWorld) -> None:
    assert can(user_with_role(Role.CONSULTA), VIEW_TICKET)
