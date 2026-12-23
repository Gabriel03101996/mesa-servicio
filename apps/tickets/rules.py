"""Permission rules of the tickets app (spec 3: TKT row), registered in core (7.3 rule 5)."""

from __future__ import annotations

from typing import Any

from apps.core.permissions import Role, UserLike, has_role, register_rule
from apps.tickets.models import FINAL_STATUSES, OPEN_STATUSES
from apps.tickets.selectors import is_group_member, visible_tickets

CREATE_TICKET = "tickets.create_ticket"
VIEW_TICKET = "tickets.view_ticket"
# TKT-08: save, apply and delete one's own filters of the ticket list.
SAVE_FILTERS = "tickets.save_filters"
# Full creation form: pick any requester, impact, urgency, category and channel (TKT-01).
CREATE_FOR_OTHERS = "tickets.create_for_others"
# TKT-03 (spec 3, row "TKT Reasignar a otro grupo").
TAKE_TICKET = "tickets.take"
ASSIGN_TICKET = "tickets.assign"
ESCALATE_TICKET = "tickets.escalate"
# TKT-04: thread of the ticket.
REPLY_PUBLIC = "tickets.reply_public"
ADD_INTERNAL_NOTE = "tickets.add_internal_note"
VIEW_INTERNAL = "tickets.view_internal"
# TKT-02: impact and urgency (Agente up) and the forced priority (Coordinador up).
EDIT_CLASSIFICATION = "tickets.edit_classification"
FORCE_PRIORITY = "tickets.force_priority"
# TKT-06 from the record: every manual transition, or only those of one's own tickets.
CHANGE_ANY_STATUS = "tickets.change_any_status"
CHANGE_OWN_STATUS = "tickets.change_own_status"
# TKT-05: download an attachment (its antivirus status is checked by the view).
DOWNLOAD_ATTACHMENT = "tickets.download_attachment"
# TKT-12: edit the ticket's data (subject, description, type, category, requester...).
EDIT_TICKET = "tickets.edit"

STAFF_ROLES: tuple[Role, ...] = (Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE)
MANAGER_ROLES: tuple[Role, ...] = (Role.ADMINISTRADOR, Role.COORDINADOR)

CREATOR_ROLES: tuple[Role, ...] = (
    Role.ADMINISTRADOR,
    Role.COORDINADOR,
    Role.AGENTE,
    Role.SOLICITANTE,
)


def can_create_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-01: every role except Consulta creates tickets."""
    return has_role(user, *CREATOR_ROLES)


def can_create_for_others(user: UserLike, obj: Any = None) -> bool:
    """TKT-01: the support staff fill the full form; a Solicitante only opens their own."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE)


def can_view_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-02: read a ticket. Without object: whether the user reads any ticket at all.

    With a ticket: the visibility of ``apps.tickets.selectors.ticket_visibility_q``.
    """
    if obj is None:
        return has_role(user, *Role)
    return visible_tickets(user).filter(pk=obj.pk).exists()


def can_save_filters(user: UserLike, obj: Any = None) -> bool:
    """TKT-08: the support staff and Consulta save filters; a Solicitante has one tab only.

    With a saved filter: only its owner.
    """
    if not has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE, Role.CONSULTA):
        return False
    return obj is None or obj.user_id == user.pk


def _is_open(ticket: Any) -> bool:
    return ticket.status in OPEN_STATUSES


def can_take_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-03: the support staff take tickets. With a ticket: open, without agent and of a
    group the user belongs to. Being available today is checked by the service."""
    if not has_role(user, *STAFF_ROLES):
        return False
    if obj is None:
        return True
    return _is_open(obj) and obj.assignee_id is None and is_group_member(user, obj.group_id)


def can_assign_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-03: Coordinador and Administrador assign any open ticket to any group."""
    if not has_role(user, *MANAGER_ROLES):
        return False
    return obj is None or _is_open(obj)


def can_escalate_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-03, spec 3 "Solo escalar": Coordinador and Administrador escalate any open
    ticket; an Agente an open ticket with a group, which they see and of whose group they
    are a member or whose agent they are. The target level is checked by the service."""
    if has_role(user, *MANAGER_ROLES):
        return obj is None or _is_open(obj)
    if not has_role(user, Role.AGENTE):
        return False
    if obj is None:
        return True
    return (
        _is_open(obj)
        and obj.group_id is not None
        and (obj.assignee_id == user.pk or is_group_member(user, obj.group_id))
        and can_view_ticket(user, obj)
    )


def _is_staff(user: UserLike) -> bool:
    return has_role(user, *STAFF_ROLES)


def can_reply_public(user: UserLike, obj: Any = None) -> bool:
    """TKT-04: the support staff who see the ticket, and the Solicitante whose ticket it is
    (its requester's Contact is theirs). Not on a closed or cancelled ticket (spec 2.5 rule 3).
    Consulta only reads."""
    if not (_is_staff(user) or has_role(user, Role.SOLICITANTE)):
        return False
    if obj is None:
        return True
    if obj.status in FINAL_STATUSES:
        return False
    if has_role(user, Role.SOLICITANTE):
        return bool(obj.requester.user_id == user.pk)
    return can_view_ticket(user, obj)


def can_view_internal(user: UserLike, obj: Any = None) -> bool:
    """TKT-04: internal notes and events are for the support staff only."""
    return _is_staff(user)


def can_add_internal_note(user: UserLike, obj: Any = None) -> bool:
    """TKT-04: the support staff who see the ticket, while it is not closed or cancelled."""
    if not _is_staff(user):
        return False
    return obj is None or (obj.status not in FINAL_STATUSES and can_view_ticket(user, obj))


def can_edit_classification(user: UserLike, obj: Any = None) -> bool:
    """TKT-02: impact and urgency of an open ticket the staff member sees."""
    if not _is_staff(user):
        return False
    return obj is None or (_is_open(obj) and can_view_ticket(user, obj))


def can_force_priority(user: UserLike, obj: Any = None) -> bool:
    """TKT-02: only Coordinador and Administrador force the priority of an open ticket."""
    if not has_role(user, *MANAGER_ROLES):
        return False
    return obj is None or _is_open(obj)


def can_change_any_status(user: UserLike, obj: Any = None) -> bool:
    """TKT-06 (T46): Coordinador and Administrador make every manual transition."""
    return has_role(user, *MANAGER_ROLES)


def can_change_own_status(user: UserLike, obj: Any = None) -> bool:
    """TKT-06 (T46): an Agente works the tickets assigned to them (no cancelling)."""
    if not has_role(user, Role.AGENTE):
        return False
    return obj is None or obj.assignee_id == user.pk


def can_edit_ticket(user: UserLike, obj: Any = None) -> bool:
    """TKT-12: Coordinador and Administrador edit any ticket that is not Cerrado or
    Cancelado; an Agente those of their groups or assigned to them. Solicitante and Consulta
    never. Without a ticket: whether the user edits tickets at all."""
    if not _is_staff(user):
        return False
    if obj is None:
        return True
    if obj.status in FINAL_STATUSES:
        return False
    if has_role(user, *MANAGER_ROLES):
        return True
    return bool(obj.assignee_id == user.pk) or is_group_member(user, obj.group_id)


def can_download_attachment(user: UserLike, obj: Any = None) -> bool:
    """TKT-05, spec 7.3 rule 5: whoever sees the ticket downloads the files of its description
    (without message, MAIL-02) and of its public replies; those of internal notes only the
    support staff (never Solicitante nor Consulta). Without an attachment:
    whether the user reads any ticket at all."""
    if obj is None:
        return can_view_ticket(user)
    internal = obj.message is not None and obj.message.is_internal
    if internal and not can_view_internal(user, obj.ticket):
        return False
    return can_view_ticket(user, obj.ticket)


def register_rules() -> None:
    register_rule(CREATE_TICKET, can_create_ticket)
    register_rule(CREATE_FOR_OTHERS, can_create_for_others)
    register_rule(VIEW_TICKET, can_view_ticket)
    register_rule(SAVE_FILTERS, can_save_filters)
    register_rule(TAKE_TICKET, can_take_ticket)
    register_rule(ASSIGN_TICKET, can_assign_ticket)
    register_rule(ESCALATE_TICKET, can_escalate_ticket)
    register_rule(REPLY_PUBLIC, can_reply_public)
    register_rule(VIEW_INTERNAL, can_view_internal)
    register_rule(ADD_INTERNAL_NOTE, can_add_internal_note)
    register_rule(EDIT_CLASSIFICATION, can_edit_classification)
    register_rule(FORCE_PRIORITY, can_force_priority)
    register_rule(CHANGE_ANY_STATUS, can_change_any_status)
    register_rule(CHANGE_OWN_STATUS, can_change_own_status)
    register_rule(DOWNLOAD_ATTACHMENT, can_download_attachment)
    register_rule(EDIT_TICKET, can_edit_ticket)
