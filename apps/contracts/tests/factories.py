"""factory_boy factories for client entities (CON-01)."""

from __future__ import annotations

import factory

from apps.contracts.models import Entity, EntityDomain
from apps.contracts.validators import compute_nit_check_digit


class EntityFactory(factory.django.DjangoModelFactory[Entity]):
    class Meta:
        model = Entity

    name = factory.Sequence(lambda n: f"Entidad {n}")
    nit = factory.Sequence(lambda n: str(890_000_000 + n))
    dv = factory.LazyAttribute(lambda obj: compute_nit_check_digit(obj.nit))


class EntityDomainFactory(factory.django.DjangoModelFactory[EntityDomain]):
    class Meta:
        model = EntityDomain

    entity = factory.SubFactory(EntityFactory)
    domain = factory.Sequence(lambda n: f"entidad{n}.gov.co")
