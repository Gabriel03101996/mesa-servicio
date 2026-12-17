"""Create fictitious tickets for development (TKT-08: try the work lists with volume).

Refuses to run unless DEBUG is True. time-machine and factory_boy's Faker are development
dependencies (requirements/dev.in), so they are imported only after that check. Tickets
are created with ``services.create_ticket`` and moved with ``workflow.transition`` at past
instants, so their deadlines, warnings and history are those of real tickets:

- most are spread over the last four weeks of working hours, in every open state and
  Resuelto (the oldest open ones end up breached);
- every ``DUE_EVERY``-th is a P1 incident (24x7 calendar) created 3 h 30 min ago: past
  75 % of its 4 h target, so "Por vencer";
- every ``BREACHED_EVERY``-th is a P1 incident created 6 h ago: "Incumplidos".
"""

from __future__ import annotations

import datetime as dt
import secrets
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import Contact, User
from apps.accounts.services import create_contact
from apps.catalog.models import (
    Category,
    ClosureCode,
    ClosureScope,
    ClosureUsage,
    Impact,
    ItilClass,
    TicketType,
    Urgency,
)
from apps.catalog.selectors import validate_itil_configuration
from apps.contracts.models import Entity
from apps.staff.models import COORDINATOR_ROLES, LINKABLE_ROLES, SupportGroup
from apps.tickets.models import Channel, Ticket, TicketStatus
from apps.tickets.services import create_ticket
from apps.tickets.workflow import transition

S = TicketStatus
CONTACTS = 8
DUE_EVERY = 7
BREACHED_EVERY = 9
SPREAD_DAYS = 28
STEP = dt.timedelta(minutes=20)
# Path from Nuevo to each seeded state (spec 2.5).
PATHS: dict[str, tuple[str, ...]] = {
    S.NEW: (),
    S.ASSIGNED: (S.ASSIGNED,),
    S.IN_PROGRESS: (S.ASSIGNED, S.IN_PROGRESS),
    S.ON_HOLD: (S.ASSIGNED, S.IN_PROGRESS, S.ON_HOLD),
    S.RESOLVED: (S.ASSIGNED, S.IN_PROGRESS, S.RESOLVED),
}
STATE_CYCLE = (S.NEW, S.ASSIGNED, S.IN_PROGRESS, S.ON_HOLD, S.IN_PROGRESS, S.RESOLVED)
LEVELS = (Impact.LOW, Impact.MEDIUM, Impact.HIGH)
URGENCIES = (Urgency.LOW, Urgency.MEDIUM, Urgency.HIGH)
SUBJECTS = (
    "No carga el módulo de nómina",
    "Error de conexión a la VPN",
    "Solicitud de creación de usuario en SECOP",
    "Impresora del despacho sin conexión",
    "Actualización del certificado de firma digital",
    "Lentitud en el sistema de gestión documental",
    "Restablecer contraseña del correo institucional",
    "Instalación de software ofimático",
)


class Command(BaseCommand):
    help = (
        "Crea tickets ficticios en estados y fechas variados, con algunos por vencer y "
        "vencidos (solo DEBUG)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--count", type=int, default=60, help="Número de tickets a crear (60 por defecto)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG:
            raise CommandError("seed_dev_tickets solo puede ejecutarse con DEBUG=True.")
        count: int = options["count"]
        if count < 1:
            raise CommandError("--count debe ser mayor o igual a 1.")
        problems = validate_itil_configuration()
        if problems:
            raise CommandError(
                "La configuración ITIL está incompleta: ejecute bootstrap primero. "
                + " ".join(problems)
            )

        import time_machine  # development-only dependency, see the module docstring
        from faker import Faker

        fake = Faker("es_CO")
        now = timezone.now()
        with transaction.atomic():
            self.by = self._author()
            self.agents = self._agents()
            self.groups = list(SupportGroup.objects.filter(is_active=True).order_by("pk"))
            if not self.groups:
                raise CommandError("No hay grupos de soporte: ejecute seed_dev_staff primero.")
            contacts = self._contacts(fake)
            types = list(TicketType.objects.filter(is_active=True).order_by("pk"))
            incident = next(t for t in types if t.itil_class == ItilClass.INCIDENT)
            self.category = Category.objects.filter(is_active=True).order_by("pk").first()

            for index in range(count):
                requester = contacts[index % len(contacts)]
                subject = SUBJECTS[index % len(SUBJECTS)]
                if index % DUE_EVERY == DUE_EVERY - 1:
                    plan = (
                        now - dt.timedelta(hours=3, minutes=30),
                        incident,
                        Impact.HIGH,
                        Urgency.HIGH,
                        S.IN_PROGRESS,
                    )
                elif index % BREACHED_EVERY == BREACHED_EVERY - 1:
                    plan = (
                        now - dt.timedelta(hours=6),
                        incident,
                        Impact.HIGH,
                        Urgency.HIGH,
                        S.ASSIGNED,
                    )
                else:
                    plan = (
                        self._spread_instant(now, index),
                        types[index % len(types)],
                        LEVELS[index % 3],
                        URGENCIES[(index // 3) % 3],
                        STATE_CYCLE[index % len(STATE_CYCLE)],
                    )
                created_at, ticket_type, impact, urgency, state = plan
                with time_machine.travel(created_at, tick=False) as clock:
                    ticket = create_ticket(
                        ticket_type=ticket_type,
                        subject=subject,
                        description=fake.paragraph(nb_sentences=3),
                        requester=requester,
                        impact=impact,
                        urgency=urgency,
                        channel=(Channel.WEB, Channel.PHONE)[index % 2],
                        by=self.by,
                    )
                    moment = created_at
                    for step in self._path(ticket, state):
                        moment += STEP
                        clock.move_to(moment)
                        ticket = self._move(ticket, step, index)
        self.stdout.write(self.style.SUCCESS(f"{count} tickets creados."))

    @staticmethod
    def _spread_instant(now: dt.datetime, index: int) -> dt.datetime:
        """A working-hours instant 1 to SPREAD_DAYS days ago (Bogotá), never in the future."""
        day = timezone.localdate(now) - dt.timedelta(days=1 + index % SPREAD_DAYS)
        if day.weekday() >= 5:
            day -= dt.timedelta(days=day.weekday() - 4)  # weekend -> the Friday before
        local = dt.datetime.combine(
            day, dt.time(7 + index % 8, (index * 7) % 60), tzinfo=timezone.get_current_timezone()
        )
        return local

    def _path(self, ticket: Ticket, state: str) -> tuple[str, ...]:
        if state == S.RESOLVED and (self.category is None or self._code(ticket) is None):
            state = S.IN_PROGRESS  # no catalog to resolve with: stop one step earlier
        return PATHS[state]

    @staticmethod
    def _code(ticket: Ticket) -> ClosureCode | None:
        return (
            ClosureCode.objects.filter(is_active=True, usage=ClosureUsage.RESOLVE)
            .filter(Q(applies_to=ClosureScope.BOTH) | Q(applies_to=ticket.ticket_type.itil_class))
            .order_by("pk")
            .first()
        )

    def _move(self, ticket: Ticket, target: str, index: int) -> Ticket:
        data: dict[str, Any] = {}
        if target == S.ASSIGNED:
            data = {
                "group": self.groups[index % len(self.groups)],
                "assignee": self.agents[index % len(self.agents)],
            }
        elif target == S.ON_HOLD:
            data = {"reason": "Esperando información del solicitante"}
        elif target == S.RESOLVED:
            data = {
                "category": self.category,
                "closure_code": self._code(ticket),
                "resolution_note": "Se aplicó la corrección y el usuario confirmó el servicio.",
            }
        return transition(ticket, target, self.by, ticket.version, **data)

    def _author(self) -> User:
        author = (
            User.objects.filter(is_active=True, role__in=COORDINATOR_ROLES).order_by("pk").first()
        )
        if author is None:
            raise CommandError(
                "No hay un Administrador ni un Coordinador activo: ejecute seed_dev_users primero."
            )
        return author

    @staticmethod
    def _agents() -> list[User]:
        return list(User.objects.filter(is_active=True, role__in=LINKABLE_ROLES).order_by("pk"))

    def _contacts(self, fake: Any) -> list[Contact]:
        entities = list(
            Entity.objects.filter(is_active=True, is_placeholder=False).order_by("pk")[:4]
        )
        if not entities:
            raise CommandError("No hay entidades activas: registre al menos una entidad.")
        prefix = secrets.token_hex(3)  # emails stay unique when run again
        return [
            create_contact(
                email=f"solicitante-{prefix}-{n}@example.co",
                name=fake.name(),
                entity=entities[n % len(entities)],
                by=self.by,
            )
            for n in range(CONTACTS)
        ]
