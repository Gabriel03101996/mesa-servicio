"""Read queries of the contracts app (spec 7.3: selectors read, services write)."""

from __future__ import annotations

from django.db.models import QuerySet
from django.utils.translation import gettext as _

from apps.contracts.models import Entity
from apps.contracts.validators import normalize_domain
from apps.core.exceptions import BusinessRuleViolation


def active_entities() -> QuerySet[Entity]:
    """Active entities by name, the placeholder "Por identificar" included (T42)."""
    return Entity.objects.filter(is_active=True).order_by("name", "pk")


def entity_for_email(address: str) -> Entity:
    """MAIL-04: the active entity that owns the domain of ``address`` (exact match in
    ``EntityDomain``), or else the placeholder "Por identificar"."""
    domain = normalize_domain(address.rpartition("@")[2])
    entity = active_entities().filter(domains__domain=domain).first()
    if entity is None:
        entity = active_entities().filter(is_placeholder=True).first()
    if entity is None:
        raise BusinessRuleViolation(
            _("Falta la entidad «Por identificar» o está inactiva; ejecute bootstrap o actívela."),
            code="placeholder_entity_missing",
        )
    return entity
