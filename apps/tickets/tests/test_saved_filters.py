"""TKT-08: own saved filters of the ticket list: save, apply and delete, isolated per user."""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any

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


# --- What the screen really sends (regression: only the search text was saved) -------------


class FormsParser(HTMLParser):
    """Forms of a page as a browser with JavaScript sees them: ``<noscript>`` content is
    text, not controls. Collects each form's attributes and its named controls."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._form: dict[str, Any] | None = None
        self._select: str | None = None
        self._noscript = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if tag == "noscript":
            self._noscript += 1
        if self._noscript:
            return
        if tag == "form":
            self._form = {"attrs": attributes, "fields": {}}
            self.forms.append(self._form)
        elif self._form is not None and tag == "input" and attributes.get("name"):
            if attributes.get("type") not in ("submit", "button"):
                self._form["fields"][attributes["name"]] = attributes.get("value", "")
        elif self._form is not None and tag == "select" and attributes.get("name"):
            self._select = attributes["name"]
            self._form["fields"][self._select] = ""
        elif self._select and tag == "option" and "selected" in attributes:
            assert self._form is not None
            self._form["fields"][self._select] = attributes.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "noscript":
            self._noscript -= 1
        elif tag == "form":
            self._form = None
        elif tag == "select":
            self._select = None


def _forms(html: str) -> list[dict[str, Any]]:
    parser = FormsParser()
    parser.feed(html)
    return parser.forms


def _screen_save(client: Client, opened: str, chosen: dict[str, str], name: str) -> Any:
    """Open ``opened``, choose ``chosen`` in the filter row (htmx replaces only the table,
    so no form is re-rendered) and press "Guardar filtros" as the browser would."""
    forms = _forms(client.get(opened).content.decode())
    # The filter row (htmx GET), not the global search of the top bar.
    [filters] = [f for f in forms if f["attrs"].get("hx-get") == URL]
    filters["fields"].update(chosen)  # the user's choices live in the page's controls
    [save] = [
        f
        for f in forms
        if SAVE_URL in (f["attrs"].get("hx-post", ""), f["attrs"].get("action", ""))
    ]
    data = dict(save["fields"])
    include = save["attrs"].get("hx-include", "")
    if include:  # htmx adds the values of the included form at the moment of the click
        [included] = [f for f in forms if f["attrs"].get("id") == include.lstrip("#")]
        data = {**included["fields"], **data}
    data["name"] = name
    url = save["attrs"].get("hx-post") or save["attrs"]["action"]
    headers = {"HX-Request": "true"} if save["attrs"].get("hx-post") else {}
    return client.post(url, data, headers=headers)


def test_tkt08_screen_saves_search_and_every_select(world: TicketWorld, client: Client) -> None:
    """Chosen after opening the page: two selects, the search and the other selects."""
    login_verified(client, user_with_role(Role.COORDINADOR))
    group = world.group
    chosen = {
        "q": "nomina",
        "status": "assigned",
        "priority": "P4",
        "type": str(world.new_ticket().ticket_type_id),
        "group": str(group.pk),
        "entity": str(world.requester.entity_id),
        "assignee": str(world.agent.pk),
    }
    _screen_save(client, "/tickets/?view=all", chosen, "Todo")
    assert SavedFilter.objects.get().query == {"view": "all", **chosen}


def test_tkt08_screen_saves_values_changed_after_a_search_from_the_top_bar(
    world: TicketWorld, client: Client
) -> None:
    """The reported case: opened from the global search (q in the URL), then two selects."""
    login_verified(client, user_with_role(Role.COORDINADOR))
    chosen = {"q": "nomina", "status": "assigned", "priority": "P4"}
    _screen_save(client, "/tickets/?view=all&q=nomina", chosen, "Desde la barra")
    assert SavedFilter.objects.get().query == {"view": "all", **chosen}


def test_tkt08_htmx_save_navigates_to_the_saved_filter(world: TicketWorld, client: Client) -> None:
    """htmx posts the form: a full navigation (HX-Redirect) reloads controls and messages."""
    login_verified(client, user_with_role(Role.AGENTE))
    response = client.post(
        SAVE_URL, {"name": "P1", "view": "due", "priority": "P1"}, headers={"HX-Request": "true"}
    )
    assert response.status_code == 204
    assert response["HX-Redirect"] == "/tickets/?view=due&priority=P1"
    invalid = client.post(SAVE_URL, {"name": "", "view": "due"}, headers={"HX-Request": "true"})
    assert invalid["HX-Redirect"] == "/tickets/?view=due"


def test_tkt08_without_javascript_the_page_copy_is_sent(world: TicketWorld, client: Client) -> None:
    """Without JavaScript each filter change reloads the page; the save form carries that
    page's filters inside <noscript>, which a browser with JavaScript ignores."""
    login_verified(client, user_with_role(Role.AGENTE))
    html = client.get(f"{URL}?view=due&priority=P1&q=red").content.decode()
    noscript = html.split("<noscript>", 1)[1].split("</noscript>", 1)[0]
    for name, value in (("view", "due"), ("q", "red"), ("priority", "P1")):
        assert f'<input type="hidden" name="{name}" value="{value}">' in noscript
