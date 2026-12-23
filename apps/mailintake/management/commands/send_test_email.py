"""MAIL-01, development only: send a test email to the GreenMail mailbox by SMTP.

Refused unless ``DEBUG=True``. Goes straight to GreenMail's SMTP (``--host``/``--port``),
never through ``EMAIL_URL``, so it never reaches a real server by mistake.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.mailintake.selectors import get_active_mailbox

DEFAULT_HOST = "greenmail"
DEFAULT_PORT = 3025
SMTP_TIMEOUT = 10


def project_file(value: str) -> Path:
    """MAIL-02: ``value`` as a file inside the project, symbolic links resolved."""
    root = Path(settings.BASE_DIR).resolve()
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise CommandError(f"El anexo debe estar dentro del proyecto: {value}")
    if not path.is_file():
        raise CommandError(f"No existe el archivo: {value}")
    return path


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

        parser.add_argument(
            "--attach",
            action="append",
            default=[],
            metavar="RUTA",
            help="Archivo del proyecto para adjuntar, por ejemplo tmp/acta.pdf (repetible).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("send_test_email solo funciona en desarrollo (DEBUG=True).")
        attachments = [project_file(value) for value in options["attach"]]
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
        for path in attachments:
            # Bytes as they are: attach_file() would decode the text files.
            kind = mimetypes.guess_type(path.name)[0] or ""
            if kind.partition("/")[0] in {"", "text", "message"}:
                kind = "application/octet-stream"
            message.attach(path.name, path.read_bytes(), kind)
        try:
            message.send()
        except OSError as exc:
            raise CommandError(
                f"No se pudo enviar a {options['host']}:{options['port']} ({type(exc).__name__}). "
                "¿Está arriba el servicio greenmail?"
            ) from exc
        self.stdout.write(self.style.SUCCESS(f"Correo de prueba enviado a {recipient}."))
