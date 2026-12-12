"""USR-04: emergency reset of a user's MFA (e.g. the last Administrador lost their phone).

From the application an Administrador resets another user's MFA; this command covers what
the application refuses: one's own account and superusers. Audited (AuditEvent "mfa_reset",
no actor, source "command").
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.accounts.models import User
from apps.accounts.services import reset_mfa_by_command


class Command(BaseCommand):
    help = (
        "Borra la verificación en dos pasos (MFA) de un usuario: deberá configurarla de nuevo "
        "al ingresar. Queda en la bitácora de auditoría."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("email", help="Correo del usuario.")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            user = reset_mfa_by_command(options["email"])
        except User.DoesNotExist as exc:
            raise CommandError("No existe un usuario con ese correo.") from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"MFA restablecido para {user.email}: deberá configurarlo de nuevo al ingresar."
            )
        )
