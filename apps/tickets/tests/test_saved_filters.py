"""TKT-08: own saved filters of the ticket list: save, apply and delete, isolated per user."""

from __future__ import annotations

import pytest
from django.db import IntegrityError
from django.http import Http404
from django.test import Client

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core.exceptions import BusinessRuleViolation
from apps.core.permissions import Role, can
from apps.tickets.models import SavedFilter
from apps.tickets.rules import SAVE_FILTERS
from apps.tickets.selectors import saved_filters_for
from apps.tickets.services import delete_filter, save_filter
from apps.tickets.tests.factories import TicketWorld, user_with_role

URL = "/tickets/"
SAVE_URL = "/tickets/filtros/"


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.ADMINISTRADOR, True),
        (Role.COORDINADOR, True),
        (Role.AGENTE, True),
        (Role.CONSULTA, True),
        (Role.SOLICITANTE, False),
    ],
)
def test_tkt08_who_saves_filters(world: TicketWorld, role: str, allowed: bool) -> None:
    assert can(user_with_role(role), SAVE_FILTERS) is allowed


def test_tkt08_save_keeps_only_list_parameters(world: TicketWorld) -> None:
    agent = user_with_role(Role.AGENTE)
    saved = save_filter(
        user=agent,
        name="  Mis   P1  ",
        query={"view": "due", "priority": "P1", "page": "3", "csrfmiddlewaretoken": "x", "q": ""},
    )
    assert saved.name == "Mis P1"
    assert saved.query == {"view": "due", "priority": "P1"}


def test_tkt08_same_name_overwrites_the_users_filter(world: TicketWorld) -> None:
    agent = user_with_role(Role.AGENTE)
    save_filter(user=agent, name="Red", query={"priority": "P1"})
    save_filter(user=agent, name="Red", query={"priority": "P2"})
    assert list(SavedFilter.objects.filter(user=agent).values_list("query", flat=True)) == [
        {"priority": "P2"}
    ]


@pytest.mark.parametrize("name", ["", "   ", "x" * 61])
def test_tkt08_invalid_name_is_rejected(world: TicketWorld, name: str) -> None:
    with pytest.raises(BusinessRuleViolation):
        save_filter(user=user_with_role(Role.AGENTE), name=name, query={})


def test_tkt08_unique_per_user_and_name_in_the_database(world: TicketWorld) -> None:
    agent = user_with_role(Role.AGENTE)
    SavedFilter.objects.create(user=agent, name="Red", query={})
    SavedFilter.objects.create(user=user_with_role(Role.AGENTE), name="Red", query={})
    with pytest.raises(IntegrityError):
        SavedFilter.objects.create(user=agent, name="Red", query={})


def test_tkt08_filters_are_isolated_per_user(world: TicketWorld) -> None:
    ana, luis = user_with_role(Role.AGENTE), user_with_role(Role.AGENTE)
    mine = save_filter(user=ana, name="Mío", query={"view": "due"})
    save_filter(user=luis, name="De Luis", query={"view": "breached"})
    assert list(saved_filters_for(ana)) == [mine]
    with pytest.raises(Http404):
        delete_filter(user=luis, pk=mine.pk)
    assert SavedFilter.objects.filter(pk=mine.pk).exists()


def test_tkt08_save_apply_and_delete_from_the_screen(world: TicketWorld, client: Client) -> None:
    agent = user_with_role(Role.AGENTE)
    other = user_with_role(Role.AGENTE)
    foreign = save_filter(user=other, name="Ajeno", query={"view": "all"})
    login_verified(client, agent)

    response = client.post(
        SAVE_URL, {"name": "Urgentes", "view": "due", "priority": "P1", "page": "2"}
    )
    assert response.status_code == 302
    assert response["Location"] == "/tickets/?view=due&priority=P1"  # applied right away

    html = client.get(URL).content.decode()
    assert "Urgentes" in html and 'href="/tickets/?view=due&amp;priority=P1"' in html
    assert "Ajeno" not in html

    saved = SavedFilter.objects.get(user=agent)
    assert client.post(f"/tickets/filtros/{foreign.pk}/eliminar/").status_code == 404
    assert SavedFilter.objects.filter(pk=foreign.pk).exists()
    assert client.post(f"/tickets/filtros/{saved.pk}/eliminar/").status_code == 302
    assert not SavedFilter.objects.filter(pk=saved.pk).exists()


def test_tkt08_save_without_name_shows_an_error(world: TicketWorld, client: Client) -> None:
    login_verified(client, user_with_role(Role.AGENTE))
    response = client.post(SAVE_URL, {"name": "", "view": "due"}, follow=True)
    assert "Escriba un nombre" in response.content.decode()
    assert not SavedFilter.objects.exists()


def test_tkt08_requester_cannot_save_filters(world: TicketWorld, client: Client) -> None:
    login_verified(client, UserFactory.create(role=Role.SOLICITANTE))
    assert client.post(SAVE_URL, {"name": "x", "view": "requests"}).status_code == 403
    assert not SavedFilter.objects.exists()


def test_tkt08_saved_filter_views_accept_only_post(world: TicketWorld, client: Client) -> None:
    login_verified(client, user_with_role(Role.AGENTE))
    assert client.get(SAVE_URL).status_code == 405
