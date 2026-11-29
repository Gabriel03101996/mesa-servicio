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
    from django.contrib.auth import get_user_model

    counter = {"n": 0}

    def _make(*, groups: tuple[Group, ...] = (), **extra: Any) -> Any:
        counter["n"] += 1
        user = get_user_model().objects.create_user(
            email=f"user{counter['n']}@example.com", password="x-Pass-12345", **extra
        )
        user.groups.set(groups)
        return user

    return _make
