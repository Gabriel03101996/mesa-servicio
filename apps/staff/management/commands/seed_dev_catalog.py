"""Create a realistic service catalog for development (spec 2.2: resolving needs a category).

Refuses to run unless DEBUG is True. It lives in staff, not catalog, because it also
creates ``CategoryRouting`` and catalog cannot import staff (spec 7.3 rule 4).

Idempotent and conservative, like ``bootstrap`` (spec 14.3): services and categories are
found by name (and service and parent) and created only if missing; existing rows are
never updated nor reactivated. Each level-1 category is routed to an active N1 group if it
has no routing yet; its subcategories inherit it (``staff.selectors.get_default_group``).
Subcategories suggest a ticket type; only those of service requests carry a default
priority (spec 2.1: incidents use the matrix). ``--dry-run`` runs the same steps and rolls
them back, so the counts it prints are exact.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.catalog.models import Category, ItilClass, Priority, Service, TicketType
from apps.core.services import BootstrapResult
from apps.staff.models import CategoryRouting, SupportGroup, SupportLevel

INC = ItilClass.INCIDENT
REQ = ItilClass.SERVICE_REQUEST

# Subcategory: (name, ticket class, default priority or "" for incidents).
Subcategory = tuple[str, ItilClass, str]

CATALOG: dict[str, tuple[str, dict[str, list[Subcategory]]]] = {
    "Sistema de Gestión Documental": (
        "Radicación, trámite y archivo de comunicaciones y PQRSD.",
        {
            "Radicación": [
                ("Error al radicar", INC, ""),
                ("Anulación de radicado", REQ, Priority.P3),
            ],
            "Usuarios y permisos": [
                ("Creación de usuario", REQ, Priority.P3),
                ("Restablecer contraseña", REQ, Priority.P4),
            ],
            "Reportes": [
                ("Reporte de PQRSD vencidas", REQ, Priority.P4),
            ],
        },
    ),
    "Sistema de Nómina y Talento Humano": (
        "Liquidación de nómina, novedades de personal y certificados.",
        {
            "Liquidación": [
                ("Error de cálculo", INC, ""),
                ("Reliquidación", REQ, Priority.P2),
            ],
            "Novedades": [
                ("Error en cargue de novedades", INC, ""),
                ("Cargue masivo de novedades", REQ, Priority.P3),
            ],
            "Certificados": [
                ("Certificado laboral", REQ, Priority.P4),
            ],
        },
    ),
    "Sistema Financiero": (
        "Presupuesto, contabilidad y tesorería de la entidad.",
        {
            "Presupuesto": [
                ("Error en CDP o RP", INC, ""),
                ("Traslado presupuestal", REQ, Priority.P3),
            ],
            "Contabilidad": [
                ("Descuadre contable", INC, ""),
                ("Apoyo en cierre contable", REQ, Priority.P2),
            ],
            "Tesorería": [
                ("Error en orden de pago", INC, ""),
            ],
        },
    ),
    "Portal Web y Trámites en Línea": (
        "Sitio web institucional, publicación de contenidos y trámites en línea.",
        {
            "Publicación de contenidos": [
                ("Publicar documento", REQ, Priority.P4),
                ("Error en página", INC, ""),
            ],
            "Trámites en línea": [
                ("Falla en pago PSE", INC, ""),
                ("Formulario no envía", INC, ""),
            ],
        },
    ),
}


class Command(BaseCommand):
    help = (
        "Crea un catálogo de servicios de ejemplo con categorías, subcategorías y su grupo "
        "N1 por defecto (solo DEBUG). Solo crea lo que falta."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Muestra lo que se crearía sin guardar nada.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("seed_dev_catalog solo puede ejecutarse con DEBUG=True.")
        dry_run: bool = options["dry_run"]
        if dry_run:
            self.stdout.write("Simulación (--dry-run): no se guardó nada.")

        groups = list(
            SupportGroup.objects.filter(is_active=True, level=SupportLevel.N1).order_by("name")
        )
        if not groups:
            raise CommandError("No hay grupos N1 activos: ejecute seed_dev_staff primero.")
        types = self._ticket_types()

        services, categories, subcategories, routings = (BootstrapResult() for _ in range(4))
        with transaction.atomic():
            for index, (service_name, (description, tree)) in enumerate(CATALOG.items()):
                service, created = Service.objects.get_or_create(
                    name=service_name, defaults={"description": description}
                )
                _count(services, created)
                group = groups[index % len(groups)]
                for category_name, children in tree.items():
                    category, created = Category.objects.get_or_create(
                        service=service, parent=None, name=category_name
                    )
                    _count(categories, created)
                    _, created = CategoryRouting.objects.get_or_create(
                        category=category, defaults={"group": group}
                    )
                    _count(routings, created)
                    for name, itil_class, priority in children:
                        _, created = Category.objects.get_or_create(
                            service=service,
                            parent=category,
                            name=name,
                            defaults={
                                "default_ticket_type": types[itil_class],
                                "default_priority": priority,
                            },
                        )
                        _count(subcategories, created)
            if dry_run:
                transaction.set_rollback(True)

        verb = "se crearían" if dry_run else "creados"
        for label, result in (
            ("Servicios", services),
            ("Categorías", categories),
            ("Subcategorías", subcategories),
            ("Enrutamientos", routings),
        ):
            self.stdout.write(f"{label}: {result.created} {verb}, {result.existing} ya existían")

    def _ticket_types(self) -> dict[ItilClass, TicketType]:
        types: dict[ItilClass, TicketType] = {}
        for itil_class in ItilClass:
            ticket_type = (
                TicketType.objects.filter(is_active=True, itil_class=itil_class)
                .order_by("name")
                .first()
            )
            if ticket_type is None:
                raise CommandError(
                    f"No hay tipos de ticket activos de la clase «{itil_class.label}»: "
                    "ejecute bootstrap primero."
                )
            types[itil_class] = ticket_type
        return types


def _count(result: BootstrapResult, created: bool) -> None:
    if created:
        result.created += 1
    else:
        result.existing += 1
