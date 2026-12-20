"""Staff write services (PER-01, PER-02, PER-04, PER-05, USR-03 + NOT-01; spec 7.3 rules 1-2).

The identity document and the personal phone never reach audit details or logs: audit
events carry field names only (spec 12.4, 12.5).
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.accounts.services import deactivate_user
from apps.catalog.models import Service
from apps.core.audit import record_event
from apps.core.events import STAFF_RETIRED, publish
from apps.core.exceptions import BusinessRuleViolation
from apps.core.fields import blind_index, normalize_for_index
from apps.core.models import AuditAction, NotificationEvent
from apps.core.pending_work import PendingWork, collect_pending_work
from apps.core.permissions import ensure_can
from apps.core.services import notify
from apps.staff.models import (
    ABSENCE_OVERLAP_MESSAGE,
    LINKABLE_ROLES,
    Absence,
    StaffMember,
    StaffStatus,
    SupportGroup,
)
from apps.staff.rules import (
    CREATE_MEMBER,
    EDIT_MEMBER,
    MANAGE_ABSENCES,
    RETIRE_MEMBER,
    VIEW_SENSITIVE,
)
from apps.staff.selectors import bogota_date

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
RETIRED_GROUPS_MESSAGE = _("No se pueden cambiar los grupos de personal retirado.")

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
    group_list = list(groups)
    current_groups = set(locked.groups.values_list("pk", flat=True))
    group_changed = {g.pk for g in group_list} != current_groups
    if group_changed and locked.status == StaffStatus.RETIRED:
        # PER-04: the memberships of a retired person are kept as they were on retirement.
        raise BusinessRuleViolation(force_str(RETIRED_GROUPS_MESSAGE), code="retired_groups_locked")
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

    skill_list = list(skills)
    if group_changed:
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


# --- Absences (PER-02) ----------------------------------------------------------------------

ABSENCE_END_BEFORE_START_MESSAGE = _("La fecha final no puede ser anterior a la fecha inicial.")
ABSENCE_RETIRED_MESSAGE = _("No se pueden registrar ausencias de personal retirado.")
ABSENCE_ALREADY_CANCELLED_MESSAGE = _("Esta ausencia ya estaba cancelada.")
ABSENCE_FINISHED_MESSAGE = _("No se puede cancelar una ausencia que ya terminó.")
_OVERLAP_CONSTRAINT = "staff_absence_no_overlap"


def _overlap_error() -> ValidationError:
    return ValidationError(ABSENCE_OVERLAP_MESSAGE, code="absence_overlap")


def _absence_audit_detail(absence: Absence) -> dict[str, Any]:
    """Dates only: the kind and the note may be health data (spec 12.4, 12.5)."""
    return {
        "staff_member_id": absence.staff_member_id,
        "start_date": absence.start_date.isoformat(),
        "end_date": absence.end_date.isoformat(),
    }


@transaction.atomic
def create_absence(
    member: StaffMember,
    *,
    by: User,
    start_date: dt.date,
    end_date: dt.date,
    kind: str,
    note: str = "",
) -> Absence:
    """PER-02: register an absence (both dates inclusive; past dates allowed).

    Locking the staff record serializes concurrent registrations for the same person; the
    exclusion constraint stays as the last line in the database.
    """
    ensure_can(by, MANAGE_ABSENCES, member)
    locked = StaffMember.objects.select_for_update().get(pk=member.pk)
    if locked.status != StaffStatus.ACTIVE:
        raise BusinessRuleViolation(
            force_str(ABSENCE_RETIRED_MESSAGE), code="absence_member_retired"
        )
    if end_date < start_date:
        raise ValidationError(
            {"end_date": ValidationError(ABSENCE_END_BEFORE_START_MESSAGE, code="end_before_start")}
        )
    overlapping = Absence.objects.filter(
        staff_member=locked,
        is_cancelled=False,
        start_date__lte=end_date,
        end_date__gte=start_date,
    )
    if overlapping.exists():
        raise _overlap_error()
    absence = Absence(
        staff_member=locked,
        start_date=start_date,
        end_date=end_date,
        kind=kind,
        note=note.strip(),
        created_by=by,
        updated_by=by,
    )
    # Constraints were checked above; the exclusion one is not validated in Python.
    absence.full_clean(validate_constraints=False)
    try:
        with transaction.atomic():
            absence.save()
    except IntegrityError as exc:
        if _OVERLAP_CONSTRAINT in str(exc):
            raise _overlap_error() from exc
        raise
    record_event(
        AuditAction.ABSENCE_CREATED, actor=by, obj=absence, detail=_absence_audit_detail(absence)
    )
    return absence


@transaction.atomic
def cancel_absence(absence: Absence, *, by: User) -> Absence:
    """PER-02: cancel a current or future absence; finished ones stay as history."""
    ensure_can(by, MANAGE_ABSENCES, absence.staff_member)
    locked = Absence.objects.select_for_update().get(pk=absence.pk)
    if locked.is_cancelled:
        raise BusinessRuleViolation(
            force_str(ABSENCE_ALREADY_CANCELLED_MESSAGE), code="absence_already_cancelled"
        )
    if locked.end_date < bogota_date():
        raise BusinessRuleViolation(force_str(ABSENCE_FINISHED_MESSAGE), code="absence_finished")
    locked.is_cancelled = True
    locked.cancelled_by = by
    locked.cancelled_at = timezone.now()
    locked.updated_by = by
    locked.save(
        update_fields=["is_cancelled", "cancelled_by", "cancelled_at", "updated_by", "updated_at"]
    )
    record_event(
        AuditAction.ABSENCE_CANCELLED, actor=by, obj=locked, detail=_absence_audit_detail(locked)
    )
    return locked


# --- Retirement (PER-04) --------------------------------------------------------------------

RETIREMENT_REASON_MAX_LENGTH = 500
ALREADY_RETIRED_MESSAGE = _("Esta ficha ya está retirada.")
RETIREMENT_REASON_REQUIRED_MESSAGE = _("Indique el motivo del retiro.")
RETIREMENT_REASON_TOO_LONG_MESSAGE = _("El motivo admite hasta %(max)d caracteres.")
RETIREMENT_BEFORE_HIRE_MESSAGE = _(
    "La fecha de retiro no puede ser anterior a la fecha de ingreso (%(hire_date)s)."
)
RETIREMENT_IN_FUTURE_MESSAGE = _("La fecha de retiro no puede ser posterior a hoy.")
PENDING_WORK_MESSAGE = _(
    "No se puede retirar a %(name)s: apareció trabajo pendiente sin reasignar (%(detail)s). "
    "Reasígnelo y vuelva a confirmar."
)
# Reason given to the deactivation of the linked user (T31): the retirement reason itself
# stays on the record and never reaches the audit log.
DEACTIVATION_REASON = _("Retiro de personal")


def validate_retirement(member: StaffMember, retired_on: dt.date, reason: str) -> str:
    """PER-04: check a retirement without writing anything and return the clean reason.

    The record must be active, the reason written (up to 500 characters) and the date
    between the hire date and today (Bogotá), both inclusive. Used by step 1 of the wizard
    and again by ``retire_staff_member``.
    """
    if member.status != StaffStatus.ACTIVE:
        raise BusinessRuleViolation(force_str(ALREADY_RETIRED_MESSAGE), code="already_retired")
    errors: dict[str, ValidationError] = {}
    reason = reason.strip()
    if not reason:
        errors["reason"] = ValidationError(RETIREMENT_REASON_REQUIRED_MESSAGE, code="required")
    elif len(reason) > RETIREMENT_REASON_MAX_LENGTH:
        errors["reason"] = ValidationError(
            RETIREMENT_REASON_TOO_LONG_MESSAGE,
            code="max_length",
            params={"max": RETIREMENT_REASON_MAX_LENGTH},
        )
    if retired_on < member.hire_date:
        errors["retired_on"] = ValidationError(
            RETIREMENT_BEFORE_HIRE_MESSAGE,
            code="before_hire",
            params={"hire_date": member.hire_date.strftime("%d/%m/%Y")},
        )
    elif retired_on > bogota_date():
        errors["retired_on"] = ValidationError(RETIREMENT_IN_FUTURE_MESSAGE, code="in_future")
    if errors:
        raise ValidationError(errors)
    return reason


def _pending_summary(pending: list[PendingWork]) -> str:
    return "; ".join(f"{force_str(work.label)}: {len(work.items)}" for work in pending)


@transaction.atomic
def retire_staff_member(
    member: StaffMember,
    *,
    by: User,
    retired_on: dt.date,
    reason: str,
    request: HttpRequest | None = None,
) -> StaffMember:
    """PER-04, step 3 of the wizard: retire ``member`` on behalf of the Administrador ``by``.

    - The open work is collected again inside the transaction (``collect_pending_work``):
      anything that appeared after step 2 blocks the retirement with a clear message.
    - Status Retirado with date and reason (history keeps the change). Group memberships are
      left as they were: the status already keeps the person out of assignment (PER-02),
      notifications and the default directory; the audit event lists them.
    - The linked user is deactivated with ``deactivate_user`` (T31, USR-03); a refusal there
      (own account, last Administrador, superuser) rolls everything back. Its
      ``user_deactivated`` event also releases any ticket assigned concurrently after the
      check above, so no open ticket stays with a retired person.
    - Audit event ``staff_retired`` (without the reason, which may be sensitive) and event
      ``staff_retired`` for other apps.
    """
    ensure_can(by, RETIRE_MEMBER, member)
    locked = StaffMember.objects.select_for_update().get(pk=member.pk)
    clean_reason = validate_retirement(locked, retired_on, reason)
    user = locked.user
    pending = collect_pending_work(user) if user is not None else []
    if pending:
        raise BusinessRuleViolation(
            force_str(PENDING_WORK_MESSAGE)
            % {"name": locked.full_name, "detail": _pending_summary(pending)},
            code="pending_work",
            action_url=reverse("staff:member_retire", args=[locked.pk]),
            action_label=force_str(_("Reasignar el trabajo pendiente")),
        )

    groups = [{"id": g.pk, "name": g.name} for g in locked.groups.order_by("name", "pk")]
    locked.status = StaffStatus.RETIRED
    locked.retired_on = retired_on
    locked.retirement_reason = clean_reason
    locked.updated_by = by
    locked.save(
        update_fields=["status", "retired_on", "retirement_reason", "updated_by", "updated_at"]
    )
    if user is not None and user.is_active:
        deactivate_user(user, by, force_str(DEACTIVATION_REASON))
    record_event(
        AuditAction.STAFF_RETIRED,
        actor=by,
        obj=locked,
        request=request,
        detail={
            "retired_on": retired_on.isoformat(),
            "groups": groups,
            "user_id": locked.user_id,
        },
    )
    publish(STAFF_RETIRED, staff_member_id=locked.pk, user_id=locked.user_id, by_id=by.pk)
    return locked


# --- Deactivated users (USR-03, NOT-01) ------------------------------------------------------


def on_user_deactivated(*, user_id: int, by_id: int | None = None, **_data: object) -> None:
    """Subscriber of ``user_deactivated`` (apps.core.events): USR-03 "se notifica al
    coordinador". The coordinators of the person's active groups are told, never the one
    who deactivated them; the link opens the staff record. Without a staff record the
    person belongs to no group and nobody is notified.
    """
    member = StaffMember.objects.select_related("user").filter(user_id=user_id).first()
    if member is None:
        return
    groups = member.groups.filter(is_active=True).select_related("coordinator").order_by("pk")
    by = User.objects.filter(pk=by_id).first() if by_id is not None else None
    name = (member.user.full_name if member.user else "") or member.full_name
    notify(
        [group.coordinator for group in groups],
        NotificationEvent.USER_DEACTIVATED,
        member,
        by,
        {"usuario": {"nombre": name}},
    )
