"""Read queries of the contracts app (spec 7.3: selectors read, services write)."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.contracts.models import Entity


def active_entities() -> QuerySet[Entity]:
    """Active entities by name, the placeholder "Por identificar" included (T42)."""
    return Entity.objects.filter(is_active=True).order_by("name", "pk")
