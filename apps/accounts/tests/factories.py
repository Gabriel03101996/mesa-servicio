"""factory_boy factories for users (USR-01, USR-02)."""

from __future__ import annotations

import factory

from apps.accounts.models import Contact, User
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role


class UserFactory(factory.django.DjangoModelFactory[User]):
    """An active Agente by default; a Solicitante gets an entity.

    Writes the role directly, as fixtures do; the application changes it only through
    ``assign_role``. The role group is not added here.
    """

    class Meta:
        model = User
        skip_postgeneration_save = True

    email = factory.Sequence(lambda n: f"usuario{n}@example.co")
    full_name = factory.Sequence(lambda n: f"Usuario {n}")
    role = Role.AGENTE
    entity = factory.Maybe(
        factory.LazyAttribute(lambda obj: obj.role == Role.SOLICITANTE),
        yes_declaration=factory.SubFactory(EntityFactory),
        no_declaration=None,
    )
    password = factory.django.Password("clave-segura-12345")


class ContactFactory(factory.django.DjangoModelFactory[Contact]):
    class Meta:
        model = Contact

    email = factory.Sequence(lambda n: f"contacto{n}@entidad.gov.co")
    name = factory.Sequence(lambda n: f"Contacto {n}")
    entity = factory.SubFactory(EntityFactory)
