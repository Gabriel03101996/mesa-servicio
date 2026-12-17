"""CFG-01: ITIL configuration models (spec 2.1-2.4, 8.1, 8.2).

Database constraints are exercised with plain ``save``/``create``/``update`` (no
``full_clean``), so the test proves the database rejects the row on its own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.mfa import login_verified
from apps.catalog.models import (
    Category,
    ClosureCode,
    ClosureScope,
    Impact,
    ItilClass,
    Priority,
    PriorityMatrix,
    Service,
    SLAPolicy,
    SLATarget,
    Urgency,
)
from apps.catalog.tests.factories import (
    BusinessCalendarFactory,
    CategoryFactory,
    ClosureCodeFactory,
    PriorityMatrixFactory,
    ServiceFactory,
    SLAPolicyFactory,
    SLATargetFactory,
    TicketTypeFactory,
)

pytestmark = pytest.mark.django_db


def rejected_by_db(action: Callable[[], Any]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        action()


# --- Choices -------------------------------------------------------------------------------
def test_cfg01_choices_have_spanish_labels() -> None:
    assert [str(label) for label in Impact.labels] == ["Alto", "Medio", "Bajo"]
    assert [str(label) for label in Urgency.labels] == ["Alta", "Media", "Baja"]
    assert [str(label) for label in Priority.labels] == [
        "P1 Crítica",
        "P2 Alta",
        "P3 Media",
        "P4 Baja",
    ]
    assert [str(label) for label in ItilClass.labels] == ["Incidente", "Solicitud de servicio"]
    assert ClosureScope.BOTH.label == "Ambos"


# --- Unique names --------------------------------------------------------------------------
def test_cfg01_service_name_is_unique() -> None:
    ServiceFactory.create(name="Nómina")
    rejected_by_db(lambda: Service.objects.create(name="Nómina"))


def test_cfg01_sla_policy_name_is_unique() -> None:
    SLAPolicyFactory.create(name="Estándar")
    rejected_by_db(lambda: SLAPolicy.objects.create(name="Estándar"))


def test_cfg01_closure_code_is_unique() -> None:
    ClosureCodeFactory.create(code="SOL-01")
    rejected_by_db(lambda: ClosureCode.objects.create(code="SOL-01", name="Otro"))


def test_cfg01_closure_code_applies_to_both_by_default_and_rejects_unknown() -> None:
    assert ClosureCodeFactory.create().applies_to == ClosureScope.BOTH
    rejected_by_db(lambda: ClosureCode.objects.create(code="X", name="X", applies_to="other"))


def test_cfg01_new_records_are_active_by_default() -> None:
    assert ServiceFactory.create().is_active
    assert CategoryFactory.create().is_active
    assert SLATargetFactory.create().is_active


# --- Category ------------------------------------------------------------------------------
def test_cfg01_category_level_is_computed_from_parent() -> None:
    parent = CategoryFactory.create()
    child = CategoryFactory.create(service=parent.service, parent=parent)
    assert (parent.level, child.level) == (1, 2)


def test_cfg01_category_level_is_recomputed_with_update_fields() -> None:
    first = CategoryFactory.create()
    second = CategoryFactory.create(service=first.service)
    second.parent = first
    second.save(update_fields=["parent"])
    second.refresh_from_db()
    assert second.level == 2


def test_cfg01_duplicate_subcategory_in_same_parent_is_rejected() -> None:
    parent = CategoryFactory.create()
    CategoryFactory.create(service=parent.service, parent=parent, name="Error de cálculo")
    rejected_by_db(
        lambda: Category.objects.create(
            service=parent.service, parent=parent, name="Error de cálculo"
        )
    )


def test_cfg01_duplicate_level1_category_in_same_service_is_rejected() -> None:
    """NULLS NOT DISTINCT: parent IS NULL must not let duplicates through."""
    service = ServiceFactory.create()
    CategoryFactory.create(service=service, name="Liquidación")
    rejected_by_db(lambda: Category.objects.create(service=service, name="Liquidación"))


def test_cfg01_same_name_is_allowed_in_another_parent_or_service() -> None:
    a = CategoryFactory.create()
    b = CategoryFactory.create(service=a.service)
    CategoryFactory.create(service=a.service, parent=a, name="Otro")
    CategoryFactory.create(service=a.service, parent=b, name="Otro")
    CategoryFactory.create(name=a.name)  # another service


def test_cfg01_level_must_match_parent_in_db() -> None:
    category = CategoryFactory.create()
    rejected_by_db(lambda: Category.objects.filter(pk=category.pk).update(level=2))
    child = CategoryFactory.create(service=category.service, parent=category)
    rejected_by_db(lambda: Category.objects.filter(pk=child.pk).update(level=1))


def test_cfg01_category_cannot_be_its_own_parent_in_db() -> None:
    category = CategoryFactory.create()
    rejected_by_db(lambda: Category.objects.filter(pk=category.pk).update(parent=category, level=2))


def test_cfg01_subcategory_cannot_have_children_in_db() -> None:
    parent = CategoryFactory.create()
    child = CategoryFactory.create(service=parent.service, parent=parent)
    rejected_by_db(lambda: Category.objects.create(service=parent.service, parent=child, name="X"))


def test_cfg01_parent_from_another_service_is_rejected_in_db() -> None:
    parent = CategoryFactory.create()
    rejected_by_db(
        lambda: Category.objects.create(service=ServiceFactory.create(), parent=parent, name="X")
    )


def test_cfg01_category_with_children_cannot_get_a_parent_in_db() -> None:
    parent = CategoryFactory.create()
    CategoryFactory.create(service=parent.service, parent=parent)
    other = CategoryFactory.create(service=parent.service)
    parent.parent = other
    rejected_by_db(parent.save)


def test_cfg01_category_with_children_cannot_change_service_in_db() -> None:
    parent = CategoryFactory.create()
    CategoryFactory.create(service=parent.service, parent=parent)
    parent.service = ServiceFactory.create()
    rejected_by_db(parent.save)


def test_cfg01_category_clean_explains_hierarchy_errors() -> None:
    parent = CategoryFactory.create()
    child = CategoryFactory.create(service=parent.service, parent=parent)

    with pytest.raises(ValidationError) as grandchild:
        Category(service=parent.service, parent=child, name="X").full_clean()
    assert grandchild.value.error_dict["parent"][0].code == "subcategory_with_children"

    with pytest.raises(ValidationError) as other_service:
        Category(service=ServiceFactory.create(), parent=parent, name="X").full_clean()
    assert other_service.value.error_dict["parent"][0].code == "parent_other_service"

    parent.parent = CategoryFactory.create(service=parent.service)
    with pytest.raises(ValidationError) as with_children:
        parent.full_clean()
    assert with_children.value.error_dict["parent"][0].code == "category_with_children"

    parent.refresh_from_db()
    parent.service = ServiceFactory.create()
    with pytest.raises(ValidationError) as moved:
        parent.full_clean()
    assert moved.value.error_dict["service"][0].code == "category_with_children_service"


def test_cfg01_category_defaults_are_optional_and_validated() -> None:
    ticket_type = TicketTypeFactory.create(itil_class=ItilClass.SERVICE_REQUEST)
    category = CategoryFactory.create(default_ticket_type=ticket_type, default_priority=Priority.P3)
    assert category.get_default_priority_display() == "P3 Media"
    assert category.default_ticket_type == ticket_type
    blank = CategoryFactory.create()
    assert (blank.default_priority, blank.default_ticket_type) == ("", None)
    rejected_by_db(
        lambda: Category.objects.create(
            service=ServiceFactory.create(), name="X", default_priority="P9"
        )
    )


# --- Priority matrix -----------------------------------------------------------------------
def test_cfg01_priority_matrix_impact_urgency_is_unique() -> None:
    PriorityMatrixFactory.create(impact=Impact.HIGH, urgency=Urgency.HIGH, priority=Priority.P1)
    rejected_by_db(
        lambda: PriorityMatrix.objects.create(
            impact=Impact.HIGH, urgency=Urgency.HIGH, priority=Priority.P2
        )
    )


@pytest.mark.parametrize(
    "values",
    [
        {"impact": "huge", "urgency": "high", "priority": "P1"},
        {"impact": "high", "urgency": "now", "priority": "P1"},
        {"impact": "high", "urgency": "high", "priority": "P0"},
    ],
)
def test_cfg01_priority_matrix_rejects_values_outside_choices(values: dict[str, str]) -> None:
    rejected_by_db(lambda: PriorityMatrix.objects.create(**values))


# --- SLA policy and targets ----------------------------------------------------------------
def test_cfg01_only_one_default_sla_policy() -> None:
    SLAPolicyFactory.create(is_default=True)
    SLAPolicyFactory.create()
    SLAPolicyFactory.create()  # several non-default policies are fine
    rejected_by_db(lambda: SLAPolicyFactory.create(is_default=True))


def test_cfg01_sla_target_policy_priority_is_unique() -> None:
    target = SLATargetFactory.create(
        priority=Priority.P1, response_minutes=30, resolution_minutes=240
    )
    rejected_by_db(
        lambda: SLATarget.objects.create(
            policy=target.policy,
            priority=Priority.P1,
            response_minutes=60,
            resolution_minutes=480,
            calendar=target.calendar,
        )
    )


@pytest.mark.parametrize(
    ("response", "resolution"),
    [(0, 60), (60, 0), (0, 0), (120, 60)],
    ids=["response-zero", "resolution-zero", "both-zero", "resolution-below-response"],
)
def test_cfg01_sla_target_minutes_are_rejected_in_db(response: int, resolution: int) -> None:
    rejected_by_db(
        lambda: SLATargetFactory.create(response_minutes=response, resolution_minutes=resolution)
    )


def test_cfg01_sla_target_resolution_equal_to_response_is_allowed() -> None:
    assert SLATargetFactory.create(response_minutes=60, resolution_minutes=60).pk


def test_cfg01_sla_target_clean_reports_resolution_below_response() -> None:
    target = SLATargetFactory.build(
        policy=SLAPolicyFactory.create(),
        calendar=BusinessCalendarFactory.create(),
        response_minutes=120,
        resolution_minutes=60,
    )
    with pytest.raises(ValidationError, match="no puede ser menor"):
        target.full_clean()


def test_cfg01_sla_target_priority_must_be_valid() -> None:
    rejected_by_db(lambda: SLATargetFactory.create(priority="P7"))


# --- History -------------------------------------------------------------------------------
def test_cfg01_changes_are_recorded_in_history() -> None:
    service = ServiceFactory.create(name="Nómina")
    service.name = "Nómina electrónica"
    service.save()
    assert [h.name for h in service.history.all()] == ["Nómina electrónica", "Nómina"]
    calendar = BusinessCalendarFactory.create()
    assert calendar.history.count() == 1


# --- Admin ---------------------------------------------------------------------------------
@pytest.fixture
def admin_client() -> tuple[Client, Any]:
    user = get_user_model().objects.create_superuser(
        "root@example.co", "pass-12345-xyz", full_name="Root"
    )
    client = Client()
    login_verified(client, user)
    return client, user


@pytest.mark.parametrize(
    ("model", "factory"),
    [
        ("service", ServiceFactory),
        ("category", CategoryFactory),
        ("prioritymatrix", PriorityMatrixFactory),
        ("slapolicy", SLAPolicyFactory),
        ("slatarget", SLATargetFactory),
        ("closurecode", ClosureCodeFactory),
        ("businesscalendar", BusinessCalendarFactory),
    ],
)
def test_cfg01_admin_pages_and_history_render(
    admin_client: tuple[Client, Any], model: str, factory: Any
) -> None:
    client, _user = admin_client
    obj = factory()
    for view, args in (("changelist", []), ("change", [obj.pk]), ("history", [obj.pk])):
        response = client.get(reverse(f"admin:catalog_{model}_{view}", args=args))
        assert response.status_code == 200, (view, response.status_code)


def test_cfg01_admin_does_not_allow_deleting(admin_client: tuple[Client, Any]) -> None:
    client, _user = admin_client
    service = ServiceFactory.create()
    response = client.get(reverse("admin:catalog_service_delete", args=[service.pk]))
    assert response.status_code == 403


def test_cfg01_admin_policy_with_inline_targets_records_author_and_history(
    admin_client: tuple[Client, Any],
) -> None:
    client, user = admin_client
    calendar = BusinessCalendarFactory.create()
    response = client.post(
        reverse("admin:catalog_slapolicy_add"),
        {
            "name": "Contrato 123",
            "is_active": "on",
            "targets-TOTAL_FORMS": "1",
            "targets-INITIAL_FORMS": "0",
            "targets-MIN_NUM_FORMS": "0",
            "targets-MAX_NUM_FORMS": "1000",
            "targets-0-priority": Priority.P1,
            "targets-0-response_minutes": "30",
            "targets-0-resolution_minutes": "240",
            "targets-0-calendar": str(calendar.pk),
            "targets-0-is_active": "on",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    policy = SLAPolicy.objects.get(name="Contrato 123")
    target = policy.targets.get()
    assert (policy.created_by, target.created_by, target.updated_by) == (user, user, user)
    assert policy.history.get().history_user == user
    assert target.history.get().history_user == user
    change = client.get(reverse("admin:catalog_slapolicy_change", args=[policy.pk]))
    assert "targets-TOTAL_FORMS" in change.content.decode()


def test_cfg01_admin_parent_choices_are_level1_categories(
    admin_client: tuple[Client, Any],
) -> None:
    client, _user = admin_client
    parent = CategoryFactory.create(name="Nivel uno")
    CategoryFactory.create(service=parent.service, parent=parent, name="Nivel dos")
    response = client.get(reverse("admin:catalog_category_add"))
    field = response.context["adminform"].form.fields["parent"]
    assert list(field.queryset) == [parent]
