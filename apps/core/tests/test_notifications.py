"""NOT-01: notify, the email task, the mail templates and their bootstrap (spec 9.3, 10.4)."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable, Iterator
from typing import Any, cast
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.conf import settings
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.template import TemplateSyntaxError

from apps.core.models import EmailTemplate, Notification, NotificationEvent
from apps.core.notifications import EVENTS, check_template_syntax, render
from apps.core.services import ensure_notification_templates, notify
from apps.core.tasks import send_notification_email

pytestmark = pytest.mark.django_db

BOGOTA = ZoneInfo("America/Bogota")
NOW = dt.datetime(2026, 12, 18, 9, 30, tzinfo=BOGOTA)
E = NotificationEvent
CONTEXT = {
    "ticket": {"number": "INC-2026-000123", "subject": "No carga la nómina"},
    "solicitante": {"nombre": "Sofía Solicitante"},
}


class Target:
    """Any object with ``get_absolute_url`` (a ticket, a staff record...)."""

    def get_absolute_url(self) -> str:
        return "/tickets/INC-2026-000123/"


@pytest.fixture
def mocked_task() -> Iterator[MagicMock]:
    with patch("apps.core.services.send_notification_email") as task:
        yield task


def test_not01_notify_never_tells_the_author_nor_inactive_users_and_once_per_person(
    make_user: Callable[..., Any], mocked_task: MagicMock
) -> None:
    author, agent, peer = make_user(), make_user(), make_user()
    inactive = make_user(is_active=False)
    with time_machine.travel(NOW, tick=False):
        created = notify(
            [agent, author, peer, agent, inactive, None],
            E.TICKET_ASSIGNED,
            Target(),
            author,
            CONTEXT,
        )
        assert [n.recipient_id for n in created] == [agent.pk, peer.pk]
        notification = Notification.objects.get(recipient=agent)
        assert notification.created_at == NOW
    assert notification.event == E.TICKET_ASSIGNED
    assert notification.url == "/tickets/INC-2026-000123/"
    assert notification.title == "Se le asignó el ticket INC-2026-000123: No carga la nómina"
    assert notification.read_at is None
    assert notification.email_sent_at is None
    assert not Notification.objects.filter(recipient__in=[author, inactive]).exists()


def test_not01_without_recipients_nothing_is_written(
    make_user: Callable[..., Any], mocked_task: MagicMock
) -> None:
    author = make_user()
    assert notify([author], E.TICKET_ASSIGNED, Target(), author, CONTEXT) == []
    assert not Notification.objects.exists()


def test_not01_email_is_queued_after_commit_only_for_who_keeps_it_on(
    make_user: Callable[..., Any],
    mocked_task: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    wants_mail = make_user()
    bell_only = make_user(email_notifications=False)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        notify([wants_mail, bell_only], E.TICKET_ESCALATED, Target(), None, CONTEXT)
        mocked_task.delay.assert_not_called()  # nothing before the commit (spec 7.3 rule 2)
    for callback in callbacks:
        callback()
    emailed = Notification.objects.get(recipient=wants_mail)
    mocked_task.delay.assert_called_once_with(emailed.pk)
    assert Notification.objects.filter(recipient=bell_only).count() == 1  # still in the bell


def test_not01_email_false_leaves_only_the_bell(
    make_user: Callable[..., Any],
    mocked_task: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    user = make_user()
    with django_capture_on_commit_callbacks(execute=True):
        notify([user], E.TICKET_RESOLVED, Target(), None, CONTEXT, email=False)
    assert Notification.objects.filter(recipient=user).count() == 1
    mocked_task.delay.assert_not_called()


def _notification(make_user: Callable[..., Any], **user_extra: Any) -> Notification:
    user = make_user(full_name="Ana Agente", **user_extra)
    with patch("apps.core.services.send_notification_email"):
        return notify([user], E.TICKET_ASSIGNED, Target(), None, CONTEXT)[0]


def test_not01_email_task_run_twice_sends_one_email(make_user: Callable[..., Any]) -> None:
    notification = _notification(make_user)
    with time_machine.travel(NOW, tick=False):
        assert send_notification_email(notification.pk) is True
        assert send_notification_email(notification.pk) is False
        notification.refresh_from_db()
        assert notification.email_sent_at == NOW
    assert len(mail.outbox) == 1
    email = mail.outbox[0]
    assert email.to == [notification.recipient.email]
    assert email.subject == "Se le asignó el ticket INC-2026-000123: No carga la nómina"
    assert email.extra_headers["Auto-Submitted"] == "auto-replied"  # spec 9.3
    assert "Hola, Ana Agente:" in email.body
    link = f"{settings.SITE_URL}/tickets/INC-2026-000123/"
    assert link in email.body
    html = email.alternatives[0][0]  # type: ignore[attr-defined]
    assert f'href="{link}"' in html


@pytest.mark.parametrize("change", [{"is_active": False}, {"email_notifications": False}])
def test_not01_email_task_sends_nothing_if_the_user_left_or_opted_out_meanwhile(
    make_user: Callable[..., Any], change: dict[str, bool]
) -> None:
    notification = _notification(make_user)
    type(notification.recipient).objects.filter(pk=notification.recipient_id).update(**change)
    assert send_notification_email(notification.pk) is False
    assert mail.outbox == []
    notification.refresh_from_db()
    assert notification.email_sent_at is None


def test_not01_email_task_ignores_a_missing_notification() -> None:
    assert send_notification_email(999_999) is False
    assert mail.outbox == []


def test_not01_email_uses_the_administrators_template_else_the_default(
    make_user: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    ensure_notification_templates()
    EmailTemplate.objects.filter(code=E.TICKET_ASSIGNED).update(
        subject="[{{ ticket.number }}] Nuevo para usted",
        body_text="Ticket {{ ticket.number }} de {{ solicitante.nombre }}: {{ enlace }}",
    )
    first = _notification(make_user)
    send_notification_email(first.pk)
    assert mail.outbox[0].subject == "[INC-2026-000123] Nuevo para usted"
    assert mail.outbox[0].body == (
        f"Ticket INC-2026-000123 de Sofía Solicitante: {settings.SITE_URL}/tickets/INC-2026-000123/"
    )

    EmailTemplate.objects.filter(code=E.TICKET_ASSIGNED).update(is_active=False)
    second = _notification(make_user)
    with caplog.at_level(logging.WARNING, logger="apps.core.notifications"):
        send_notification_email(second.pk)
    assert mail.outbox[1].subject == second.title  # default subject: {{ titulo }}
    assert "notification_template_missing event=ticket_assigned" in caplog.text


def test_not01_templates_only_see_plain_text_variables() -> None:
    class Secret:
        password = "no-debe-salir"

    rendered = render(
        "{{ destinatario.password }}|{{ ticket.number }}",
        {"destinatario": Secret(), "ticket": {"number": "INC-1"}},
    )
    assert rendered == "|INC-1"  # objects become text, so their attributes are unreachable
    with pytest.raises(TemplateSyntaxError):
        check_template_syntax("{% load static %}", "", "")
    with pytest.raises(TemplateSyntaxError):
        check_template_syntax("", "{% if %}", "")
    assert render("<b>{{ titulo }}</b>", {"titulo": "<script>"}, html=True) == (
        "<b>&lt;script&gt;</b>"
    )


def test_not01_long_titles_are_one_line_and_cut(
    make_user: Callable[..., Any], mocked_task: MagicMock
) -> None:
    user = make_user()
    context = {"ticket": {"number": "INC-1", "subject": "línea\r\nBcc: x@y.co " + "a" * 400}}
    title = notify([user], E.TICKET_ASSIGNED, Target(), None, context)[0].title
    assert "\n" not in title and "\r" not in title
    assert len(title) == 255 and title.endswith("…")


def test_not01_bootstrap_creates_missing_templates_and_never_touches_existing() -> None:
    first = ensure_notification_templates()
    assert (first.created, first.existing) == (len(EVENTS), 0)
    assert set(EmailTemplate.objects.values_list("code", flat=True)) == set(E.values)
    EmailTemplate.objects.filter(code=E.TICKET_P1).update(subject="Editado", is_active=False)
    EmailTemplate.objects.filter(code=E.SLA_WARNING).delete()

    second = ensure_notification_templates()
    assert (second.created, second.existing) == (1, len(EVENTS) - 1)
    edited = EmailTemplate.objects.get(code=E.TICKET_P1)
    assert (edited.subject, edited.is_active) == ("Editado", False)
    assert ensure_notification_templates().created == 0


def test_not01_logs_carry_no_address_title_or_body(
    make_user: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    notification = _notification(make_user)
    with caplog.at_level(logging.DEBUG):
        send_notification_email(notification.pk)
        send_notification_email(notification.pk)
    text = caplog.text
    assert f"notification_email_sent notification_id={notification.pk}" in text
    assert notification.recipient.email not in text
    assert "No carga la nómina" not in text
    assert "Hola" not in text


def test_not01_email_links_go_straight_to_the_object(make_user: Callable[..., Any]) -> None:
    """The email never points to a URL that changes data (e.g. /notificaciones/<id>/abrir/):
    a GET from a mail client must not mark anything, nor fail for lack of a CSRF token."""
    notification = _notification(make_user)
    send_notification_email(notification.pk)
    email = cast(EmailMultiAlternatives, mail.outbox[0])
    body = str(email.body)
    html = str(email.alternatives[0][0])
    link = f"{settings.SITE_URL}/tickets/INC-2026-000123/"
    assert notification.url == "/tickets/INC-2026-000123/"
    assert re.findall(r"https?://\S+", body) == [link]
    assert re.findall(r'href="([^"]+)"', html) == [link]
    assert "/notificaciones/" not in body + html
