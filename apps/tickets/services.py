"""Ticket write services (TKT-01, TKT-02, TKT-03, TKT-04, TKT-05, TKT-06, TKT-08, USR-03,
PER-04, NOT-01, SLA-01; spec 7.3 rule 2).

``create_ticket`` is the only way a ticket is born: web form, phone and mail intake.
Attachments (TKT-05) come with the thread messages or, without message, with the email that
opens the ticket (MAIL-02); those of the creation form arrive later.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from email.utils import make_msgid, parseaddr
from typing import Any

from django.conf import settings
from django.core.files.storage import storages
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.http import Http404, HttpRequest
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django_celery_beat.models import IntervalSchedule

from apps.accounts.models import Contact, User
from apps.accounts.services import create_contact, get_or_create_own_contact
from apps.catalog.models import (
    Category,
    ClosureCode,
    Impact,
    Priority,
    Service,
    TicketType,
    Urgency,
)
from apps.catalog.selectors import (
    compute_sla_deadlines,
    compute_sla_warnings,
    get_business_schedule,
)
from apps.contracts.models import Entity
from apps.core.antivirus import AntivirusUnavailable, get_scanner
from apps.core.audit import record_event
from apps.core.business_time import WorkSchedule, add_business_minutes
from apps.core.exceptions import BusinessRuleViolation
from apps.core.locks import redis_lock
from apps.core.models import AuditAction
from apps.core.permissions import Role, can, ensure_can, has_role, is_active_superuser
from apps.core.services import BootstrapResult, ensure_interval_tasks
from apps.staff.models import SupportGroup
from apps.staff.selectors import get_default_group
from apps.tickets.attachments import RejectedUpload, ValidatedUpload, validate_uploads
from apps.tickets.models import (
    FINAL_STATUSES,
    OPEN_STATUSES,
    SCANNED_STATUSES,
    AssignmentKind,
    Attachment,
    AttachmentScanStatus,
    Channel,
    EventField,
    EventKind,
    MessageKind,
    SavedFilter,
    SlaKind,
    Ticket,
    TicketAssignment,
    TicketEvent,
    TicketMessage,
    TicketStatus,
    TicketStatusChange,
    storage_path_for,
)
from apps.tickets.notifications import (
    became_p1,
    notify_assignment,
    notify_p1,
    notify_priority_forced,
    notify_requester_reply,
    notify_resolved,
    notify_sla_breached,
    notify_sla_warning,
)
from apps.tickets.numbering import next_ticket_number
from apps.tickets.rules import (
    ADD_INTERNAL_NOTE,
    ASSIGN_TICKET,
    CREATE_TICKET,
    EDIT_CLASSIFICATION,
    EDIT_TICKET,
    ESCALATE_TICKET,
    FORCE_PRIORITY,
    REPLY_PUBLIC,
    SAVE_FILTERS,
    TAKE_TICKET,
    VIEW_INTERNAL,
)
from apps.tickets.selectors import (
    SlaMark,
    auto_close_candidates,
    is_assignable,
    is_higher_level,
    rescan_candidates,
    resolve_priority,
    sla_candidates,
    sla_condition,
)
from apps.tickets.tasks import scan_attachment, send_public_reply_email
from apps.tickets.workflow import (
    BREACH_FIELDS,
    AssignmentChange,
    apply_breaches,
    change_assignment,
    ensure_manual_transition,
    lock_ticket,
    recompute_sla,
    transition,
)

logger = logging.getLogger(__name__)

# Channels of a ticket typed in by a person; Correo is set only by mail intake (MAIL).
MANUAL_CHANNELS: tuple[str, ...] = (Channel.WEB, Channel.PHONE)


@dataclass(frozen=True)
class NewContact:
    """A requester to register in the same transaction as the ticket (TKT-01)."""

    email: str
    name: str
    entity: Entity


def _check_catalog(ticket_type: TicketType, category: Category | None) -> None:
    if not ticket_type.is_active:
        raise BusinessRuleViolation(
            _("El tipo de ticket «%(type)s» está inactivo.") % {"type": ticket_type.name},
            code="ticket_type_inactive",
        )
    if category is not None and not category.is_active:
        raise BusinessRuleViolation(
            _("La categoría «%(category)s» está inactiva.") % {"category": category.name},
            code="category_inactive",
        )


@transaction.atomic
def create_ticket(
    *,
    ticket_type: TicketType,
    subject: str,
    description: str,
    requester: Contact | NewContact,
    impact: str,
    urgency: str,
    channel: Channel | str,
    by: User | None,
    category: Category | None = None,
    uploads: Sequence[ValidatedUpload] = (),
    request: HttpRequest | None = None,
) -> Ticket:
    """Create a ticket in state Nuevo and return it (TKT-01, TKT-02).

    - Requester: an existing Contact, or a ``NewContact`` registered here.
    - Entity: the requester's (TKT-01).
    - Priority: ``resolve_priority`` (matrix for Incidente, category default for Solicitud).
    - Group: the category's routing with inheritance from the parent (spec 2.2), else none.
      The state stays Nuevo: Asignado also needs an agent (spec 2.5).
    - Deadlines: default SLA policy (spec 10.3 rule 1); contracts arrive with CON-02.
    - Warnings: 75 % of each target in business time (spec 2.4; TKT-07, TKT-08).
    - Number: yearly policy of T41a; initial ``TicketStatusChange``; audit event.
    - A P1 notifies the group's coordinator and available members (NOT-01).
    - Channel: Correo only without ``by`` (mail intake, MAIL-02).
    - ``uploads``: files of the description, already validated (MAIL-02). If the caller's
      transaction fails, it must call ``discard_uploads`` with them.

    Raises ``BusinessRuleViolation`` (inactive type or category, wrong channel, incomplete
    ITIL configuration) or ``ValidationError`` (duplicate contact).
    """
    if by is not None:
        ensure_can(by, CREATE_TICKET)
    # MAIL-02: only the system (mail intake, without user) uses the channel Correo.
    if channel not in MANUAL_CHANNELS and not (by is None and channel == Channel.EMAIL):
        raise BusinessRuleViolation(
            _("Un ticket creado por una persona entra por el portal web o por teléfono."),
            code="channel_not_manual",
        )
    _check_catalog(ticket_type, category)
    if isinstance(requester, NewContact):
        requester = create_contact(
            email=requester.email, name=requester.name, entity=requester.entity, by=by
        )

    now = timezone.now()
    priority = resolve_priority(ticket_type, impact, urgency, category)
    response_due, resolution_due = compute_sla_deadlines(now, priority)
    response_warn_at, resolution_warn_at = compute_sla_warnings(now, priority)
    ticket = Ticket.objects.create(
        number=next_ticket_number(ticket_type, now),
        ticket_type=ticket_type,
        subject=subject.strip(),
        description=description.strip(),
        requester=requester,
        entity_id=requester.entity_id,
        channel=channel,
        status=TicketStatus.NEW,
        impact=impact,
        urgency=urgency,
        priority=priority,
        category=category,
        group=get_default_group(category) if category is not None else None,
        response_due=response_due,
        resolution_due=resolution_due,
        response_warn_at=response_warn_at,
        resolution_warn_at=resolution_warn_at,
        created_by=by,
        updated_by=by,
    )
    TicketStatusChange.objects.create(
        ticket=ticket, from_status="", to_status=TicketStatus.NEW, changed_by=by, changed_at=now
    )
    detail: dict[str, Any] = {
        "number": ticket.number,
        "priority": priority,
        "channel": str(channel),
    }
    if uploads:
        detail["attachments"] = _store_attachments(ticket, None, uploads, by, now)
    record_event(AuditAction.TICKET_CREATED, actor=by, obj=ticket, request=request, detail=detail)
    if priority == Priority.P1:  # NOT-01, spec 10.4: "Ticket P1 creado", immediately
        notify_p1(ticket, by)
    return ticket


@transaction.atomic
def create_requester_ticket(
    *,
    user: User,
    ticket_type: TicketType,
    subject: str,
    description: str,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-01: a Solicitante opens a ticket for themself from the portal.

    The requester is their own Contact (created on the fly when missing); impact Medio,
    urgency Media and channel Web are fixed.
    """
    ensure_can(user, CREATE_TICKET)
    return create_ticket(
        ticket_type=ticket_type,
        subject=subject,
        description=description,
        requester=get_or_create_own_contact(user),
        impact=Impact.MEDIUM,
        urgency=Urgency.MEDIUM,
        channel=Channel.WEB,
        by=user,
        request=request,
    )


# --- Saved filters (TKT-08) -----------------------------------------------------------------

# URL parameters of the ticket list that a saved filter keeps (``page`` is left out).
FILTER_PARAMS: tuple[str, ...] = (
    "view",
    "q",
    "status",
    "priority",
    "type",
    "group",
    "entity",
    "assignee",
)
FILTER_NAME_MAX_LENGTH = 60


@transaction.atomic
def save_filter(*, user: User, name: str, query: Mapping[str, str]) -> SavedFilter:
    """Save the list's current filters under ``name``; the same name overwrites the user's
    previous one. Only the keys of ``FILTER_PARAMS`` are kept, as text.

    Raises ``BusinessRuleViolation`` for an empty or too long name.
    """
    ensure_can(user, SAVE_FILTERS)
    name = " ".join(name.split())
    if not name:
        raise BusinessRuleViolation(_("Escriba un nombre para el filtro."), code="filter_name")
    if len(name) > FILTER_NAME_MAX_LENGTH:
        raise BusinessRuleViolation(
            _("El nombre del filtro admite hasta %(max)d caracteres.")
            % {"max": FILTER_NAME_MAX_LENGTH},
            code="filter_name",
        )
    kept = {key: str(query[key]) for key in FILTER_PARAMS if query.get(key)}
    saved, _created = SavedFilter.objects.update_or_create(
        user=user,
        name=name,
        defaults={"query": kept, "updated_by": user},
        create_defaults={"query": kept, "created_by": user, "updated_by": user},
    )
    return saved


@transaction.atomic
def delete_filter(*, user: User, pk: int) -> None:
    """Delete one of the user's saved filters (a preference: the row is removed).

    Another user's filter answers like a missing one (``Http404``), so ids cannot be probed.
    """
    ensure_can(user, SAVE_FILTERS)
    deleted, _rows = SavedFilter.objects.filter(user=user, pk=pk).delete()
    if not deleted:
        raise Http404


# --- Take, assign, escalate and release (TKT-03, USR-03) -------------------------------------

_AUDIT_ACTIONS: dict[str, str] = {
    AssignmentKind.TAKE: AuditAction.TICKET_TAKEN,
    AssignmentKind.ASSIGN: AuditAction.TICKET_ASSIGNED,
    AssignmentKind.ESCALATE: AuditAction.TICKET_ESCALATED,
    AssignmentKind.RELEASE: AuditAction.TICKET_RELEASED,
}


def _record_assignment(
    change: AssignmentChange,
    kind: AssignmentKind,
    by: User | None,
    *,
    reason: str = "",
    request: HttpRequest | None = None,
) -> None:
    """The ``TicketAssignment`` row and the audit event of one change."""
    ticket = change.ticket
    TicketAssignment.objects.create(
        ticket=ticket,
        kind=kind,
        from_group_id=change.from_group_id,
        to_group_id=ticket.group_id,
        from_user_id=change.from_user_id,
        to_user_id=ticket.assignee_id,
        reason=reason,
        by=by,
        at=timezone.now(),
    )
    record_event(
        _AUDIT_ACTIONS[kind],
        actor=by,
        obj=ticket,
        request=request,
        detail={
            "number": ticket.number,
            "from_group": change.from_group_id,
            "to_group": ticket.group_id,
            "from_user": change.from_user_id,
            "to_user": ticket.assignee_id,
            "from_status": str(change.from_status),
            "to_status": ticket.status,
            "reason": reason,
        },
    )


def _check_group(group: SupportGroup) -> None:
    if not group.is_active:
        raise BusinessRuleViolation(
            _("El grupo «%(group)s» está inactivo.") % {"group": group.name},
            code="group_inactive",
        )


def _check_assignable(user: User, group: SupportGroup) -> None:
    """TKT-03: only active members of the group without a current absence (PER-02)."""
    if not is_assignable(user, group):
        raise BusinessRuleViolation(
            _(
                "%(user)s no se puede asignar: debe ser un usuario activo del grupo "
                "«%(group)s» y no tener una ausencia vigente hoy."
            )
            % {"user": user.full_name or user.email, "group": group.name},
            code="user_not_assignable",
        )


def _version(ticket: Ticket, expected_version: int | None) -> int:
    return ticket.version if expected_version is None else expected_version


@transaction.atomic
def take_ticket(
    ticket: Ticket,
    by: User,
    *,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-03 "Tomar": the user becomes the agent of an unassigned ticket of their group.

    ``expected_version`` is the version the user saw (TKT-11; the ticket's by default): of
    two simultaneous takes, the second gets ``ConcurrencyConflict``. The user must be
    available today (PER-02). Nuevo becomes Asignado through the workflow.
    """
    # Version first: of two simultaneous takes the second gets ConcurrencyConflict, not a
    # permission error; the permission is then checked against the current row.
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, TAKE_TICKET, locked)
    if locked.group is None or not is_assignable(by, locked.group):
        raise BusinessRuleViolation(
            _(
                "No puede tomar este ticket: debe pertenecer a su grupo y estar disponible "
                "hoy (sin ausencia vigente)."
            ),
            code="cannot_take",
        )
    change = change_assignment(locked, by, locked.version, group=locked.group, assignee=by)
    _record_assignment(change, AssignmentKind.TAKE, by, request=request)
    notify_assignment(change, AssignmentKind.TAKE, by)
    return change.ticket


@transaction.atomic
def assign_ticket(
    ticket: Ticket,
    group: SupportGroup,
    user: User | None = None,
    *,
    by: User,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-03: Coordinador and Administrador give the ticket to ``group`` and, optionally,
    to ``user`` (an available member of the group). Without user the ticket waits in the
    group's queue in Nuevo; with user, Nuevo becomes Asignado and other states are kept.
    """
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, ASSIGN_TICKET, locked)
    _check_group(group)
    if user is not None:
        _check_assignable(user, group)
    if locked.group_id == group.pk and locked.assignee_id == (user.pk if user else None):
        raise BusinessRuleViolation(
            _("El ticket ya tiene ese grupo y ese agente."), code="assignment_unchanged"
        )
    change = change_assignment(locked, by, locked.version, group=group, assignee=user)
    _record_assignment(change, AssignmentKind.ASSIGN, by, request=request)
    notify_assignment(change, AssignmentKind.ASSIGN, by)
    return change.ticket


@transaction.atomic
def escalate_ticket(
    ticket: Ticket,
    to_group: SupportGroup,
    reason: str,
    user: User | None = None,
    *,
    by: User,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-03, spec 2.5 rule 5: functional escalation to another group, with a reason.

    An Agente escalates only to a group of a higher level than the current one; Coordinador
    and Administrador to any other group. With ``user`` (an available member of
    ``to_group``) the state is kept (Nuevo becomes Asignado); without user the ticket goes
    back to Nuevo in the new group's queue. The SLA and its 75 % warnings never restart.
    """
    reason = reason.strip()
    if not reason:
        raise BusinessRuleViolation(
            _("Indique el motivo del escalamiento."), code="escalation_reason_required"
        )
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, ESCALATE_TICKET, locked)
    _check_group(to_group)
    if locked.group_id == to_group.pk:
        raise BusinessRuleViolation(
            _("El ticket ya está en el grupo «%(group)s».") % {"group": to_group.name},
            code="escalation_same_group",
        )
    is_agent = has_role(by, Role.AGENTE) and not is_active_superuser(by)
    if is_agent and not is_higher_level(to_group, locked.group):
        raise BusinessRuleViolation(
            _("Solo puede escalar a un grupo de nivel superior al actual."),
            code="escalation_level",
        )
    if user is not None:
        _check_assignable(user, to_group)
    change = change_assignment(
        locked, by, locked.version, group=to_group, assignee=user, reason=reason
    )
    _record_assignment(change, AssignmentKind.ESCALATE, by, reason=reason, request=request)
    notify_assignment(change, AssignmentKind.ESCALATE, by)
    return change.ticket


@transaction.atomic
def release_ticket(
    ticket: Ticket,
    *,
    by: User,
    reason: str,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """PER-04 with TKT-03: Coordinador and Administrador take the agent off ``ticket``, which
    goes back to its group's queue in Nuevo (the SLA pause of En espera is closed first,
    workflow). Recorded as a release with ``reason``; the group's available members are told
    (spec 10.4 "asignado a mi grupo sin agente").
    """
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, ASSIGN_TICKET, locked)
    if locked.assignee_id is None:
        raise BusinessRuleViolation(
            _("El ticket ya está en la cola de su grupo, sin agente."), code="release_unassigned"
        )
    change = change_assignment(
        locked, by, locked.version, group=locked.group, assignee=None, reason=reason
    )
    _record_assignment(change, AssignmentKind.RELEASE, by, reason=reason, request=request)
    notify_assignment(change, AssignmentKind.RELEASE, by)
    return change.ticket


@transaction.atomic
def release_user_tickets(user: User, *, by: User | None = None) -> int:
    """USR-03: the open tickets of ``user`` go back, without agent, to their group's queue
    in Nuevo; from En espera the SLA pause is closed first (workflow). Returns how many.

    Triggered by the system when ``user`` is deactivated (event ``user_deactivated``), so it
    checks no permission; ``by`` is who deactivated them.
    """
    released = 0
    pks = Ticket.objects.filter(assignee=user, status__in=OPEN_STATUSES).order_by("pk")
    for pk in pks.values_list("pk", flat=True):
        # Locked before reading the version, so a concurrent edit waits instead of failing.
        current = Ticket.objects.select_for_update().get(pk=pk)
        change = change_assignment(
            current,
            by,
            current.version,
            group=current.group,
            assignee=None,
            reason=_("Usuario desactivado"),
        )
        _record_assignment(change, AssignmentKind.RELEASE, by, reason=_("Usuario desactivado"))
        released += 1
    return released


def on_user_deactivated(*, user_id: int, by_id: int | None = None, **_data: object) -> None:
    """Subscriber of ``user_deactivated`` (apps.core.events; USR-03)."""
    user = User.objects.get(pk=user_id)
    by = User.objects.filter(pk=by_id).first() if by_id is not None else None
    release_user_tickets(user, by=by)


# --- Thread (TKT-04) --------------------------------------------------------------------------

MESSAGE_MAX_LENGTH = 20_000
# Spec 2.5 rule 3; the record shows the same text with a link to create a ticket (SLA-01).
CLOSED_TICKET_MESSAGE = gettext_lazy("Este ticket está cerrado. Crea uno nuevo.")


def _message_domain() -> str | None:
    """Domain of the Message-IDs: the one of DEFAULT_FROM_EMAIL (spec 9.3)."""
    address = parseaddr(settings.DEFAULT_FROM_EMAIL)[1]
    return address.rpartition("@")[2] or None


def _clean_body(body: str, empty_message: str) -> str:
    body = body.strip()
    if not body:
        raise BusinessRuleViolation(empty_message, code="message_body_required")
    if len(body) > MESSAGE_MAX_LENGTH:
        raise BusinessRuleViolation(
            _("El mensaje admite hasta %(max)d caracteres.") % {"max": MESSAGE_MAX_LENGTH},
            code="message_body_too_long",
        )
    return body


def _check_time_spent(author: User, time_spent: int | None) -> None:
    """TKT-04: optional minutes, only for the support staff."""
    if time_spent is None:
        return
    if not can(author, VIEW_INTERNAL):
        raise BusinessRuleViolation(
            _("Solo el personal de soporte registra tiempo dedicado."), code="time_spent_staff"
        )
    if time_spent <= 0:
        raise BusinessRuleViolation(
            _("El tiempo dedicado debe ser mayor que cero minutos."), code="time_spent_positive"
        )


def _post_public_reply(
    ticket: Ticket, author: User, body: str, time_spent: int | None, now: dt.datetime
) -> TicketMessage:
    """Insert a public reply on a ticket already locked by the caller (TKT-04).

    - Email to the requester, queued on commit (spec 7.3 rule 2), unless the author is the
      requester themself; the Message-ID is fixed now so the task is idempotent.
    - First public reply of a staff member: ``first_response_at`` (spec 10.3 rule 2). The
      caller saves the ticket.
    """
    is_requester = ticket.requester.user_id == author.pk
    message = TicketMessage.objects.create(
        ticket=ticket,
        author=author,
        kind=MessageKind.PUBLIC,
        body=body,
        time_spent_minutes=time_spent,
        created_at=now,
        email_message_id="" if is_requester else make_msgid(domain=_message_domain()),
    )
    if not is_requester:
        message_pk = message.pk
        transaction.on_commit(lambda: send_public_reply_email.delay(message_pk))
    if ticket.first_response_at is None and can(author, VIEW_INTERNAL):
        ticket.first_response_at = now
    return message


def _mark_breaches(ticket: Ticket, now: dt.datetime, by: User | None) -> list[SlaKind]:
    """Mark the targets of a locked ticket already past their deadline and notify them
    (SLA-01; spec 10.3 rules 4 and 6). The caller saves the ticket.

    Called by every service that may leave a deadline behind (priority, classification,
    state, first response), so the breach is recorded in that same transaction, with the
    instant of the deadline, even if ``check_sla`` had not run yet.
    """
    breached = apply_breaches(ticket, now)
    for kind in breached:
        notify_sla_breached(ticket, kind, by)
    return breached


def _touch(ticket: Ticket, by: User) -> None:
    """New version of a locked ticket (TKT-11) and save."""
    ticket.version += 1
    ticket.updated_by = by
    ticket.save()


# --- Attachments of the thread (TKT-05) -------------------------------------------------------


def attachment_storage() -> Any:
    """The private storage of the attachments (``STORAGES["attachments"]``)."""
    return storages["attachments"]


def _queue_scan(attachment_id: int) -> None:
    """Scan on commit. ``robust``: without broker, ``rescan_attachments`` picks it up. Not a
    ``partial``: to log the failure of a robust callback Django needs its ``__qualname__``."""
    transaction.on_commit(lambda: scan_attachment.delay(attachment_id), robust=True)


def _store_attachments(
    ticket: Ticket,
    message: TicketMessage | None,
    uploads: Sequence[ValidatedUpload],
    by: User | None,
    at: dt.datetime,
) -> list[int]:
    """Save the content and the row of each validated file of ``message`` (``None``: of the
    ticket's description), inside the caller's transaction, and queue its scan on commit
    (spec 7.3 rule 2)."""
    storage = attachment_storage()
    ids: list[int] = []
    for upload in uploads:
        path = storage_path_for(upload.stored_name.hex)
        upload.file.seek(0)
        saved = storage.save(path, upload.file)
        if saved != path:  # a UUID never collides; never keep a file under another name
            storage.delete(saved)
            raise RuntimeError("attachment_path_collision")
        attachment = Attachment.objects.create(
            ticket=ticket,
            message=message,
            original_name=upload.original_name,
            stored_name=upload.stored_name,
            size=upload.size,
            sha256=upload.sha256,
            detected_mime=upload.detected_mime,
            uploaded_by=by,
            is_inline=upload.is_inline,
            created_at=at,
        )
        _queue_scan(attachment.pk)
        ids.append(attachment.pk)
    return ids


def discard_uploads(uploads: Sequence[ValidatedUpload]) -> None:
    """Delete what a failed message or ticket left in the storage (its rows were rolled back).
    Call it outside the failed transaction.

    A file that has its row is kept: the failure came after the commit (for example, no broker
    to queue a task) and its content must not be lost."""
    if not uploads:
        return
    storage = attachment_storage()
    saved = set(
        Attachment.objects.filter(
            stored_name__in=[upload.stored_name for upload in uploads]
        ).values_list("stored_name", flat=True)
    )
    for upload in uploads:
        if upload.stored_name in saved:
            continue
        try:
            storage.delete(storage_path_for(upload.stored_name.hex))
        except OSError:
            logger.warning("attachment_discard_failed stored_name=%s", upload.stored_name)


def _post_with_attachments(
    action: str,
    post: Any,
    author: User,
    attachments: Sequence[UploadedFile],
    **kwargs: Any,
) -> TicketMessage:
    """TKT-05: validate every file before writing anything (a rejection stores nothing), then
    ``post`` the message in its transaction; if that fails, the stored files are removed."""
    ensure_can(author, action)
    uploads = validate_uploads(attachments) if attachments else []
    try:
        message: TicketMessage = post(author=author, uploads=uploads, **kwargs)
    except Exception:
        discard_uploads(uploads)
        raise
    return message


def add_rejected_files_note(ticket: Ticket, rejected: Sequence[RejectedUpload]) -> TicketMessage:
    """MAIL-08: one internal note of the system with every file of the email that was not
    stored and why. Like the antivirus note, it does not change the ticket's version."""
    lines = [_("Archivos del correo que no se guardaron:")]
    room = MESSAGE_MAX_LENGTH - len(lines[0]) - 50  # 50: the "y N más" line
    for index, item in enumerate(rejected):
        line = f"- {item.reason}"
        room -= len(line) + 1
        if room < 0:
            lines.append(_("… y %(count)d más.") % {"count": len(rejected) - index})
            break
        lines.append(line)
    return TicketMessage.objects.create(
        ticket=ticket,
        author=None,
        kind=MessageKind.INTERNAL,
        body="\n".join(lines),
        created_at=timezone.now(),
    )


def add_public_reply(
    ticket: Ticket,
    author: User,
    body: str,
    time_spent: int | None = None,
    *,
    attachments: Sequence[UploadedFile] = (),
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> TicketMessage:
    """TKT-04: public reply of the staff or of the Solicitante whose ticket it is, with up
    to 10 attachments (TKT-05).

    Sent by email to the requester (never back to them when they wrote it); a reply of the
    requester notifies their agent or, without one, the group (NOT-01). Raises
    ``PermissionDenied``, ``ConcurrencyConflict`` or ``BusinessRuleViolation``.
    """
    return _post_with_attachments(
        REPLY_PUBLIC,
        _add_public_reply,
        author,
        attachments,
        ticket=ticket,
        body=body,
        time_spent=time_spent,
        expected_version=expected_version,
        request=request,
    )


@transaction.atomic
def _add_public_reply(
    *,
    ticket: Ticket,
    author: User,
    body: str,
    time_spent: int | None,
    uploads: Sequence[ValidatedUpload],
    expected_version: int | None,
    request: HttpRequest | None,
) -> TicketMessage:
    ensure_can(author, REPLY_PUBLIC)
    body = _clean_body(body, _("Escriba la respuesta."))
    _check_time_spent(author, time_spent)
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    if locked.status == TicketStatus.CLOSED:  # spec 2.5 rule 3: Cerrado is final
        raise BusinessRuleViolation(str(CLOSED_TICKET_MESSAGE), code="ticket_closed")
    ensure_can(author, REPLY_PUBLIC, locked)
    now = timezone.now()
    message = _post_public_reply(locked, author, body, time_spent, now)
    attachment_ids = _store_attachments(locked, message, uploads, author, message.created_at)
    by_requester = locked.requester.user_id == author.pk
    if by_requester and locked.status == TicketStatus.RESOLVED:
        locked = _reopen(locked, author, request)
    _mark_breaches(locked, now, author)
    _touch(locked, author)
    detail: dict[str, Any] = {"number": locked.number, "message": message.pk}
    if attachment_ids:
        detail["attachments"] = attachment_ids
    record_event(
        AuditAction.TICKET_PUBLIC_REPLY, actor=author, obj=locked, request=request, detail=detail
    )
    if by_requester:
        notify_requester_reply(locked, author)
    return message


def _reopen(ticket: Ticket, by: User, request: HttpRequest | None) -> Ticket:
    """SLA-01, spec 2.5 rule 2: the requester answered a Resuelto ticket within its 3
    business days, so it goes back to En progreso and the resolution clock resumes (the
    time in Resuelto counts as pause, spec 10.3 rule 5). The caller saves the message."""
    reopened = transition(
        ticket,
        TicketStatus.IN_PROGRESS,
        by,
        ticket.version,
        reason=_("Respuesta del solicitante"),
    )
    record_event(
        AuditAction.TICKET_STATUS_CHANGED,
        actor=by,
        obj=reopened,
        request=request,
        detail={
            "number": reopened.number,
            "from": TicketStatus.RESOLVED,
            "to": reopened.status,
            "reopened_by_requester": True,
        },
    )
    return reopened


def add_internal_note(
    ticket: Ticket,
    author: User,
    body: str,
    time_spent: int | None = None,
    *,
    attachments: Sequence[UploadedFile] = (),
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> TicketMessage:
    """TKT-04: internal note of the support staff, never sent by email, with up to 10
    attachments that only the staff may download (TKT-05)."""
    return _post_with_attachments(
        ADD_INTERNAL_NOTE,
        _add_internal_note,
        author,
        attachments,
        ticket=ticket,
        body=body,
        time_spent=time_spent,
        expected_version=expected_version,
        request=request,
    )


@transaction.atomic
def _add_internal_note(
    *,
    ticket: Ticket,
    author: User,
    body: str,
    time_spent: int | None,
    uploads: Sequence[ValidatedUpload],
    expected_version: int | None,
    request: HttpRequest | None,
) -> TicketMessage:
    ensure_can(author, ADD_INTERNAL_NOTE)
    body = _clean_body(body, _("Escriba la nota."))
    _check_time_spent(author, time_spent)
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(author, ADD_INTERNAL_NOTE, locked)
    message = TicketMessage.objects.create(
        ticket=locked,
        author=author,
        kind=MessageKind.INTERNAL,
        body=body,
        time_spent_minutes=time_spent,
        created_at=timezone.now(),
    )
    attachment_ids = _store_attachments(locked, message, uploads, author, message.created_at)
    _touch(locked, author)
    detail: dict[str, Any] = {"number": locked.number, "message": message.pk}
    if attachment_ids:
        detail["attachments"] = attachment_ids
    record_event(
        AuditAction.TICKET_INTERNAL_NOTE, actor=author, obj=locked, request=request, detail=detail
    )
    return message


# --- Priority, impact and urgency (TKT-02) ---------------------------------------------------


def _field_event(
    ticket: Ticket,
    field: EventField,
    old: object,
    new: object,
    by: User | None,
    now: dt.datetime,
    *,
    kind: EventKind = EventKind.FIELD_CHANGED,
    reason: str = "",
) -> TicketEvent:
    return TicketEvent.objects.create(
        ticket=ticket,
        kind=kind,
        field=field,
        old_value="" if old is None else str(old),
        new_value="" if new is None else str(new),
        reason=reason,
        by=by,
        at=now,
    )


@transaction.atomic
def force_priority(
    ticket: Ticket,
    priority: str,
    justification: str,
    by: User,
    *,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-02: Coordinador and Administrador force the priority with a justification.

    The priority is marked as forced, so impact and urgency no longer change it; deadlines
    and 75 % warnings are recalculated from the creation, minus pauses (spec 10.3 rule 4).
    The agent is notified, and the group too when it becomes P1 (NOT-01).
    """
    ensure_can(by, FORCE_PRIORITY)
    justification = justification.strip()
    if not justification:
        raise BusinessRuleViolation(
            _("Escriba la justificación para forzar la prioridad."),
            code="priority_justification_required",
        )
    if priority not in Priority.values:
        raise BusinessRuleViolation(_("Seleccione una prioridad válida."), code="priority_invalid")
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, FORCE_PRIORITY, locked)
    old = locked.priority
    now = timezone.now()
    _field_event(
        locked,
        EventField.PRIORITY,
        old,
        priority,
        by,
        now,
        kind=EventKind.PRIORITY_FORCED,
        reason=justification,
    )
    locked.priority = priority
    locked.priority_overridden = True
    recompute_sla(locked)
    _mark_breaches(locked, now, by)  # spec 10.3 rule 4: already due -> breached now
    _touch(locked, by)
    record_event(
        AuditAction.TICKET_PRIORITY_FORCED,
        actor=by,
        obj=locked,
        request=request,
        detail={"number": locked.number, "from": old, "to": priority},
    )
    notify_priority_forced(locked, old, by)  # NOT-01: the agent; P1 also the group
    return locked


def _apply_priority_rule(ticket: Ticket, by: User | None, now: dt.datetime) -> None:
    """Recalculate the priority of a locked ticket after a change of impact, urgency, type
    or category (TKT-02, TKT-12). The caller saves the ticket.

    Unless the priority is forced, it follows the creation rule (``resolve_priority``,
    spec 2.1 and 2.3); only if it changes are the deadlines and 75 % warnings recalculated
    (``recompute_sla``, spec 10.3 rule 4) and a deadline already past marked as breached at
    once (``_mark_breaches``, SLA-01).
    """
    if ticket.priority_overridden:
        return
    priority = resolve_priority(ticket.ticket_type, ticket.impact, ticket.urgency, ticket.category)
    if priority == ticket.priority:
        return
    _field_event(ticket, EventField.PRIORITY, ticket.priority, priority, by, now)
    ticket.priority = priority
    recompute_sla(ticket)
    _mark_breaches(ticket, now, by)  # spec 10.3 rule 4


@transaction.atomic
def update_classification(
    ticket: Ticket,
    impact: str,
    urgency: str,
    by: User,
    *,
    expected_version: int | None = None,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-02: change impact and urgency of an open ticket.

    Unless the priority is forced, it is recalculated with the creation rule (spec 2.1:
    matrix, or the category's default for a service request); only if it changes are the
    deadlines and warnings recalculated (spec 2.1, 10.3 rule 4).
    """
    ensure_can(by, EDIT_CLASSIFICATION)
    if impact not in Impact.values or urgency not in Urgency.values:
        raise BusinessRuleViolation(
            _("Seleccione un impacto y una urgencia válidos."), code="classification_invalid"
        )
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_can(by, EDIT_CLASSIFICATION, locked)
    if (locked.impact, locked.urgency) == (impact, urgency):
        raise BusinessRuleViolation(
            _("El impacto y la urgencia no cambiaron."), code="classification_unchanged"
        )
    now = timezone.now()
    before = {"impact": locked.impact, "urgency": locked.urgency, "priority": locked.priority}
    if locked.impact != impact:
        _field_event(locked, EventField.IMPACT, locked.impact, impact, by, now)
    if locked.urgency != urgency:
        _field_event(locked, EventField.URGENCY, locked.urgency, urgency, by, now)
    locked.impact, locked.urgency = impact, urgency
    _apply_priority_rule(locked, by, now)
    _touch(locked, by)
    record_event(
        AuditAction.TICKET_CLASSIFICATION_CHANGED,
        actor=by,
        obj=locked,
        request=request,
        detail={
            "number": locked.number,
            "from": before,
            "to": {"impact": impact, "urgency": urgency, "priority": locked.priority},
        },
    )
    if became_p1(before["priority"], locked.priority):  # NOT-01, spec 10.4
        notify_p1(locked, by)
    return locked


# --- Edition of the ticket's data (TKT-12) --------------------------------------------------

# Keys ``update_ticket`` accepts. ``service`` only validates the category (spec 2.2): it is
# not a field of the ticket. Number, entity, priority, state, group and agent never change
# here (the entity follows the requester; the others have their own actions).
EDITABLE_FIELDS: tuple[str, ...] = (
    "ticket_type",
    "subject",
    "description",
    "service",
    "category",
    "impact",
    "urgency",
    "channel",
    "requester",
)
SUBJECT_MAX_LENGTH = 255
# Fields whose change may move the priority (spec 2.1, 2.3).
_PRIORITY_FIELDS = frozenset({"impact", "urgency", "ticket_type", "category"})
# Ticket attribute and timeline field of each edited value, in the order of the events.
_EDIT_EVENT_FIELDS: tuple[tuple[str, EventField], ...] = (
    ("subject", EventField.SUBJECT),
    ("description", EventField.DESCRIPTION),
    ("ticket_type", EventField.TICKET_TYPE),
    ("category", EventField.CATEGORY),
    ("impact", EventField.IMPACT),
    ("urgency", EventField.URGENCY),
    ("channel", EventField.CHANNEL),
    ("requester", EventField.REQUESTER),
    ("entity", EventField.ENTITY),
)
# Foreign keys: the event and the audit keep their primary key.
_EDIT_FK_FIELDS = frozenset({"ticket_type", "category", "requester", "entity"})


def _clean_edit_values(changes: Mapping[str, Any]) -> dict[str, Any]:
    """Check the keys and the format of the values of an edition (TKT-12)."""
    unknown = sorted(set(changes) - set(EDITABLE_FIELDS))
    if unknown:
        raise BusinessRuleViolation(
            _("Estos datos no se editan desde aquí: %(fields)s.") % {"fields": ", ".join(unknown)},
            code="field_not_editable",
        )
    values = dict(changes)
    if "subject" in values:
        values["subject"] = str(values["subject"] or "").strip()
        if not values["subject"]:
            raise BusinessRuleViolation(_("Escriba el asunto."), code="subject_required")
        if len(values["subject"]) > SUBJECT_MAX_LENGTH:
            raise BusinessRuleViolation(
                _("El asunto admite hasta %(max)d caracteres.") % {"max": SUBJECT_MAX_LENGTH},
                code="subject_too_long",
            )
    if "description" in values:
        values["description"] = str(values["description"] or "").strip()
        if not values["description"]:
            raise BusinessRuleViolation(_("Escriba la descripción."), code="description_required")
    for name, choices in (("impact", Impact), ("urgency", Urgency), ("channel", Channel)):
        if name in values and values[name] not in choices.values:
            raise BusinessRuleViolation(
                _("Seleccione un valor válido de %(field)s.")
                % {"field": EventField(name).label.lower()},
                code=f"{name}_invalid",
            )
    if "ticket_type" in values and values["ticket_type"] is None:
        raise BusinessRuleViolation(_("Seleccione el tipo de ticket."), code="ticket_type_required")
    if "requester" in values and values["requester"] is None:
        raise BusinessRuleViolation(_("Seleccione el solicitante."), code="requester_required")
    return values


def _check_category_service(service: Service | None, category: Category | None) -> None:
    """TKT-12, spec 2.2: the new category is active, of an active service and of the
    chosen service (with its parent category active too)."""
    if category is None:
        return
    if not category.is_active:
        raise BusinessRuleViolation(
            _("La categoría «%(category)s» está inactiva.") % {"category": category.name},
            code="category_inactive",
        )
    if service is not None and category.service_id != service.pk:
        raise BusinessRuleViolation(
            _("La categoría «%(category)s» no pertenece al servicio «%(service)s».")
            % {"category": category.name, "service": service.name},
            code="category_other_service",
        )
    if not category.service.is_active:
        raise BusinessRuleViolation(
            _("El servicio «%(service)s» está inactivo.") % {"service": category.service.name},
            code="service_inactive",
        )
    parent = category.parent
    if parent is not None and not parent.is_active:
        raise BusinessRuleViolation(
            _("La categoría «%(category)s» está inactiva.") % {"category": parent.name},
            code="category_inactive",
        )


def _edit_value(ticket: Ticket, name: str) -> object:
    """Value of ``name`` as the event and the audit store it: a pk, a code or the text."""
    return getattr(ticket, f"{name}_id") if name in _EDIT_FK_FIELDS else getattr(ticket, name)


@transaction.atomic
def update_ticket(
    ticket: Ticket,
    changes: Mapping[str, Any],
    by: User,
    expected_version: int,
    *,
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-12: edit subject, description, type, service and category, impact and urgency,
    channel and requester of a ticket; the entity follows the requester.

    ``changes`` holds only keys of ``EDITABLE_FIELDS``; a key with the current value is not a
    change. ``expected_version`` is the version the user saw (TKT-11). Only the values that
    change are validated: type, service and category active, the category of the service,
    the requester active. Cerrado and Cancelado are not edited; in Resuelto the type does
    not change (spec 2.1) and the category stays. Each changed field leaves a
    ``TicketEvent`` with its previous and new value (the whole previous description) and the
    edition one audit event. The number never changes and the category never moves the
    group. Impact, urgency, type and category recalculate the priority unless it is forced
    (``_apply_priority_rule``).

    Raises ``PermissionDenied``, ``ConcurrencyConflict`` or ``BusinessRuleViolation``.
    """
    ensure_can(by, EDIT_TICKET)
    values = _clean_edit_values(changes)
    locked = lock_ticket(ticket, expected_version)
    if locked.status in FINAL_STATUSES:
        raise BusinessRuleViolation(
            _("Un ticket %(status)s no se edita.")
            % {"status": TicketStatus(locked.status).label.lower()},
            code="ticket_final_not_editable",
        )
    ensure_can(by, EDIT_TICKET, locked)

    service: Service | None = values.pop("service", None)
    new: dict[str, Any] = {}
    for name, value in values.items():
        if name in _EDIT_FK_FIELDS:
            changed = (value.pk if value is not None else None) != getattr(locked, f"{name}_id")
        else:
            changed = getattr(locked, name) != value
        if changed:
            new[name] = value
    kept = locked.category if "category" not in new else None
    if service is not None and kept is not None and kept.service_id != service.pk:
        # The category stays, so the chosen service must be its own (spec 2.2).
        raise BusinessRuleViolation(
            _("La categoría «%(category)s» no pertenece al servicio «%(service)s».")
            % {"category": kept.name, "service": service.name},
            code="category_other_service",
        )

    if "ticket_type" in new:
        if locked.status == TicketStatus.RESOLVED:
            raise BusinessRuleViolation(
                _("El tipo de un ticket resuelto no cambia: se reclasifica antes de resolver."),
                code="resolved_type_locked",
            )
        _check_catalog(new["ticket_type"], None)
    if "category" in new:
        category: Category | None = new["category"]
        if category is None and locked.status == TicketStatus.RESOLVED:
            raise BusinessRuleViolation(
                _("Un ticket resuelto debe conservar su categoría."), code="category_required"
            )
        if category is not None:
            _check_category_service(service, category)
    if "requester" in new:
        requester: Contact = new["requester"]
        if not requester.is_active:
            raise BusinessRuleViolation(
                _("El solicitante «%(name)s» está inactivo.") % {"name": requester.name},
                code="requester_inactive",
            )
        if requester.entity_id != locked.entity_id:
            new["entity"] = requester.entity
    if not new:
        raise BusinessRuleViolation(_("No hay cambios para guardar."), code="ticket_unchanged")

    now = timezone.now()
    before_priority = locked.priority
    audit: dict[str, Any] = {}
    for name, field in _EDIT_EVENT_FIELDS:
        if name not in new:
            continue
        old_value = _edit_value(locked, name)
        setattr(locked, name, new[name])
        new_value = _edit_value(locked, name)
        _field_event(locked, field, old_value, new_value, by, now)
        # Spec 12.5, record_event: the description's text stays out of the audit log.
        audit[name] = (
            {"edited": True} if name == "description" else {"from": old_value, "to": new_value}
        )
    if _PRIORITY_FIELDS & new.keys():
        _apply_priority_rule(locked, by, now)
    if locked.priority != before_priority:
        audit["priority"] = {"from": before_priority, "to": locked.priority}
    _touch(locked, by)
    record_event(
        AuditAction.TICKET_UPDATED,
        actor=by,
        obj=locked,
        request=request,
        detail={"number": locked.number, "changes": audit},
    )
    if became_p1(before_priority, locked.priority):  # NOT-01, spec 10.4
        notify_p1(locked, by)
    return locked


# --- State changes from the record (TKT-06) --------------------------------------------------


@transaction.atomic
def change_status(
    ticket: Ticket,
    to_status: str,
    by: User,
    *,
    expected_version: int | None = None,
    reason: str = "",
    category: Category | None = None,
    closure_code: ClosureCode | None = None,
    resolution_note: str = "",
    request: HttpRequest | None = None,
) -> Ticket:
    """TKT-06: a manual transition the user may make (``allowed_manual_transitions``).

    The requirements are the workflow's: En espera needs a reason (and pauses the SLA);
    Resolver a category, a closure code of use "resolve" and a solution note, which is also
    posted as a public reply; Cancelar a code of use "cancel" and a reason. Category and
    closure code changes appear in the timeline as ``TicketEvent``.
    """
    locked = lock_ticket(ticket, _version(ticket, expected_version))
    ensure_manual_transition(by, locked, to_status)
    target = TicketStatus(to_status)
    data: dict[str, Any] = {"reason": reason}
    if target == TicketStatus.RESOLVED:
        data |= {
            "category": category or locked.category,
            "closure_code": closure_code,
            "resolution_note": resolution_note,
        }
    elif target == TicketStatus.CANCELLED:
        data["closure_code"] = closure_code
    old_category, old_code, source = locked.category_id, locked.closure_code_id, locked.status
    result = transition(locked, target, by, locked.version, **data)
    now = timezone.now()
    if result.category_id != old_category:
        _field_event(result, EventField.CATEGORY, old_category, result.category_id, by, now)
    if result.closure_code_id != old_code:
        _field_event(result, EventField.CLOSURE_CODE, old_code, result.closure_code_id, by, now)
    changed: list[str] = []
    if target == TicketStatus.RESOLVED:
        responded = result.first_response_at
        _post_public_reply(result, by, result.resolution_note, None, now)
        if result.first_response_at != responded:
            changed.append("first_response_at")
        notify_resolved(result, by)  # NOT-01: only the bell; the note went by email (T46)
    # SLA-01: resolving, or pausing, after the deadline is a breach at the deadline.
    if _mark_breaches(result, now, by):
        changed.extend(BREACH_FIELDS)
    if changed:
        result.save(update_fields=changed)
    record_event(
        AuditAction.TICKET_STATUS_CHANGED,
        actor=by,
        obj=result,
        request=request,
        detail={"number": result.number, "from": source, "to": result.status},
    )
    return result


# --- SLA control and automatic closing (SLA-01; spec 2.4, 2.5, 10.2) --------------------------

# Breaches first: a ticket found past 100 % gets the breach, never a late 75 % warning.
SLA_SWEEPS: tuple[tuple[SlaKind, SlaMark], ...] = (
    ("response", "breach"),
    ("resolution", "breach"),
    ("response", "warning"),
    ("resolution", "warning"),
)
AUTO_CLOSE_BUSINESS_DAYS = 3  # spec 2.5 rule 2
AUTO_CLOSE_REASON = gettext_lazy("Cierre automático: 3 días hábiles sin respuesta del solicitante")


@dataclass
class SlaCheckResult:
    """What one run of ``check_sla`` did."""

    warnings: int = 0
    breaches: int = 0


@transaction.atomic
def _apply_sla_mark(ticket_id: int, kind: SlaKind, mark: SlaMark, now: dt.datetime) -> int:
    """Lock the ticket if it still meets the condition of its sweep, set the mark and notify.

    ``skip_locked``: a ticket that a user is saving right now is left for the next run.
    The marks are saved without a new ``version``, so whoever is editing the ticket does
    not get a ``ConcurrencyConflict`` because of the system (TKT-11). Returns the number
    of notices (warnings or breached targets).
    """
    ticket = (
        Ticket.objects.select_for_update(skip_locked=True, of=("self",))
        .select_related("group__coordinator", "assignee", "requester")
        .filter(sla_condition(kind, mark, now), pk=ticket_id)
        .first()
    )
    if ticket is None:
        return 0
    if mark == "breach":
        breached = _mark_breaches(ticket, now, None)
        ticket.save(update_fields=list(BREACH_FIELDS))
        return len(breached)
    field = f"{kind}_warned_at"
    setattr(ticket, field, now)
    ticket.save(update_fields=[field])
    notify_sla_warning(ticket, kind)
    return 1


def check_sla(now: dt.datetime | None = None) -> SlaCheckResult:
    """SLA-01, spec 2.4 and 10.2: 75 % warnings and breaches of the open tickets.

    Runs the four sweeps in batches (``sla_candidates``), one transaction per ticket.
    Idempotent: a mark set is never set again, so running twice repeats no notice. The
    resolution of a ticket En espera does not run; its first response does (spec 10.3
    rule 3). ``now`` lets the management command run it at another instant (DEBUG only).
    """
    now = now or timezone.now()
    result = SlaCheckResult()
    for kind, mark in SLA_SWEEPS:
        seen: set[int] = set()
        while batch := sla_candidates(kind, mark, now, exclude=seen):
            for ticket_id in batch:
                seen.add(ticket_id)
                notices = _apply_sla_mark(ticket_id, kind, mark, now)
                if mark == "breach":
                    result.breaches += notices
                else:
                    result.warnings += notices
    logger.info("check_sla_done warnings=%s breaches=%s", result.warnings, result.breaches)
    return result


def business_day_minutes(schedule: WorkSchedule) -> int:
    """Business minutes of the longest working day of ``schedule`` (24 h if 24x7)."""
    if schedule.is_24x7:
        return 24 * 60
    day = dt.date(2000, 1, 3)  # any date: only the clock times of the slots matter
    return max(
        sum(
            int((dt.datetime.combine(day, end) - dt.datetime.combine(day, begin)).total_seconds())
            // 60
            for begin, end in slots
        )
        for slots in schedule.slots
    )


@transaction.atomic
def _auto_close(ticket_id: int, schedule: WorkSchedule, minutes: int, now: dt.datetime) -> bool:
    ticket = (
        Ticket.objects.select_for_update(skip_locked=True)
        .filter(pk=ticket_id, status=TicketStatus.RESOLVED)
        .first()
    )
    if ticket is None or ticket.resolved_at is None:
        return False
    if add_business_minutes(ticket.resolved_at, minutes, schedule) > now:
        return False
    closed = transition(
        ticket, TicketStatus.CLOSED, None, ticket.version, reason=str(AUTO_CLOSE_REASON)
    )
    record_event(
        AuditAction.TICKET_STATUS_CHANGED,
        actor=None,
        obj=closed,
        detail={
            "number": closed.number,
            "from": TicketStatus.RESOLVED,
            "to": closed.status,
            "automatic": True,
        },
    )
    return True


def auto_close_resolved(now: dt.datetime | None = None) -> int:
    """SLA-01, spec 2.5 rule 2: a Resuelto ticket without an answer of the requester for 3
    business days ("Horario hábil" calendar) becomes Cerrado, by the system. Returns how many.

    3 business days are three working days of the calendar in business time (today 30 h):
    resolved Friday 16:30, closed Wednesday 16:30. An answer of the requester reopens the
    ticket (``add_public_reply``), so every Resuelto ticket is still waiting. Idempotent.
    """
    now = now or timezone.now()
    schedule = get_business_schedule()
    minutes = AUTO_CLOSE_BUSINESS_DAYS * business_day_minutes(schedule)
    resolved_before = now - dt.timedelta(minutes=minutes)
    closed = 0
    seen: set[int] = set()
    while batch := auto_close_candidates(resolved_before, exclude=seen):
        for ticket_id in batch:
            seen.add(ticket_id)
            closed += _auto_close(ticket_id, schedule, minutes, now)
    logger.info("auto_close_resolved_done closed=%s", closed)
    return closed


# Spec 10.1: periodic tasks never overlap. The expiry is the task's time limit, so a worker
# that dies holding the lock blocks the next runs for at most 10 minutes.
SLA_LOCK_TIMEOUT = 10 * 60


def run_check_sla(now: dt.datetime | None = None) -> SlaCheckResult | None:
    """``check_sla`` under the Redis lock; ``None`` if another run holds it (skipped)."""
    with redis_lock("check_sla", timeout=SLA_LOCK_TIMEOUT) as acquired:
        if not acquired:
            logger.info("check_sla_skipped reason=locked")
            return None
        return check_sla(now)


def run_auto_close_resolved(now: dt.datetime | None = None) -> int | None:
    """``auto_close_resolved`` under the Redis lock; ``None`` if another run holds it."""
    with redis_lock("auto_close_resolved", timeout=SLA_LOCK_TIMEOUT) as acquired:
        if not acquired:
            logger.info("auto_close_resolved_skipped reason=locked")
            return None
        return auto_close_resolved(now)


SLA_TASK_NAME = "Control de SLA"
AUTO_CLOSE_TASK_NAME = "Cierre automático de tickets resueltos"
# Spec 10.2: (name, task, every, period).
SLA_PERIODIC_TASKS: tuple[tuple[str, str, int, str], ...] = (
    (SLA_TASK_NAME, "apps.tickets.tasks.check_sla", 60, IntervalSchedule.SECONDS),
    (AUTO_CLOSE_TASK_NAME, "apps.tickets.tasks.auto_close_resolved", 1, IntervalSchedule.HOURS),
)


@transaction.atomic
def ensure_sla_periodic_tasks() -> BootstrapResult:
    """Beat entries of ``check_sla`` (every 60 s) and ``auto_close_resolved`` (every hour).

    Bootstrap step (spec 10.2, 14.3): creates only the missing ones.
    """
    return ensure_interval_tasks(SLA_PERIODIC_TASKS)


# --- Antivirus scan and download of attachments (TKT-05; spec 12.2, 12.5) --------------------

RESCAN_TASK_NAME = "Reanálisis antivirus de anexos"
# Spec 12.2: "una tarea reintenta cada 5 min" (T49 said 10; the specification prevails).
ATTACHMENT_PERIODIC_TASKS: tuple[tuple[str, str, int, str], ...] = (
    (RESCAN_TASK_NAME, "apps.tickets.tasks.rescan_attachments", 5, IntervalSchedule.MINUTES),
)
RESCAN_LOCK_TIMEOUT = 10 * 60
# A pending file younger than this still has its own scan queued on commit.
RESCAN_PENDING_GRACE = dt.timedelta(minutes=2)
RESCAN_BATCH = 200


@transaction.atomic
def ensure_attachment_periodic_tasks() -> BootstrapResult:
    """Beat entry of ``rescan_attachments`` (every 5 min); bootstrap step (spec 10.2, 12.2)."""
    return ensure_interval_tasks(ATTACHMENT_PERIODIC_TASKS)


def _blocked_note_body(attachment: Attachment) -> str:
    return _("El anexo «%(name)s» fue bloqueado por el antivirus y su contenido se eliminó.") % {
        "name": attachment.original_name
    }


@transaction.atomic
def scan_attachment_now(attachment_id: int) -> str | None:
    """TKT-05: scan one attachment with ClamAV and record the verdict.

    - clean: the file can be downloaded.
    - infected: its content is deleted, the row stays, the ticket gets an internal note
      written by the system (it does not change the ticket's version, so nobody editing the
      ticket gets a conflict) and an ``attachment_infected`` audit event.
    - ClamAV unavailable or content missing: quarantined, never clean (fail closed, 12.2).

    Idempotent: the row is locked (``skip_locked``, so a concurrent scan of the same file
    is skipped) and a file already clean or infected is left alone. Returns the new status,
    or ``None`` when nothing was done. Only ids are logged, never names nor content.
    """
    attachment = (
        Attachment.objects.select_for_update(skip_locked=True, of=("self",))
        .select_related("ticket")
        .filter(pk=attachment_id)
        .first()
    )
    if attachment is None or attachment.scan_status in SCANNED_STATUSES:
        logger.info("attachment_scan_skipped attachment_id=%s", attachment_id)
        return None
    storage = attachment_storage()
    try:
        with storage.open(attachment.storage_path, "rb") as content:
            result = get_scanner().scan(content)
    except (AntivirusUnavailable, OSError) as exc:
        attachment.scan_status = AttachmentScanStatus.QUARANTINED
        attachment.save(update_fields=["scan_status"])
        logger.warning(
            "attachment_quarantined attachment_id=%s reason=%s",
            attachment_id,
            getattr(exc, "code", type(exc).__name__),
        )
        return attachment.scan_status
    now = timezone.now()
    attachment.scanned_at = now
    if not result.infected:
        attachment.scan_status = AttachmentScanStatus.CLEAN
        attachment.save(update_fields=["scan_status", "scanned_at"])
        logger.info("attachment_clean attachment_id=%s", attachment_id)
        return attachment.scan_status
    storage.delete(attachment.storage_path)
    attachment.scan_status = AttachmentScanStatus.INFECTED
    attachment.save(update_fields=["scan_status", "scanned_at"])
    note = TicketMessage.objects.create(
        ticket_id=attachment.ticket_id,
        author=None,
        kind=MessageKind.INTERNAL,
        body=_blocked_note_body(attachment),
        created_at=now,
    )
    record_event(
        AuditAction.ATTACHMENT_INFECTED,
        obj=attachment,
        detail={
            "number": attachment.ticket.number,
            "attachment": attachment.pk,
            "message": attachment.message_id,
            "note": note.pk,
            "signature": result.signature,
        },
    )
    logger.warning("attachment_infected attachment_id=%s", attachment_id)
    return attachment.scan_status


def rescan_attachments(now: dt.datetime | None = None) -> int:
    """Spec 12.2: queue a new scan of every quarantined file and of the pending ones whose
    own scan did not run (older than 2 minutes), in batches. Returns how many were queued."""
    ids = rescan_candidates((now or timezone.now()) - RESCAN_PENDING_GRACE, limit=RESCAN_BATCH)
    for attachment_id in ids:
        scan_attachment.delay(attachment_id)
    logger.info("attachment_rescan_queued count=%s", len(ids))
    return len(ids)


def run_rescan_attachments(now: dt.datetime | None = None) -> int | None:
    """``rescan_attachments`` under the Redis lock; ``None`` if another run holds it."""
    with redis_lock("rescan_attachments", timeout=RESCAN_LOCK_TIMEOUT) as acquired:
        if not acquired:
            logger.info("rescan_attachments_skipped reason=locked")
            return None
        return rescan_attachments(now)


@transaction.atomic
def record_attachment_download(
    user: User, attachment: Attachment, request: HttpRequest | None = None
) -> None:
    """Spec 12.5: every download of an attachment goes to the audit log."""
    record_event(
        AuditAction.ATTACHMENT_DOWNLOADED,
        actor=user,
        obj=attachment,
        request=request,
        detail={
            "number": attachment.ticket.number,
            "attachment": attachment.pk,
            "message": attachment.message_id,
        },
    )
