"""TKT-06 (T41): accounts.Contact, the requester of every ticket (spec 8.2)."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.accounts.models import Contact
from apps.accounts.tests.factories import ContactFactory, UserFactory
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
