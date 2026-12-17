"""TKT-06 (T41): accounts.Contact, the requester of every ticket (spec 8.2)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.accounts.models import Contact
from apps.accounts.selectors import search_contacts
from apps.accounts.services import create_contact, get_or_create_own_contact
from apps.accounts.tests.factories import ContactFactory, UserFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.exceptions import BusinessRuleViolation
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


def test_tkt06_contact_email_is_stored_lowercase() -> None:
    contact = ContactFactory.create(email="  Maria.Perez@Alcaldia.GOV.co ")
    contact.refresh_from_db()
    assert contact.email == "maria.perez@alcaldia.gov.co"


def test_tkt06_contact_email_is_unique_ignoring_case() -> None:
    existing = ContactFactory.create(email="soporte@entidad.gov.co")
    # bulk_create skips save(): the database alone must reject the other capitalization.
    with (
        pytest.raises(IntegrityError, match="accounts_contact_email_ci_unique"),
        transaction.atomic(),
    ):
        Contact.objects.bulk_create(
            [Contact(email="SOPORTE@entidad.gov.co", name="Otro", entity=existing.entity)]
        )


def test_tkt06_contact_user_is_optional_and_unique() -> None:
    ContactFactory.create(user=None)
    ContactFactory.create(user=None)  # several contacts without user
    user = UserFactory.create(role=Role.SOLICITANTE)
    ContactFactory.create(user=user)
    with pytest.raises(IntegrityError, match="accounts_contact_user_unique"), transaction.atomic():
        ContactFactory.create(user=user)


# --- T42: services of the new ticket screen (TKT-01) -------------------------------------------


def test_tkt01_create_contact_normalizes_and_rejects_duplicates() -> None:
    entity = EntityFactory.create()
    contact = create_contact(email=" Ana@Entidad.GOV.co ", name=" Ana ", entity=entity, by=None)
    assert (contact.email, contact.name, contact.entity) == ("ana@entidad.gov.co", "Ana", entity)
    with pytest.raises(ValidationError) as duplicate:
        create_contact(email="ANA@entidad.gov.co", name="Otra", entity=entity, by=None)
    assert "email" in duplicate.value.error_dict
    inactive = EntityFactory.create(is_active=False)
    with pytest.raises(ValidationError) as closed:
        create_contact(email="nuevo@entidad.gov.co", name="Nuevo", entity=inactive, by=None)
    assert "entity" in closed.value.error_dict


def test_tkt01_own_contact_is_created_once() -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    first = get_or_create_own_contact(user)
    assert (first.user, first.email, first.entity_id) == (user, user.email, user.entity_id)
    assert get_or_create_own_contact(user) == first
    assert Contact.objects.count() == 1


def test_tkt01_own_contact_of_another_entity_is_not_taken_over() -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    ContactFactory.create(email=user.email)  # another entity
    with pytest.raises(BusinessRuleViolation):
        get_or_create_own_contact(user)
    with pytest.raises(BusinessRuleViolation):
        get_or_create_own_contact(UserFactory.create(role=Role.AGENTE))


def test_tkt01_search_contacts_by_email_or_name() -> None:
    ana = ContactFactory.create(name="Ána Gómez", email="ana@hospital.gov.co")
    ContactFactory.create(name="Inactivo", email="ana.vieja@hospital.gov.co", is_active=False)
    assert list(search_contacts("ana gomez")) == [ana]  # accents ignored
    assert list(search_contacts("HOSPITAL")) == [ana]
    assert list(search_contacts("a")) == []  # too short
