"""PER-01 / spec 2.2: default support group of a category (staff.CategoryRouting)."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction
from pytest_django import DjangoAssertNumQueries

from apps.catalog.selectors import itil_configuration_warnings
from apps.catalog.tests.factories import CategoryFactory
from apps.staff.selectors import get_default_group
from apps.staff.tests.factories import CategoryRoutingFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db


def test_per01_routing_of_the_category_itself() -> None:
    routing = CategoryRoutingFactory.create()
    assert get_default_group(routing.category) == routing.group


def test_per01_subcategory_inherits_parent_routing() -> None:
    parent_routing = CategoryRoutingFactory.create()
    parent = parent_routing.category
    child = CategoryFactory.create(service=parent.service, parent=parent)
    assert get_default_group(child) == parent_routing.group


def test_per01_subcategory_routing_wins_over_parent() -> None:
    parent_routing = CategoryRoutingFactory.create()
    parent = parent_routing.category
    child = CategoryFactory.create(service=parent.service, parent=parent)
    own = CategoryRoutingFactory.create(category=child)
    assert get_default_group(child) == own.group != parent_routing.group


def test_per01_no_routing_gives_none() -> None:
    parent = CategoryFactory.create()
    child = CategoryFactory.create(service=parent.service, parent=parent)
    assert get_default_group(parent) is None
    assert get_default_group(child) is None


def test_per01_lookup_is_one_query(django_assert_num_queries: DjangoAssertNumQueries) -> None:
    parent_routing = CategoryRoutingFactory.create()
    child = CategoryFactory.create(
        service=parent_routing.category.service, parent=parent_routing.category
    )
    with django_assert_num_queries(1):
        group = get_default_group(child)
        assert group is not None
        assert group.name


def test_per01_single_routing_per_category() -> None:
    routing = CategoryRoutingFactory.create()
    with pytest.raises(IntegrityError), transaction.atomic():
        CategoryRoutingFactory.create(category=routing.category, group=SupportGroupFactory.create())


def test_per01_routing_keeps_history() -> None:
    routing = CategoryRoutingFactory.create()
    assert routing.history.count() == 1
    assert str(routing.group) in str(routing)


# --- check_itil warnings that depend on routing (CFG-01; spec 2.2) -------------------------
def test_cfg01_routed_category_and_inheriting_subcategory_give_no_warning() -> None:
    routing = CategoryRoutingFactory.create()
    CategoryFactory.create(service=routing.category.service, parent=routing.category)
    assert itil_configuration_warnings() == []


def test_cfg01_warning_only_for_the_unrouted_active_category() -> None:
    routing = CategoryRoutingFactory.create()
    service = routing.category.service
    unrouted = CategoryFactory.create(service=service, name="Sin grupo")
    CategoryFactory.create(service=service, name="Inactiva", is_active=False)
    routed_child = CategoryFactory.create(service=service, parent=unrouted, name="Con grupo")
    CategoryRoutingFactory.create(category=routed_child)
    assert itil_configuration_warnings() == [
        f"La categoría «{service.name} / Sin grupo» no tiene grupo de soporte por defecto."
    ]
