"""PER-03: seed_dev_staff creates varied fictitious staff records, only with DEBUG."""

from __future__ import annotations

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.core.permissions import Role
from apps.staff.models import StaffMember, StaffStatus

pytestmark = pytest.mark.django_db


@override_settings(DEBUG=False)
def test_per03_seed_refuses_without_debug() -> None:
    UserFactory.create(role=Role.COORDINADOR)
    with pytest.raises(CommandError, match="DEBUG=True"):
        call_command("seed_dev_staff", "--count", "3")
    assert not StaffMember.objects.exists()


@override_settings(DEBUG=True)
def test_per03_seed_requires_a_coordinator_or_admin() -> None:
    with pytest.raises(CommandError, match="seed_dev_users"):
        call_command("seed_dev_staff", "--count", "3")


@override_settings(DEBUG=True)
def test_per03_seed_rejects_count_below_one() -> None:
    with pytest.raises(CommandError, match="--count"):
        call_command("seed_dev_staff", "--count", "0")


@override_settings(DEBUG=True)
def test_per03_seed_creates_varied_members() -> None:
    UserFactory.create(role=Role.ADMINISTRADOR)
    call_command("seed_dev_staff", "--count", "10")
    call_command("seed_dev_staff", "--count", "2")  # runs again without document clashes
    members = StaffMember.objects.prefetch_related("groups", "skills")
    assert members.count() == 12
    assert {m.level for m in members} == {"N1", "N2", "N3"}
    assert {m.status for m in members} == {StaffStatus.ACTIVE, StaffStatus.RETIRED}
    assert all(m.groups.exists() for m in members)
    assert {len(m.skills.all()) for m in members} == {0, 1, 2}
    assert len({m.position for m in members}) > 1
