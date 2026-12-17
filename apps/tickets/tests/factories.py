"""Helpers to build tickets for the TKT tests.

Tickets are created through ``create_ticket`` and moved through ``transition`` so that
every fixture goes through the same rules as the application.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from apps.accounts.models import Contact, User
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.catalog import services as catalog_services
from apps.catalog.models import Category, ClosureCode, Impact, TicketType, Urgency
from apps.catalog.tests.factories import CategoryFactory
from apps.contracts.models import Entity
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role
from apps.staff.models import SupportGroup
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory
from apps.tickets.models import Channel, Ticket, TicketStatus
from apps.tickets.services import create_ticket
from apps.tickets.workflow import transition

S = TicketStatus


def load_itil_defaults() -> None:
    """Priority matrix, default SLA policy (without holidays), closure codes and types."""
    catalog_services.ensure_priority_matrix()
    catalog_services.ensure_default_sla_policy()
    catalog_services.ensure_closure_codes()
    catalog_services.ensure_ticket_types()


def user_with_role(
    role: str,
    *,
    groups: tuple[SupportGroup, ...] = (),
    consult: tuple[Entity, ...] = (),
    **extra: Any,
) -> User:
    """A user of ``role``: an Agente with a staff record in ``groups``, a Consulta user
    with ``consult`` entities (a new one if none)."""
    user = UserFactory.create(role=role, **extra)
    if role == Role.AGENTE:
        member = StaffMemberFactory.create(user=user, full_name=user.full_name)
        member.groups.add(*groups)
    if role == Role.CONSULTA:
        user.consult_entities.add(*(consult or (EntityFactory.create(),)))
    return user


@dataclass
class TicketWorld:
    """Everything a transition may need."""

    agent: User
    group: SupportGroup
    category: Category
    resolve_code: ClosureCode
    cancel_code: ClosureCode
    requester: Contact

    @classmethod
    def build(cls) -> TicketWorld:
        return cls(
            agent=UserFactory.create(),
            group=SupportGroupFactory.create(),
            category=CategoryFactory.create(),
            resolve_code=ClosureCode.objects.get(code="RESUELTO"),
            cancel_code=ClosureCode.objects.get(code="DUPLICADO"),
            requester=ContactFactory.create(),
        )

    def new_ticket(
        self,
        *,
        prefix: str = "INC",
        impact: str = Impact.LOW,
        urgency: str = Urgency.MEDIUM,
        channel: str = Channel.WEB,
        subject: str = "No carga el módulo de nómina",
        description: str = "Desde esta mañana aparece un error.",
        requester: Contact | None = None,
        **extra: Any,
    ) -> Ticket:
        return create_ticket(
            ticket_type=TicketType.objects.get(prefix=prefix),
            subject=subject,
            description=description,
            requester=requester or self.requester,
            impact=impact,
            urgency=urgency,
            channel=channel,
            by=self.agent,
            **extra,
        )

    def valid_data(self, source: str, target: str) -> dict[str, Any]:
        """Data that meets the requirements of ``source -> target``."""
        if target == S.ASSIGNED:
            return {"group": self.group, "assignee": self.agent}
        if target == S.ON_HOLD:
            return {"reason": "Esperando respuesta del solicitante"}
        if target == S.RESOLVED:
            return {
                "category": self.category,
                "closure_code": self.resolve_code,
                "resolution_note": "Se corrigió la configuración del módulo.",
            }
        if target == S.CANCELLED:
            return {"closure_code": self.cancel_code}
        return {}

    def move(self, ticket: Ticket, target: str, **data: Any) -> Ticket:
        payload = self.valid_data(ticket.status, target) | data
        return transition(ticket, target, self.agent, ticket.version, **payload)

    def ticket_in(self, status: str, **extra: Any) -> Ticket:
        """A ticket brought to ``status`` along the usual path."""
        ticket = self.new_ticket(**extra)
        for step in PATHS[status]:
            ticket = self.move(ticket, step)
        return ticket


PATHS: dict[str, tuple[str, ...]] = {
    S.NEW: (),
    S.ASSIGNED: (S.ASSIGNED,),
    S.IN_PROGRESS: (S.ASSIGNED, S.IN_PROGRESS),
    S.ON_HOLD: (S.ASSIGNED, S.IN_PROGRESS, S.ON_HOLD),
    S.RESOLVED: (S.ASSIGNED, S.IN_PROGRESS, S.RESOLVED),
    S.CLOSED: (S.ASSIGNED, S.IN_PROGRESS, S.RESOLVED, S.CLOSED),
    S.CANCELLED: (S.CANCELLED,),
}
