"""Staff write services (PER-01, PER-05; spec 7.3 rules 1-2).

The identity document and the personal phone never reach audit details or logs: audit
events carry field names only (spec 12.4, 12.5).
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.catalog.models import Service
from apps.core.audit import record_event
from apps.core.fields import blind_index, normalize_for_index
from apps.core.models import AuditAction
from apps.core.permissions import ensure_can
from apps.staff.models import LINKABLE_ROLES, StaffMember, SupportGroup
from apps.staff.rules import CREATE_MEMBER, EDIT_MEMBER, VIEW_SENSITIVE

DOCUMENT_MIN_LENGTH = 5
DOCUMENT_MAX_LENGTH = 15
_DOCUMENT_RE = re.compile(rf"^[0-9A-Z]{{{DOCUMENT_MIN_LENGTH},{DOCUMENT_MAX_LENGTH}}}$")

DUPLICATE_DOCUMENT_MESSAGE = _("Ya existe una ficha con este documento")
INVALID_DOCUMENT_MESSAGE = _(
    "El documento debe tener entre 5 y 15 letras o dígitos (puntos, guiones y espacios se ignoran)."
)
INVALID_LINKED_ROLE_MESSAGE = _(
    "Solo se puede vincular un usuario con rol Agente, Coordinador o Administrador."
)
LINKED_USER_TAKEN_MESSAGE = _("Ese usuario ya está vinculado a otra ficha.")

# PER-05: the only fields revealed on demand; any other name is a programming error.
SENSITIVE_FIELDS: tuple[str, ...] = ("document_number", "personal_phone")

# Plain fields copied as given on create and compared on update.
_PLAIN_FIELDS: tuple[str, ...] = (
    "full_name",
    "position",
    "level",
    "work_email",
    "work_phone",
    "hire_date",
    "user",
)


def normalize_document(value: str) -> str:
    """Keep letters and digits in upper case (``1.234.567`` → ``1234567``) and validate:
    5 to 15 characters (PER-05)."""
    normalized = normalize_for_index(value or "")
    if not _DOCUMENT_RE.match(normalized):
        raise ValidationError(
            {"document_number": ValidationError(INVALID_DOCUMENT_MESSAGE, code="invalid")}
        )
    return normalized


def ensure_document_free(normalized: str, exclude_pk: int | None = None) -> None:
    """Reject a document already on another record, in any format (blind index)."""
    duplicates = StaffMember.objects.filter(document_hash=blind_index(normalized))
    if exclude_pk is not None:
        duplicates = duplicates.exclude(pk=exclude_pk)
    if duplicates.exists():
        raise ValidationError(
            {
                "document_number": ValidationError(
                    DUPLICATE_DOCUMENT_MESSAGE, code="document_duplicate"
                )
            }
        )


def validate_linked_user(user: User | None, member: StaffMember | None = None) -> None:
    """A linked user must be Agente, Coordinador or Administrador and have no other record.

    The one-to-one column stays as the last line in the database.
    """
    if user is None:
        return
    if user.role not in LINKABLE_ROLES:
        raise ValidationError(
            {"user": ValidationError(INVALID_LINKED_ROLE_MESSAGE, code="invalid_role")}
        )
    others = StaffMember.objects.filter(user=user)
    if member is not None and member.pk is not None:
        others = others.exclude(pk=member.pk)
    if others.exists():
        raise ValidationError({"user": ValidationError(LINKED_USER_TAKEN_MESSAGE, code="taken")})


@transaction.atomic
def create_staff_member(
    *,
    by: User,
    full_name: str,
    document_number: str,
    position: str,
    level: str,
    hire_date: dt.date,
    groups: Iterable[SupportGroup] = (),
    skills: Iterable[Service] = (),
    work_email: str = "",
    work_phone: str = "",
    personal_phone: str = "",
    user: User | None = None,
) -> StaffMember:
    """PER-01, PER-05: create a staff record; the creation is audited without the document
    or the personal phone."""
    ensure_can(by, CREATE_MEMBER)
    document = normalize_document(document_number)
    ensure_document_free(document)
    validate_linked_user(user)
    member = StaffMember(
        full_name=full_name,
        document_number=document,
        position=position,
        level=level,
        hire_date=hire_date,
        work_email=work_email,
        work_phone=work_phone,
        personal_phone=personal_phone.strip(),
        user=user,
        created_by=by,
        updated_by=by,
    )
    member.full_clean()
    member.save()
    member.groups.set(list(groups))
    member.skills.set(list(skills))
    record_event(
        AuditAction.STAFF_CREATED,
        actor=by,
        obj=member,
        detail={
            "full_name": member.full_name,
            "level": member.level,
            "user_id": member.user_id,
        },
    )
    return member


@transaction.atomic
def update_staff_member(
    member: StaffMember,
    *,
    by: User,
    full_name: str,
    position: str,
    level: str,
    hire_date: dt.date,
    groups: Iterable[SupportGroup] = (),
    skills: Iterable[Service] = (),
    work_email: str = "",
    work_phone: str = "",
    user: User | None = None,
    document_number: str = "",
    personal_phone: str = "",
) -> StaffMember:
    """PER-01, PER-05: edit a staff record.

    An empty ``document_number`` or ``personal_phone`` keeps the stored value; a written one
    replaces it. The audit event lists the names of the changed fields, never their values.
    """
    ensure_can(by, EDIT_MEMBER, member)
    locked = StaffMember.objects.select_for_update().get(pk=member.pk)
    wanted: dict[str, Any] = {
        "full_name": full_name,
        "position": position,
        "level": level,
        "work_email": work_email,
        "work_phone": work_phone,
        "hire_date": hire_date,
        "user": user,
    }
    changed: list[str] = []
    if user is not None:
        validate_linked_user(user, locked)
    for name in _PLAIN_FIELDS:
        if getattr(locked, name) != wanted[name]:
            setattr(locked, name, wanted[name])
            changed.append(name)
    if document_number.strip():
        document = normalize_document(document_number)
        if document != locked.document_number:
            ensure_document_free(document, exclude_pk=locked.pk)
            locked.document_number = document
            changed.append("document_number")
    phone = personal_phone.strip()
    if phone and phone != locked.personal_phone:
        locked.personal_phone = phone
        changed.append("personal_phone")

    locked.updated_by = by
    locked.full_clean()
    locked.save()

    group_list, skill_list = list(groups), list(skills)
    if {g.pk for g in group_list} != set(locked.groups.values_list("pk", flat=True)):
        locked.groups.set(group_list)
        changed.append("groups")
    if {s.pk for s in skill_list} != set(locked.skills.values_list("pk", flat=True)):
        locked.skills.set(skill_list)
        changed.append("skills")

    if changed:
        record_event(AuditAction.STAFF_UPDATED, actor=by, obj=locked, detail={"changed": changed})
    return locked


@transaction.atomic
def reveal_sensitive_value(
    member: StaffMember, field: str, *, by: User, request: HttpRequest | None = None
) -> str:
    """PER-05, spec 12.5: return the full value of a sensitive field and audit who saw which
    field of which record. The value itself is never logged nor audited."""
    if field not in SENSITIVE_FIELDS:
        raise ValueError(f"Not a sensitive staff field: {field!r}")
    ensure_can(by, VIEW_SENSITIVE, member)
    record_event(
        AuditAction.SENSITIVE_DATA_VIEWED,
        actor=by,
        obj=member,
        detail={"field": field},
        request=request,
    )
    value: str = getattr(member, field)
    return value


def record_document_search(
    *, by: User, document_tail: str, request: HttpRequest | None = None
) -> None:
    """PER-03, RNF-07: audit a directory search by identity document.

    Only the last 4 digits are kept: the searched number never reaches the audit log.
    """
    ensure_can(by, VIEW_SENSITIVE)
    with transaction.atomic():
        record_event(
            AuditAction.STAFF_DOCUMENT_SEARCHED,
            actor=by,
            object_type=StaffMember._meta.label_lower,
            detail={"document_last4": document_tail[-4:]},
            request=request,
        )
