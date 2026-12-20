"""TKT-12: the "Editar" button of the record, its htmx form and the readable timeline."""

from __future__ import annotations

import re
from typing import Any

import pytest
from django.test import Client

from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import Impact, Urgency
from apps.catalog.tests.factories import CategoryFactory
from apps.tickets.models import Channel, Ticket
from apps.tickets.tests.conftest import Thread

HTMX = {"HX-Request": "true"}


def url(ticket: Ticket, action: str = "") -> str:
    return f"/tickets/{ticket.number}/{action}"


def form_data(ticket: Ticket, **overrides: Any) -> dict[str, Any]:
    """What the edition form posts for ``ticket`` unchanged (level-1 category)."""
    data: dict[str, Any] = {
        "subject": ticket.subject,
        "description": ticket.description,
        "ticket_type": ticket.ticket_type_id,
        "requester": ticket.requester_id,
        "service": ticket.category.service_id if ticket.category else "",
        "category": ticket.category_id or "",
        "subcategory": "",
        "impact": ticket.impact,
        "urgency": ticket.urgency,
        "channel": ticket.channel,
        "version": ticket.version,
    }
    return data | overrides


@pytest.mark.parametrize(
    ("who", "visible"),
    [
        ("agent", True),
        ("coordinator", True),
        ("admin", True),
        ("owner", False),
        ("consulta", False),
    ],
)
def test_tkt12_edit_button_follows_the_permission(
    thread: Thread, client: Client, who: str, visible: bool
) -> None:
    users = {
        "agent": thread.desk.agent,
        "coordinator": thread.desk.coordinator,
        "admin": thread.desk.admin,
        "owner": thread.owner,
        "consulta": thread.consulta,
    }
    login_verified(client, users[who])
    page = client.get(url(thread.ticket)).content.decode()
    assert ('data-action="edit"' in page) is visible


def test_tkt12_edit_form_is_an_htmx_fragment(thread: Thread, client: Client) -> None:
    login_verified(client, thread.desk.agent)
    response = client.get(url(thread.ticket, "editar/"), headers=HTMX)
    assert response.status_code == 200
    page = response.content.decode()
    assert 'data-form="edit"' in page and "<html" not in page
    assert f'value="{thread.ticket.version}"' in page
    assert thread.ticket.subject in page and 'id="edit_subcategory"' in page


def test_tkt12_without_javascript_the_record_opens_the_form(thread: Thread, client: Client) -> None:
    login_verified(client, thread.desk.agent)
    response = client.get(url(thread.ticket, "editar/"))
    assert response.status_code == 302 and response["Location"].endswith("?editar=1")
    page = client.get(response["Location"]).content.decode()
    assert 'data-form="edit"' in page


def test_tkt12_requester_cannot_open_or_post_the_form(thread: Thread, client: Client) -> None:
    login_verified(client, thread.owner)
    assert client.get(url(thread.ticket, "editar/"), headers=HTMX).status_code == 403
    data = form_data(thread.ticket, subject="Cambio del solicitante")
    assert client.post(url(thread.ticket, "editar/"), data).status_code == 403
    thread.ticket.refresh_from_db()
    assert thread.ticket.subject != "Cambio del solicitante"


def test_tkt12_saved_edition_shows_readable_changes_in_the_timeline(
    thread: Thread, client: Client
) -> None:
    ticket = thread.ticket
    previous = ticket.description
    service = ticket.category.service  # type: ignore[union-attr]
    old_category = str(ticket.category)
    firma = CategoryFactory.create(service=service, name="Firma digital")
    login_verified(client, thread.desk.agent)
    data = form_data(
        ticket,
        subject="Error al firmar documentos",
        description="La firma digital rechaza los documentos.",
        category=firma.pk,
        impact=Impact.MEDIUM,
        urgency=Urgency.HIGH,
        channel=Channel.PHONE,
    )
    response = client.post(url(ticket, "editar/"), data, follow=True)
    page = response.content.decode()
    assert "Datos del ticket guardados" in page
    ticket.refresh_from_db()
    assert (ticket.subject, ticket.category_id, ticket.channel) == (
        "Error al firmar documentos",
        firma.pk,
        Channel.PHONE,
    )
    assert f"Categoría: {old_category} → <strong>{firma}</strong>" in page
    assert "Canal: Portal web → <strong>Teléfono</strong>" in page
    assert (
        "Asunto: No carga el módulo de nómina → <strong>Error al firmar documentos</strong>" in page
    )
    description = re.search(r'data-event="description".*?</li>', page, re.S)
    assert description is not None
    assert "Descripción editada" in description.group(0)
    assert "<details" in description.group(0) and previous in description.group(0)


def test_tkt12_invalid_form_keeps_what_was_written(thread: Thread, client: Client) -> None:
    login_verified(client, thread.desk.agent)
    data = form_data(thread.ticket, subject="", description="Mi descripción a medias")
    response = client.post(url(thread.ticket, "editar/"), data, follow=True)
    page = response.content.decode()
    assert 'data-form="edit"' in page and "Mi descripción a medias" in page
    thread.ticket.refresh_from_db()
    assert thread.ticket.description != "Mi descripción a medias"


def test_tkt12_category_options_empty_the_edition_subcategory(
    thread: Thread, client: Client
) -> None:
    login_verified(client, thread.desk.agent)
    service = thread.ticket.category.service_id  # type: ignore[union-attr]
    page = client.get(
        "/tickets/nuevo/categorias/", {"service": service, "target": "edit_subcategory"}
    ).content.decode()
    assert '<select id="edit_subcategory" hx-swap-oob="innerHTML">' in page
    other = client.get(
        "/tickets/nuevo/categorias/", {"service": service, "target": "x"}
    ).content.decode()
    assert '<select id="id_subcategory"' in other
