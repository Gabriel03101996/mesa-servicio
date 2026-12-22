"""MAIL-01: read the support mailbox once, as the ``poll_mailbox`` task does every 60 s.

Same lock as the task, so it never overlaps a running reading. Useful in development with
GreenMail (see README) and to check a mailbox by hand.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.mailintake.services import run_poll_mailbox


class Command(BaseCommand):
    help = "Lee una vez el buzón de soporte activo (lo mismo que la tarea poll_mailbox)."

    def handle(self, *args: Any, **options: Any) -> None:
        result = run_poll_mailbox()
        if result.skipped == "no_active_mailbox":
            raise CommandError("No hay un buzón de soporte activo.")
        if result.skipped == "locked":
            raise CommandError("Otra lectura del buzón está en curso; intente en un minuto.")
        summary = (
            f"leídos: {result.fetched}, nuevos: {result.created}, "
            f"repetidos: {result.duplicates}, movidos: {result.moved}"
        )
        if result.error:
            raise CommandError(f"La lectura falló ({summary}): {result.error}")
        self.stdout.write(self.style.SUCCESS(f"Lectura correcta ({summary})."))
