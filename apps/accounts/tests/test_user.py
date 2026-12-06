"""Tests for the custom user model (FND-03; email uniqueness also backs USR-01)."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.accounts.forms import UserCreationForm
from apps.accounts.models import User
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


def test_fnd03_duplicate_email_with_different_case_is_rejected() -> None:
    User.objects.create_user("Ana@Example.co", "pass-12345-xyz", full_name="Ana", role=Role.AGENTE)
    with pytest.raises(IntegrityError, match="email"), transaction.atomic():
        # Bypass the manager's normalization: the database itself must reject it.
        User.objects.bulk_create([User(email="ANA@example.CO", full_name="Otra", role=Role.AGENTE)])


def test_fnd03_create_user_normalizes_email_to_lowercase() -> None:
    user = User.objects.create_user(
        "  Ana.Perez@Example.CO ", "pass-12345-xyz", full_name="Ana", role=Role.AGENTE
    )
    assert user.email == "ana.perez@example.co"
    assert not user.is_staff
    assert not user.is_superuser
    assert user.check_password("pass-12345-xyz")


def test_fnd03_create_superuser_sets_is_staff_and_is_superuser() -> None:
    admin = User.objects.create_superuser("root@example.co", "pass-12345-xyz", full_name="Root")
    assert admin.is_staff
    assert admin.is_superuser
    assert admin.is_active


@pytest.mark.parametrize("email", ["", "   ", None])
def test_fnd03_create_user_without_email_fails(email: str | None) -> None:
    with pytest.raises(ValueError):
        User.objects.create_user(email, "pass-12345-xyz", full_name="Sin correo")


def test_fnd03_creation_form_rejects_duplicate_email_ignoring_case() -> None:
    User.objects.create_user("ana@example.co", "pass-12345-xyz", full_name="Ana", role=Role.AGENTE)
    form = UserCreationForm(
        data={
            "email": "ANA@example.co",
            "full_name": "Otra Ana",
            "password1": "clave-segura-12345",
            "password2": "clave-segura-12345",
        }
    )
    assert not form.is_valid()
    assert "Ya existe un usuario con este correo" in form.errors["email"]
