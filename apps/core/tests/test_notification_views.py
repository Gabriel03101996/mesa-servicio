"""NOT-01: the bell (counter and menu), opening and marking, and /notificaciones/."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.core import notifications
from apps.core.models import Notification, NotificationEvent

pytestmark = pytest.mark.django_db

BOGOTA = ZoneInfo("America/Bogota")
NOW = dt.datetime(2026, 12, 18, 9, 30, tzinfo=BOGOTA)
HTMX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def notification_rules(isolated_rules: None) -> None:
    """The core conftest empties the rule registry; the bell needs its own rule."""
    notifications.register_rules()


def make_notifications(
    user: Any, count: int, prefix: str = "Aviso", **extra: Any
) -> list[Notification]:
    """``count`` notifications of ``user``, one minute apart; the last is the newest."""
    base = timezone.now() - dt.timedelta(hours=1)
    return [
        Notification.objects.create(
            recipient=user,
            event=NotificationEvent.TICKET_ASSIGNED,
            title=f"{prefix} {n}",
            url=f"/tickets/INC-2026-{n:06d}/",
            created_at=base + dt.timedelta(minutes=n),
            **extra,
        )
        for n in range(1, count + 1)
    ]


@pytest.fixture
def agent(make_user: Callable[..., Any]) -> Any:
    return make_user(full_name="Ana Agente")


@pytest.fixture
def other(make_user: Callable[..., Any]) -> Any:
    return make_user(full_name="Pedro Par")


@pytest.fixture
def agent_client(client: Client, agent: Any) -> Client:
    client.force_login(agent)
    return client


def test_not01_counter_shows_only_own_unread(agent_client: Client, agent: Any, other: Any) -> None:
    make_notifications(agent, 3)
    make_notifications(agent, 2, read_at=timezone.now())
    make_notifications(other, 4, prefix="Ajeno")
    response = agent_client.get(reverse("core:notification_count"), headers=HTMX)
    page = response.content.decode()
    assert response.status_code == 200
    assert 'data-unread="3"' in page
    assert "3 notificaciones sin leer" in page


def test_not01_counter_without_unread_has_no_badge(agent_client: Client) -> None:
    page = agent_client.get(reverse("core:notification_count")).content.decode()
    assert "data-unread" not in page
    assert "0 notificaciones sin leer" in page


def test_not01_menu_lists_the_latest_ten(agent_client: Client, agent: Any, other: Any) -> None:
    make_notifications(agent, 12)
    make_notifications(other, 1, prefix="Ajeno")
    page = agent_client.get(reverse("core:notification_menu"), headers=HTMX).content.decode()
    for n in range(3, 13):
        assert f">Aviso {n}<" in page
    assert ">Aviso 1<" not in page and ">Aviso 2<" not in page
    assert page.index(">Aviso 12<") < page.index(">Aviso 3<")  # newest first
    assert "No leída" in page  # spec 6.1 rule 3: text, not only style
    assert "Marcar todas como leídas" in page
    assert reverse("core:notification_list") in page
    assert "Ajeno" not in page


def test_not01_click_marks_as_read_and_opens_the_object(agent_client: Client, agent: Any) -> None:
    notification = make_notifications(agent, 1)[0]
    url = reverse("core:notification_open", args=[notification.pk])
    with time_machine.travel(NOW, tick=False):
        response = agent_client.post(url)
        notification.refresh_from_db()
        assert notification.read_at == NOW
    assert response.status_code == 302
    assert response["Location"] == "/tickets/INC-2026-000001/"
    # Opening it again keeps the first reading time.
    agent_client.post(url)
    notification.refresh_from_db()
    assert notification.read_at == NOW


def test_not01_open_requires_post(agent_client: Client, agent: Any) -> None:
    notification = make_notifications(agent, 1)[0]
    response = agent_client.get(reverse("core:notification_open", args=[notification.pk]))
    assert response.status_code == 405
    notification.refresh_from_db()
    assert notification.read_at is None


def test_not01_nobody_opens_or_marks_another_persons_notification(
    agent_client: Client, other: Any
) -> None:
    foreign = make_notifications(other, 1)[0]
    response = agent_client.post(reverse("core:notification_open", args=[foreign.pk]))
    assert response.status_code == 404
    foreign.refresh_from_db()
    assert foreign.read_at is None
    assert agent_client.post(reverse("core:notification_open", args=[999_999])).status_code == 404


def test_not01_mark_all_touches_only_own_notifications(
    agent_client: Client, agent: Any, other: Any
) -> None:
    make_notifications(agent, 3)
    make_notifications(other, 2)
    with time_machine.travel(NOW, tick=False):
        response = agent_client.post(reverse("core:notification_mark_all"))
        assert set(
            Notification.objects.filter(recipient=agent).values_list("read_at", flat=True)
        ) == {NOW}
    assert response.status_code == 302
    assert response["Location"] == reverse("core:notification_list")
    assert not Notification.objects.filter(recipient=other, read_at__isnull=False).exists()


def test_not01_mark_all_from_the_bell_redraws_menu_and_refreshes_counter(
    agent_client: Client, agent: Any
) -> None:
    make_notifications(agent, 2)
    response = agent_client.post(reverse("core:notification_mark_all"), headers=HTMX)
    assert response.status_code == 200
    assert response["HX-Trigger"] == "notifications-changed"
    page = response.content.decode()
    assert ">Aviso 2<" in page
    assert "No leída" not in page


def test_not01_list_is_paginated_and_shows_only_own(
    agent_client: Client, agent: Any, other: Any
) -> None:
    make_notifications(agent, 30)
    make_notifications(other, 1, prefix="Ajeno")
    first = agent_client.get(reverse("core:notification_list")).content.decode()
    assert ">Aviso 30<" in first and ">Aviso 6<" in first and ">Aviso 5<" not in first
    assert "Página 1 de 2" in first
    second = agent_client.get(reverse("core:notification_list") + "?page=2").content.decode()
    assert ">Aviso 5<" in second and ">Aviso 1<" in second and ">Aviso 6<" not in second
    assert "Ajeno" not in first + second


def test_not01_empty_list_explains_why(agent_client: Client) -> None:
    page = agent_client.get(reverse("core:notification_list")).content.decode()
    assert "No tiene notificaciones" in page


@pytest.mark.parametrize(
    "name", ["core:notification_list", "core:notification_count", "core:notification_menu"]
)
def test_not01_anonymous_goes_to_login(client: Client, name: str) -> None:
    response = client.get(reverse(name))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))


def test_not01_topbar_has_the_bell_polling_every_minute(agent_client: Client) -> None:
    page = agent_client.get(reverse("core:notification_list")).content.decode()
    assert 'hx-trigger="load, every 60s, notifications-changed from:body"' in page
    assert reverse("core:notification_count") in page
    assert reverse("core:notification_menu") in page
    assert reverse("profile") in page  # "Mi perfil" in the user menu


# --- CSRF (NOT-01 fix): the browser posts the token the page gave it ------------------------
# Django's test client skips CSRF checks unless ``enforce_csrf_checks=True``; these tests take
# the token from the HTML actually served, as the browser and htmx do.

POST_FORM = re.compile(r'<form\b[^>]*method="post"[^>]*>(.*?)</form>', re.DOTALL)
FORM_TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
HX_HEADERS_TOKEN = re.compile(r"hx-headers='\{\"X-CSRFToken\": \"([^\"]+)\"\}'")


def form_token(html: str, action: str) -> str:
    """The CSRF token of the POST form of ``html`` whose action is ``action``; "" if the form
    carries none (what the browser would send)."""
    for match in re.finditer(r'<form\b[^>]*action="([^"]+)"[^>]*>(.*?)</form>', html, re.DOTALL):
        if match.group(1) == action:
            token = FORM_TOKEN.search(match.group(2))
            return token.group(1) if token else ""
    raise AssertionError(f"No form posts to {action}")


@pytest.fixture
def csrf_client(agent: Any) -> Client:
    client = Client(enforce_csrf_checks=True)
    client.force_login(agent)
    return client


def test_not01_csrf_menu_item_opens_with_its_form_token(csrf_client: Client, agent: Any) -> None:
    notification = make_notifications(agent, 1)[0]
    menu = csrf_client.get(reverse("core:notification_menu"), headers=HTMX).content.decode()
    url = reverse("core:notification_open", args=[notification.pk])
    with time_machine.travel(NOW, tick=False):
        response = csrf_client.post(url, {"csrfmiddlewaretoken": form_token(menu, url)})
        notification.refresh_from_db()
        assert notification.read_at == NOW
    assert response.status_code == 302
    assert response["Location"] == "/tickets/INC-2026-000001/"


def test_not01_csrf_list_item_opens_with_its_form_token(csrf_client: Client, agent: Any) -> None:
    notification = make_notifications(agent, 1)[0]
    page = csrf_client.get(reverse("core:notification_list")).content.decode()
    url = reverse("core:notification_open", args=[notification.pk])
    response = csrf_client.post(url, {"csrfmiddlewaretoken": form_token(page, url)})
    assert response.status_code == 302
    assert response["Location"] == "/tickets/INC-2026-000001/"
    notification.refresh_from_db()
    assert notification.read_at is not None


def test_not01_csrf_every_post_form_carries_a_token(csrf_client: Client, agent: Any) -> None:
    make_notifications(agent, 3)
    menu = csrf_client.get(reverse("core:notification_menu"), headers=HTMX).content.decode()
    page = csrf_client.get(reverse("core:notification_list")).content.decode()
    for html in (menu, page):
        forms = POST_FORM.findall(html)
        assert len(forms) >= 4  # three notices and "Marcar todas como leídas"
        for body in forms:
            assert FORM_TOKEN.search(body), body


def test_not01_csrf_mark_all_from_bell_with_htmx_header(csrf_client: Client, agent: Any) -> None:
    """htmx sends the token of ``hx-headers`` on the page's <body> (base.html)."""
    make_notifications(agent, 2)
    page = csrf_client.get(reverse("core:notification_list")).content.decode()
    header_token = HX_HEADERS_TOKEN.search(page)
    assert header_token is not None
    response = csrf_client.post(
        reverse("core:notification_mark_all"),
        headers={**HTMX, "X-CSRFToken": header_token.group(1)},
    )
    assert response.status_code == 200
    assert response["HX-Trigger"] == "notifications-changed"
    assert not Notification.objects.filter(recipient=agent, read_at__isnull=True).exists()


def test_not01_csrf_mark_all_from_bell_with_form_token(csrf_client: Client, agent: Any) -> None:
    make_notifications(agent, 2)
    menu = csrf_client.get(reverse("core:notification_menu"), headers=HTMX).content.decode()
    url = reverse("core:notification_mark_all")
    response = csrf_client.post(url, {"csrfmiddlewaretoken": form_token(menu, url)}, headers=HTMX)
    assert response.status_code == 200
    assert not Notification.objects.filter(recipient=agent, read_at__isnull=True).exists()


def test_not01_csrf_mark_all_from_list_page(csrf_client: Client, agent: Any) -> None:
    make_notifications(agent, 2)
    page = csrf_client.get(reverse("core:notification_list")).content.decode()
    url = reverse("core:notification_mark_all")
    response = csrf_client.post(url, {"csrfmiddlewaretoken": form_token(page, url)})
    assert response.status_code == 302
    assert not Notification.objects.filter(recipient=agent, read_at__isnull=True).exists()


def test_not01_csrf_post_without_token_is_rejected(csrf_client: Client, agent: Any) -> None:
    notification = make_notifications(agent, 1)[0]
    csrf_client.get(reverse("core:notification_list"))  # the CSRF cookie exists
    open_url = reverse("core:notification_open", args=[notification.pk])
    assert csrf_client.post(open_url).status_code == 403
    assert csrf_client.post(reverse("core:notification_mark_all"), headers=HTMX).status_code == 403
    notification.refresh_from_db()
    assert notification.read_at is None
