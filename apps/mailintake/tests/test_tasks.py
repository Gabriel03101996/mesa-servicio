"""MAIL-01: the poll_mailbox task, its lock, the bootstrap entry and the commands
(spec 9.2, 10.1, 10.2)."""

from __future__ import annotations

import os
import subprocess
import sys
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django_celery_beat.models import IntervalSchedule, PeriodicTask
from pytest_django.fixtures import Settings

from apps.core.bootstrap import get_bootstrap_steps
from apps.core.locks import redis_lock
from apps.core.tests.test_locks import FakeRedis
from apps.mailintake import tasks
from apps.mailintake.models import InboundEmail, Mailbox
from apps.mailintake.periodic import POLL_TASK_NAME, PROCESS_TASK_NAME, ensure_mailbox_periodic_task
from apps.mailintake.services import POLL_LOCK_NAME
from apps.mailintake.tests.fakes import FakeImapServer, make_raw

pytestmark = pytest.mark.django_db


def test_mail01_task_reads_the_mailbox(
    mailbox: Mailbox, server: FakeImapServer, fake_redis: FakeRedis
) -> None:
    server.deliver(make_raw())
    tasks.poll_mailbox()
    assert InboundEmail.objects.count() == 1
    assert fake_redis.data == {}  # lock released


def test_mail01_task_skips_while_another_reading_holds_the_lock(
    mailbox: Mailbox, server: FakeImapServer, fake_redis: FakeRedis
) -> None:
    server.deliver(make_raw())
    with redis_lock(POLL_LOCK_NAME, timeout=60) as acquired:
        assert acquired
        tasks.poll_mailbox()
    assert server.configs == [] and InboundEmail.objects.count() == 0


def test_mail01_task_goes_to_the_mail_queue() -> None:
    from config.celery import app

    route = app.amqp.router.route({}, "apps.mailintake.tasks.poll_mailbox")
    assert route["queue"].name == "mail"
    assert settings.CELERY_TASK_ROUTES["apps.mailintake.tasks.*"] == {"queue": "mail"}


def test_mail01_bootstrap_registers_the_periodic_task_once() -> None:
    first = ensure_mailbox_periodic_task()
    second = ensure_mailbox_periodic_task()
    assert (first.created, first.existing) == (2, 0)
    assert (second.created, second.existing) == (0, 2)
    entry = PeriodicTask.objects.select_related("interval").get(name=POLL_TASK_NAME)
    assert entry.task == "apps.mailintake.tasks.poll_mailbox"
    assert (entry.interval.every, entry.interval.period) == (60, IntervalSchedule.SECONDS)
    sweep = PeriodicTask.objects.select_related("interval").get(name=PROCESS_TASK_NAME)
    assert sweep.task == "apps.mailintake.tasks.process_pending_inbound"
    assert (sweep.interval.every, sweep.interval.period) == (60, IntervalSchedule.SECONDS)
    assert "Lectura del buzón de soporte" in [str(label) for label, _step in get_bootstrap_steps()]


def test_mail01_poll_mailbox_command(
    mailbox: Mailbox, server: FakeImapServer, fake_redis: FakeRedis
) -> None:
    server.deliver(make_raw())
    out = StringIO()
    call_command("poll_mailbox", stdout=out)
    assert "nuevos: 1" in out.getvalue() and "movidos: 1" in out.getvalue()

    server.fail("login", ConnectionRefusedError())
    with pytest.raises(CommandError, match="No se pudo conectar con el servidor IMAP"):
        call_command("poll_mailbox")


def test_mail01_poll_mailbox_command_without_mailbox(db: None, fake_redis: FakeRedis) -> None:
    with pytest.raises(CommandError, match="No hay un buzón de soporte activo"):
        call_command("poll_mailbox")


def test_mail01_send_test_email_only_with_debug(settings: Settings) -> None:
    settings.DEBUG = False
    with (
        patch("apps.mailintake.management.commands.send_test_email.get_connection") as conn,
        pytest.raises(CommandError, match="DEBUG=True"),
    ):
        call_command("send_test_email", "--from=a@b.co", "--subject=s", "--body=b", "--to=x@y.co")
    conn.assert_not_called()


def test_mail01_send_test_email_goes_to_greenmail(settings: Settings, mailbox: Mailbox) -> None:
    settings.DEBUG = True
    connection = MagicMock()
    connection.send_messages.return_value = 1
    with patch(
        "apps.mailintake.management.commands.send_test_email.get_connection",
        return_value=connection,
    ) as get_connection:
        out = StringIO()
        call_command(
            "send_test_email",
            "--from=ana@entidad.gov.co",
            "--subject=Hola",
            "--body=Prueba",
            stdout=out,
        )
    args, kwargs = get_connection.call_args
    assert args == ("django.core.mail.backends.smtp.EmailBackend",)
    assert (kwargs["host"], kwargs["port"]) == ("greenmail", 3025)
    (message,) = connection.send_messages.call_args.args[0]
    assert message.to == ["soporte@mesa.local"] and message.from_email == "ana@entidad.gov.co"
    assert message.subject == "Hola" and message.body == "Prueba"
    assert "soporte@mesa.local" in out.getvalue()


def test_mail02_worker_without_a_dependency_refuses_to_start() -> None:
    """A container of an old image, without nh3: loading the tasks as the worker does at
    startup must fail there, not later inside each task with the emails left pending."""
    code = (
        "import sys; sys.modules['nh3'] = None; "
        "from config.celery import app; app.loader.import_default_modules(); "
        "print('worker started')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=settings.BASE_DIR,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode != 0 and "worker started" not in result.stdout
    assert "ModuleNotFoundError" in result.stderr and "nh3" in result.stderr


def test_mail02_send_test_email_attaches_project_files(
    settings: Settings, mailbox: Mailbox, tmp_path: Path
) -> None:
    settings.DEBUG = True
    settings.BASE_DIR = tmp_path / "proyecto"
    (settings.BASE_DIR / "tmp").mkdir(parents=True)
    (settings.BASE_DIR / "tmp" / "acta.pdf").write_bytes(b"%PDF-1.4")
    (settings.BASE_DIR / "tmp" / "notas.txt").write_bytes("sesión".encode("cp1252"))
    (tmp_path / "secreto.txt").write_text("fuera")
    (settings.BASE_DIR / "tmp" / "enlace.txt").symlink_to(tmp_path / "secreto.txt")
    connection = MagicMock()

    def send(*paths: str) -> None:
        with patch(
            "apps.mailintake.management.commands.send_test_email.get_connection",
            return_value=connection,
        ):
            call_command(
                "send_test_email",
                "--from=a@b.co",
                "--subject=s",
                "--body=b",
                *[f"--attach={path}" for path in paths],
                stdout=StringIO(),
            )

    send("tmp/acta.pdf", "tmp/notas.txt")
    (message,) = connection.send_messages.call_args.args[0]
    assert [(name, content) for name, content, _kind in message.attachments] == [
        ("acta.pdf", b"%PDF-1.4"),
        ("notas.txt", "sesión".encode("cp1252")),
    ]
    connection.reset_mock()
    for bad in ("../secreto.txt", str(tmp_path / "secreto.txt"), "tmp/enlace.txt"):
        with pytest.raises(CommandError, match="dentro del proyecto"):
            send(bad)
    with pytest.raises(CommandError, match="No existe"):
        send("tmp/nada.pdf")
    connection.send_messages.assert_not_called()
