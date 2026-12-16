"""factory_boy factories for the staff models (PER-01)."""

from __future__ import annotations

import datetime as dt

import factory
from django.utils import timezone

from apps.accounts.tests.factories import UserFactory
from apps.catalog.tests.factories import CategoryFactory
from apps.core.permissions import Role
from apps.staff.models import (
    Absence,
    AbsenceKind,
    CategoryRouting,
    StaffMember,
    SupportGroup,
    SupportLevel,
)


class SupportGroupFactory(factory.django.DjangoModelFactory[SupportGroup]):
    class Meta:
        model = SupportGroup

    name = factory.Sequence(lambda n: f"Grupo {n}")
    level = SupportLevel.N1
    coordinator = factory.SubFactory(UserFactory, role=Role.COORDINADOR)


class StaffMemberFactory(factory.django.DjangoModelFactory[StaffMember]):
    class Meta:
        model = StaffMember
        skip_postgeneration_save = True

    full_name = factory.Sequence(lambda n: f"Persona {n}")
    document_number = factory.Sequence(lambda n: f"{10_000_000 + n}")
    position = "Analista de soporte"
    level = SupportLevel.N1
    hire_date = dt.date(2025, 1, 15)


class CategoryRoutingFactory(factory.django.DjangoModelFactory[CategoryRouting]):
    class Meta:
        model = CategoryRouting

    category = factory.SubFactory(CategoryFactory)
    group = factory.SubFactory(SupportGroupFactory)


class AbsenceFactory(factory.django.DjangoModelFactory[Absence]):
    """PER-02. Dates relative to today (Bogotá) so tests never become time bombs."""

    class Meta:
        model = Absence

    staff_member = factory.SubFactory(StaffMemberFactory)
    start_date = factory.LazyFunction(timezone.localdate)
    end_date = factory.LazyAttribute(lambda o: o.start_date + dt.timedelta(days=2))
    kind = AbsenceKind.VACATION
