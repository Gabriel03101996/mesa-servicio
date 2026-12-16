"""Staff read queries (PER-01, PER-03, PER-05)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.db.models import Prefetch, Q, QuerySet

from apps.accounts.models import User
from apps.catalog.models import Category, Service
from apps.core.fields import blind_index
from apps.core.permissions import UserLike, can
from apps.staff.models import (
    COORDINATOR_ROLES,
    LINKABLE_ROLES,
    CategoryRouting,
    StaffMember,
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
    members = staff_with_relations()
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
