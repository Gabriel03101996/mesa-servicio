"""Report whether the ITIL configuration is complete (CFG-01, TKT-01; spec 2.1, 2.3, 2.4).

Exit code 0 when complete, 1 when there are problems, so deploy scripts can use it.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.catalog import selectors


class Command(BaseCommand):
    help = (
        "Revisa la configuración ITIL (tipos de ticket, matriz de prioridad, políticas y "
        "metas de SLA)."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        problems = selectors.validate_itil_configuration()
        if not problems:
            self.stdout.write(self.style.SUCCESS("Configuración ITIL completa"))
            return
        self.stderr.write("Configuración ITIL incompleta:")
        for problem in problems:
            self.stderr.write(f"- {problem}")
        raise SystemExit(1)
