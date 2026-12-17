"""TKT-01: configurable ticket types and numbering policy per year (spec 2.1, 4.2, 8.2)."""

from __future__ import annotations

from collections.abc import Callable
from io import StringIO
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.mfa import login_verified
from apps.catalog import admin as catalog_admin
from apps.catalog import selectors, services
from apps.catalog.models import ItilClass, NumberingMode, NumberingPolicy, TicketType
from apps.catalog.selectors import (
    EffectiveNumberingPolicy,
    format_ticket_number,
    get_numbering_policy,
    policy_is_locked,
)
from apps.catalog.tests.factories import NumberingPolicyFactory, TicketTypeFactory

pytestmark = pytest.mark.django_db


def rejected_by_db(action: Callable[[], Any]) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        action()


# --- Ticket types --------------------------------------------------------------------------
@pytest.mark.parametrize("prefix", ["S", "SOLICI", "sd", "S1", "SÑ", ""])
def test_tkt01_invalid_prefix_is_rejected(prefix: str) -> None:
    ticket_type = TicketType(name="Otro", prefix=prefix, itil_class=ItilClass.INCIDENT)
    with pytest.raises(ValidationError) as error:
        ticket_type.full_clean()
    assert "prefix" in error.value.error_dict
    if len(prefix) <= 5:  # longer values are cut by the column length first
        rejected_by_db(
            lambda: TicketType.objects.create(
                name="Otro", prefix=prefix, itil_class=ItilClass.INCIDENT
            )
        )


@pytest.mark.parametrize("prefix", ["SD", "INC", "ABCDE"])
def test_tkt01_valid_prefix_is_accepted(prefix: str) -> None:
    TicketType(name="Otro", prefix=prefix, itil_class=ItilClass.INCIDENT).full_clean()


def test_tkt01_duplicate_prefix_is_rejected() -> None:
    TicketTypeFactory.create(prefix="SD")
    duplicate = TicketType(name="Otro", prefix="SD", itil_class=ItilClass.SERVICE_REQUEST)
    with pytest.raises(ValidationError) as error:
        duplicate.full_clean()
    assert "Ya existe" in str(error.value)
    rejected_by_db(
        lambda: TicketType.objects.create(
            name="Otro", prefix="SD", itil_class=ItilClass.SERVICE_REQUEST
        )
    )


def test_tkt01_duplicate_name_is_rejected() -> None:
    TicketTypeFactory.create(name="Solicitud de desarrollo")
    rejected_by_db(lambda: TicketTypeFactory.create(name="Solicitud de desarrollo"))


def test_tkt01_unknown_itil_class_is_rejected() -> None:
    rejected_by_db(lambda: TicketTypeFactory.create(itil_class="problem"))


def test_tkt01_ticket_type_keeps_history() -> None:
    ticket_type = TicketTypeFactory.create(name="Desarrollo")
    ticket_type.name = "Solicitud de desarrollo"
    ticket_type.save()
    assert [h.name for h in ticket_type.history.all()] == ["Solicitud de desarrollo", "Desarrollo"]
    assert str(ticket_type) == f"{ticket_type.prefix} · Solicitud de desarrollo"


# --- Numbering policy ----------------------------------------------------------------------
def test_tkt01_policy_defaults_by_type_with_6_digits() -> None:
    policy = NumberingPolicy.objects.create(year=2027)
    assert (policy.mode, policy.digits) == (NumberingMode.BY_TYPE, 6)
    assert str(policy) == "2027 · Por tipo · 6"


def test_tkt01_digits_below_three_rejected() -> None:
    with pytest.raises(ValidationError) as error:
        NumberingPolicy(year=2027, digits=2).full_clean()
    assert "digits" in error.value.error_dict
    rejected_by_db(lambda: NumberingPolicy.objects.create(year=2027, digits=2))
    NumberingPolicy(year=2027, digits=3).full_clean()


def test_tkt01_policy_year_is_unique_and_valid() -> None:
    NumberingPolicyFactory.create(year=2027)
    rejected_by_db(lambda: NumberingPolicy.objects.create(year=2027))
    rejected_by_db(lambda: NumberingPolicy.objects.create(year=1999))
    rejected_by_db(lambda: NumberingPolicy.objects.create(year=2028, mode="monthly"))


def test_tkt01_policy_of_the_year() -> None:
    NumberingPolicyFactory.create(year=2026, mode=NumberingMode.BY_TYPE, digits=6)
    NumberingPolicyFactory.create(year=2027, mode=NumberingMode.GENERAL, digits=4)
    assert get_numbering_policy(2027) == EffectiveNumberingPolicy(
        mode=NumberingMode.GENERAL, digits=4, source_year=2027
    )


def test_tkt01_policy_inherited_from_nearest_previous_year() -> None:
    NumberingPolicyFactory.create(year=2024, mode=NumberingMode.BY_TYPE, digits=5)
    NumberingPolicyFactory.create(year=2026, mode=NumberingMode.GENERAL, digits=4)
    assert get_numbering_policy(2028) == EffectiveNumberingPolicy(
        mode=NumberingMode.GENERAL, digits=4, source_year=2026
    )
    assert get_numbering_policy(2025).source_year == 2024


def test_tkt01_later_policies_are_not_inherited() -> None:
    NumberingPolicyFactory.create(year=2030, digits=4)
    assert get_numbering_policy(2027) == EffectiveNumberingPolicy(
        mode=NumberingMode.BY_TYPE, digits=6, source_year=None
    )


def test_tkt01_no_policy_defaults_to_by_type_6_digits() -> None:
    assert get_numbering_policy(2027) == EffectiveNumberingPolicy(
        mode=NumberingMode.BY_TYPE, digits=6, source_year=None
    )


def test_tkt01_inactive_policy_not_inherited() -> None:
    NumberingPolicyFactory.create(year=2024, digits=5)
    NumberingPolicyFactory.create(year=2026, digits=4, is_active=False)
    assert get_numbering_policy(2026).source_year == 2024
    assert get_numbering_policy(2027).digits == 5


def test_tkt01_numbering_policy_lookup_is_one_query(
    django_assert_num_queries: Any,
) -> None:
    NumberingPolicyFactory.create(year=2024)
    with django_assert_num_queries(1):
        get_numbering_policy(2028)


def test_tkt01_policy_without_tickets_is_not_locked() -> None:
    """The locked case, with real tickets, is in apps/tickets/tests/test_numbering.py."""
    NumberingPolicyFactory.create(year=2026)
    assert policy_is_locked(2026) is False


# --- Number format -------------------------------------------------------------------------
def test_tkt01_format_with_4_and_6_digits() -> None:
    assert format_ticket_number("SD", 2027, 45, 4) == "SD-2027-0045"
    assert format_ticket_number("SD", 2027, 45, 6) == "SD-2027-000045"


def test_tkt01_format_overflow_keeps_all_digits() -> None:
    assert format_ticket_number("SD", 2027, 10000, 4) == "SD-2027-10000"


@pytest.mark.parametrize(("n", "digits"), [(0, 6), (-1, 6), (1, 0)])
def test_tkt01_format_rejects_non_positive_values(n: int, digits: int) -> None:
    with pytest.raises(ValueError):
        format_ticket_number("SD", 2027, n, digits)


# --- check_itil and bootstrap --------------------------------------------------------------
def test_tkt01_check_itil_reports_missing_class() -> None:
    TicketTypeFactory.create(itil_class=ItilClass.INCIDENT)
    TicketTypeFactory.create(itil_class=ItilClass.SERVICE_REQUEST, is_active=False)
    problems = selectors.validate_itil_configuration()
    assert "No hay tipos de ticket activos de la clase «Solicitud de servicio»." in problems
    assert "No hay tipos de ticket activos de la clase «Incidente»." not in problems
    err = StringIO()
    with pytest.raises(SystemExit) as exit_info:
        call_command("check_itil", stdout=StringIO(), stderr=err)
    assert exit_info.value.code == 1
    assert "- No hay tipos de ticket activos de la clase «Solicitud de servicio»." in (
        err.getvalue()
    )


def test_tkt01_bootstrap_ticket_types_idempotent() -> None:
    first = services.ensure_ticket_types()
    assert (first.created, first.existing) == (3, 0)
    types = {t.prefix: (t.name, t.itil_class) for t in TicketType.objects.all()}
    assert types == {
        "INC": ("Incidente", ItilClass.INCIDENT),
        "SS": ("Solicitud de servicio", ItilClass.SERVICE_REQUEST),
        "SD": ("Solicitud de desarrollo", ItilClass.SERVICE_REQUEST),
    }
    # An administrator's changes survive a second run.
    TicketType.objects.filter(prefix="SD").update(name="Desarrollo a la medida", is_active=False)
    second = services.ensure_ticket_types()
    assert (second.created, second.existing) == (0, 3)
    sd = TicketType.objects.get(prefix="SD")
    assert (sd.name, sd.is_active) == ("Desarrollo a la medida", False)
    assert TicketType.objects.count() == 3


def test_tkt01_bootstrap_name_conflict_is_a_note() -> None:
    TicketTypeFactory.create(name="Incidente", prefix="INCI")
    result = services.ensure_ticket_types()
    assert (result.created, result.existing) == (2, 0)
    assert result.notes == ["Ya existe el tipo «Incidente» con la sigla INCI; no se creó INC."]
    assert not TicketType.objects.filter(prefix="INC").exists()


def test_tkt01_bootstrap_numbering_policy_keeps_existing() -> None:
    first = services.ensure_numbering_policy(2026)
    assert (first.created, first.existing) == (1, 0)
    NumberingPolicy.objects.filter(year=2026).update(mode=NumberingMode.GENERAL, digits=4)
    second = services.ensure_numbering_policy(2026)
    assert (second.created, second.existing) == (0, 1)
    policy = NumberingPolicy.objects.get(year=2026)
    assert (policy.mode, policy.digits) == (NumberingMode.GENERAL, 4)


# --- Admin ---------------------------------------------------------------------------------
@pytest.fixture
def admin_client() -> Client:
    user = get_user_model().objects.create_superuser(
        "root@example.co", "pass-12345-xyz", full_name="Root"
    )
    client = Client()
    login_verified(client, user)
    return client


@pytest.fixture
def locked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every year has tickets (what T41 will compute)."""
    monkeypatch.setattr(catalog_admin, "policy_is_locked", lambda year: True)


@pytest.mark.parametrize(
    ("model", "factory"),
    [("tickettype", TicketTypeFactory), ("numberingpolicy", NumberingPolicyFactory)],
)
def test_tkt01_admin_pages_and_history_render(
    admin_client: Client, model: str, factory: Any
) -> None:
    obj = factory()
    for view, args in (("changelist", []), ("change", [obj.pk]), ("history", [obj.pk])):
        response = admin_client.get(reverse(f"admin:catalog_{model}_{view}", args=args))
        assert response.status_code == 200, (view, response.status_code)
    delete = admin_client.get(reverse(f"admin:catalog_{model}_delete", args=[obj.pk]))
    assert delete.status_code == 403


def test_tkt01_admin_unlocked_policy_is_editable(admin_client: Client) -> None:
    policy = NumberingPolicyFactory.create(year=2027, digits=6)
    response = admin_client.post(
        reverse("admin:catalog_numberingpolicy_change", args=[policy.pk]),
        {"year": 2027, "mode": NumberingMode.GENERAL, "digits": 4, "is_active": "on"},
    )
    assert response.status_code == 302
    policy.refresh_from_db()
    assert (policy.mode, policy.digits) == (NumberingMode.GENERAL, 4)
    assert policy.updated_by is not None
    assert policy.history.count() == 2


@pytest.mark.usefixtures("locked")
def test_tkt01_admin_locked_policy_is_read_only(admin_client: Client) -> None:
    policy = NumberingPolicyFactory.create(year=2027, digits=6)
    url = reverse("admin:catalog_numberingpolicy_change", args=[policy.pk])
    page = admin_client.get(url).content.decode()
    assert 'name="digits"' not in page
    admin_client.post(url, {"year": 2027, "mode": NumberingMode.GENERAL, "digits": 4})
    policy.refresh_from_db()
    assert (policy.mode, policy.digits) == (NumberingMode.BY_TYPE, 6)


@pytest.mark.usefixtures("locked")
def test_tkt01_admin_rejects_policy_for_locked_year(admin_client: Client) -> None:
    response = admin_client.post(
        reverse("admin:catalog_numberingpolicy_add"),
        {"year": 2027, "mode": NumberingMode.BY_TYPE, "digits": 6, "is_active": "on"},
    )
    assert response.status_code == 200
    assert "La vigencia 2027 ya tiene tickets" in response.content.decode()
    assert not NumberingPolicy.objects.exists()


# --- Data migration 0007 -------------------------------------------------------------------
@pytest.mark.django_db(transaction=True)
def test_tkt01_migration_converts_category_ticket_type_both_ways() -> None:
    before = [("catalog", "0006_tickettype_numberingpolicy")]
    after = [("catalog", "0008_category_ticket_type_fk")]
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        service = old.get_model("catalog", "Service").objects.create(name="Nómina")
        category_model = old.get_model("catalog", "Category")
        incident = category_model.objects.create(
            service=service, name="Liquidación", default_ticket_type="incident"
        )
        request = category_model.objects.create(
            service=service, name="Reportes", default_ticket_type="service_request"
        )
        empty = category_model.objects.create(service=service, name="Otros")

        executor = MigrationExecutor(connection)
        executor.migrate(after)
        new = executor.loader.project_state(after).apps
        new_category = new.get_model("catalog", "Category")
        prefixes = dict(new_category.objects.values_list("pk", "default_ticket_type__prefix"))
        assert prefixes == {incident.pk: "INC", request.pk: "SS", empty.pk: None}
        assert new.get_model("catalog", "TicketType").objects.count() == 2

        executor = MigrationExecutor(connection)
        executor.migrate(before)
        classes = dict(category_model.objects.values_list("pk", "default_ticket_type"))
        assert classes == {
            incident.pk: "incident",
            request.pk: "service_request",
            empty.pk: "",
        }
    finally:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())
