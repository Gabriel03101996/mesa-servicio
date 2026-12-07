"""USR-06: seed_dev_users creates fictitious users only in development."""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


def test_usr06_seed_dev_users_refuses_without_debug(settings: Settings) -> None:
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG=True"):
        call_command("seed_dev_users", count=5)
    assert User.objects.count() == 0


def test_usr06_seed_dev_users_creates_varied_users(settings: Settings) -> None:
    settings.DEBUG = True
    call_command("seed_dev_users", count=12)
    call_command("seed_dev_users", count=3)  # runs again without email clashes
    users = User.objects.all()
    assert users.count() == 15
    assert set(users.values_list("role", flat=True)) == set(Role.values)
    assert users.filter(is_active=False).exists()
    assert not users.filter(role=Role.SOLICITANTE, entity__isnull=True).exists()
    for viewer in users.filter(role=Role.CONSULTA):
        assert viewer.consult_entities.exists()


def test_usr06_seed_dev_users_rejects_a_count_below_one(settings: Settings) -> None:
    settings.DEBUG = True
    with pytest.raises(CommandError, match="--count"):
        call_command("seed_dev_users", count=0)
