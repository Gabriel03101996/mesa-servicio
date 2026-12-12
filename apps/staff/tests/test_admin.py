"""PER-01 admin; PER-05 (partial, until T38): document and personal phone for superusers only."""

from __future__ import annotations

from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core.permissions import Role
from apps.staff.models import StaffMember, SupportGroup
from apps.staff.tests.factories import (
    CategoryRoutingFactory,
    StaffMemberFactory,
    SupportGroupFactory,
)

pytestmark = pytest.mark.django_db

DOCUMENT = "1.098.765.432"
PHONE = "3009876543"


@pytest.fixture
def superuser_client() -> Client:
    user = get_user_model().objects.create_superuser(
        "root@example.co", "pass-12345-xyz", full_name="Root"
    )
    return login_verified(Client(), user)


@pytest.fixture
def staff_client() -> Client:
    """An admin user who is not a superuser, with view/change rights on staff records."""
    user = UserFactory.create(role=Role.COORDINADOR, is_staff=True)
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="staff",
            codename__in=["view_staffmember", "change_staffmember", "add_staffmember"],
        )
    )
    return login_verified(Client(), user)


@pytest.fixture
def member() -> StaffMember:
    return StaffMemberFactory.create(
        full_name="Ana Pérez", document_number=DOCUMENT, personal_phone=PHONE
    )


def _change_url(member: StaffMember) -> str:
    return reverse("admin:staff_staffmember_change", args=[member.pk])


def test_per05_superuser_sees_document_and_personal_phone(
    superuser_client: Client, member: StaffMember
) -> None:
    content = superuser_client.get(_change_url(member)).content.decode()
    assert DOCUMENT in content
    assert PHONE in content


def test_per05_other_admin_users_do_not_see_sensitive_fields(
    staff_client: Client, member: StaffMember
) -> None:
    response = staff_client.get(_change_url(member))
    assert response.status_code == 200
    content = response.content.decode()
    assert "Ana Pérez" in content
    assert DOCUMENT not in content
    assert PHONE not in content
    assert 'name="document_number"' not in content
    assert 'name="personal_phone"' not in content


def test_per05_other_admin_users_cannot_open_history(
    staff_client: Client, member: StaffMember
) -> None:
    url = reverse("admin:staff_staffmember_history", args=[member.pk])
    assert staff_client.get(url).status_code == 403
    version = member.history.first()
    assert version is not None
    url = reverse("admin:staff_staffmember_simple_history", args=[member.pk, version.history_id])
    assert staff_client.get(url).status_code == 403


def test_per05_superuser_history_pages_render(
    superuser_client: Client, member: StaffMember
) -> None:
    url = reverse("admin:staff_staffmember_history", args=[member.pk])
    assert superuser_client.get(url).status_code == 200
    version = member.history.first()
    assert version is not None
    url = reverse("admin:staff_staffmember_simple_history", args=[member.pk, version.history_id])
    assert superuser_client.get(url).status_code == 200


def test_per05_other_admin_user_saves_without_touching_the_document(
    staff_client: Client, member: StaffMember
) -> None:
    data = {
        "full_name": "Ana María Pérez",
        "position": member.position,
        "level": member.level,
        "work_email": "",
        "work_phone": "",
        "hire_date": "2025-01-15",
        "status": member.status,
    }
    response = staff_client.post(_change_url(member), data)
    assert response.status_code == 302, response.content.decode()[:2000]
    member.refresh_from_db()
    assert member.full_name == "Ana María Pérez"
    assert member.document_number == DOCUMENT
    assert member.personal_phone == PHONE


def test_per01_add_form_accepts_document_and_rejects_duplicate(
    superuser_client: Client, member: StaffMember
) -> None:
    group = SupportGroupFactory.create()
    data: dict[str, Any] = {
        "full_name": "Luis Gómez",
        "document_number": "52.111.222",
        "position": "Ingeniero",
        "level": "N2",
        "groups": [group.pk],
        "work_email": "luis@empresa.co",
        "work_phone": "",
        "personal_phone": "",
        "hire_date": "2025-03-01",
        "status": "active",
    }
    url = reverse("admin:staff_staffmember_add")
    assert superuser_client.post(url, data).status_code == 302
    created = StaffMember.objects.get(full_name="Luis Gómez")
    assert created.created_by is not None
    assert list(created.groups.all()) == [group]

    duplicate = {**data, "full_name": "Otro", "document_number": "1 098 765 432"}
    response = superuser_client.post(url, duplicate)
    assert response.status_code == 200
    assert "Ya existe una ficha con ese número de documento." in response.content.decode()
    assert not StaffMember.objects.filter(full_name="Otro").exists()


def test_per05_search_by_document_only_for_superusers(
    superuser_client: Client, staff_client: Client, member: StaffMember
) -> None:
    StaffMemberFactory.create(full_name="Carlos Ruiz")
    url = reverse("admin:staff_staffmember_changelist")
    content = superuser_client.get(url, {"q": "1098765432"}).content.decode()
    assert "Ana Pérez" in content
    assert "Carlos Ruiz" not in content
    content = staff_client.get(url, {"q": "1098765432"}).content.decode()
    assert "Ana Pérez" not in content
    by_name = superuser_client.get(url, {"q": "carlos"}).content.decode()
    assert "Carlos Ruiz" in by_name


def test_per01_group_admin_rejects_invalid_coordinator(superuser_client: Client) -> None:
    agent = UserFactory.create(role=Role.AGENTE)
    data = {"name": "Mesa N1", "level": "N1", "coordinator": agent.pk, "is_active": "on"}
    response = superuser_client.post(reverse("admin:staff_supportgroup_add"), data)
    assert response.status_code == 200
    assert not SupportGroup.objects.exists()
    coordinator = UserFactory.create(role=Role.COORDINADOR)
    data["coordinator"] = coordinator.pk
    response = superuser_client.post(reverse("admin:staff_supportgroup_add"), data)
    assert response.status_code == 302
    assert SupportGroup.objects.get().coordinator == coordinator


def test_per01_admin_pages_render_and_delete_is_forbidden(superuser_client: Client) -> None:
    routing = CategoryRoutingFactory.create()
    member = StaffMemberFactory.create()
    for name, pk in (
        ("staff_supportgroup", routing.group.pk),
        ("staff_staffmember", member.pk),
        ("staff_categoryrouting", routing.pk),
    ):
        assert superuser_client.get(reverse(f"admin:{name}_changelist")).status_code == 200
        assert superuser_client.get(reverse(f"admin:{name}_change", args=[pk])).status_code == 200
    for name, pk in (("staff_supportgroup", routing.group.pk), ("staff_staffmember", member.pk)):
        response = superuser_client.get(reverse(f"admin:{name}_delete", args=[pk]))
        assert response.status_code == 403
