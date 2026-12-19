"""CFG-01: priority and SLA selectors, configuration check (spec 2.3, 2.4, 10.3, 12.1).

Every test builds its own data; nothing depends on the bootstrap (T26).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from io import StringIO
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command

from apps.catalog import selectors, services
from apps.catalog.models import (
    BusinessCalendar,
    Impact,
    Priority,
    PriorityMatrix,
    SLAPolicy,
    SLATarget,
    Urgency,
)
from apps.catalog.tests.factories import (
    CategoryFactory,
    ServiceFactory,
    SLAPolicyFactory,
    SLATargetFactory,
)
from apps.core.exceptions import BusinessRuleViolation

pytestmark = pytest.mark.django_db

BOGOTA = ZoneInfo("America/Bogota")

# Spec 2.3, row by row.
MATRIX_2_3 = [
    (Impact.HIGH, Urgency.HIGH, Priority.P1),
    (Impact.HIGH, Urgency.MEDIUM, Priority.P2),
    (Impact.HIGH, Urgency.LOW, Priority.P3),
    (Impact.MEDIUM, Urgency.HIGH, Priority.P2),
    (Impact.MEDIUM, Urgency.MEDIUM, Priority.P3),
    (Impact.MEDIUM, Urgency.LOW, Priority.P4),
    (Impact.LOW, Urgency.HIGH, Priority.P3),
    (Impact.LOW, Urgency.MEDIUM, Priority.P4),
    (Impact.LOW, Urgency.LOW, Priority.P4),
]


@dataclass
class Itil:
    business: BusinessCalendar
    always: BusinessCalendar
    policy: SLAPolicy


@pytest.fixture
def itil() -> Itil:
    """Complete configuration: ticket types of 2.1, matrix of 2.3 and a default policy with
    the targets of 2.4."""
    services.ensure_ticket_types()
    business, always = services.ensure_default_calendars()
    services.load_colombian_holidays(business, 2026)
    for impact, urgency, priority in MATRIX_2_3:
        PriorityMatrix.objects.create(impact=impact, urgency=urgency, priority=priority)
    policy = SLAPolicyFactory.create(name="Por defecto", is_default=True)
    for priority, response, resolution, calendar in [
        (Priority.P1, 30, 240, always),
        (Priority.P2, 60, 480, business),
        (Priority.P3, 240, 1440, business),
        (Priority.P4, 480, 2400, business),
    ]:
        SLATargetFactory.create(
            policy=policy,
            priority=priority,
            response_minutes=response,
            resolution_minutes=resolution,
            calendar=calendar,
        )
    return Itil(business=business, always=always, policy=policy)


@contextmanager
def raises_rule(code: str, *fragments: str) -> Iterator[None]:
    """Expect a BusinessRuleViolation with ``code`` whose message contains ``fragments``."""
    with pytest.raises(BusinessRuleViolation) as info:
        yield
    assert info.value.code == code
    for fragment in fragments:
        assert fragment in info.value.user_message


# --- calculate_priority --------------------------------------------------------------------
@pytest.mark.parametrize(("impact", "urgency", "expected"), MATRIX_2_3)
def test_cfg01_priority_matrix_of_spec_2_3(
    itil: Itil,
    impact: Impact,
    urgency: Urgency,
    expected: Priority,
    django_assert_num_queries: Any,
) -> None:
    with django_assert_num_queries(1):
        assert selectors.calculate_priority(impact, urgency) == expected


def test_cfg01_missing_matrix_combination_is_a_business_error() -> None:
    with raises_rule("priority_matrix_missing", "«Alto»", "«Media»"):
        selectors.calculate_priority(Impact.HIGH, Urgency.MEDIUM)


def test_cfg01_inactive_matrix_cell_counts_as_missing(itil: Itil) -> None:
    PriorityMatrix.objects.filter(impact=Impact.LOW, urgency=Urgency.LOW).update(is_active=False)
    with raises_rule("priority_matrix_missing", "«Bajo»", "«Baja»"):
        selectors.calculate_priority(Impact.LOW, Urgency.LOW)


# --- get_sla_target ------------------------------------------------------------------------
def test_cfg01_sla_target_of_default_policy_in_one_query(
    itil: Itil, django_assert_num_queries: Any
) -> None:
    with django_assert_num_queries(1):
        target = selectors.get_sla_target(Priority.P3)
        assert (target.policy.name, target.calendar.name) == ("Por defecto", "Horario hábil")
    assert (target.response_minutes, target.resolution_minutes) == (240, 1440)


def test_cfg01_sla_target_of_explicit_policy(itil: Itil) -> None:
    contract_policy = SLAPolicyFactory.create(name="Contrato 45")
    SLATargetFactory.create(
        policy=contract_policy,
        priority=Priority.P3,
        response_minutes=120,
        resolution_minutes=600,
        calendar=itil.business,
    )
    target = selectors.get_sla_target(Priority.P3, contract_policy)
    assert (target.policy, target.response_minutes) == (contract_policy, 120)


def test_cfg01_sla_without_default_policy() -> None:
    SLAPolicyFactory.create(name="No por defecto")
    with raises_rule("no_default_sla_policy", "por defecto"):
        selectors.get_sla_target(Priority.P1)


def test_cfg01_sla_with_inactive_default_policy(itil: Itil) -> None:
    SLAPolicy.objects.filter(pk=itil.policy.pk).update(is_active=False)
    with raises_rule("no_default_sla_policy", "por defecto"):
        selectors.get_sla_target(Priority.P1)


def test_cfg01_sla_with_inactive_explicit_policy(itil: Itil) -> None:
    policy = SLAPolicyFactory.create(name="Contrato viejo", is_active=False)
    with raises_rule("sla_policy_inactive", "«Contrato viejo»", "inactiva"):
        selectors.get_sla_target(Priority.P1, policy)


def test_cfg01_sla_target_missing_for_priority(itil: Itil) -> None:
    policy = SLAPolicyFactory.create(name="Contrato 7")
    with raises_rule("sla_target_missing", "«Contrato 7»", "P2 Alta"):
        selectors.get_sla_target(Priority.P2, policy)


def test_cfg01_inactive_sla_target_counts_as_missing(itil: Itil) -> None:
    SLATarget.objects.filter(policy=itil.policy, priority=Priority.P4).update(is_active=False)
    with raises_rule("sla_target_missing", "«Por defecto»", "P4 Baja"):
        selectors.get_sla_target(Priority.P4)


def test_cfg01_sla_target_with_inactive_calendar(itil: Itil) -> None:
    BusinessCalendar.objects.filter(pk=itil.always.pk).update(is_active=False)
    with raises_rule("sla_calendar_inactive", "P1 Crítica", "«24x7»"):
        selectors.get_sla_target(Priority.P1)


def test_cfg01_sla_target_with_calendar_without_hours(itil: Itil) -> None:
    BusinessCalendar.objects.filter(pk=itil.business.pk).update(work_hours={})
    with raises_rule("sla_calendar_without_hours", "P3 Media", "«Horario hábil»"):
        selectors.get_sla_target(Priority.P3)


# --- compute_sla_deadlines (oracle: do not adapt to the code) ------------------------------
FRIDAY_1630 = dt.datetime(2026, 11, 20, 16, 30, tzinfo=BOGOTA)


def test_cfg01_p3_deadlines_friday_1630(itil: Itil, django_assert_num_queries: Any) -> None:
    with django_assert_num_queries(2):
        response_due, resolution_due = selectors.compute_sla_deadlines(FRIDAY_1630, Priority.P3)
    assert response_due == dt.datetime(2026, 11, 23, 10, 30, tzinfo=BOGOTA)
    assert resolution_due == dt.datetime(2026, 11, 25, 10, 30, tzinfo=BOGOTA)


def test_cfg01_p1_deadlines_friday_1630_24x7(itil: Itil) -> None:
    response_due, resolution_due = selectors.compute_sla_deadlines(FRIDAY_1630, Priority.P1)
    assert response_due == dt.datetime(2026, 11, 20, 17, 0, tzinfo=BOGOTA)
    assert resolution_due == dt.datetime(2026, 11, 20, 20, 30, tzinfo=BOGOTA)


def test_cfg01_deadlines_use_the_given_policy(itil: Itil) -> None:
    contract_policy = SLAPolicyFactory.create(name="Contrato 24x7")
    SLATargetFactory.create(
        policy=contract_policy,
        priority=Priority.P3,
        response_minutes=60,
        resolution_minutes=120,
        calendar=itil.always,
    )
    assert selectors.compute_sla_deadlines(FRIDAY_1630, Priority.P3, contract_policy) == (
        dt.datetime(2026, 11, 20, 17, 30, tzinfo=BOGOTA),
        dt.datetime(2026, 11, 20, 18, 30, tzinfo=BOGOTA),
    )


def test_cfg01_deadlines_propagate_configuration_errors() -> None:
    with raises_rule("no_default_sla_policy"):
        selectors.compute_sla_deadlines(FRIDAY_1630, Priority.P3)


# --- validate_itil_configuration -----------------------------------------------------------
def test_cfg01_complete_configuration_has_no_problems(itil: Itil) -> None:
    assert selectors.validate_itil_configuration() == []


def test_cfg01_empty_configuration_lists_matrix_and_policy() -> None:
    problems = selectors.validate_itil_configuration()
    assert len(problems) == 12
    assert problems[0] == "Falta en la matriz de prioridad: impacto Alto y urgencia Alta."
    assert problems[9] == "No hay una política de SLA por defecto activa."
    assert problems[10:] == [  # TKT-01
        "No hay tipos de ticket activos de la clase «Incidente».",
        "No hay tipos de ticket activos de la clase «Solicitud de servicio».",
    ]


def test_cfg01_incomplete_matrix_is_reported(itil: Itil) -> None:
    PriorityMatrix.objects.filter(impact=Impact.MEDIUM, urgency=Urgency.LOW).update(is_active=False)
    assert selectors.validate_itil_configuration() == [
        "Falta en la matriz de prioridad: impacto Medio y urgencia Baja."
    ]


def test_cfg01_missing_targets_of_default_policy_are_reported(itil: Itil) -> None:
    SLATarget.objects.filter(policy=itil.policy, priority__in=[Priority.P2, Priority.P4]).update(
        is_active=False
    )
    assert selectors.validate_itil_configuration() == [
        "La política por defecto «Por defecto» no tiene meta activa para P2 Alta.",
        "La política por defecto «Por defecto» no tiene meta activa para P4 Baja.",
    ]


def test_cfg01_inactive_default_policy_is_reported(itil: Itil) -> None:
    SLAPolicy.objects.filter(pk=itil.policy.pk).update(is_active=False)
    assert selectors.validate_itil_configuration() == [
        "No hay una política de SLA por defecto activa."
    ]


def test_cfg01_targets_with_inactive_calendar_are_reported(itil: Itil) -> None:
    BusinessCalendar.objects.filter(pk=itil.always.pk).update(is_active=False)
    assert selectors.validate_itil_configuration() == [
        "La meta P1 Crítica de «Por defecto» usa el calendario inactivo «24x7»."
    ]


def test_cfg01_targets_with_calendar_without_hours_are_reported(itil: Itil) -> None:
    BusinessCalendar.objects.filter(pk=itil.business.pk).update(work_hours={})
    problems = selectors.validate_itil_configuration()
    assert problems == [
        f"La meta {label} de «Por defecto» usa el calendario «Horario hábil», "
        "que no tiene horario hábil."
        for label in ("P2 Alta", "P3 Media", "P4 Baja")
    ]


# --- Catalog warnings (spec 2.2) -----------------------------------------------------------
NO_CATEGORIES = "No hay categorías activas en el catálogo de servicios."


def test_cfg01_warning_without_active_categories() -> None:
    assert selectors.itil_configuration_warnings() == [NO_CATEGORIES]
    CategoryFactory.create(is_active=False)
    CategoryFactory.create(service=ServiceFactory.create(is_active=False))
    assert selectors.itil_configuration_warnings() == [NO_CATEGORIES]


def test_cfg01_warning_for_each_active_category_without_routing() -> None:
    service = ServiceFactory.create(name="Nómina")
    parent = CategoryFactory.create(service=service, name="Liquidación")
    CategoryFactory.create(service=service, parent=parent, name="Error de cálculo")
    CategoryFactory.create(service=service, name="Inactiva", is_active=False)
    assert selectors.itil_configuration_warnings() == [
        "La categoría «Nómina / Liquidación» no tiene grupo de soporte por defecto.",
        "La categoría «Nómina / Liquidación / Error de cálculo» no tiene grupo de soporte "
        "por defecto.",
    ]


# --- check_itil ----------------------------------------------------------------------------
def test_cfg01_check_itil_complete(itil: Itil) -> None:
    out, err = StringIO(), StringIO()
    call_command("check_itil", stdout=out, stderr=err)
    assert out.getvalue().strip() == "Configuración ITIL completa"
    assert err.getvalue().splitlines() == [f"Advertencia: {NO_CATEGORIES}"]


def test_cfg01_check_itil_warnings_do_not_change_the_exit_code(itil: Itil) -> None:
    CategoryFactory.create(service=ServiceFactory.create(name="Portal"), name="Contenidos")
    out, err = StringIO(), StringIO()
    call_command("check_itil", stdout=out, stderr=err)  # no SystemExit: exit code 0
    assert out.getvalue().strip() == "Configuración ITIL completa"
    assert err.getvalue().splitlines() == [
        "Advertencia: La categoría «Portal / Contenidos» no tiene grupo de soporte por defecto."
    ]


def test_cfg01_check_itil_with_problems_exits_with_1(itil: Itil) -> None:
    SLAPolicy.objects.filter(pk=itil.policy.pk).update(is_active=False)
    out, err = StringIO(), StringIO()
    with pytest.raises(SystemExit) as exit_info:
        call_command("check_itil", stdout=out, stderr=err)
    assert exit_info.value.code == 1
    assert err.getvalue().splitlines() == [
        "Configuración ITIL incompleta:",
        "- No hay una política de SLA por defecto activa.",
        f"Advertencia: {NO_CATEGORIES}",
    ]
    assert "completa" not in out.getvalue()
