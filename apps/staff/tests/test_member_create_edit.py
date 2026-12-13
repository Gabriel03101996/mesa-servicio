"""PER-05 (with PER-01): create and edit staff records with protected sensitive data."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.catalog.tests.factories import ServiceFactory
from apps.core.fields import blind_index
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role
from apps.staff.models import StaffMember, SupportLevel
from apps.staff.services import create_staff_member, update_staff_member
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db

CREATE_URL = "/personal/nuevo/"
DUPLICATE = "Ya existe una ficha con este documento"
KEEP_HELP = "Déjelo vacío para conservar el actual"
MANAGERS = [Role.ADMINISTRADOR, Role.COORDINADOR]
OTHERS = [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA]


def edit_url(member: StaffMember) -> str:
    return f"/personal/{member.pk}/editar/"


def logged(client: Client, role: str) -> tuple[Client, User]:
    user = UserFactory.create(role=role)
    login_verified(client, user)
    return client, user


def form_data(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "full_name": "Ana Pérez",
        "document_number": "1.098.765.432",
        "personal_phone": "300 123 4567",
        "position": "Analista de soporte",
        "level": SupportLevel.N2,
        "hire_date": "2026-02-01",
        "work_email": "ana.perez@empresa.co",
        "work_phone": "6011234567",
    }
    data.update(extra)
    return data


def audit_details(member: StaffMember) -> str:
    events = AuditEvent.objects.filter(object_type="staff.staffmember", object_id=str(member.pk))
    return json.dumps([event.detail for event in events], ensure_ascii=False)


# --- Permissions --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", MANAGERS)
def test_per05_admin_and_coordinator_create_member(client: Client, role: str) -> None:
    """PER-05: Administrador and Coordinador create a record; the document is normalized."""
    client, user = logged(client, role)
    group = SupportGroupFactory.create()
    service = ServiceFactory.create()
    assert client.get(CREATE_URL).status_code == 200
    response = client.post(
        CREATE_URL, form_data(groups=[group.pk], skills=[service.pk]), follow=False
    )
    member = StaffMember.objects.get()
    assert response.status_code == 302
    assert response["Location"] == edit_url(member)
    assert member.document_number == "1098765432"
    assert member.personal_phone == "300 123 4567"
    assert member.created_by == user
    assert list(member.groups.all()) == [group]
    assert list(member.skills.all()) == [service]
    event = AuditEvent.objects.get(action=AuditAction.STAFF_CREATED)
    assert event.actor == user
    assert event.object_id == str(member.pk)


@pytest.mark.parametrize("role", MANAGERS)
def test_per05_admin_and_coordinator_edit_member(client: Client, role: str) -> None:
    client, user = logged(client, role)
    member = StaffMemberFactory.create()
    assert client.get(edit_url(member)).status_code == 200
    response = client.post(
        edit_url(member), form_data(full_name="Ana María Pérez", document_number="")
    )
    assert response.status_code == 302
    member.refresh_from_db()
    assert member.full_name == "Ana María Pérez"
    assert member.updated_by == user
    event = AuditEvent.objects.get(action=AuditAction.STAFF_UPDATED)
    assert "full_name" in event.detail["changed"]


@pytest.mark.parametrize("role", OTHERS)
def test_per05_agent_requester_viewer_get_403(client: Client, role: str) -> None:
    client, _ = logged(client, role)
    member = StaffMemberFactory.create()
    assert client.get(CREATE_URL).status_code == 403
    assert client.post(CREATE_URL, form_data()).status_code == 403
    assert client.get(edit_url(member)).status_code == 403
    assert client.post(edit_url(member), form_data(document_number="")).status_code == 403
    assert StaffMember.objects.count() == 1


def test_per05_anonymous_is_sent_to_login(client: Client) -> None:
    response = client.get(CREATE_URL)
    assert response.status_code == 302
    assert "/ingresar/" in response["Location"]


@pytest.mark.parametrize("role", OTHERS)
def test_per05_services_reject_other_roles(role: str) -> None:
    by = UserFactory.create(role=role)
    member = StaffMemberFactory.create()
    with pytest.raises(PermissionDenied):
        create_staff_member(by=by, **_service_kwargs())
    with pytest.raises(PermissionDenied):
        update_staff_member(member, by=by, **_service_kwargs(document_number=""))


def _service_kwargs(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "full_name": "Ana Pérez",
        "document_number": "1098765432",
        "position": "Analista",
        "level": SupportLevel.N1,
        "hire_date": dt.date(2026, 2, 1),
    }
    data.update(extra)
    return data


# --- Document -----------------------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["1098765432", "1 098 765 432", "1-098-765-432"])
def test_per05_duplicate_document_other_format_is_rejected(client: Client, typed: str) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    StaffMemberFactory.create(document_number="1.098.765.432")
    response = client.post(CREATE_URL, form_data(document_number=typed))
    assert response.status_code == 200
    assert DUPLICATE in response.content.decode()
    assert StaffMember.objects.count() == 1


def test_per05_duplicate_document_rejected_by_service() -> None:
    by = UserFactory.create(role=Role.COORDINADOR)
    StaffMemberFactory.create(document_number="1098765432")
    with pytest.raises(ValidationError) as exc:
        create_staff_member(by=by, **_service_kwargs(document_number="1.098.765.432"))
    assert DUPLICATE in str(exc.value.message_dict["document_number"])


def test_per05_duplicate_document_rejected_on_edit(client: Client) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    StaffMemberFactory.create(document_number="55555555")
    member = StaffMemberFactory.create(document_number="66666666")
    response = client.post(edit_url(member), form_data(document_number="55.555.555"))
    assert response.status_code == 200
    assert DUPLICATE in response.content.decode()
    member.refresh_from_db()
    assert member.document_number == "66666666"


@pytest.mark.parametrize("document", ["1234", "1234567890123456", "..--  ", "12.34"])
def test_per05_invalid_document_is_rejected(client: Client, document: str) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    response = client.post(CREATE_URL, form_data(document_number=document))
    assert response.status_code == 200
    assert "entre 5 y 15 letras o dígitos" in response.content.decode()
    assert not StaffMember.objects.exists()


def test_per05_alphanumeric_document_is_upper_cased() -> None:
    by = UserFactory.create(role=Role.ADMINISTRADOR)
    member = create_staff_member(by=by, **_service_kwargs(document_number="ab-12345"))
    assert member.document_number == "AB12345"
    assert member.document_hash == blind_index("AB12345")


def test_per05_empty_document_keeps_current(client: Client) -> None:
    client, _ = logged(client, Role.COORDINADOR)
    member = StaffMemberFactory.create(document_number="77777777", personal_phone="3007777777")
    response = client.post(edit_url(member), form_data(document_number="", personal_phone=""))
    assert response.status_code == 302
    member.refresh_from_db()
    assert member.document_number == "77777777"
    assert member.personal_phone == "3007777777"


def test_per05_written_document_and_phone_replace(client: Client) -> None:
    client, _ = logged(client, Role.COORDINADOR)
    member = StaffMemberFactory.create(document_number="77777777", personal_phone="3007777777")
    response = client.post(
        edit_url(member), form_data(document_number="88.888.888", personal_phone="3108888888")
    )
    assert response.status_code == 302
    member.refresh_from_db()
    assert member.document_number == "88888888"
    assert member.document_hash == blind_index("88888888")
    assert member.personal_phone == "3108888888"
    event = AuditEvent.objects.get(action=AuditAction.STAFF_UPDATED)
    assert {"document_number", "personal_phone"} <= set(event.detail["changed"])


def test_per05_edit_without_changes_is_not_audited() -> None:
    by = UserFactory.create(role=Role.ADMINISTRADOR)
    member = create_staff_member(by=by, **_service_kwargs())
    update_staff_member(member, by=by, **_service_kwargs(document_number="1.098.765.432"))
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_UPDATED).exists()


# --- Linked user --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.AGENTE, Role.COORDINADOR, Role.ADMINISTRADOR])
def test_per05_link_user_with_allowed_role(role: str) -> None:
    by = UserFactory.create(role=Role.ADMINISTRADOR)
    linked = UserFactory.create(role=role)
    member = create_staff_member(by=by, **_service_kwargs(user=linked))
    assert member.user == linked


@pytest.mark.parametrize("role", [Role.SOLICITANTE, Role.CONSULTA])
def test_per05_link_user_with_other_role_is_rejected(role: str) -> None:
    by = UserFactory.create(role=Role.ADMINISTRADOR)
    linked = UserFactory.create(role=role)
    with pytest.raises(ValidationError) as exc:
        create_staff_member(by=by, **_service_kwargs(user=linked))
    assert "user" in exc.value.message_dict
    assert not StaffMember.objects.exists()


def test_per05_link_user_with_another_record_is_rejected() -> None:
    by = UserFactory.create(role=Role.ADMINISTRADOR)
    linked = UserFactory.create(role=Role.AGENTE)
    StaffMemberFactory.create(user=linked)
    other = StaffMemberFactory.create()
    with pytest.raises(ValidationError) as exc:
        update_staff_member(other, by=by, **_service_kwargs(document_number="", user=linked))
    assert "otra ficha" in str(exc.value.message_dict["user"])


def test_per05_linked_user_choices_in_form(client: Client) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    agent = UserFactory.create(role=Role.AGENTE, full_name="Agente Libre")
    taken = UserFactory.create(role=Role.AGENTE, full_name="Agente Ocupado")
    StaffMemberFactory.create(user=taken)
    UserFactory.create(role=Role.SOLICITANTE, full_name="Solicitante X")
    html = client.get(CREATE_URL).content.decode()
    assert f'value="{agent.pk}"' in html
    assert f'value="{taken.pk}"' not in html
    assert "Solicitante X" not in html


# --- What never leaves the server ---------------------------------------------------------------


def test_per05_initial_html_has_no_full_document(client: Client) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    member = StaffMemberFactory.create(document_number="1098765432", personal_phone="3001239876")
    html = client.get(edit_url(member)).content.decode()
    assert "1098765432" not in html
    assert "3001239876" not in html
    assert "••••••5432" in html
    assert "••••••9876" in html
    assert KEEP_HELP in html
    assert "Mostrar" in html


def test_per05_failed_edit_does_not_echo_stored_document(client: Client) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    member = StaffMemberFactory.create(document_number="1098765432")
    html = client.post(edit_url(member), form_data(document_number="", full_name="")).content
    assert b"1098765432" not in html


def test_per05_history_table_has_no_plain_document() -> None:
    """PER-05: the simple-history rows, read with plain SQL, hold no document in clear."""
    by = UserFactory.create(role=Role.ADMINISTRADOR)
    member = create_staff_member(
        by=by, **_service_kwargs(document_number="1098765432", personal_phone="3001239876")
    )
    update_staff_member(
        member,
        by=by,
        **_service_kwargs(document_number="2.098.765.432", personal_phone="3101239876"),
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT document_number, personal_phone FROM staff_historicalstaffmember WHERE id = %s",
            [member.pk],
        )
        rows = cursor.fetchall()
    assert len(rows) == 2
    stored = json.dumps(rows)
    for plain in ("1098765432", "2098765432", "3001239876", "3101239876"):
        assert plain not in stored


def test_per05_create_and_edit_audit_events_exclude_document_and_phone(client: Client) -> None:
    client, _ = logged(client, Role.ADMINISTRADOR)
    client.post(CREATE_URL, form_data(document_number="1.098.765.432"))
    member = StaffMember.objects.get()
    client.post(
        edit_url(member), form_data(document_number="2098765432", personal_phone="3109990000")
    )
    assert AuditEvent.objects.filter(action=AuditAction.STAFF_CREATED).count() == 1
    assert AuditEvent.objects.filter(action=AuditAction.STAFF_UPDATED).count() == 1
    details = audit_details(member)
    for plain in ("1098765432", "1.098.765.432", "2098765432", "300 123 4567", "3109990000"):
        assert plain not in details
