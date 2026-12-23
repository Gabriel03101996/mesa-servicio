"""MAIL-02, MAIL-04: from a pending InboundEmail to a ticket (spec 9.2, 13.2)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import time_machine
from django.db import IntegrityError, transaction
from django.test import Client
from django.utils import timezone
from django_celery_beat.models import PeriodicTask

from apps.accounts.models import Contact
from apps.accounts.services import get_or_create_mail_contact
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.catalog.models import Impact, Priority, PriorityMatrix, TicketType, Urgency
from apps.contracts.models import Entity, EntityDomain
from apps.contracts.selectors import entity_for_email
from apps.contracts.services import ensure_placeholder_entity
from apps.contracts.tests.factories import EntityFactory
from apps.core.exceptions import BusinessRuleViolation
from apps.core.locks import redis_lock
from apps.core.models import AuditAction, AuditEvent, Notification, NotificationEvent
from apps.core.permissions import Role
from apps.core.tests.test_locks import FakeRedis
from apps.mailintake import tasks
from apps.mailintake.models import InboundEmail, InboundStatus, Mailbox
from apps.mailintake.periodic import PROCESS_TASK_NAME, ensure_mailbox_periodic_task
from apps.mailintake.processing import (
    MAX_ATTEMPTS,
    RETRY_DELAYS,
    SWEEP_LOCK_NAME,
    process_inbound,
    run_process_pending,
)
from apps.mailintake.services import poll_mailbox_once, register_inbound_email
from apps.mailintake.tests.fakes import FakeImapServer, make_raw
from apps.mailintake.tests.test_parsing import load
from apps.tickets.models import Channel, MessageKind, Ticket, TicketMessage, TicketStatus
from apps.tickets.tests.factories import load_itil_defaults

pytestmark = pytest.mark.django_db

START = dt.datetime(2027, 3, 3, 14, 0, tzinfo=dt.UTC)
Store = Callable[[bytes], InboundEmail]


@pytest.fixture
def entity(db: None) -> Entity:
    entity = EntityFactory.create()
    EntityDomain.objects.create(entity=entity, domain="alcaldia.gov.co")
    return entity


@pytest.fixture
def mailbox(db: None, entity: Entity) -> Mailbox:
    """The active mailbox with the ITIL configuration; default type Incidente."""
    load_itil_defaults()
    ensure_placeholder_entity()
    return Mailbox.objects.create(
        address="soporte@mesa.local",
        host="imap.mesa.local",
        username="soporte",
        credentials="clave",
        default_ticket_type=TicketType.objects.get(prefix="INC"),
    )


@pytest.fixture
def queued() -> Iterator[MagicMock]:
    """The per-email task, so nothing needs a broker."""
    with (
        patch("apps.mailintake.processing.process_inbound_email") as task,
        patch("apps.mailintake.services.process_inbound_email", task),
    ):
        yield task


@pytest.fixture
def store(mailbox: Mailbox, queued: MagicMock) -> Store:
    from apps.mailintake.imap import FetchedMessage

    uids = iter(range(1, 1000))

    def _store(raw: bytes) -> InboundEmail:
        assert register_inbound_email(mailbox.pk, 7, FetchedMessage(next(uids), raw, START))
        return InboundEmail.objects.latest("pk")

    return _store


def placeholder() -> Entity:
    return Entity.objects.get(is_placeholder=True)


# --- MAIL-02: the ticket ----------------------------------------------------------------------


def test_mail02_plain_email_creates_ticket(store: Store, mailbox: Mailbox) -> None:
    mailbox.default_ticket_type = TicketType.objects.get(prefix="SD")
    mailbox.save()
    inbound = store(load("plain_text"))

    ticket = process_inbound(inbound.pk)

    assert ticket is not None
    ticket.refresh_from_db()
    assert ticket.status == TicketStatus.NEW and ticket.channel == Channel.EMAIL
    assert ticket.ticket_type == mailbox.default_ticket_type
    assert ticket.number.startswith("SD-")
    assert ticket.subject == "No funciona la impresora"
    assert ticket.description.startswith("Buenos días:")
    assert (ticket.impact, ticket.urgency) == (Impact.MEDIUM, Urgency.MEDIUM)
    assert ticket.priority == Priority.P3 and ticket.resolution_due > ticket.response_due
    assert ticket.category is None and ticket.group is None and ticket.created_by is None
    inbound.refresh_from_db()
    assert inbound.status == InboundStatus.PROCESSED and inbound.ticket == ticket
    assert inbound.reason == "" and inbound.next_attempt_at is None
    event = AuditEvent.objects.get(action=AuditAction.TICKET_CREATED)
    assert event.actor is None and event.detail["channel"] == "email"


def test_mail02_html_is_never_stored(store: Store) -> None:
    ticket = process_inbound(store(load("html_only")).pk)
    assert ticket is not None
    assert "error 500" in ticket.description
    for fragment in ("<", "alert", "robar", "color", "rastreo"):
        assert fragment not in ticket.description.replace("Valor < 5", "")


@pytest.mark.parametrize(
    ("name", "subject"),
    [
        ("subject_utf8", "Nómina: liquidación errónea"),
        ("subject_latin1", "Contraseña vencida y sesión cerrada"),
    ],
)
def test_mail02_encoded_subject(store: Store, name: str, subject: str) -> None:
    ticket = process_inbound(store(load(name)).pk)
    assert ticket is not None and ticket.subject == subject


def test_mail02_same_email_twice_creates_one_ticket(store: Store) -> None:
    inbound = store(load("plain_text"))
    assert process_inbound(inbound.pk) is not None
    assert process_inbound(inbound.pk) is None
    tasks.process_inbound_email(inbound.pk)
    assert Ticket.objects.count() == 1


def test_mail02_database_rejects_a_second_ticket(store: Store) -> None:
    inbound = store(load("plain_text"))
    first = process_inbound(inbound.pk)
    other = process_inbound(store(load("unknown_domain")).pk)
    assert first is not None and other is not None
    rows = InboundEmail.objects.filter(pk=inbound.pk)
    for value in (other, None):
        with pytest.raises(IntegrityError), transaction.atomic():
            rows.update(ticket=value, status=InboundStatus.ERROR)
    rows.update(reason="otro campo", ticket=first)  # the same ticket is not a change


def test_mail02_status_and_ticket_agree_in_the_database(store: Store) -> None:
    pending = store(load("plain_text"))
    ticket = process_inbound(store(load("unknown_domain")).pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        InboundEmail.objects.filter(pk=pending.pk).update(status=InboundStatus.PROCESSED)
    with pytest.raises(IntegrityError), transaction.atomic():
        InboundEmail.objects.filter(pk=pending.pk).update(ticket=ticket)


def test_mail02_p1_by_email_notifies(store: Store) -> None:
    coordinator = UserFactory.create(role=Role.COORDINADOR)
    PriorityMatrix.objects.filter(impact=Impact.MEDIUM, urgency=Urgency.MEDIUM).update(
        priority=Priority.P1
    )
    ticket = process_inbound(store(load("plain_text")).pk)
    assert ticket is not None and ticket.priority == Priority.P1
    notice = Notification.objects.get(event=NotificationEvent.TICKET_P1)
    assert notice.recipient == coordinator and notice.url == ticket.get_absolute_url()


# --- MAIL-04: requester and entity --------------------------------------------------------------


def test_mail04_known_sender_ignoring_case(store: Store) -> None:
    contact = ContactFactory.create(email="ana@alcaldia.gov.co", name="Ana Registrada")
    ticket = process_inbound(store(load("plain_text")).pk)  # From: Ana@Alcaldia.gov.co
    assert ticket is not None and ticket.requester == contact
    assert ticket.entity == contact.entity  # not the one of the domain
    assert Contact.objects.count() == 1


def test_mail04_unknown_sender_of_an_entity_domain(store: Store, entity: Entity) -> None:
    ticket = process_inbound(store(load("plain_text")).pk)
    assert ticket is not None and ticket.entity == entity
    contact = ticket.requester
    assert (contact.email, contact.name) == ("ana@alcaldia.gov.co", "Ana Pérez")
    assert contact.entity == entity and contact.user is None and contact.created_by is None


def test_mail04_unknown_domain_goes_to_placeholder(store: Store) -> None:
    ticket = process_inbound(store(load("unknown_domain")).pk)
    assert ticket is not None and ticket.entity == placeholder()
    assert ticket.entity.name == "Por identificar"
    assert ticket.requester.name == "carlos"  # no display name: the local part


def test_mail04_entity_for_email(mailbox: Mailbox, entity: Entity) -> None:
    assert entity_for_email("x@ALCALDIA.gov.co") == entity
    assert entity_for_email("x@gmail.com") == placeholder()
    assert entity_for_email("x@otra.alcaldia.gov.co") == placeholder()  # exact domain only
    Entity.objects.filter(pk=entity.pk).update(is_active=False)
    assert entity_for_email("x@alcaldia.gov.co") == placeholder()
    Entity.objects.filter(is_placeholder=True).update(is_active=False)
    with pytest.raises(BusinessRuleViolation):
        entity_for_email("x@alcaldia.gov.co")


def test_mail04_requester_user_without_contact(store: Store) -> None:
    user = UserFactory.create(
        role=Role.SOLICITANTE, email="ana@alcaldia.gov.co", entity=EntityFactory.create()
    )
    ticket = process_inbound(store(load("plain_text")).pk)
    assert ticket is not None and ticket.requester.user == user
    assert ticket.entity == user.entity


def test_mail04_contact_registered_meanwhile_is_used(mailbox: Mailbox) -> None:
    existing = ContactFactory.create(email="luis@alcaldia.gov.co")
    with patch("apps.accounts.services.Contact.objects.filter") as lookup:
        lookup.return_value.first.side_effect = [None, existing]
        lookup.return_value.exists.return_value = True  # create_contact: duplicate
        assert get_or_create_mail_contact(email="luis@alcaldia.gov.co", name="") == existing


# --- Answers wait for MAIL-03 -------------------------------------------------------------------


@pytest.fixture
def ticket(store: Store) -> Ticket:
    ticket = process_inbound(store(load("plain_text")).pk)
    assert ticket is not None
    return ticket


def assert_waits_for_mail03(inbound: InboundEmail) -> None:
    before = Ticket.objects.count()
    assert process_inbound(inbound.pk) is None
    inbound.refresh_from_db()
    assert inbound.status == InboundStatus.PENDING and inbound.is_reply
    assert inbound.ticket is None and inbound.attempts == 0
    assert process_inbound(inbound.pk) is None  # and it stays so
    assert Ticket.objects.count() == before


def test_mail02_reply_with_ticket_tag_creates_no_ticket(store: Store, ticket: Ticket) -> None:
    raw = load("reply_with_tag").replace(b"@NUMBER@", ticket.number.encode())
    assert_waits_for_mail03(store(raw))


def test_mail02_unknown_tag_is_a_new_ticket(store: Store) -> None:
    raw = load("reply_with_tag").replace(b"@NUMBER@", b"INC-2020-999999")
    assert process_inbound(store(raw).pk) is not None


@pytest.mark.parametrize("header", ["In-Reply-To", "References"])
def test_mail02_reply_by_headers_creates_no_ticket(
    store: Store, ticket: Ticket, header: str
) -> None:
    author = UserFactory.create()
    TicketMessage.objects.create(
        ticket=ticket,
        author=author,
        kind=MessageKind.PUBLIC,
        body="Hola",
        email_message_id="<sd-1@mesa.local>",
    )
    answer = make_raw("<r1@x.co>", headers={header: "<otro@x.co> <sd-1@mesa.local>"})
    assert_waits_for_mail03(store(answer))
    # An answer to the email that opened the ticket, and one to an answer still waiting.
    assert_waits_for_mail03(
        store(make_raw("<r2@x.co>", headers={header: "<texto@alcaldia.gov.co>"}))
    )
    assert_waits_for_mail03(store(make_raw("<r3@x.co>", headers={header: "<r1@x.co>"})))


def test_mail02_unrelated_references_are_a_new_ticket(store: Store) -> None:
    raw = make_raw("<n@x.co>", headers={"In-Reply-To": "<nadie@x.co>", "References": "basura"})
    assert process_inbound(store(raw).pk) is not None


# --- Failures -----------------------------------------------------------------------------------


def test_mail02_malformed_email_fails_without_stopping_the_rest(
    store: Store, queued: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    bad, good = store(load("malformed")), store(load("plain_text"))
    tasks.process_inbound_email(bad.pk)
    tasks.process_inbound_email(good.pk)

    bad.refresh_from_db()
    good.refresh_from_db()
    assert bad.status == InboundStatus.ERROR and bad.attempts == 1
    assert bad.reason == "El correo no tiene un remitente válido."
    assert bad.ticket is None and good.status == InboundStatus.PROCESSED
    queued.apply_async.assert_not_called()  # trying again would not help
    assert "secreto" not in caplog.text


def test_mail02_unexpected_failure_retries_then_errors(
    store: Store,
    queued: MagicMock,
    caplog: pytest.LogCaptureFixture,
    django_capture_on_commit_callbacks: Callable[..., object],
) -> None:
    inbound = store(load("plain_text"))
    failure = RuntimeError("La impresora del segundo piso")
    with (
        time_machine.travel(START, tick=False) as clock,
        patch("apps.mailintake.processing.create_ticket", side_effect=failure),
    ):
        for delay in RETRY_DELAYS:
            with django_capture_on_commit_callbacks(execute=True):  # type: ignore[attr-defined]
                assert process_inbound(inbound.pk) is None
            queued.apply_async.assert_called_with(args=[inbound.pk], countdown=delay + 1)
            inbound.refresh_from_db()
            assert inbound.status == InboundStatus.PENDING
            assert inbound.next_attempt_at == timezone.now() + dt.timedelta(seconds=delay)
            attempts = inbound.attempts
            process_inbound(inbound.pk)  # too early: not an attempt
            inbound.refresh_from_db()
            assert inbound.attempts == attempts
            clock.shift(delay + 1)
        process_inbound(inbound.pk)

    inbound.refresh_from_db()
    assert inbound.status == InboundStatus.ERROR and inbound.attempts == MAX_ATTEMPTS == 6
    assert inbound.reason == "Error inesperado al procesar el correo (RuntimeError)."
    assert queued.apply_async.call_count == 5
    assert "impresora" not in caplog.text
    assert not Ticket.objects.exists() and not Contact.objects.exists()  # rolled back


def test_mail02_retry_succeeds_after_the_configuration_is_fixed(store: Store) -> None:
    inbound = store(load("plain_text"))
    TicketType.objects.update(is_active=False)
    with time_machine.travel(START, tick=False) as clock:
        assert process_inbound(inbound.pk) is None
        TicketType.objects.update(is_active=True)
        clock.shift(31)
        assert process_inbound(inbound.pk) is not None


def test_mail02_worker_death_also_uses_up_the_attempts(store: Store) -> None:
    """A BaseException stands for a killed worker: nothing after the claim runs."""
    inbound = store(load("plain_text"))
    with (
        time_machine.travel(START, tick=False) as clock,
        patch("apps.mailintake.processing._process", side_effect=SystemExit),
    ):
        for _attempt in range(MAX_ATTEMPTS):
            with pytest.raises(SystemExit):
                process_inbound(inbound.pk)
            clock.shift(481)
        assert process_inbound(inbound.pk) is None
    inbound.refresh_from_db()
    assert inbound.status == InboundStatus.ERROR
    assert inbound.reason == "El procesamiento se interrumpió en todos los intentos."


def test_mail02_failed_emails_are_shown_on_the_mailbox_page(
    store: Store, admin_client: Client
) -> None:
    process_inbound(store(load("malformed")).pk)
    store(load("plain_text"))
    html = admin_client.get("/administracion/buzon/").content.decode()
    assert 'data-inbound-failed="1"' in html
    assert "El correo no tiene un remitente válido." in html
    assert "secreto" not in html and "No funciona la impresora" not in html


# --- Queueing and sweep -------------------------------------------------------------------------


def test_mail02_poll_queues_each_new_email_on_commit(
    mailbox: Mailbox,
    server: FakeImapServer,
    queued: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., object],
) -> None:
    server.deliver(make_raw("<a@x.co>"))
    server.deliver(make_raw("<a@x.co>"))  # a duplicate queues nothing
    with django_capture_on_commit_callbacks() as callbacks:  # type: ignore[attr-defined]
        poll_mailbox_once()
    queued.delay.assert_not_called()
    for callback in callbacks:
        callback()
    queued.delay.assert_called_once_with(InboundEmail.objects.get().pk)


@pytest.mark.django_db(transaction=True)
def test_mail02_broker_down_keeps_row_and_eml(
    mailbox: Mailbox, server: FakeImapServer, queued: MagicMock
) -> None:
    queued.delay.side_effect = ConnectionError("sin broker")
    server.deliver(make_raw("<b@x.co>"))
    result = poll_mailbox_once()
    assert result.ok and result.created == 1
    inbound = InboundEmail.objects.get()
    with inbound.eml_file.open("rb") as stored:
        assert stored.read() == make_raw("<b@x.co>")


def test_mail02_sweep_queues_only_what_is_due(
    store: Store, queued: MagicMock, fake_redis: FakeRedis
) -> None:
    now = timezone.now()
    names = ("lost", "recent", "due", "waiting", "reply", "failed")
    emails = {name: store(make_raw(f"<{name}@x.co>")) for name in names}

    def change(name: str, **values: object) -> None:
        InboundEmail.objects.filter(pk=emails[name].pk).update(**values)

    old = now - dt.timedelta(minutes=10)
    change("lost", created_at=old)
    change("due", next_attempt_at=now - dt.timedelta(seconds=1))
    change("waiting", created_at=old, next_attempt_at=now + dt.timedelta(minutes=5))
    change("reply", created_at=old, is_reply=True)
    change("failed", created_at=old, status=InboundStatus.ERROR)

    tasks.process_pending_inbound()

    assert [call.args[0] for call in queued.delay.call_args_list] == [
        emails["lost"].pk,
        emails["due"].pk,
    ]
    with redis_lock(SWEEP_LOCK_NAME, timeout=60):
        assert run_process_pending() is None


def test_mail02_missing_eml_is_retried(store: Store, private_storage: object) -> None:
    inbound = store(load("plain_text"))
    inbound.eml_file.storage.delete(str(inbound.eml_file.name))
    assert process_inbound(inbound.pk) is None
    inbound.refresh_from_db()
    assert inbound.status == InboundStatus.PENDING and inbound.attempts == 1


# --- The whole way, with the real conversion task -------------------------------------------------


def run_now(task: Any) -> Any:
    """``delay`` runs the real task at once instead of needing a broker."""
    return patch.object(task, "delay", side_effect=lambda *args: task(*args))


def test_mail02_poll_to_ticket(
    mailbox: Mailbox,
    server: FakeImapServer,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    server.deliver(load("plain_text"))
    with (
        run_now(tasks.process_inbound_email),
        django_capture_on_commit_callbacks(execute=True),
    ):
        result = poll_mailbox_once()
    assert result.created == 1
    inbound = InboundEmail.objects.get()
    assert inbound.status == InboundStatus.PROCESSED
    assert inbound.ticket == Ticket.objects.get()


def test_mail02_bootstrap_sweep_to_ticket(
    mailbox: Mailbox, server: FakeImapServer, fake_redis: FakeRedis
) -> None:
    """The beat entry names a registered task of the queue mail, and that task turns into a
    ticket an email left exactly as poll_mailbox stores it."""
    from config.celery import app

    ensure_mailbox_periodic_task()
    entry = PeriodicTask.objects.get(name=PROCESS_TASK_NAME)
    app.loader.import_default_modules()
    assert entry.enabled and entry.queue is None and entry.task in app.tasks
    assert app.amqp.router.route({}, entry.task)["queue"].name == "mail"

    server.deliver(load("plain_text"))
    with time_machine.travel(START, tick=False) as clock:
        poll_mailbox_once()  # its on_commit is lost: nothing runs it in this test
        clock.shift(dt.timedelta(minutes=3))
        with run_now(tasks.process_inbound_email):
            app.tasks[entry.task]()
    assert InboundEmail.objects.get().ticket == Ticket.objects.get()
