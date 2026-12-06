"""USR-01: database constraints of the user's role and entity (spec 8.2)."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


def _rejected(constraint: str, **fields: object) -> None:
    with pytest.raises(IntegrityError, match=constraint), transaction.atomic():
        UserFactory.create(**fields)


def test_usr01_empty_role_rejected_for_regular_user() -> None:
    _rejected("accounts_user_role_required_ck", role="")


def test_usr01_empty_role_allowed_for_superuser() -> None:
    user = User.objects.create_superuser("root@example.co", "clave-segura-12345", full_name="R")
    assert user.role == ""


def test_usr01_invalid_role_rejected() -> None:
    _rejected("accounts_user_role_valid_ck", role="Jefe")


def test_usr01_requester_without_entity_rejected() -> None:
    _rejected("accounts_user_requester_entity_ck", role=Role.SOLICITANTE, entity=None)


def test_usr01_requester_with_entity_accepted() -> None:
    user = UserFactory.create(role=Role.SOLICITANTE)
    assert user.entity is not None


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE, Role.CONSULTA])
def test_usr01_entity_rejected_for_other_roles(role: Role) -> None:
    _rejected("accounts_user_entity_only_requester_ck", role=role, entity=EntityFactory.create())


def test_usr01_superuser_without_role_cannot_have_entity() -> None:
    entity = EntityFactory.create()
    with (
        pytest.raises(IntegrityError, match="accounts_user_entity_only_requester_ck"),
        transaction.atomic(),
    ):
        User.objects.create_superuser(
            "root@example.co", "clave-segura-12345", full_name="R", entity=entity
        )
