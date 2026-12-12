"""Staff read queries (PER-01)."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.accounts.models import User
from apps.catalog.models import Category
from apps.staff.models import COORDINATOR_ROLES, CategoryRouting, SupportGroup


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
