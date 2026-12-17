"""TKT-08 end to end: save the filters chosen on /tickets/, clear them, apply the saved one."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import Page, expect
from pytest_django.live_server_helper import LiveServer

from apps.core.permissions import Role
from apps.tickets.models import SavedFilter, TicketStatus
from apps.tickets.tests.factories import TicketWorld, load_itil_defaults

pytestmark = pytest.mark.e2e

ROWS = "#tabla-tickets [data-ticket-row]"
CLEAR = "#limpiar-filtros-tickets [data-clear-filters]"


def test_tkt08_saved_filter_keeps_search_and_selects(
    page: Page,
    live_server: LiveServer,
    make_role_user: Callable[..., Any],
    login_as: Callable[[Any], None],
) -> None:
    load_itil_defaults()
    world = TicketWorld.build()
    world.move(world.new_ticket(), TicketStatus.ASSIGNED, group=world.group, assignee=world.agent)
    world.new_ticket()  # same subject and priority, but Nuevo
    world.move(
        world.new_ticket(subject="Impresora sin tóner"),
        TicketStatus.ASSIGNED,
        group=world.group,
        assignee=world.agent,
    )
    user = make_role_user(Role.COORDINADOR)
    login_as(user)

    page.goto(f"{live_server.url}/tickets/?view=all")
    expect(page.locator(ROWS)).to_have_count(3)
    expect(page.locator(CLEAR)).to_have_count(0)  # no filter yet

    # Two selects and a text: each change replaces only the table (htmx).
    page.select_option("#id_priority", "P4")
    page.select_option("#id_status", TicketStatus.ASSIGNED)
    page.fill("#id_q", "nomina")
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.locator(CLEAR)).to_be_visible()  # appeared without reloading (out of band)

    page.fill("[data-saved-filters] input[name=name]", "Asignados de nómina")
    with page.expect_request(lambda r: r.method == "POST" and "/tickets/filtros/" in r.url) as sent:
        page.get_by_role("button", name="Guardar filtros").click()
    # HX-Redirect: the browser lands on the saved filter, with the success message.
    expect(page).to_have_url(
        f"{live_server.url}/tickets/?view=all&q=nomina&status={TicketStatus.ASSIGNED}&priority=P4"
    )
    expect(page.get_by_text("Filtro «Asignados de nómina» guardado")).to_be_visible()
    posted = parse_qs(sent.value.post_data or "")
    assert {key: values[-1] for key, values in posted.items() if key != "csrfmiddlewaretoken"} == {
        "view": "all",
        "q": "nomina",
        "status": TicketStatus.ASSIGNED,
        "priority": "P4",
        "name": "Asignados de nómina",
    }
    saved = SavedFilter.objects.get(user=user)
    assert saved.query == {
        "view": "all",
        "q": "nomina",
        "status": TicketStatus.ASSIGNED,
        "priority": "P4",
    }

    # Clear the filters: same tab, empty controls, every ticket.
    page.locator(CLEAR).click()
    expect(page).to_have_url(f"{live_server.url}/tickets/?view=all")
    expect(page.locator("#id_q")).to_have_value("")
    expect(page.locator("#id_priority")).to_have_value("")
    expect(page.locator("#id_status")).to_have_value("")
    expect(page.locator(ROWS)).to_have_count(3)
    expect(page.locator(CLEAR)).to_have_count(0)

    # Apply the saved filter: the three values come back, in the controls and in the table.
    page.get_by_role("button", name="Filtros guardados").click()
    page.get_by_role("link", name="Asignados de nómina").click()
    expect(page.locator("#id_q")).to_have_value("nomina")
    expect(page.locator("#id_priority")).to_have_value("P4")
    expect(page.locator("#id_status")).to_have_value(TicketStatus.ASSIGNED)
    expect(page.locator(ROWS)).to_have_count(1)
    expect(page.locator(ROWS)).to_contain_text("No carga el módulo de nómina")
