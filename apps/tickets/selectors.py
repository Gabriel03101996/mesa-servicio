"""Ticket read queries: visibility, priority preview, SLA indicators, the work lists and
assignment (TKT-01, TKT-02, TKT-03, TKT-07, TKT-08).

``ticket_visibility_q`` is the single statement of who sees which ticket (spec 3); the
``tickets.view_ticket`` rule evaluates it through ``visible_tickets``, so the rule and the
lists of T43 cannot drift apart.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from django.contrib.postgres.search import SearchQuery
from django.db import models
from django.db.models import Q, QuerySet
from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from apps.accounts.models import Contact, User
from apps.catalog.models import (
    Category,
    ClosureCode,
    Impact,
    ItilClass,
    Priority,
    SLATarget,
    TicketType,
    Urgency,
)
from apps.catalog.selectors import (
    calculate_priority,
    default_sla_targets,
    get_schedule,
    get_sla_target,
)
from apps.contracts.models import Entity
from apps.core.business_time import WorkSchedule, business_minutes_between
from apps.core.pending_work import PendingItem
from apps.core.permissions import (
    Role,
    UserLike,
    can,
    has_role,
    is_active_superuser,
    is_active_user,
)
from apps.staff.models import SupportGroup, SupportLevel
from apps.staff.selectors import available_members
from apps.tickets.models import (
    FINAL_STATUSES,
    OPEN_STATUSES,
    RUNNING_STATUSES,
    Attachment,
    AttachmentScanStatus,
    Channel,
    EventField,
    MessageKind,
    SavedFilter,
    SlaKind,
    Ticket,
    TicketAssignment,
    TicketEvent,
    TicketMessage,
    TicketStatus,
    TicketStatusChange,
)

# --- Visibility (spec 3) ----------------------------------------------------------------------


def ticket_visibility_q(user: UserLike) -> Q | None:
    """Filter of the tickets ``user`` may read; ``None`` means all of them.

    Administrador and Coordinador: all. Agente: those of their support groups
    (``StaffMember.groups``), those assigned to them and those they created. Solicitante:
    those whose requester is their Contact. Consulta: those of their consult entities.
    Anyone else (anonymous, inactive, without role): an always-false filter.
    """
    if is_active_superuser(user) or has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR):
        return None
    nothing = Q(pk__in=[])
    if not is_active_user(user):
        return nothing
    if has_role(user, Role.AGENTE):
        own_groups = SupportGroup.objects.filter(members__user_id=user.pk).values("pk")
        return Q(group_id__in=own_groups) | Q(assignee_id=user.pk) | Q(created_by_id=user.pk)
    if has_role(user, Role.SOLICITANTE):
        return Q(requester__user_id=user.pk)
    if has_role(user, Role.CONSULTA):
        consulted = User.consult_entities.through.objects.filter(user_id=user.pk).values(
            "entity_id"
        )
        return Q(entity_id__in=consulted)
    return nothing


def visible_tickets(user: UserLike) -> QuerySet[Ticket]:
    """Tickets ``user`` may read (spec 3), with the relations the screens show."""
    tickets = Ticket.objects.select_related(
        "ticket_type", "requester", "entity", "category__parent__service", "group", "assignee"
    )
    condition = ticket_visibility_q(user)
    return tickets if condition is None else tickets.filter(condition)


def get_visible_ticket(user: UserLike, number: str) -> Ticket:
    """The ticket ``number`` if ``user`` may read it; ``Http404`` otherwise.

    A ticket that exists but is not visible answers exactly like one that does not exist,
    so its number cannot be probed (IDOR, TKT-02).
    """
    ticket = visible_tickets(user).filter(number=number).first()
    if ticket is None:
        raise Http404
    return ticket


def ticket_status_history(ticket: Ticket) -> QuerySet[TicketStatusChange]:
    """State changes of ``ticket`` in chronological order (spec 8.2)."""
    return ticket.status_changes.select_related("changed_by").order_by("changed_at", "id")


# --- Timeline (TKT-04) ------------------------------------------------------------------------

TimelineKind = Literal["message", "event", "status", "assignment"]
# Rule of apps.tickets.rules (which imports this module): internal notes and events.
VIEW_INTERNAL_ACTION = "tickets.view_internal"
# Same instant: the state change first, then what it brought (events, messages).
_SOURCE_ORDER: dict[str, int] = {"status": 0, "assignment": 1, "event": 2, "message": 3}


@dataclass(frozen=True)
class TimelineItem:
    """One entry of the record's timeline: ``obj`` is a TicketMessage, TicketEvent,
    TicketStatusChange or TicketAssignment, according to ``kind``. Field events carry their
    readable values in ``old_label`` and ``new_label``."""

    kind: TimelineKind
    at: dt.datetime
    obj: models.Model
    old_label: str = ""
    new_label: str = ""

    @property
    def is_internal(self) -> bool:
        return self.kind == "assignment" or bool(getattr(self.obj, "is_internal", False))


_CHOICE_FIELDS: dict[str, type[models.TextChoices]] = {
    EventField.IMPACT: Impact,
    EventField.URGENCY: Urgency,
    EventField.PRIORITY: Priority,
    EventField.CHANNEL: Channel,
    "status": TicketStatus,
}


def _category_labels(pks: set[str]) -> dict[str, str]:
    categories = Category.objects.filter(pk__in=pks).select_related("service", "parent")
    return {str(category.pk): str(category) for category in categories}


def _labels_of(
    model: type[models.Model], label: Callable[[Any], str]
) -> Callable[[set[str]], dict[str, str]]:
    def labels(pks: set[str]) -> dict[str, str]:
        return {str(obj.pk): label(obj) for obj in model._default_manager.filter(pk__in=pks)}

    return labels


# Fields whose values are primary keys: one query each for their readable names.
_RELATED_LABELS: dict[str, Callable[[set[str]], dict[str, str]]] = {
    EventField.CATEGORY: _category_labels,
    EventField.CLOSURE_CODE: _labels_of(ClosureCode, lambda code: code.name),
    EventField.TICKET_TYPE: _labels_of(TicketType, lambda ticket_type: ticket_type.name),
    EventField.REQUESTER: _labels_of(Contact, lambda contact: f"{contact.name} <{contact.email}>"),
    EventField.ENTITY: _labels_of(Entity, lambda entity: entity.name),
    "group": _labels_of(SupportGroup, lambda group: group.name),
    "assignee": _labels_of(User, lambda user: user.full_name or user.email),
}


def _value_labels(pairs: Iterable[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Readable values of ``(field, value)`` pairs (TKT-04, TKT-11, TKT-12): choice labels,
    names of the related rows in one query per field, and text as it is."""
    labels: dict[tuple[str, str], str] = {}
    related: dict[str, set[str]] = {}
    for field, value in pairs:
        if field in _CHOICE_FIELDS:
            choices = _CHOICE_FIELDS[field]
            labels[(field, value)] = str(choices(value).label) if value in choices.values else value
        elif field in _RELATED_LABELS:
            if value.isdigit():
                related.setdefault(field, set()).add(value)
        else:
            labels[(field, value)] = value
    for field, pks in related.items():
        for pk, label in _RELATED_LABELS[field](pks).items():
            labels[(field, pk)] = label
    return labels


def _event_labels(events: list[TicketEvent]) -> dict[tuple[str, str], str]:
    """Readable values of field events."""
    return _value_labels(
        (event.field, value) for event in events for value in (event.old_value, event.new_value)
    )


def ticket_timeline(user: UserLike, ticket: Ticket) -> list[TimelineItem]:
    """Messages, field events, state changes and assignments of ``ticket`` in chronological
    order (TKT-04).

    Without the ``tickets.view_internal`` permission (Solicitante, Consulta) internal notes,
    internal events and assignments are filtered out in the queries, never in the template.
    """
    messages = ticket.messages.select_related("author").prefetch_related("attachments")
    events_qs = ticket.events.select_related("by")
    assignments = ticket_assignment_history(ticket)
    if not can(user, VIEW_INTERNAL_ACTION, ticket):
        messages = messages.filter(kind=MessageKind.PUBLIC)
        events_qs = events_qs.filter(is_internal=False)
        assignments = assignments.none()
    events = list(events_qs)
    labels = _event_labels(events)
    items = [TimelineItem("message", m.created_at, m) for m in messages]
    items += [
        TimelineItem(
            "event",
            e.at,
            e,
            labels.get((e.field, e.old_value), e.old_value) or "—",
            labels.get((e.field, e.new_value), e.new_value) or "—",
        )
        for e in events
    ]
    items += [TimelineItem("status", c.changed_at, c) for c in ticket_status_history(ticket)]
    items += [TimelineItem("assignment", a.at, a) for a in assignments]
    items.sort(key=lambda item: (item.at, _SOURCE_ORDER[item.kind], item.obj.pk))
    return items


# --- Conflicts of concurrent edition (TKT-11) ---------------------------------------------

# Ticket fields compared between the version the user saw and the current one.
CONFLICT_FIELDS: tuple[str, ...] = (
    "status",
    "subject",
    "description",
    "ticket_type",
    "category",
    "impact",
    "urgency",
    "priority",
    "channel",
    "requester",
    "entity",
    "group",
    "assignee",
)
# Without the internal view (Solicitante, Consulta) only the state is shown (spec 3).
PUBLIC_CONFLICT_FIELDS: tuple[str, ...] = ("status",)


def _field_label(field: str) -> str:
    extra = {"status": _("Estado"), "group": _("Grupo"), "assignee": _("Agente")}
    return extra[field] if field in extra else str(EventField(field).label)


@dataclass(frozen=True)
class FieldChange:
    """One field that someone else changed after the version the user saw."""

    field: str
    label: str
    old: str
    new: str


@dataclass(frozen=True)
class ConflictSummary:
    """What changed in a ticket since a version (TKT-11): fields and new messages."""

    fields: list[FieldChange]
    messages: list[TicketMessage]
    current_version: int

    @property
    def is_empty(self) -> bool:
        return not self.fields and not self.messages


def ticket_at_version(ticket: Ticket, version: int) -> Ticket | None:
    """TKT-11: ``ticket`` as it was in ``version`` (its first snapshot in the history), or
    ``None`` if the history does not have it."""
    seen = ticket.history.filter(version=version).order_by("history_date", "history_id").first()
    return seen.instance if seen is not None else None


def changes_since(user: UserLike, ticket: Ticket, version: int) -> ConflictSummary:
    """TKT-11: what changed in ``ticket`` after ``version``, as ``user`` may see it.

    Compares the snapshot of ``version`` in the history (django-simple-history; the first
    one, since saves that do not change the version, such as SLA marks, repeat it) with the
    current one, and adds the messages written after it. Without the internal view, only the
    state and the public replies. Without a snapshot of ``version``, an empty summary.
    """
    history = ticket.history.order_by("history_date", "history_id")
    seen = history.filter(version=version).first()
    current = history.last()
    if seen is None or current is None:
        return ConflictSummary([], [], ticket.version)
    staff = can(user, VIEW_INTERNAL_ACTION, ticket)
    included = CONFLICT_FIELDS if staff else PUBLIC_CONFLICT_FIELDS
    delta = current.diff_against(seen, included_fields=included)

    def text(value: object) -> str:
        return "" if value is None else str(value)

    changes = sorted(delta.changes, key=lambda change: included.index(change.field))
    labels = _value_labels(
        (change.field, text(value)) for change in changes for value in (change.old, change.new)
    )
    fields = [
        FieldChange(
            change.field,
            _field_label(change.field),
            labels.get((change.field, text(change.old)), text(change.old)) or "—",
            labels.get((change.field, text(change.new)), text(change.new)) or "—",
        )
        for change in changes
    ]
    messages = ticket.messages.filter(created_at__gt=seen.history_date).select_related("author")
    if not staff:
        messages = messages.filter(kind=MessageKind.PUBLIC)
    return ConflictSummary(fields, list(messages.order_by("created_at", "id")), current.version)


# --- Assignment (TKT-03, PER-02) ------------------------------------------------------------
# Functional levels in escalation order (spec 2.5 rule 5): N1 < N2 < N3.
LEVEL_ORDER: dict[str, int] = {level: rank for rank, level in enumerate(SupportLevel.values)}


def assignable_agents(
    group: SupportGroup, on_date: dt.date | dt.datetime | None = None
) -> QuerySet[User]:
    """TKT-03: active users of the active members of ``group`` not absent on ``on_date``
    (Bogotá day, today by default; ``available_members`` of PER-02). Ordered by name."""
    members = available_members(group, on_date).filter(user__isnull=False)
    return User.objects.filter(is_active=True, staff_member__in=members.values("pk")).order_by(
        "full_name", "pk"
    )


def is_assignable(
    user: User, group: SupportGroup, on_date: dt.date | dt.datetime | None = None
) -> bool:
    """TKT-03: ``user`` is active, a member of ``group`` and not absent on ``on_date``."""
    return assignable_agents(group, on_date).filter(pk=user.pk).exists()


def handover_targets(ticket: Ticket) -> QuerySet[User]:
    """PER-04: people the ticket may be handed over to from the retirement wizard: the
    agents of its group available today (``assignable_agents``), except its current one."""
    if ticket.group is None:
        return User.objects.none()
    agents = assignable_agents(ticket.group)
    return agents if ticket.assignee_id is None else agents.exclude(pk=ticket.assignee_id)


def pending_tickets_of(user: UserLike) -> list[PendingItem]:
    """PER-04, provider "tickets" of ``apps.core.pending_work``: open tickets assigned to
    ``user``, by number. Each links to the handover action that resolves it."""
    tickets = Ticket.objects.filter(assignee_id=user.pk, status__in=OPEN_STATUSES).order_by(
        "number"
    )
    return [
        PendingItem(
            id=ticket.pk,
            label=f"{ticket.number} · {ticket.subject}",
            url=reverse("tickets:handover", args=[ticket.number]),
        )
        for ticket in tickets.only("pk", "number", "subject")
    ]


def is_group_member(user: UserLike, group_id: int | None) -> bool:
    """``user`` has a staff record in the group ``group_id`` (``StaffMember.groups``)."""
    if group_id is None or not is_active_user(user):
        return False
    return SupportGroup.objects.filter(pk=group_id, members__user_id=user.pk).exists()


def is_higher_level(target: SupportGroup, current: SupportGroup | None) -> bool:
    """``target`` is of a higher functional level than ``current`` (none counts as below N1)."""
    current_rank = LEVEL_ORDER[current.level] if current is not None else -1
    return LEVEL_ORDER[target.level] > current_rank


def assignment_groups() -> QuerySet[SupportGroup]:
    """Active groups a ticket may be assigned to, by name."""
    return SupportGroup.objects.filter(is_active=True).order_by("name")


def escalation_groups(user: UserLike, ticket: Ticket) -> list[SupportGroup]:
    """Groups ``user`` may escalate ``ticket`` to: active and other than the current one; an
    Agente only those of a higher level than the current group (spec 3, 2.5 rule 5)."""
    groups = [g for g in assignment_groups() if g.pk != ticket.group_id]
    if has_role(user, Role.AGENTE) and not is_active_superuser(user):
        groups = [g for g in groups if is_higher_level(g, ticket.group)]
    return groups


def ticket_assignment_history(ticket: Ticket) -> QuerySet[TicketAssignment]:
    """Assignment changes of ``ticket`` in chronological order (TKT-03)."""
    return ticket.assignments.select_related(
        "from_group", "to_group", "from_user", "to_user", "by"
    ).order_by("at", "id")


# --- Priority (spec 2.1, 2.3; TKT-02) --------------------------------------------------------


def resolve_priority(
    ticket_type: TicketType, impact: str, urgency: str, category: Category | None
) -> Priority:
    """Priority of a new ticket (spec 2.1).

    Incidente: the impact x urgency matrix. Solicitud de servicio: the default priority of
    the category or, if empty, of its parent category; without one, the matrix.
    """
    if ticket_type.itil_class == ItilClass.SERVICE_REQUEST and category is not None:
        for level in (category, category.parent):
            if level is not None and level.default_priority:
                return Priority(level.default_priority)
    return calculate_priority(impact, urgency)


# --- SLA indicator (spec 6.5; TKT-07) --------------------------------------------------------

SlaState = Literal["ok", "warning", "breached", "paused"]
WARNING_FRACTION = 0.25  # amber with 25 % or less of the target left (TKT-07)


@dataclass(frozen=True)
class SlaIndicator:
    """What ``components/sla_badge.html`` shows for one deadline."""

    state: SlaState
    remaining: str
    due: dt.datetime


def _duration_text(minutes: int) -> str:
    """ "2 h 30 min", "45 min", "3 h" in business time."""
    hours, mins = divmod(max(minutes, 0), 60)
    if hours and mins:
        return _("%(hours)d h %(minutes)d min") % {"hours": hours, "minutes": mins}
    if hours:
        return _("%(hours)d h") % {"hours": hours}
    return ngettext("%(minutes)d min", "%(minutes)d min", mins) % {"minutes": mins}


class SlaContext:
    """SLA targets and work schedules loaded once for a list of tickets (RNF-02).

    Two queries when built, none per ticket; a priority without a usable default target
    falls back to ``get_sla_target``, which raises the error that explains it.
    """

    def __init__(self, targets: Mapping[str, SLATarget] | None = None) -> None:
        self._targets: dict[str, SLATarget] = dict(
            default_sla_targets() if targets is None else targets
        )
        self._schedules: dict[int, WorkSchedule] = {}

    def target(self, priority: str) -> SLATarget:
        if priority not in self._targets:
            self._targets[priority] = get_sla_target(priority)
        return self._targets[priority]

    def schedule(self, target: SLATarget) -> WorkSchedule:
        if target.calendar_id not in self._schedules:
            self._schedules[target.calendar_id] = get_schedule(target.calendar)
        return self._schedules[target.calendar_id]


def sla_indicator(
    ticket: Ticket,
    kind: SlaKind,
    now: dt.datetime | None = None,
    context: SlaContext | None = None,
) -> SlaIndicator | None:
    """State and remaining business time of the response or resolution deadline.

    ``None`` when the deadline no longer runs: response already given, or ticket closed or
    cancelled. The response clock never pauses (spec 10.3 rule 3); the resolution clock is
    paused while ``sla_paused_at`` is set (En espera, Resuelto). Breached once the deadline
    passed or the breach flag is set (rule 6). Amber with 25 % or less of the target left.
    ``context`` avoids the two queries per ticket in lists.
    """
    if ticket.status in FINAL_STATUSES:
        return None
    if kind == "response":
        if ticket.first_response_at is not None:
            return None
        due, breached, paused_at = ticket.response_due, ticket.response_breached, None
    else:
        due, breached, paused_at = (
            ticket.resolution_due,
            ticket.resolution_breached,
            ticket.sla_paused_at,
        )
    now = now or timezone.now()
    reference = paused_at or now
    if breached or due <= reference:
        moment = date_format(timezone.localtime(due), "d/m/Y H:i")
        return SlaIndicator("breached", _("Venció el %(moment)s") % {"moment": moment}, due)

    if context is None:
        target = get_sla_target(ticket.priority)
        schedule = get_schedule(target.calendar)
    else:
        target = context.target(ticket.priority)
        schedule = context.schedule(target)
    left = business_minutes_between(reference, due, schedule)
    duration = _duration_text(left)
    if paused_at is not None:
        return SlaIndicator("paused", _("Quedan %(time)s") % {"time": duration}, due)
    total = target.response_minutes if kind == "response" else target.resolution_minutes
    state: SlaState = "warning" if left <= total * WARNING_FRACTION else "ok"
    return SlaIndicator(state, _("Vence en %(time)s") % {"time": duration}, due)


# --- Work lists (TKT-08; spec 6.3) -----------------------------------------------------------


class TicketView(models.TextChoices):
    """Tabs of the ticket list. ``requests`` is the only one of a Solicitante."""

    MINE = "mine", _("Mis tickets")
    UNASSIGNED = "unassigned", _("Sin asignar")
    DUE = "due", _("Por vencer")
    BREACHED = "breached", _("Incumplidos")
    ALL = "all", _("Todos")
    REQUESTS = "requests", _("Mis solicitudes")


STAFF_VIEWS: tuple[TicketView, ...] = (
    TicketView.MINE,
    TicketView.UNASSIGNED,
    TicketView.DUE,
    TicketView.BREACHED,
    TicketView.ALL,
)
CONSULT_VIEWS: tuple[TicketView, ...] = (TicketView.ALL, TicketView.DUE, TicketView.BREACHED)
REQUESTER_VIEWS: tuple[TicketView, ...] = (TicketView.REQUESTS,)

# TKT-02: readable numbers such as SD-2026-000123 (the URL pattern of the record).
_NUMBER = re.compile(r"^[A-Z]{2,5}-\d{4}-\d+$")
# Text search configurations of the search vector (migrations 0002 and 0005): es_unaccent
# matches a word with or without accents; spanish stems "autorización" like "autorizar".
SEARCH_CONFIGS: tuple[str, ...] = ("public.es_unaccent", "pg_catalog.spanish")


def available_views(user: UserLike) -> tuple[TicketView, ...]:
    """Tabs ``user`` sees, the default one first. None for a user without a role."""
    if is_active_superuser(user) or has_role(
        user, Role.ADMINISTRADOR, Role.COORDINADOR, Role.AGENTE
    ):
        return STAFF_VIEWS
    if has_role(user, Role.CONSULTA):
        return CONSULT_VIEWS
    if has_role(user, Role.SOLICITANTE):
        return REQUESTER_VIEWS
    return ()


@dataclass(frozen=True)
class TicketFilters:
    """Combinable filters of the ticket list (TKT-08); empty values do not filter."""

    status: str = ""
    priority: str = ""
    ticket_type: int | None = None
    group: int | None = None
    entity: int | None = None
    assignee: int | None = None
    search: str = ""


def _view_condition(user: UserLike, view: TicketView, now: dt.datetime) -> Q:
    open_q = Q(status__in=OPEN_STATUSES)
    running = open_q & ~Q(status=TicketStatus.ON_HOLD)  # the clock is stopped in En espera
    if view == TicketView.MINE:
        return open_q & Q(assignee_id=user.pk)
    if view == TicketView.UNASSIGNED:
        condition = open_q & Q(assignee__isnull=True)
        if is_active_superuser(user) or has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR):
            return condition
        own_groups = SupportGroup.objects.filter(members__user_id=user.pk).values("pk")
        return condition & Q(group_id__in=own_groups)
    if view == TicketView.DUE:
        return running & Q(
            resolution_warn_at__lte=now, resolution_due__gt=now, resolution_breached=False
        )
    if view == TicketView.BREACHED:
        # A breach is permanent (spec 10.3 rule 6): a later, lower priority does not hide it.
        return running & (Q(resolution_due__lte=now) | Q(resolution_breached=True))
    return Q()  # ALL, REQUESTS: everything visible


def _search_condition(text: str) -> Q:
    """Exact number, full text (spec 8.3) or requester by name or email.

    The full text query is the OR of both configurations, matching the vector built with
    both (migration 0005).
    """
    if _NUMBER.fullmatch(text.upper()):
        return Q(number=text.upper())
    unaccented, spanish = (
        SearchQuery(text, config=config, search_type="websearch") for config in SEARCH_CONFIGS
    )
    query = unaccented | spanish
    return (
        Q(search_vector=query)
        | Q(requester__name__unaccent__icontains=text)
        | Q(requester__email__unaccent__icontains=text)
    )


def list_tickets(
    user: UserLike,
    view: TicketView | str,
    filters: TicketFilters | None = None,
    now: dt.datetime | None = None,
) -> QuerySet[Ticket]:
    """TKT-08: tickets of ``view`` that ``user`` may read, filtered and ordered.

    Built on ``visible_tickets``, so no view or search can reach a ticket the user may not
    read. A view the user does not have gives nothing. Views:

    - mine: open, assigned to the user.
    - unassigned: open, without agent; an Agente only those of their groups.
    - due: open and not En espera, ``resolution_warn_at <= now < resolution_due``, not
      marked as breached.
    - breached: open and not En espera, ``resolution_due <= now`` or marked as breached.
    - all / requests: everything visible.

    due and breached go by deadline (most urgent first); the rest newest first. The
    relations shown in the table come with ``select_related`` (no N+1, RNF-02).
    """
    if view not in available_views(user):
        return Ticket.objects.none()
    view = TicketView(view)
    filters = filters or TicketFilters()
    now = now or timezone.now()
    tickets = visible_tickets(user).filter(_view_condition(user, view, now))
    exact = {
        "status": filters.status,
        "priority": filters.priority,
        "ticket_type_id": filters.ticket_type,
        "group_id": filters.group,
        "entity_id": filters.entity,
        "assignee_id": filters.assignee,
    }
    tickets = tickets.filter(**{name: value for name, value in exact.items() if value})
    search = filters.search.strip()
    if search:
        tickets = tickets.filter(_search_condition(search))
    if view in (TicketView.DUE, TicketView.BREACHED):
        return tickets.order_by("resolution_due", "pk")
    return tickets.order_by("-created_at", "-pk")


@dataclass(frozen=True)
class TicketRow:
    """A row of the ticket table: the ticket and its resolution SLA (TKT-07)."""

    ticket: Ticket
    sla: SlaIndicator | None


def ticket_rows(tickets: Iterable[Ticket], now: dt.datetime | None = None) -> list[TicketRow]:
    """Rows with the resolution SLA; a constant number of queries (RNF-02)."""
    now = now or timezone.now()
    context = SlaContext()
    return [TicketRow(t, sla_indicator(t, "resolution", now, context)) for t in tickets]


def saved_filters_for(user: UserLike) -> QuerySet[SavedFilter]:
    """TKT-08: the filters ``user`` saved, by name; never those of another user."""
    if not is_active_user(user):
        return SavedFilter.objects.none()
    return SavedFilter.objects.filter(user_id=user.pk).order_by("name", "pk")


# --- SLA control and automatic closing (SLA-01; spec 10.2) ----------------------------------

SLA_BATCH_SIZE = 200
# What a sweep of check_sla sets: the 75 % warning or the breach (100 %).
SlaMark = Literal["warning", "breach"]


def sla_condition(kind: SlaKind, mark: SlaMark, now: dt.datetime) -> Q:
    """Tickets whose 75 % warning or breach of ``kind`` is due at ``now`` and not yet marked.

    The response clock runs in every open state, En espera included (spec 10.3 rule 3);
    the resolution clock only while not paused. Each condition matches one of the partial
    indexes of ``Ticket.Meta`` (``tickets_sla_*``). A breached target gets no 75 % warning.
    The service locks each ticket with the same condition, so it is checked again under lock.
    """
    if kind == "response":
        condition = (
            Q(status__in=OPEN_STATUSES)
            & Q(first_response_at__isnull=True)
            & Q(response_breached=False)
        )
        if mark == "warning":
            return condition & Q(response_warned_at__isnull=True, response_warn_at__lte=now)
        return condition & Q(response_due__lte=now)
    condition = Q(status__in=RUNNING_STATUSES) & Q(resolution_breached=False)
    if mark == "warning":
        return condition & Q(resolution_warned_at__isnull=True, resolution_warn_at__lte=now)
    return condition & Q(resolution_due__lte=now)


def sla_candidates(
    kind: SlaKind,
    mark: SlaMark,
    now: dt.datetime,
    *,
    exclude: Iterable[int] = (),
    limit: int = SLA_BATCH_SIZE,
) -> list[int]:
    """IDs of the next batch for ``check_sla``, oldest instant first (spec 10.2).

    ``exclude`` leaves out the tickets already seen in this run (for instance, locked by
    another transaction), so a run always ends.
    """
    if kind == "response":
        order = "response_warn_at" if mark == "warning" else "response_due"
    else:
        order = "resolution_warn_at" if mark == "warning" else "resolution_due"
    return list(
        Ticket.objects.filter(sla_condition(kind, mark, now))
        .exclude(pk__in=list(exclude))
        .order_by(order, "pk")
        .values_list("pk", flat=True)[:limit]
    )


def auto_close_candidates(
    resolved_before: dt.datetime,
    *,
    exclude: Iterable[int] = (),
    limit: int = SLA_BATCH_SIZE,
) -> list[int]:
    """IDs of Resuelto tickets resolved at or before ``resolved_before`` (spec 2.5 rule 2).

    A safe pre-filter on the partial index ``tickets_resolved_at_idx``: business time never
    runs faster than real time, so the exact business-day check is done per ticket.
    """
    return list(
        Ticket.objects.filter(status=TicketStatus.RESOLVED, resolved_at__lte=resolved_before)
        .exclude(pk__in=list(exclude))
        .order_by("resolved_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )


# --- Attachments (TKT-05) ---------------------------------------------------------------------


def get_ticket_attachment(ticket: Ticket, pk: int) -> Attachment | None:
    """Attachment ``pk`` of ``ticket`` (``None`` if it belongs to another ticket), with its
    message for the permission check."""
    return (
        Attachment.objects.select_related("message", "ticket").filter(pk=pk, ticket=ticket).first()
    )


def description_attachments(ticket: Ticket) -> list[Attachment]:
    """MAIL-02: files of the ticket's description, documents before embedded images. Whoever
    sees the ticket sees them."""
    return list(ticket.attachments.filter(message__isnull=True).order_by("is_inline", "id"))


def rescan_candidates(pending_before: dt.datetime, *, limit: int) -> list[int]:
    """Spec 12.2: ids of the quarantined attachments and of the pending ones created before
    ``pending_before``, oldest first."""
    return list(
        Attachment.objects.filter(
            Q(scan_status=AttachmentScanStatus.QUARANTINED)
            | Q(scan_status=AttachmentScanStatus.PENDING, created_at__lt=pending_before)
        )
        .order_by("created_at", "id")
        .values_list("id", flat=True)[:limit]
    )
