"""Staff read queries (PER-01, PER-05)."""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.accounts.models import User
from apps.catalog.models import Category
from apps.staff.models import (
    COORDINATOR_ROLES,
    LINKABLE_ROLES,
    CategoryRouting,
    StaffMember,
    SupportGroup,
)

MASK_CHAR = "•"
MASK_PREFIX_LEN = 6
VISIBLE_TAIL = 4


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
