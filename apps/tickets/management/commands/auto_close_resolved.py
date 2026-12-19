"""Run the automatic closing of resolved tickets once (SLA-01; spec 2.5 rule 2, 10.2)."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from apps.tickets.management.commands._as_of import add_as_of_argument, resolve_now
from apps.tickets.services import run_auto_close_resolved


class Command(BaseCommand):
    help = (
        "Cierra los tickets Resueltos con 3 días hábiles sin respuesta del solicitante. "
        "Idempotente."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        add_as_of_argument(parser)

    def handle(self, *args: Any, **options: Any) -> None:
        closed = run_auto_close_resolved(resolve_now(options))
        if closed is None:
            self.stdout.write(
                self.style.WARNING("Otra ejecución del cierre automático está en curso.")
            )
            return
        self.stdout.write(f"Tickets cerrados automáticamente: {closed}.")
