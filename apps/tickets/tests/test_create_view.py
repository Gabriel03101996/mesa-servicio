"""TKT-01, TKT-02: the one-screen new ticket form (spec 6.4) and its htmx helpers."""

from __future__ import annotations

from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import Contact
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import Impact, Priority, SLAPolicy, TicketType, Urgency
from apps.catalog.tests.factories import CategoryFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role
from apps.staff.tests.factories import CategoryRoutingFactory
from apps.tickets.models import Channel, Ticket
from apps.tickets.tests.factories import TicketWorld, user_with_role

NEW_URL = "/tickets/nuevo/"


@pytest.fixture
def agent_client(world: TicketWorld, client: Client) -> Client:
    return login_verified(client, user_with_role(Role.AGENTE))


def _payload(world: TicketWorld, **extra: Any) -> dict[str, Any]:
    data = {
        "requester": world.requester.pk,
        "ticket_type": TicketType.objects.get(prefix="INC").pk,
        "subject": "No carga el módulo de nómina",
        "description": "Desde esta mañana aparece un error.",
        "impact": Impact.HIGH,
        "urgency": Urgency.HIGH,
        "channel": Channel.PHONE,
    }
    data.update(extra)
    return {key: value for key, value in data.items() if value is not None}


def test_tkt01_agent_creates_ticket_and_lands_on_its_record(
    world: TicketWorld, agent_client: Client
) -> None:
    response = agent_client.post(NEW_URL, _payload(world), follow=True)
    ticket = Ticket.objects.get()
    assert response.redirect_chain == [(f"/tickets/{ticket.number}/", 302)]
    assert f"Ticket {ticket.number} creado" in response.content.decode()
    assert ticket.number.startswith("INC-")
    assert (ticket.priority, ticket.channel) == (Priority.P1, Channel.PHONE)
    assert ticket.requester == world.requester
    assert ticket.entity == world.requester.entity


def test_tkt01_agent_registers_a_new_requester(world: TicketWorld, agent_client: Client) -> None:
    entity = EntityFactory.create()
    payload = _payload(
        world,
        requester="",
        new_contact_email="Nueva.Persona@Entidad.gov.co",
        new_contact_name="Nueva Persona",
        new_contact_entity=entity.pk,
    )
    assert agent_client.post(NEW_URL, payload).status_code == 302
    ticket = Ticket.objects.get()
    assert ticket.requester.email == "nueva.persona@entidad.gov.co"
    assert ticket.entity == entity


def test_tkt01_duplicate_new_requester_email_shows_error(
    world: TicketWorld, agent_client: Client
) -> None:
    payload = _payload(
        world,
        requester="",
        new_contact_email=world.requester.email.upper(),
        new_contact_name="Repetido",
        new_contact_entity=world.requester.entity_id,
    )
    response = agent_client.post(NEW_URL, payload)
    assert response.status_code == 200
    assert "Ya existe un contacto con ese correo." in response.content.decode()
    assert not Ticket.objects.exists()
    assert Contact.objects.count() == 1


def test_tkt01_requester_is_required(world: TicketWorld, agent_client: Client) -> None:
    response = agent_client.post(NEW_URL, _payload(world, requester=""))
    assert response.status_code == 200
    assert "Busque el solicitante o registre uno nuevo" in response.content.decode()
    incomplete = _payload(world, requester="", new_contact_email="solo@correo.co")
    response = agent_client.post(NEW_URL, incomplete)
    assert "Este dato es obligatorio para registrar el solicitante." in response.content.decode()
    assert not Ticket.objects.exists()


def test_tkt01_category_cascade_sets_category_and_group(
    world: TicketWorld, agent_client: Client
) -> None:
    routing = CategoryRoutingFactory.create()
    parent = routing.category
    sub = CategoryFactory.create(service=parent.service, parent=parent)
    payload = _payload(world, service=parent.service_id, category=parent.pk, subcategory=sub.pk)
    assert agent_client.post(NEW_URL, payload).status_code == 302
    ticket = Ticket.objects.get()
    assert ticket.category == sub
    assert ticket.group == routing.group


def test_tkt01_subcategory_of_another_category_is_rejected(
    world: TicketWorld, agent_client: Client
) -> None:
    parent = CategoryFactory.create()
    stranger = CategoryFactory.create(
        service=parent.service, parent=CategoryFactory.create(service=parent.service)
    )
    payload = _payload(
        world, service=parent.service_id, category=parent.pk, subcategory=stranger.pk
    )
    assert agent_client.post(NEW_URL, payload).status_code == 200
    assert not Ticket.objects.exists()


def test_tkt01_domain_error_returns_to_the_form(world: TicketWorld, agent_client: Client) -> None:
    """A business rule from the service (here: no default SLA policy) keeps the form."""
    SLAPolicy.objects.update(is_active=False)
    response = agent_client.post(NEW_URL, _payload(world))
    assert response.status_code == 200
    assert "No hay una política de SLA por defecto activa." in response.content.decode()
    assert not Ticket.objects.exists()


# --- Solicitante: reduced form ---------------------------------------------------------------


def test_tkt01_requester_form_is_reduced(world: TicketWorld, client: Client) -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    login_verified(client, user)
    page = client.get(NEW_URL).content.decode()
    for present in ('name="ticket_type"', 'name="subject"', 'name="description"'):
        assert present in page
    for absent in ("impact", "urgency", "requester", "category", "channel", "new_contact"):
        assert f'name="{absent}' not in page

    payload = {
        "ticket_type": TicketType.objects.get(prefix="SS").pk,
        "subject": "Necesito acceso al reporte",
        "description": "Para el cierre del mes.",
        # Ignored: the Solicitante does not choose these.
        "impact": Impact.HIGH,
        "urgency": Urgency.HIGH,
        "channel": Channel.PHONE,
        "requester": world.requester.pk,
    }
    assert client.post(NEW_URL, payload).status_code == 302
    ticket = Ticket.objects.get()
    assert (ticket.impact, ticket.urgency) == (Impact.MEDIUM, Urgency.MEDIUM)
    assert ticket.priority == Priority.P3
    assert ticket.channel == Channel.WEB
    assert ticket.requester.user == user  # their Contact, created on the fly
    assert ticket.requester.email == user.email
    assert ticket.entity == user.entity
    # And they can open the ticket they just created.
    assert client.get(f"/tickets/{ticket.number}/").status_code == 200


def test_tkt01_requester_reuses_unlinked_contact_with_their_email(
    world: TicketWorld, client: Client
) -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    contact = ContactFactory.create(email=user.email, entity=user.entity)
    login_verified(client, user)
    payload = {
        "ticket_type": TicketType.objects.get(prefix="INC").pk,
        "subject": "Error",
        "description": "Detalle",
    }
    assert client.post(NEW_URL, payload).status_code == 302
    contact.refresh_from_db()
    assert contact.user == user
    assert Ticket.objects.get().requester == contact


# --- htmx helpers ----------------------------------------------------------------------------


def test_tkt02_priority_preview_follows_the_rule(world: TicketWorld, agent_client: Client) -> None:
    inc = TicketType.objects.get(prefix="INC")
    params: dict[str, str | int] = {
        "ticket_type": inc.pk,
        "impact": Impact.HIGH,
        "urgency": Urgency.HIGH,
    }
    assert "P1 Crítica" in agent_client.get("/tickets/nuevo/prioridad/", params).content.decode()

    request_type = TicketType.objects.get(prefix="SS")
    category = CategoryFactory.create(default_priority=Priority.P2)
    params = {
        "ticket_type": request_type.pk,
        "impact": Impact.LOW,
        "urgency": Urgency.LOW,
        "category": category.pk,
    }
    assert "P2 Alta" in agent_client.get("/tickets/nuevo/prioridad/", params).content.decode()

    empty = agent_client.get("/tickets/nuevo/prioridad/").content.decode()
    assert "Elija tipo, impacto y urgencia." in empty


def test_tkt01_contact_search_by_email_or_name(world: TicketWorld, agent_client: Client) -> None:
    ContactFactory.create(name="María Pérez", email="maria@alcaldia.gov.co")
    by_name = agent_client.get("/tickets/nuevo/contactos/", {"q": "maria"}).content.decode()
    assert "maria@alcaldia.gov.co" in by_name
    by_email = agent_client.get("/tickets/nuevo/contactos/", {"q": "alcaldia"}).content.decode()
    assert "María Pérez" in by_email
    none = agent_client.get("/tickets/nuevo/contactos/", {"q": "zzzz"}).content.decode()
    assert "No hay solicitantes que coincidan" in none


def test_tkt01_category_options_cascade(world: TicketWorld, agent_client: Client) -> None:
    parent = CategoryFactory.create(name="Liquidación")
    CategoryFactory.create(service=parent.service, parent=parent, name="Error de cálculo")
    CategoryFactory.create(service=parent.service, name="Inactiva", is_active=False)
    url = "/tickets/nuevo/categorias/"
    categories = agent_client.get(url, {"service": parent.service_id}).content.decode()
    assert "Liquidación" in categories
    assert "Inactiva" not in categories
    assert 'hx-swap-oob="innerHTML"' in categories  # subcategories are emptied
    subcategories = agent_client.get(url, {"category": parent.pk}).content.decode()
    assert "Error de cálculo" in subcategories


@pytest.mark.parametrize(
    "url", ["/tickets/nuevo/contactos/", "/tickets/nuevo/categorias/", "/tickets/nuevo/prioridad/"]
)
def test_tkt01_requester_cannot_use_staff_helpers(
    world: TicketWorld, client: Client, url: str
) -> None:
    login_verified(client, UserFactory.create(role=Role.SOLICITANTE))
    assert client.get(url, {"q": "contacto"}).status_code == 403


def test_tkt01_new_ticket_button_points_to_the_form(
    world: TicketWorld, agent_client: Client
) -> None:
    page = agent_client.get("/").content.decode()
    assert 'href="/tickets/nuevo/" class="btn btn-primary" data-new-ticket' in page
