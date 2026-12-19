"""Initial load of a new installation (CFG-02, TKT-01; spec 3, 2.1, 2.3, 2.4, 10.2, 14.3).

Idempotent and conservative: creates only what is missing and never updates or reactivates
existing rows (role groups only receive the table permissions they lack). Everything runs
in one transaction; ``--dry-run`` runs the same steps and rolls them back, so the counts it
prints are exact. Exits with code 1 if the ITIL configuration is still incomplete.

Apps above catalog add their steps through ``apps.core.bootstrap`` (spec 7.3 rule 4); core
registers there the mail templates of the notifications (spec 14.3, NOT-01).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.utils import timezone

from apps.catalog import selectors, services
from apps.core.bootstrap import get_bootstrap_steps
from apps.core.services import BootstrapResult, ensure_role_groups


class Command(BaseCommand):
    help = (
        "Carga inicial: roles y permisos, calendarios y festivos, matriz de prioridad, "
        "política de SLA, códigos de cierre, tipos de ticket, política de numeración, "
        "tarea de festivos, entidad por identificar y plantillas de correo de avisos. "
        "Solo crea lo que falta."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Muestra lo que se crearía sin guardar nada.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        dry_run: bool = options["dry_run"]
        self._dry_run = dry_run
        if dry_run:
            self.stdout.write("Simulación (--dry-run): no se guardó nada.")

        with transaction.atomic():
            roles = ensure_role_groups()
            self._report(
                "Roles",
                roles,
                f" ({roles.extra['permissions']} permisos "
                + ("por asignar)" if dry_run else "asignados)"),
            )
            year = timezone.localdate().year
            calendars, holidays = services.ensure_calendars_and_holidays([year, year + 1])
            self._report("Calendarios", calendars)
            self._report(f"Festivos {year}-{year + 1}", holidays)
            self._report("Matriz de prioridad", services.ensure_priority_matrix())
            policies, targets = services.ensure_default_sla_policy()
            self._report("Políticas de SLA", policies)
            self._report("Metas de SLA", targets)
            self._report("Códigos de cierre", services.ensure_closure_codes())
            self._report("Tipos de ticket", services.ensure_ticket_types())
            self._report(f"Política de numeración {year}", services.ensure_numbering_policy(year))
            self._report("Tareas periódicas", services.ensure_holiday_task())
            # Steps of higher-layer apps (spec 7.3 rule 4: catalog does not import them).
            for label, step in get_bootstrap_steps():
                self._report(str(label), step())

            problems = selectors.validate_itil_configuration()
            if dry_run:
                transaction.set_rollback(True)

        if not problems:
            self.stdout.write(self.style.SUCCESS("Configuración ITIL completa"))
            return
        self.stderr.write("Configuración ITIL incompleta:")
        for problem in problems:
            self.stderr.write(f"- {problem}")
        raise SystemExit(1)

    def _report(self, section: str, result: BootstrapResult, suffix: str = "") -> None:
        verb = "se crearían" if self._dry_run else "creados"
        self.stdout.write(
            f"{section}: {result.created} {verb}, {result.existing} ya existían{suffix}"
        )
        for note in result.notes:
            self.stdout.write(self.style.WARNING(f"  Aviso: {note}"))
