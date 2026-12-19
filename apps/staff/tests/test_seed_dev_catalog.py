"""TKT-06 / spec 2.2: seed_dev_catalog creates a routed service catalog, only with DEBUG."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from apps.catalog.models import Category, ItilClass, Service, TicketType
from apps.catalog.selectors import itil_configuration_warnings
from apps.catalog.services import ensure_ticket_types
from apps.staff.models import CategoryRouting, SupportLevel
from apps.staff.tests.factories import SupportGroupFactory

pytestmark = pytest.mark.django_db


def seed(*args: str) -> str:
    out = StringIO()
    call_command("seed_dev_catalog", *args, stdout=out)
    return out.getvalue()


def counts() -> tuple[int, int, int, int]:
    return (
        Service.objects.count(),
        Category.objects.filter(level=Category.LEVEL_CATEGORY).count(),
        Category.objects.filter(level=Category.LEVEL_SUBCATEGORY).count(),
        CategoryRouting.objects.count(),
    )


@pytest.fixture
def ready() -> None:
    ensure_ticket_types()
    SupportGroupFactory.create(name="Mesa N1 A", level=SupportLevel.N1)
    SupportGroupFactory.create(name="Mesa N1 B", level=SupportLevel.N1)
    SupportGroupFactory.create(name="Mesa N2", level=SupportLevel.N2)


@override_settings(DEBUG=False)
def test_tkt06_seed_catalog_refuses_without_debug(ready: None) -> None:
    with pytest.raises(CommandError, match="DEBUG=True"):
        seed()
    assert counts() == (0, 0, 0, 0)


@override_settings(DEBUG=True)
def test_tkt06_seed_catalog_requires_an_active_n1_group() -> None:
    ensure_ticket_types()
    SupportGroupFactory.create(level=SupportLevel.N2)
    SupportGroupFactory.create(level=SupportLevel.N1, is_active=False)
    with pytest.raises(CommandError, match="seed_dev_staff"):
        seed()
    assert counts() == (0, 0, 0, 0)


@override_settings(DEBUG=True)
def test_tkt06_seed_catalog_requires_ticket_types_of_both_classes() -> None:
    ensure_ticket_types()
    TicketType.objects.filter(itil_class=ItilClass.SERVICE_REQUEST).update(is_active=False)
    SupportGroupFactory.create(level=SupportLevel.N1)
    with pytest.raises(CommandError, match="bootstrap"):
        seed()
    assert counts() == (0, 0, 0, 0)


@override_settings(DEBUG=True)
def test_tkt06_seed_catalog_creates_services_categories_and_routing(ready: None) -> None:
    seed()
    services = Service.objects.prefetch_related("categories")
    assert services.count() == 4
    for service in services:
        top = [c for c in service.categories.all() if c.parent_id is None]
        assert 2 <= len(top) <= 3, service
    subcategories = Category.objects.filter(level=Category.LEVEL_SUBCATEGORY).select_related(
        "default_ticket_type"
    )
    assert subcategories.exists()
    for sub in subcategories:
        assert sub.default_ticket_type is not None
        is_request = sub.default_ticket_type.itil_class == ItilClass.SERVICE_REQUEST
        assert bool(sub.default_priority) == is_request, sub  # spec 2.1
    example = Category.objects.select_related("parent", "service").get(name="Error de cálculo")
    assert str(example) == "Sistema de Nómina y Talento Humano / Liquidación / Error de cálculo"

    top_level = Category.objects.filter(level=Category.LEVEL_CATEGORY)
    routings = CategoryRouting.objects.select_related("group")
    assert {r.category_id for r in routings} == set(top_level.values_list("pk", flat=True))
    assert {r.group.name for r in routings} == {"Mesa N1 A", "Mesa N1 B"}  # N1 only, shared
    assert itil_configuration_warnings() == []


@override_settings(DEBUG=True)
def test_tkt06_seed_catalog_is_idempotent_and_keeps_existing_rows(ready: None) -> None:
    first = seed()
    created = counts()
    assert "Servicios: 4 creados, 0 ya existían" in first
    Category.objects.filter(name="Reliquidación").update(is_active=False, default_priority="")

    second = seed()
    assert counts() == created
    assert "Servicios: 0 creados, 4 ya existían" in second
    assert f"Subcategorías: 0 creados, {created[2]} ya existían" in second
    assert f"Enrutamientos: 0 creados, {created[3]} ya existían" in second
    untouched = Category.objects.get(name="Reliquidación")
    assert (untouched.is_active, untouched.default_priority) == (False, "")


@override_settings(DEBUG=True)
def test_tkt06_seed_catalog_dry_run_saves_nothing_and_reports_exact_counts(ready: None) -> None:
    dry = seed("--dry-run")
    assert counts() == (0, 0, 0, 0)
    assert dry.startswith("Simulación (--dry-run): no se guardó nada.")
    real = seed()
    assert dry.splitlines()[1:] == [
        line.replace("creados", "se crearían") for line in real.splitlines()
    ]
