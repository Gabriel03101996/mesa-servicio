"""Read queries of the accounts app (spec 7.3: selectors read, services write)."""

from __future__ import annotations

from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet

from apps.contracts.models import Entity

from .models import User


def list_users(
    *,
    search: str = "",
    role: str = "",
    is_active: bool | None = None,
    entity_id: int | None = None,
) -> QuerySet[User]:
    """USR-06: users filtered by role, status and entity, searched by name or email.

    The search ignores case and accents (PostgreSQL unaccent) and treats ``%`` and ``_``
    literally. The entity filter matches the Solicitante's entity and the Consulta user's
    consult entities, each user once. The query count does not grow with the rows (RNF-02).
    """
    users = User.objects.select_related("entity").prefetch_related(
        Prefetch("consult_entities", queryset=Entity.objects.order_by("name", "pk"))
    )
    search = search.strip()
    if search:
        users = users.filter(
            Q(full_name__unaccent__icontains=search) | Q(email__unaccent__icontains=search)
        )
    if role:
        users = users.filter(role=role)
    if is_active is not None:
        users = users.filter(is_active=is_active)
    if entity_id is not None:
        consults = User.consult_entities.through.objects.filter(
            user_id=OuterRef("pk"), entity_id=entity_id
        )
        users = users.filter(Q(entity_id=entity_id) | Q(Exists(consults)))
    return users.order_by("full_name", "pk")
