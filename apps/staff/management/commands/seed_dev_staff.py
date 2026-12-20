"""Create fictitious staff records for development (PER-03: try the directory with volume).

Refuses to run unless DEBUG is True. factory_boy (and its Faker) is a development dependency
(requirements/dev.in), so it is imported only after that check. Records are created through
``services.create_staff_member`` on behalf of the first active Administrador or Coordinador.
"""

from __future__ import annotations

import datetime as dt
import secrets
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.catalog.models import Service
from apps.staff.models import (
    COORDINATOR_ROLES,
    StaffStatus,
    SupportGroup,
    SupportLevel,
)
from apps.staff.services import create_staff_member

MIN_GROUPS = 3
MIN_SERVICES = 3
RETIRED_EVERY = 5  # about 20 % of the records are retired
POSITIONS = (
    "Analista de soporte",
    "Técnico de campo",
    "Ingeniero de infraestructura",
    "Especialista en redes",
    "Administrador de bases de datos",
    "Gestor de la mesa de servicio",
)
SEED_SERVICES = ("Servicio semilla correo", "Servicio semilla redes", "Servicio semilla SECOP")


class Command(BaseCommand):
    help = "Crea fichas de personal ficticias con grupos, niveles y especialidades (solo DEBUG)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--count", type=int, default=30, help="Número de fichas a crear (30 por defecto)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("seed_dev_staff solo puede ejecutarse con DEBUG=True.")
        count: int = options["count"]
        if count < 1:
            raise CommandError("--count debe ser mayor o igual a 1.")

        from faker import Faker  # development-only dependency, see the module docstring

        fake = Faker("es_CO")
        prefix = 10 + secrets.randbelow(80)  # documents stay unique when run again
        with transaction.atomic():
            by = self._author()
            groups = self._groups(by)
            services = self._services()
            for index in range(count):
                member = create_staff_member(
                    by=by,
                    full_name=fake.name(),
                    document_number=f"{prefix}{secrets.randbelow(10**8):08d}",
                    position=POSITIONS[index % len(POSITIONS)],
                    level=SupportLevel.values[index % len(SupportLevel.values)],
                    hire_date=dt.date(2020 + index % 6, 1 + index % 12, 1 + index % 28),
                    groups=groups[index % len(groups) : index % len(groups) + 1 + index % 2],
                    skills=services[: index % 3],
                    work_email=f"personal-{prefix}-{index}@example.co",
                    work_phone=f"601{secrets.randbelow(10**7):07d}",
                    personal_phone=f"3{secrets.randbelow(10**9):09d}",
                )
                if index % RETIRED_EVERY == RETIRED_EVERY - 1:
                    # Dev data only: seeded records have no open work nor linked user, so
                    # the retirement wizard (PER-04) is not needed to retire them.
                    member.status = StaffStatus.RETIRED
                    member.retired_on = min(
                        timezone.localdate(), member.hire_date + dt.timedelta(days=365)
                    )
                    member.retirement_reason = "Retiro de datos de desarrollo."
                    member.save(update_fields=["status", "retired_on", "retirement_reason"])
        self.stdout.write(self.style.SUCCESS(f"{count} fichas de personal creadas."))

    def _author(self) -> User:
        author = (
            User.objects.filter(is_active=True, role__in=COORDINATOR_ROLES).order_by("pk").first()
        )
        if author is None:
            raise CommandError(
                "No hay un Administrador ni un Coordinador activo: ejecute seed_dev_users primero."
            )
        return author

    def _groups(self, coordinator: User) -> list[SupportGroup]:
        groups = list(SupportGroup.objects.filter(is_active=True).order_by("name"))
        for level in SupportLevel.values[: max(0, MIN_GROUPS - len(groups))]:
            group, _created = SupportGroup.objects.get_or_create(
                name=f"Grupo semilla {level}",
                defaults={"level": level, "coordinator": coordinator},
            )
            groups.append(group)
        return groups

    def _services(self) -> list[Service]:
        services = list(Service.objects.filter(is_active=True).order_by("name"))
        for name in SEED_SERVICES[: max(0, MIN_SERVICES - len(services))]:
            service, _created = Service.objects.get_or_create(name=name)
            services.append(service)
        return services
