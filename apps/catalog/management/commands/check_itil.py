"""Report whether the ITIL configuration is complete (CFG-01, TKT-01; spec 2.1-2.4).

Exit code 0 when complete, 1 when there are problems, so deploy scripts can use it.
Catalog warnings (no active categories, categories without a default group; spec 2.2) are
printed to stderr but do not change the exit code: a new installation has no catalog yet.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.catalog import selectors


class Command(BaseCommand):
    help = (
        "Revisa la configuración ITIL (tipos de ticket, matriz de prioridad, políticas y "
        "metas de SLA) y advierte si el catálogo de servicios no tiene categorías activas "
        "o tiene categorías sin grupo de soporte por defecto."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        problems = selectors.validate_itil_configuration()
        if problems:
            self.stderr.write("Configuración ITIL incompleta:")
            for problem in problems:
                self.stderr.write(f"- {problem}")
        else:
            self.stdout.write(self.style.SUCCESS("Configuración ITIL completa"))
        for warning in selectors.itil_configuration_warnings():
            self.stderr.write(f"Advertencia: {warning}", style_func=self.style.WARNING)
        if problems:
            raise SystemExit(1)
