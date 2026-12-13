"""PER-05: sensitive staff data is masked, revealed on demand and the lookup is audited."""

from __future__ import annotations

import logging

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role
from apps.staff.models import StaffMember
from apps.staff.selectors import mask_sensitive
from apps.staff.services import reveal_sensitive_value
from apps.staff.tests.factories import StaffMemberFactory

pytestmark = pytest.mark.django_db

DOCUMENT = "1098765432"
PHONE = "3001239876"
HTMX = {"HX-Request": "true"}


@pytest.fixture
def member() -> StaffMember:
    return StaffMemberFactory.create(document_number=DOCUMENT, personal_phone=PHONE)


def reveal_url(member: StaffMember, field: str = "documento") -> str:
    return f"/personal/{member.pk}/sensible/{field}/"


def logged(client: Client, role: str) -> tuple[Client, User]:
    user = UserFactory.create(role=role)
    login_verified(client, user)
    return client, user


@pytest.mark.parametrize(
    ("value", "masked"),
    [("1098765432", "••••••5432"), ("12345", "••••••2345"), ("1234", "••••••"), ("", "")],
)
def test_per05_mask_shows_last_four(value: str, masked: str) -> None:
    assert mask_sensitive(value) == masked


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR])
@pytest.mark.parametrize(
    ("slug", "field", "plain"),
    [
        ("documento", "document_number", DOCUMENT),
        ("telefono-personal", "personal_phone", PHONE),
    ],
)
def test_per05_reveal_returns_value_and_audits(
    client: Client, member: StaffMember, role: str, slug: str, field: str, plain: str
) -> None:
    client, user = logged(client, role)
    response = client.post(reveal_url(member, slug), headers=HTMX)
    assert response.status_code == 200
    assert plain in response.content.decode()
    assert "no-store" in response["Cache-Control"]
    event = AuditEvent.objects.get(action=AuditAction.SENSITIVE_DATA_VIEWED)
    assert event.actor == user
    assert event.object_type == "staff.staffmember"
    assert event.object_id == str(member.pk)
    assert event.detail == {"field": field}
    assert plain not in str(event.detail)


@pytest.mark.parametrize("role", [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_per05_reveal_without_permission_is_403(
    client: Client, member: StaffMember, role: str
) -> None:
    client, _ = logged(client, role)
    response = client.post(reveal_url(member), headers=HTMX)
    assert response.status_code == 403
    assert DOCUMENT not in response.content.decode()
    assert not AuditEvent.objects.filter(action=AuditAction.SENSITIVE_DATA_VIEWED).exists()


def test_per05_reveal_service_without_permission_is_denied(member: StaffMember) -> None:
    agent = UserFactory.create(role=Role.AGENTE)
    with pytest.raises(PermissionDenied):
        reveal_sensitive_value(member, "document_number", by=agent)
    assert not AuditEvent.objects.filter(action=AuditAction.SENSITIVE_DATA_VIEWED).exists()


def test_per05_reveal_service_refuses_other_fields(member: StaffMember) -> None:
    admin = UserFactory.create(role=Role.ADMINISTRADOR)
    with pytest.raises(ValueError, match="sensitive"):
        reveal_sensitive_value(member, "full_name", by=admin)


def test_per05_reveal_anonymous_is_sent_to_login(client: Client, member: StaffMember) -> None:
    response = client.post(reveal_url(member))
    assert response.status_code == 302
    assert DOCUMENT not in response.content.decode()


def test_per05_reveal_get_is_405(client: Client, member: StaffMember) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    assert client.get(reveal_url(member)).status_code == 405
    assert not AuditEvent.objects.exists()


def test_per05_reveal_unknown_field_is_404(client: Client, member: StaffMember) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    assert client.post(reveal_url(member, "nombre")).status_code == 404
    assert client.post(f"/personal/{member.pk + 1000}/sensible/documento/").status_code == 404


def test_per05_no_show_button_without_permission() -> None:
    """The component renders no "Mostrar" button when ``can_view`` is false."""
    from django.template.loader import render_to_string

    item = {
        "member_pk": 1,
        "slug": "documento",
        "label": "número de documento",
        "masked": "••••••5432",
        "can_view": False,
    }
    html = render_to_string("components/sensitive_value.html", {"item": item})
    assert "••••••5432" in html
    assert "Mostrar" not in html
    assert "hx-post" not in html
    html = render_to_string("components/sensitive_value.html", {"item": {**item, "can_view": True}})
    assert "Mostrar" in html


def test_per05_reveal_does_not_log_value(
    client: Client, member: StaffMember, caplog: pytest.LogCaptureFixture
) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    with caplog.at_level(logging.DEBUG):
        client.post(reveal_url(member), headers=HTMX)
        client.get(f"/personal/{member.pk}/editar/")
    assert DOCUMENT not in caplog.text
    assert PHONE not in caplog.text
