"""Staff read queries (PER-01, PER-03, PER-05)."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from django.apps import apps as django_apps
from django.db.models import Count, Exists, IntegerField, OuterRef, Prefetch, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.accounts.models import User
from apps.catalog.models import Category, Service
from apps.core.fields import blind_index
from apps.core.pending_work import PendingWork, collect_pending_work
from apps.core.permissions import UserLike, can
from apps.staff.models import (
    COORDINATOR_ROLES,
    LINKABLE_ROLES,
    Absence,
    CategoryRouting,
    StaffMember,
    StaffStatus,
    SupportGroup,
)
from apps.staff.rules import VIEW_SENSITIVE

MASK_CHAR = "•"
MASK_PREFIX_LEN = 6
VISIBLE_TAIL = 4

# PER-03: a search text that looks like an identity document: only digits, dots and spaces,
# with at least DOCUMENT_SEARCH_MIN_DIGITS digits.
DOCUMENT_SEARCH_MIN_DIGITS = 6
_DOCUMENT_LIKE = re.compile(r"^[\d.\s]+$")


def eligible_coordinators() -> QuerySet[User]:
    """Users who may coordinate a support group: active Coordinador or Administrador."""
    return User.objects.filter(is_active=True, role__in=COORDINATOR_ROLES).order_by("full_name")


def get_default_group(category: Category) -> SupportGroup | None:
    """Default support group of a category (spec 2.2).

    The category's own routing wins; a subcategory without one inherits its parent's;
    otherwise ``None``. One query for both levels.
    """
    candidates = [category.pk]
    if category.parent_id is not None:
        candidates.append(category.parent_id)
    routings = {
        routing.category_id: routing.group
        for routing in CategoryRouting.objects.filter(category_id__in=candidates).select_related(
            "group"
        )
    }
    for category_id in candidates:
        if category_id in routings:
            return routings[category_id]
    return None


def linkable_users(member: StaffMember | None = None) -> QuerySet[User]:
    """PER-05: active users with role Agente, Coordinador or Administrador and no other
    staff record (the one already linked to ``member`` stays selectable)."""
    free = Q(staff_member__isnull=True)
    if member is not None and member.pk is not None:
        free |= Q(staff_member=member)
    return User.objects.filter(free, is_active=True, role__in=LINKABLE_ROLES).order_by("full_name")


def mask_sensitive(value: str) -> str:
    """PER-05: ``••••••1234`` (last 4 characters); short values are fully masked."""
    if not value:
        return ""
    tail = value[-VISIBLE_TAIL:] if len(value) > VISIBLE_TAIL else ""
    return MASK_CHAR * MASK_PREFIX_LEN + tail


@dataclass(frozen=True)
class StaffSearch:
    """Result of ``list_staff``: the records, and the last 4 digits of the document searched
    for ("" when the search did not use the document). The caller audits that search.
    ``document_deferred`` is True when the text looks like a document the user may search
    for, but ``by_document`` was False: only an explicit submit searches by document."""

    members: QuerySet[StaffMember]
    document_tail: str = ""
    document_deferred: bool = False


def looks_like_document(text: str) -> bool:
    """PER-03: only digits, dots or spaces, with 6 or more digits (``1.098.765``)."""
    text = text.strip()
    if not _DOCUMENT_LIKE.fullmatch(text):
        return False
    return sum(char.isdigit() for char in text) >= DOCUMENT_SEARCH_MIN_DIGITS


def staff_with_relations() -> QuerySet[StaffMember]:
    """Staff records with their groups and skills prefetched, each in name order (RNF-02)."""
    return StaffMember.objects.select_related("user").prefetch_related(
        Prefetch("groups", queryset=SupportGroup.objects.order_by("name", "pk")),
        Prefetch("skills", queryset=Service.objects.order_by("name", "pk")),
    )


def list_staff(
    *,
    search: str = "",
    group: int | None = None,
    level: str = "",
    skill: int | None = None,
    status: str = "",
    by_document: bool = False,
    user: UserLike,
) -> StaffSearch:
    """PER-03: staff directory filtered by group, level, skill and status.

    The search matches the name or the position ignoring case and accents (PostgreSQL
    unaccent). When ``user`` may see sensitive data (PER-05) and the text looks like a
    document, it also matches the document's blind index, and ``document_tail`` says so:
    this selector only reads, the view audits the search (spec 7.3). The document is searched
    only with ``by_document`` (explicit submit, not the live search while typing); without it
    ``document_deferred`` says the text was left unsearched. The query count does not grow
    with the rows (RNF-02).
    """
    members = with_open_ticket_count(with_absent_until(staff_with_relations()))
    search = search.strip()
    document_tail = ""
    document_deferred = False
    if search:
        condition = Q(full_name__unaccent__icontains=search) | Q(
            position__unaccent__icontains=search
        )
        if looks_like_document(search) and can(user, VIEW_SENSITIVE):
            if by_document:
                condition |= Q(document_hash=blind_index(search))
                document_tail = "".join(char for char in search if char.isdigit())[-VISIBLE_TAIL:]
            else:
                document_deferred = True
        members = members.filter(condition)
    if group is not None:
        members = members.filter(groups__pk=group)
    if skill is not None:
        members = members.filter(skills__pk=skill)
    if group is not None or skill is not None:
        members = members.distinct()
    if level:
        members = members.filter(level=level)
    if status:
        members = members.filter(status=status)
    return StaffSearch(
        members=members.order_by("full_name", "pk"),
        document_tail=document_tail,
        document_deferred=document_deferred,
    )


# --- Absences (PER-02) ----------------------------------------------------------------------


def bogota_date(on_date: dt.date | dt.datetime | None = None) -> dt.date:
    """The calendar day in Bogotá (spec 7.3 rule 6): today when ``None``; an aware datetime is
    converted first, so 22:00 in Bogotá is still that day although UTC is already the next."""
    if on_date is None:
        return timezone.localdate()
    if isinstance(on_date, dt.datetime):
        return timezone.localtime(on_date).date()
    return on_date


def _covering_absences(on_date: dt.date) -> QuerySet[Absence]:
    """Non-cancelled absences that include ``on_date`` (both ends inclusive)."""
    return Absence.objects.filter(
        is_cancelled=False, start_date__lte=on_date, end_date__gte=on_date
    )


def is_available(staff_member: StaffMember, on_date: dt.date | dt.datetime | None = None) -> bool:
    """PER-02: active and not absent on ``on_date`` (Bogotá day; today by default)."""
    if staff_member.status != StaffStatus.ACTIVE:
        return False
    day = bogota_date(on_date)
    return not _covering_absences(day).filter(staff_member=staff_member).exists()


def available_members(
    group: SupportGroup, on_date: dt.date | dt.datetime | None = None
) -> QuerySet[StaffMember]:
    """PER-02, for TKT-03: active members of ``group`` not absent on ``on_date`` (Bogotá)."""
    day = bogota_date(on_date)
    absent = _covering_absences(day).filter(staff_member=OuterRef("pk"))
    return (
        StaffMember.objects.filter(groups=group, status=StaffStatus.ACTIVE)
        .exclude(Exists(absent))
        .order_by("full_name", "pk")
    )


def with_absent_until(
    members: QuerySet[StaffMember], on_date: dt.date | dt.datetime | None = None
) -> QuerySet[StaffMember]:
    """Annotate ``absent_until``: last day of the absence covering ``on_date`` (Bogotá), or
    ``None``. A subquery, so the directory's query count does not grow (RNF-02)."""
    day = bogota_date(on_date)
    covering = _covering_absences(day).filter(staff_member=OuterRef("pk")).order_by("-end_date")
    return members.annotate(absent_until=Subquery(covering.values("end_date")[:1]))


def upcoming_absences(
    member: StaffMember, on_date: dt.date | dt.datetime | None = None
) -> QuerySet[Absence]:
    """PER-02: current and future non-cancelled absences of ``member``, by start date."""
    day = bogota_date(on_date)
    return Absence.objects.filter(
        staff_member=member, is_cancelled=False, end_date__gte=day
    ).order_by("start_date", "pk")


# --- Current load (PER-03) ------------------------------------------------------------------


def with_open_ticket_count(members: QuerySet[StaffMember]) -> QuerySet[StaffMember]:
    """Annotate ``open_tickets``: open tickets assigned to the member's user (0 without one).

    A correlated subquery, so the directory's query count does not grow (RNF-02). The
    ticket model and its open states are looked up by name: staff may not import tickets
    (spec 7.3 rule 4). Open tasks arrive with TAR.
    """
    ticket_model = django_apps.get_model("tickets", "Ticket")
    open_count = (
        ticket_model.objects.filter(
            assignee_id=OuterRef("user_id"), status__in=ticket_model.OPEN_STATUSES
        )
        .order_by()
        .values("assignee_id")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return members.annotate(
        open_tickets=Coalesce(Subquery(open_count, output_field=IntegerField()), 0)
    )


# --- Retirement (PER-04) --------------------------------------------------------------------


def pending_work_of(member: StaffMember) -> list[PendingWork]:
    """PER-04: open work of the member's linked user, per provider (tickets, later tasks).
    Work is assigned to users, so a record without a linked user has none."""
    if member.user_id is None:
        return []
    return collect_pending_work(member.user)
