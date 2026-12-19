"""TKT-04, TKT-02, TKT-06, TKT-11: the record's forms (thin views over the services)."""

from __future__ import annotations

import re
from unittest.mock import MagicMock

from django.contrib.messages import get_messages
from django.test import Client

from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import Category, Impact, Priority, Urgency
from apps.core.permissions import Role
from apps.tickets.models import MessageKind, TicketMessage, TicketStatus
from apps.tickets.tests.conftest import Thread
from apps.tickets.tests.factories import user_with_role

S = TicketStatus


def url(thread: Thread, action: str = "") -> str:
    return f"/tickets/{thread.ticket.number}/{action}"


def page_for(client: Client, thread: Thread) -> str:
    return client.get(url(thread)).content.decode()


def buttons(page: str) -> list[str]:
    return re.findall(r'data-transition="([a-z_]+)"', page)


def test_tkt04_script_body_is_escaped(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.desk.agent)
    response = client.post(
        url(thread, "mensajes/"),
        {
            "kind": "public",
            "body": "<script>alert('x')</script>\nsegunda",
            "version": thread.ticket.version,
        },
    )
    assert response.status_code == 302
    page = page_for(client, thread)
    assert "<script>alert('x')</script>" not in page
    assert "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;<br>segunda" in page


def test_tkt04_staff_default_is_internal_note_and_requester_only_public(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.desk.agent)
    page = page_for(client, thread)
    assert re.search(r'value="internal"[^>]*checked', page)
    assert "Respuesta pública" in page and "Nota interna" in page

    owner = Client()
    login_verified(owner, thread.owner)
    page = page_for(owner, thread)
    assert 'value="internal"' not in page
    assert 'name="time_spent"' not in page
    assert 'name="kind" value="public"' in page


def test_tkt04_requester_cannot_post_an_internal_note(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.owner)
    version = thread.ticket.version
    client.post(url(thread, "mensajes/"), {"kind": "internal", "body": "x", "version": version})
    assert not TicketMessage.objects.exists()
    client.post(url(thread, "mensajes/"), {"kind": "public", "body": "Hola", "version": version})
    assert TicketMessage.objects.get().kind == MessageKind.PUBLIC


def test_tkt04_consulta_is_read_only(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.consulta)
    page = page_for(client, thread)
    assert 'data-form="message"' not in page
    assert buttons(page) == []
    assert 'data-action="classify"' not in page
    assert 'data-action="force-priority"' not in page
    data = {"kind": "public", "body": "x", "version": thread.ticket.version}
    assert client.post(url(thread, "mensajes/"), data).status_code == 403


def test_tkt06_status_buttons_match_allowed_transitions_by_role(
    thread: Thread, client: Client
) -> None:
    expected = {
        thread.desk.agent: ["on_hold", "resolved"],
        thread.desk.peer: [],
        thread.desk.coordinator: ["on_hold", "resolved", "cancelled"],
        thread.desk.admin: ["on_hold", "resolved", "cancelled"],
        thread.owner: [],
    }
    for user, targets in expected.items():
        browser = Client()
        login_verified(browser, user)
        assert buttons(page_for(browser, thread)) == targets, user


def test_tkt02_force_priority_button_and_403_for_agent(thread: Thread, client: Client) -> None:
    login_verified(client, thread.desk.agent)
    assert 'data-action="force-priority"' not in page_for(client, thread)
    assert 'data-action="classify"' in page_for(client, thread)
    data = {"priority": Priority.P1, "justification": "x", "version": thread.ticket.version}
    assert client.post(url(thread, "prioridad/"), data).status_code == 403

    coordinator = Client()
    login_verified(coordinator, thread.desk.coordinator)
    assert 'data-action="force-priority"' in page_for(coordinator, thread)
    coordinator.post(url(thread, "prioridad/"), data)
    thread.ticket.refresh_from_db()
    assert (thread.ticket.priority, thread.ticket.priority_overridden) == (Priority.P1, True)


def test_tkt02_classification_view(thread: Thread, client: Client) -> None:
    login_verified(client, thread.desk.agent)
    data = {"impact": Impact.HIGH, "urgency": Urgency.MEDIUM, "version": thread.ticket.version}
    response = client.post(url(thread, "clasificacion/"), data)
    assert response.status_code == 302
    thread.ticket.refresh_from_db()
    assert thread.ticket.priority == Priority.P2


def test_tkt06_resolve_view_without_note_fails_and_keeps_the_form(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.desk.agent)
    data = {
        "to_status": "resolved",
        "category": thread.desk.world.category.pk,
        "closure_code": "",
        "resolution_note": "Nota de prueba",
        "version": thread.ticket.version,
    }
    response = client.post(url(thread, "estado/"), data, follow=True)
    page = response.content.decode()
    assert "Seleccione el código de cierre." in page
    assert "Nota de prueba" in page  # what the user wrote comes back
    thread.ticket.refresh_from_db()
    assert thread.ticket.status == S.IN_PROGRESS


NO_CATEGORIES = (
    "No hay categorías configuradas. Pide al Administrador que registre el catálogo de servicios."
)


def resolve_form(page: str) -> str:
    match = re.search(r'<form id="form-estado-resolved".*?</form>', page, re.S)
    assert match is not None
    return match.group(0)


def test_tkt06_resolve_form_lists_categories_when_there_are(thread: Thread, client: Client) -> None:
    login_verified(client, thread.desk.agent)
    form = resolve_form(page_for(client, thread))
    assert 'name="category"' in form
    assert NO_CATEGORIES not in form
    assert re.search(r'<button type="submit" class="btn btn-primary">', form)


def test_tkt06_resolve_form_without_categories_explains_and_cannot_be_sent(
    thread: Thread, client: Client
) -> None:
    Category.objects.update(is_active=False)
    login_verified(client, thread.desk.agent)
    form = resolve_form(page_for(client, thread))
    assert NO_CATEGORIES in form
    assert 'name="category"' not in form
    assert re.search(r'<button type="submit" class="btn btn-primary" disabled', form)


def test_tkt06_resolve_post_without_categories_fails_and_saves_nothing(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    category = thread.desk.world.category
    Category.objects.update(is_active=False)
    messages_before = TicketMessage.objects.filter(ticket=thread.ticket).count()
    login_verified(client, thread.desk.agent)
    for posted in ("", category.pk):  # an empty choice and a forged one
        data = {
            "to_status": "resolved",
            "category": posted,
            "closure_code": thread.desk.world.resolve_code.pk,
            "resolution_note": "Nota de prueba",
            "version": thread.ticket.version,
        }
        page = client.post(url(thread, "estado/"), data, follow=True).content.decode()
        assert f"Categoría: {NO_CATEGORIES}" in page, posted
    thread.ticket.refresh_from_db()
    assert thread.ticket.status == S.IN_PROGRESS
    assert TicketMessage.objects.filter(ticket=thread.ticket).count() == messages_before
    mocked_reply_email.delay.assert_not_called()


def test_tkt11_stale_version_keeps_the_draft_and_saves_nothing(
    thread: Thread, mocked_reply_email: MagicMock, client: Client
) -> None:
    login_verified(client, thread.desk.agent)
    stale = thread.ticket.version - 1
    response = client.post(
        url(thread, "mensajes/"),
        {"kind": "internal", "body": "Mi texto largo", "version": stale},
        follow=True,
    )
    page = response.content.decode()
    assert "Otra persona modificó este ticket" in page
    assert "Mi texto largo" in page
    assert not TicketMessage.objects.exists()
    for action, data in (
        ("clasificacion/", {"impact": Impact.HIGH, "urgency": Urgency.HIGH}),
        ("estado/", {"to_status": "on_hold", "reason": "Esperando"}),
    ):
        response = client.post(url(thread, action), {**data, "version": stale})
        texts = [str(m) for m in get_messages(response.wsgi_request)]
        assert any("Otra persona modificó" in text for text in texts), action
    thread.ticket.refresh_from_db()
    assert thread.ticket.status == S.IN_PROGRESS
    assert thread.ticket.impact == Impact.LOW


def test_tkt04_other_requester_gets_404(thread: Thread, client: Client) -> None:
    other = user_with_role(Role.SOLICITANTE, entity=thread.owner.entity)
    login_verified(client, other)
    assert client.get(url(thread)).status_code == 404
    data = {"kind": "public", "body": "x", "version": thread.ticket.version}
    assert client.post(url(thread, "mensajes/"), data).status_code == 404
