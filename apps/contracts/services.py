"""Contracts write services (CON-01)."""

from __future__ import annotations

from django.db import transaction

from apps.contracts.models import Entity
from apps.core.services import BootstrapResult

PLACEHOLDER_ENTITY_NAME = "Por identificar"


@transaction.atomic
def ensure_placeholder_entity() -> BootstrapResult:
    """Create the "Por identificar" entity used by MAIL-04 if it does not exist.

    Conservative like the rest of the bootstrap (CFG-02): an existing placeholder is never
    renamed or reactivated.
    """
    _entity, created = Entity.objects.get_or_create(
        is_placeholder=True, defaults={"name": PLACEHOLDER_ENTITY_NAME}
    )
    return BootstrapResult(created=int(created), existing=int(not created))
