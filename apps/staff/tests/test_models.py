"""PER-01: support groups and staff records, checked against PostgreSQL."""

from __future__ import annotations

import base64

import pytest
from django.core.exceptions import FieldError, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import override_settings

from apps.accounts.tests.factories import UserFactory
from apps.catalog.tests.factories import ServiceFactory
from apps.core.fields import blind_index
from apps.core.permissions import Role
from apps.staff.models import StaffMember, StaffStatus, SupportLevel
from apps.staff.selectors import eligible_coordinators
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db

KEY_OLD = base64.urlsafe_b64encode(b"o" * 32).decode()
KEY_NEW = base64.urlsafe_b64encode(b"n" * 32).decode()


def _raw(table: str, column: str, where: str, pk: int) -> list[str]:
    """Stored values read with plain SQL, bypassing the field's decryption."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {column} FROM {table} WHERE {where} = %s", [pk])  # noqa: S608
        return [row[0] for row in cursor.fetchall()]


# --- Encryption at rest -----------------------------------------------------------------------


def test_per01_document_is_not_stored_in_plain_text() -> None:
    """PER-01 / spec 8.1: neither the table nor its history holds the document in clear."""
    member = StaffMemberFactory.create(document_number="1.098.765.432", personal_phone="3001234567")
    for table, where in (("staff_staffmember", "id"), ("staff_historicalstaffmember", "id")):
        documents = _raw(table, "document_number", where, member.pk)
        phones = _raw(table, "personal_phone", where, member.pk)
        assert documents and phones
        for stored in (*documents, *phones):
            assert "1098765432" not in stored
            assert "1.098.765.432" not in stored
            assert "3001234567" not in stored
            assert stored.startswith("gAAAAA")  # Fernet token, version byte 0x80
    hashes = _raw("staff_staffmember", "document_hash", "id", member.pk)
    assert hashes == [blind_index("1098765432")]


def test_per01_document_roundtrip_through_the_database() -> None:
    """PER-01: the ORM returns the plaintext the user typed."""
    member = StaffMemberFactory.create(document_number="CC 79.123.456", personal_phone="")
    fresh = StaffMember.objects.get(pk=member.pk)
    assert fresh.document_number == "CC 79.123.456"
    assert fresh.personal_phone == ""
    assert _raw("staff_staffmember", "personal_phone", "id", member.pk) == [""]


def test_per01_record_reads_with_previous_key_after_rotation() -> None:
    """PER-01: rotate by putting the new key first; old rows still read, new saves use it."""
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_OLD]):
        member = StaffMemberFactory.create(document_number="52123456")
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_NEW, KEY_OLD]):
        fresh = StaffMember.objects.get(pk=member.pk)
        assert fresh.document_number == "52123456"
        fresh.save()  # re-encrypts with the new key; the hash does not change
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_NEW]):
        assert StaffMember.objects.get(pk=member.pk).document_number == "52123456"
    assert StaffMember.objects.filter(document_hash=blind_index("52123456")).count() == 1


def test_per01_encrypted_fields_cannot_be_filtered() -> None:
    """PER-01: search goes through the blind index, never the token."""
    with pytest.raises(FieldError):
        StaffMember.objects.filter(document_number="52123456")
    assert not StaffMember.objects.filter(personal_phone__isnull=True).exists()


# --- Unique document ----------------------------------------------------------------------------


@pytest.mark.parametrize("second", ["1234567", "1.234.567", "1 234 567", " 1-234-567 "])
def test_per01_duplicate_document_rejected_by_database(second: str) -> None:
    """PER-01: the same document in another format violates the unique blind index."""
    StaffMemberFactory.create(document_number="1.234.567")
    with pytest.raises(IntegrityError), transaction.atomic():
        StaffMemberFactory.create(document_number=second)


def test_per01_duplicate_document_rejected_by_raw_sql() -> None:
    """PER-01: the constraint is in PostgreSQL, not only in the ORM."""
    first = StaffMemberFactory.create(document_number="1234567")
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO staff_staffmember (created_at, updated_at, full_name, document_number,"
            " document_hash, position, level, work_email, work_phone, personal_phone,"
            " hire_date, status) VALUES (now(), now(), 'X', 'x', %s, 'X', 'N1', '', '', '',"
            " '2025-01-01', 'active')",
            [first.document_hash],
        )


def test_per01_duplicate_document_has_a_readable_validation_message() -> None:
    """PER-01: forms get a message on the document field instead of a database error."""
    StaffMemberFactory.create(document_number="1.234.567")
    member = StaffMemberFactory.build(document_number="1 234 567")
    with pytest.raises(ValidationError) as exc:
        member.full_clean()
    assert exc.value.message_dict["document_number"] == [
        "Ya existe una ficha con ese número de documento."
    ]


def test_per01_editing_own_record_is_not_a_duplicate() -> None:
    member = StaffMemberFactory.create(document_number="1234567")
    member.document_number = "1.234.567"
    member.full_clean()
    member.save(update_fields=["document_number"])
    member.refresh_from_db()
    assert member.document_number == "1.234.567"
    assert member.document_hash == blind_index("1234567")


def test_per01_update_fields_keeps_hash_in_step() -> None:
    member = StaffMemberFactory.create(document_number="1111111")
    member.document_number = "2222222"
    member.save(update_fields=["document_number"])
    assert _raw("staff_staffmember", "document_hash", "id", member.pk) == [blind_index("2222222")]


@pytest.mark.parametrize("document", ["", " .- "])
def test_per01_document_without_letters_or_digits_is_rejected(document: str) -> None:
    member = StaffMemberFactory.build(document_number=document)
    with pytest.raises(ValidationError) as exc:
        member.full_clean()
    assert "document_number" in exc.value.message_dict


@pytest.mark.parametrize(
    ("column", "value"),
    [("level", "N4"), ("status", "otro"), ("document_hash", "no-hex")],
)
def test_per01_check_constraints(column: str, value: str) -> None:
    member = StaffMemberFactory.create()
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE staff_staffmember SET {column} = %s WHERE id = %s",  # noqa: S608
            [value, member.pk],
        )


def test_per01_full_record_fields() -> None:
    """PER-01: name, document, position, level, groups, skills, contact, hire date, status, user."""
    user = UserFactory.create()
    group = SupportGroupFactory.create()
    service = ServiceFactory.create()
    member = StaffMemberFactory.create(
        user=user,
        level=SupportLevel.N2,
        work_email="persona@empresa.co",
        work_phone="6011234567",
        personal_phone="3001234567",
    )
    member.groups.add(group)
    member.skills.add(service)
    member.full_clean()
    assert member.status == StaffStatus.ACTIVE
    assert user.staff_member == member
    assert list(group.members.all()) == [member]
    assert list(service.skilled_staff.all()) == [member]
    assert str(member) == member.full_name
    assert member.document_number not in str(member)
    assert member.history.count() == 1


def test_per01_user_link_is_one_to_one() -> None:
    user = UserFactory.create()
    StaffMemberFactory.create(user=user)
    with pytest.raises(IntegrityError), transaction.atomic():
        StaffMemberFactory.create(user=user)


# --- Support groups -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.ADMINISTRADOR])
def test_per01_coordinator_with_valid_role_is_accepted(role: Role) -> None:
    group = SupportGroupFactory.build(coordinator=UserFactory.create(role=role))
    group.full_clean()


@pytest.mark.parametrize("role", [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_per01_coordinator_with_invalid_role_is_rejected(role: Role) -> None:
    group = SupportGroupFactory.build(coordinator=UserFactory.create(role=role))
    with pytest.raises(ValidationError) as exc:
        group.full_clean()
    assert exc.value.error_dict["coordinator"][0].code == "invalid_coordinator"


def test_per01_inactive_coordinator_is_rejected() -> None:
    coordinator = UserFactory.create(role=Role.COORDINADOR, is_active=False)
    group = SupportGroupFactory.build(coordinator=coordinator)
    with pytest.raises(ValidationError) as exc:
        group.full_clean()
    assert "coordinator" in exc.value.message_dict


def test_per01_coordinator_choices_are_limited() -> None:
    valid = UserFactory.create(role=Role.COORDINADOR)
    UserFactory.create(role=Role.AGENTE)
    UserFactory.create(role=Role.ADMINISTRADOR, is_active=False)
    assert list(eligible_coordinators()) == [valid]


def test_per01_group_name_is_unique() -> None:
    SupportGroupFactory.create(name="Mesa N1")
    with pytest.raises(IntegrityError), transaction.atomic():
        SupportGroupFactory.create(name="Mesa N1")


def test_per01_group_level_check_constraint() -> None:
    group = SupportGroupFactory.create()
    assert group.history.count() == 1
    assert str(group) == group.name
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE staff_supportgroup SET level = 'N9' WHERE id = %s", [group.pk])
