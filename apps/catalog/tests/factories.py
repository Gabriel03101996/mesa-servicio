"""factory_boy factories for the catalog models (CFG-01)."""

from __future__ import annotations

import factory

from apps.catalog.models import (
    BusinessCalendar,
    Category,
    ClosureCode,
    ItilClass,
    NumberingPolicy,
    Priority,
    PriorityMatrix,
    Service,
    SLAPolicy,
    SLATarget,
    TicketType,
)


class ServiceFactory(factory.django.DjangoModelFactory[Service]):
    class Meta:
        model = Service

    name = factory.Sequence(lambda n: f"Servicio {n}")


class CategoryFactory(factory.django.DjangoModelFactory[Category]):
    class Meta:
        model = Category

    service = factory.SubFactory(ServiceFactory)
    name = factory.Sequence(lambda n: f"Categoría {n}")


class BusinessCalendarFactory(factory.django.DjangoModelFactory[BusinessCalendar]):
    class Meta:
        model = BusinessCalendar

    name = factory.Sequence(lambda n: f"Calendario {n}")


class SLAPolicyFactory(factory.django.DjangoModelFactory[SLAPolicy]):
    class Meta:
        model = SLAPolicy

    name = factory.Sequence(lambda n: f"Política {n}")


class SLATargetFactory(factory.django.DjangoModelFactory[SLATarget]):
    class Meta:
        model = SLATarget

    policy = factory.SubFactory(SLAPolicyFactory)
    priority = Priority.P3
    response_minutes = 240
    resolution_minutes = 1440
    calendar = factory.SubFactory(BusinessCalendarFactory)


class PriorityMatrixFactory(factory.django.DjangoModelFactory[PriorityMatrix]):
    class Meta:
        model = PriorityMatrix

    impact = "high"
    urgency = "high"
    priority = Priority.P1


class ClosureCodeFactory(factory.django.DjangoModelFactory[ClosureCode]):
    class Meta:
        model = ClosureCode

    code = factory.Sequence(lambda n: f"COD-{n}")
    name = factory.Sequence(lambda n: f"Código {n}")


def _letter_prefix(n: int) -> str:
    """Letters-only prefix (spec 2.1): QAAA, QAAB, ... never INC, SS or SD."""
    letters = ""
    for _ in range(3):
        n, digit = divmod(n, 26)
        letters = chr(65 + digit) + letters
    return f"Q{letters}"


class TicketTypeFactory(factory.django.DjangoModelFactory[TicketType]):
    class Meta:
        model = TicketType

    name = factory.Sequence(lambda n: f"Tipo {n}")
    prefix = factory.Sequence(_letter_prefix)
    itil_class = ItilClass.INCIDENT


class NumberingPolicyFactory(factory.django.DjangoModelFactory[NumberingPolicy]):
    class Meta:
        model = NumberingPolicy

    year = factory.Sequence(lambda n: 2030 + n)
