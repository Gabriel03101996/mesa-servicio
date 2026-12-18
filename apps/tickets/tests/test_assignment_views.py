"""TKT-03 screens: "Tomar" in the Sin asignar tab (htmx) and the "Asignación" panel of the
record (spec 6.3, 6.4). Dates: Monday 2027-03-08 10:00 in Bogotá."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.test import Client

from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role
from apps.staff.tests.factories import AbsenceFactory
from apps.tickets.models import Ticket, TicketStatus
from apps.tickets.tests.factories import Desk, user_with_role

S = TicketStatus
BOGOTA = ZoneInfo("America/Bogota")
NOW = dt.datetime(2027, 3, 8, 10, 0, tzinfo=BOGOTA)
HTMX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def _monday_morning() -> object:
    with time_machine.travel(NOW, tick=False) as clock:
        yield clock


def fresh(ticket: Ticket) -> Ticket:
    return Ticket.objects.get(pk=ticket.pk)


def detail(client: Client, ticket: Ticket) -> str:
    response = client.get(f"/tickets/{ticket.number}/")
    assert response.status_code == 200
    return response.content.decode()


# --- "Tomar" in the list ----------------------------------------------------------------------
def test_tkt03_unassigned_tab_shows_take_button_for_members(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    page = client.get("/tickets/?view=unassigned").content.decode()
    assert f'action="/tickets/{ticket.number}/tomar/"' in page
    assert 'data-action="take"' in page


def test_tkt03_take_button_hidden_in_other_tabs(desk: Desk, client: Client) -> None:
    desk.new_ticket()
    login_verified(client, desk.agent)
    assert 'data-action="take"' not in client.get("/tickets/?view=all").content.decode()


def test_tkt03_htmx_take_returns_updated_row(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    response = client.post(
        f"/tickets/{ticket.number}/tomar/", {"version": ticket.version}, headers=HTMX
    )
    assert response.status_code == 200
    assert response["HX-Retarget"] == f"#fila-{ticket.pk}"
    assert response["HX-Reswap"] == "outerHTML"
    row = response.content.decode()
    assert row.strip().startswith("<tr") or "<tr data-ticket-row" in row
    assert "Ana Agente" in row
    assert "Asignado" in row
    assert "<td>Mesa N1</td>" in row  # the "Grupo" column, as in the table
    assert row.count("<td") == 8
    assert 'data-action="take"' not in row
    assert fresh(ticket).assignee == desk.agent


def test_tkt03_htmx_take_of_stale_version_shows_conflict(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    version = ticket.version
    login_verified(client, desk.peer)
    client.post(f"/tickets/{ticket.number}/tomar/", {"version": version}, headers=HTMX)
    client.logout()
    login_verified(client, desk.agent)
    response = client.post(f"/tickets/{ticket.number}/tomar/", {"version": version}, headers=HTMX)
    assert response.status_code == 422
    assert "Otra persona modificó este ticket" in response.content.decode()
    assert fresh(ticket).assignee == desk.peer


def test_tkt03_take_without_htmx_redirects_to_record(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    response = client.post(f"/tickets/{ticket.number}/tomar/", {"version": ticket.version})
    assert response.status_code == 302
    assert response["Location"] == f"/tickets/{ticket.number}/"


@pytest.mark.parametrize("role", [Role.SOLICITANTE, Role.CONSULTA])
def test_tkt03_take_view_forbidden_for_requester_and_consult(
    desk: Desk, client: Client, role: str
) -> None:
    ticket = desk.new_ticket()
    login_verified(client, user_with_role(role))
    response = client.post(f"/tickets/{ticket.number}/tomar/", {"version": ticket.version})
    assert response.status_code == 403


# --- "Asignación" panel -----------------------------------------------------------------------
def test_tkt03_panel_for_agent_shows_take_and_escalate(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    page = detail(client, ticket)
    assert 'data-panel="assignment"' in page
    assert 'data-action="take"' in page
    assert 'data-action="escalate"' in page
    assert 'data-action="assign"' not in page
    assert "Motivo del escalamiento" in page


def test_tkt03_panel_for_coordinator_shows_assign_and_escalate(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.coordinator)
    page = detail(client, ticket)
    assert 'data-action="assign"' in page
    assert 'data-action="escalate"' in page
    assert 'data-action="take"' not in page  # no staff record in the group


def test_tkt03_panel_for_consult_has_no_actions(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, user_with_role(Role.CONSULTA, consult=(ticket.entity,)))
    page = detail(client, ticket)
    assert 'data-panel="assignment"' in page
    for action in ("take", "assign", "escalate"):
        assert f'data-action="{action}"' not in page


def test_tkt03_assign_form_lists_only_people_available_today(desk: Desk, client: Client) -> None:
    AbsenceFactory.create(
        staff_member=desk.peer.staff_member, start_date=NOW.date(), end_date=NOW.date()
    )
    ticket = desk.new_ticket()
    login_verified(client, desk.coordinator)
    page = detail(client, ticket)
    assert "Ana Agente" in page
    assert "Pedro Par" not in page


def test_tkt03_agent_options_lists_only_available_people(desk: Desk, client: Client) -> None:
    AbsenceFactory.create(
        staff_member=desk.peer.staff_member, start_date=NOW.date(), end_date=NOW.date()
    )
    login_verified(client, desk.coordinator)
    response = client.get(f"/tickets/agentes/?group={desk.n1.pk}", headers=HTMX)
    options = response.content.decode()
    assert f'value="{desk.agent.pk}"' in options
    assert f'value="{desk.peer.pk}"' not in options
    assert f'value="{desk.expert.pk}"' not in options


def test_tkt03_agent_options_forbidden_for_requester(desk: Desk, client: Client) -> None:
    login_verified(client, user_with_role(Role.SOLICITANTE))
    assert client.get(f"/tickets/agentes/?group={desk.n1.pk}").status_code == 403


def test_tkt03_assignment_history_is_shown(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.coordinator)
    client.post(
        f"/tickets/{ticket.number}/escalar/",
        {
            "to_group": desk.n2.pk,
            "user": desk.expert.pk,
            "reason": "Falla de la aplicación",
            "version": ticket.version,
        },
    )
    page = detail(client, ticket)
    assert "Línea de tiempo" in page
    assert "data-assignment" in page
    assert "Escalar" in page
    assert "Falla de la aplicación" in page
    assert "Elena Experta" in page


def test_tkt03_assign_view_assigns(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.coordinator)
    response = client.post(
        f"/tickets/{ticket.number}/asignar/",
        {"group": desk.n1.pk, "user": desk.peer.pk, "version": ticket.version},
    )
    assert response.status_code == 302
    assert (fresh(ticket).status, fresh(ticket).assignee) == (S.ASSIGNED, desk.peer)


def test_tkt03_escalate_view_without_reason_changes_nothing(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    response = client.post(
        f"/tickets/{ticket.number}/escalar/",
        {"to_group": desk.n2.pk, "reason": "", "version": ticket.version},
        follow=True,
    )
    assert "Motivo del escalamiento" in response.content.decode()
    assert fresh(ticket).group == desk.n1


def test_tkt03_agent_cannot_post_escalation_to_lower_group(desk: Desk, client: Client) -> None:
    ticket = desk.new_ticket()
    login_verified(client, desk.coordinator)
    client.post(
        f"/tickets/{ticket.number}/escalar/",
        {"to_group": desk.n2.pk, "user": desk.expert.pk, "reason": "N2", "version": 1},
    )
    client.logout()
    login_verified(client, desk.expert)
    escalated = fresh(ticket)
    client.post(
        f"/tickets/{ticket.number}/escalar/",
        {"to_group": desk.n1.pk, "reason": "Devolver", "version": escalated.version},
    )
    assert fresh(ticket).group == desk.n2  # N1 is not offered to an N2 agent


# --- Where the user lands after the action (T45) --------------------------------------------


def test_tkt03_agent_escalating_away_lands_on_list_with_message(desk: Desk, client: Client) -> None:
    """TKT-03 (T45): the N1 agent escalates to N2 without agent and no longer sees the
    ticket, so they go to the list instead of a 404 record."""
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    data = {"to_group": desk.n2.pk, "reason": "Requiere N2", "version": ticket.version}
    response = client.post(f"/tickets/{ticket.number}/escalar/", data)
    assert response.status_code == 302
    assert response["Location"] == "/tickets/"
    page = client.get(response["Location"])
    assert page.status_code == 200
    expected = f"Ticket {ticket.number} escalado a Aplicaciones N2. Ya no está en tus grupos."
    assert expected in page.content.decode()
    assert fresh(ticket).group == desk.n2


def test_tkt03_htmx_escalation_away_uses_hx_redirect(desk: Desk, client: Client) -> None:
    """TKT-03 (T45): the same case from htmx navigates with HX-Redirect."""
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    data = {"to_group": desk.n2.pk, "reason": "Requiere N2", "version": ticket.version}
    response = client.post(f"/tickets/{ticket.number}/escalar/", data, headers=HTMX)
    assert response.status_code == 204
    assert response["HX-Redirect"] == "/tickets/"


def test_tkt03_escalation_still_visible_returns_to_record(desk: Desk, client: Client) -> None:
    """TKT-03 (T45): who still sees the ticket goes back to its record."""
    ticket = desk.new_ticket()
    login_verified(client, desk.coordinator)
    data = {"to_group": desk.n2.pk, "reason": "Requiere N2", "version": ticket.version}
    response = client.post(f"/tickets/{ticket.number}/escalar/", data)
    assert response.status_code == 302
    assert response["Location"] == f"/tickets/{ticket.number}/"


def test_tkt03_detail_still_404_after_escalating_away(desk: Desk, client: Client) -> None:
    """TKT-03, TKT-02 (T45): visibility and IDOR protection are unchanged."""
    ticket = desk.new_ticket()
    login_verified(client, desk.agent)
    data = {"to_group": desk.n2.pk, "reason": "Requiere N2", "version": ticket.version}
    client.post(f"/tickets/{ticket.number}/escalar/", data)
    assert client.get(f"/tickets/{ticket.number}/").status_code == 404
