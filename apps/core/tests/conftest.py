from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth.models import Group

from apps.core import permissions
from apps.core.permissions import Role


@pytest.fixture(autouse=True)
def isolated_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with an empty rule registry."""
    monkeypatch.setattr(permissions, "_RULES", {})


@pytest.fixture
def role_groups(db: None) -> dict[str, Group]:
    return {role.value: Group.objects.get_or_create(name=role.value)[0] for role in Role}


@pytest.fixture
def make_user(db: None) -> Callable[..., Any]:
    """Create an active user with ``role`` (default Agente; a Solicitante gets an entity).

    ``role=""`` is valid only with ``is_superuser=True`` (accounts_user_role_required_ck).
    The role's group is not added: ``has_role`` reads ``User.role`` (USR-02).
    """
    from django.apps import apps
    from django.contrib.auth import get_user_model

    counter = {"n": 0}

    def _make(*, role: str | None = None, **extra: Any) -> Any:
        counter["n"] += 1
        if role is None:
            role = "" if extra.get("is_superuser") else Role.AGENTE
        if role == Role.SOLICITANTE and "entity" not in extra:
            entity_model = apps.get_model("contracts", "Entity")
            extra["entity"] = entity_model.objects.create(
                name=f"Entidad {counter['n']}", nit=str(800_000_000 + counter["n"]), dv=0
            )
        return get_user_model().objects.create_user(
            email=f"user{counter['n']}@example.com",
            password="x-Pass-12345",
            role=role,
            **extra,
        )

    return _make
