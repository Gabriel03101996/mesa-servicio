"""MAIL-01, development only: send a test email to the GreenMail mailbox by SMTP.

Refused unless ``DEBUG=True``. Goes straight to GreenMail's SMTP (``--host``/``--port``),
never through ``EMAIL_URL``, so it never reaches a real server by mistake.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.mailintake.selectors import get_active_mailbox

DEFAULT_HOST = "greenmail"
DEFAULT_PORT = 3025
SMTP_TIMEOUT = 10


class Command(BaseCommand):
    help = (
        "Solo desarrollo (DEBUG=True): envía un correo de prueba al buzón de GreenMail para "
        "que poll_mailbox lo lea."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--from", dest="sender", required=True, help="Remitente.")
        parser.add_argument("--subject", required=True, help="Asunto.")
        parser.add_argument("--body", required=True, help="Texto del correo.")
        parser.add_argument(
            "--to", default="", help="Destinatario (por defecto, la dirección del buzón activo)."
        )
        parser.add_argument("--host", default=DEFAULT_HOST, help="Servidor SMTP de GreenMail.")
        parser.add_argument(
            "--port", type=int, default=DEFAULT_PORT, help="Puerto SMTP de GreenMail."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("send_test_email solo funciona en desarrollo (DEBUG=True).")
        recipient = options["to"]
        if not recipient:
            mailbox = get_active_mailbox()
            if mailbox is None:
                raise CommandError("No hay un buzón activo: indique el destinatario con --to.")
            recipient = mailbox.address
        connection = get_connection(
            "django.core.mail.backends.smtp.EmailBackend",
            host=options["host"],
            port=options["port"],
            username="",
            password="",
            use_tls=False,
            use_ssl=False,
            timeout=SMTP_TIMEOUT,
            fail_silently=False,
        )
        message = EmailMessage(
            subject=options["subject"],
            body=options["body"],
            from_email=options["sender"],
            to=[recipient],
            connection=connection,
        )
        try:
            message.send()
        except OSError as exc:
            raise CommandError(
                f"No se pudo enviar a {options['host']}:{options['port']} ({type(exc).__name__}). "
                "¿Está arriba el servicio greenmail?"
            ) from exc
        self.stdout.write(self.style.SUCCESS(f"Correo de prueba enviado a {recipient}."))
