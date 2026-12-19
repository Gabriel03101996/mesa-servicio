"""Run the SLA control once (SLA-01; spec 10.2), the same work as the periodic task."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from apps.tickets.management.commands._as_of import add_as_of_argument, resolve_now
from apps.tickets.services import run_check_sla


class Command(BaseCommand):
    help = (
        "Envía los avisos de SLA al 75 % y marca los incumplimientos de los tickets "
        "abiertos. Idempotente."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        add_as_of_argument(parser)

    def handle(self, *args: Any, **options: Any) -> None:
        result = run_check_sla(resolve_now(options))
        if result is None:
            self.stdout.write(
                self.style.WARNING("Otra ejecución del control de SLA está en curso.")
            )
            return
        self.stdout.write(
            f"Avisos del 75 %: {result.warnings}. Incumplimientos: {result.breaches}."
        )
