"""Create fictitious users for development (USR-06: try the user list with real volume).

Refuses to run unless DEBUG is True. factory_boy is a development dependency
(requirements/dev.in), so it is imported only after that check.
"""

from __future__ import annotations

import secrets
from itertools import cycle
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.accounts.services import create_user_with_role
from apps.contracts.models import Entity
from apps.core.permissions import Role

MIN_ENTITIES = 4
INACTIVE_EVERY = 5  # about 20 % of the users are created inactive
FIRST_SEED_NIT = 890_000_000


class Command(BaseCommand):
    help = "Crea usuarios ficticios para desarrollo, con roles y entidades variados (solo DEBUG)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--count", type=int, default=30, help="Número de usuarios a crear (30 por defecto)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("seed_dev_users solo puede ejecutarse con DEBUG=True.")
        count: int = options["count"]
        if count < 1:
            raise CommandError("--count debe ser mayor o igual a 1.")

        import factory  # development-only dependency, see the module docstring

        tag = secrets.token_hex(3)  # emails stay unique when the command runs again

        class SeedUserData(factory.DictFactory):
            email = factory.Sequence(lambda n: f"semilla-{tag}-{n}@example.co")
            full_name = factory.Faker("name", locale="es_CO")

        with transaction.atomic():
            entities = self._entities()
            roles = cycle(Role)
            for index in range(count):
                role = next(roles)
                data: dict[str, str] = SeedUserData.create()
                entity = entities[index % len(entities)] if role == Role.SOLICITANTE else None
                consult = (
                    entities[index % len(entities) : index % len(entities) + 1 + index % 2]
                    if role == Role.CONSULTA
                    else []
                )
                user = create_user_with_role(
                    email=data["email"],
                    full_name=data["full_name"],
                    password=None,
                    role=role,
                    by=None,
                    entity=entity,
                    consult_entities=consult,
                )
                if index % INACTIVE_EVERY == INACTIVE_EVERY - 1:
                    user.is_active = False
                    user.save(update_fields=["is_active"])
        self.stdout.write(self.style.SUCCESS(f"Se crearon {count} usuarios."))

    def _entities(self) -> list[Entity]:
        """Active entities to spread among the users; creates some if there are too few."""
        from apps.contracts.tests.factories import EntityFactory

        entities = list(
            Entity.objects.filter(is_active=True, is_placeholder=False).order_by("pk")[:8]
        )
        used = set(Entity.objects.values_list("nit", flat=True))
        candidate = FIRST_SEED_NIT
        while len(entities) < MIN_ENTITIES:
            while str(candidate) in used:
                candidate += 1
            used.add(str(candidate))
            entities.append(
                EntityFactory.create(nit=str(candidate), name=f"Entidad de prueba {candidate}")
            )
        return entities
