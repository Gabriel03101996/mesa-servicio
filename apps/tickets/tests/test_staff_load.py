"""PER-03 with TKT-08: the staff directory and record show the current load (open tickets
assigned), annotated in the query. Lives in tickets: staff may not depend on tickets."""

from __future__ import annotations

from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role
from apps.staff.models import StaffMember
from apps.staff.selectors import list_staff, with_open_ticket_count
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.tests.factories import TicketWorld, user_with_role

S = TicketStatus
MAX_QUERIES = 20  # RNF-02


def load_of(member: StaffMember) -> int:
    annotated = with_open_ticket_count(StaffMember.objects.filter(pk=member.pk)).get()
    return int(annotated.open_tickets)  # type: ignore[attr-defined]


def test_per03_load_counts_only_open_tickets_assigned(world: TicketWorld) -> None:
    group = SupportGroupFactory.create()
    agent = user_with_role(Role.AGENTE, groups=(group,))
    member = agent.staff_member

    def mine() -> Ticket:
        return world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)

    mine()  # Asignado
    world.move(mine(), S.IN_PROGRESS)  # En progreso
    world.move(world.move(mine(), S.IN_PROGRESS), S.ON_HOLD)  # En espera: still open
    world.move(world.move(mine(), S.IN_PROGRESS), S.RESOLVED)  # not open
    world.move(mine(), S.CANCELLED)  # not open
    world.new_ticket()  # not assigned
    world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=world.agent)  # someone else
    assert load_of(member) == 3


def test_per03_member_without_user_has_zero_load(world: TicketWorld) -> None:
    assert load_of(StaffMemberFactory.create(user=None)) == 0


def test_per03_directory_and_record_show_the_load(world: TicketWorld, client: Client) -> None:
    group = SupportGroupFactory.create()
    agent = user_with_role(Role.AGENTE, groups=(group,))
    for _ in range(2):
        world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)
    login_verified(client, user_with_role(Role.COORDINADOR))

    directory = client.get("/personal/").content.decode()
    assert "Tickets abiertos" in directory
    assert '<td class="text-end" data-open-tickets>2</td>' in directory

    record = client.get(f"/personal/{agent.staff_member.pk}/").content.decode()
    assert "Carga actual" in record and "2 tickets abiertos" in record


def test_per03_directory_load_without_n_plus_one(world: TicketWorld, client: Client) -> None:
    group = SupportGroupFactory.create()
    login_verified(client, user_with_role(Role.COORDINADOR))

    def count() -> int:
        with CaptureQueriesContext(connection) as queries:
            assert client.get("/personal/").status_code == 200
        return len(queries)

    for _ in range(2):
        agent = user_with_role(Role.AGENTE, groups=(group,))
        world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)
    few = count()
    for _ in range(8):
        agent = user_with_role(Role.AGENTE, groups=(group,))
        world.move(world.new_ticket(), S.ASSIGNED, group=group, assignee=agent)
    assert count() == few <= MAX_QUERIES


def test_per03_list_staff_selector_is_annotated(world: TicketWorld) -> None:
    coordinator = user_with_role(Role.COORDINADOR)
    agent = user_with_role(Role.AGENTE)
    world.move(world.new_ticket(), S.ASSIGNED, group=world.group, assignee=agent)
    members = {m.pk: m.open_tickets for m in list_staff(user=coordinator).members}  # type: ignore[attr-defined]
    assert members[agent.staff_member.pk] == 1
