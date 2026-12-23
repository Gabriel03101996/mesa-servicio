"""CFG-02: bootstrap command (spec 3, 2.3, 2.4, 10.2, 14.3)."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterator
from io import StringIO
from zoneinfo import ZoneInfo

import holidays
import pytest
import time_machine
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django_celery_beat.models import CrontabSchedule, PeriodicTask

from apps.catalog.models import (
    BusinessCalendar,
    ClosureCode,
    ClosureUsage,
    Holiday,
    Impact,
    ItilClass,
    NumberingMode,
    NumberingPolicy,
    Priority,
    PriorityMatrix,
    SLAPolicy,
    SLATarget,
    TicketType,
    Urgency,
)
from apps.core.models import EmailTemplate
from apps.core.permissions import ROLE_MODEL_PERMISSIONS, Role
from apps.core.services import ensure_role_groups

pytestmark = pytest.mark.django_db

BOGOTA = ZoneInfo("America/Bogota")
ITIL = [
    "service",
    "category",
    "prioritymatrix",
    "slapolicy",
    "slatarget",
    "closurecode",
    "businesscalendar",
    "holiday",
    "tickettype",
    "numberingpolicy",
]
COUNTED = (
    Group,
    BusinessCalendar,
    Holiday,
    PriorityMatrix,
    SLAPolicy,
    SLATarget,
    ClosureCode,
    TicketType,
    NumberingPolicy,
    PeriodicTask,
    CrontabSchedule,
    EmailTemplate,
)
# Report sections of a run on 2026-06-15 (see the june_2026 fixture).
SECTIONS = {
    "Roles",
    "Calendarios",
    "Festivos 2026-2027",
    "Matriz de prioridad",
    "Políticas de SLA",
    "Metas de SLA",
    "Códigos de cierre",
    "Tipos de ticket",  # TKT-01
    "Política de numeración 2026",  # TKT-01
    "Tareas periódicas",
    "Entidad por identificar",  # CON-01, registered through apps.core.bootstrap
    "Plantillas de correo de avisos",  # NOT-01, registered through apps.core.bootstrap
    "Tareas periódicas de SLA",  # SLA-01, registered through apps.core.bootstrap
    "Reanálisis antivirus de anexos",  # TKT-05, registered through apps.core.bootstrap
    "Lectura del buzón de soporte",  # MAIL-01, registered through apps.core.bootstrap
}
SECTION_LINE = re.compile(
    r"^(?P<name>[^:]+): (?P<counts>\d+ (?:creados|se crearían), \d+ ya existían)"
)


@pytest.fixture(autouse=True)
def june_2026() -> Iterator[None]:
    with time_machine.travel(dt.datetime(2026, 6, 15, 12, tzinfo=BOGOTA), tick=False):
        yield


def run(*args: str) -> tuple[str, str]:
    out, err = StringIO(), StringIO()
    call_command("bootstrap", *args, stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def totals() -> dict[str, int]:
    return {model.__name__: model.objects.count() for model in COUNTED}


def report(out: str) -> dict[str, str]:
    """Section name -> counts text, for each section line of the bootstrap report."""
    matches = [m for line in out.splitlines() if (m := SECTION_LINE.match(line))]
    names = [m["name"] for m in matches]
    assert len(names) == len(set(names)), names
    return {m["name"]: m["counts"] for m in matches}


def codes(group: str) -> set[str]:
    return {
        f"{app}.{codename}"
        for app, codename in Permission.objects.filter(group__name=group).values_list(
            "content_type__app_label", "codename"
        )
    }


# --- Empty database --------------------------------------------------------------------------
def test_cfg02_empty_database_ends_complete() -> None:
    out, err = run()
    assert err == ""
    assert out.splitlines()[-1] == "Configuración ITIL completa"
    check = StringIO()
    call_command("check_itil", stdout=check)
    assert check.getvalue().strip() == "Configuración ITIL completa"

    official = len(holidays.country_holidays("CO", years=[2026, 2027]))
    assert totals() == {
        "Group": 5,
        "BusinessCalendar": 2,
        "Holiday": official,
        "PriorityMatrix": 9,
        "SLAPolicy": 1,
        "SLATarget": 4,
        "ClosureCode": 6,
        "TicketType": 3,
        "NumberingPolicy": 1,
        # holidays; SLA-01: check_sla and auto_close_resolved; TKT-05: rescan_attachments;
        # MAIL-01: poll_mailbox; MAIL-02: process_pending_inbound
        "PeriodicTask": 6,
        "CrontabSchedule": 1,
        "EmailTemplate": 11,  # NOT-01: one per notification event
    }
    assert "Roles: 5 creados, 0 ya existían" in out
    assert "Plantillas de correo de avisos: 11 creados, 0 ya existían" in out
    assert f"Festivos 2026-2027: {official} creados, 0 ya existían" in out


def test_cfg02_loaded_values_follow_the_spec() -> None:
    run()
    matrix = {(c.impact, c.urgency): c.priority for c in PriorityMatrix.objects.all()}
    assert matrix[(Impact.HIGH, Urgency.HIGH)] == Priority.P1
    assert matrix[(Impact.MEDIUM, Urgency.LOW)] == Priority.P4
    assert matrix[(Impact.LOW, Urgency.HIGH)] == Priority.P3

    policy = SLAPolicy.objects.get()
    assert (policy.name, policy.is_default, policy.is_active) == (
        "Política por defecto",
        True,
        True,
    )
    targets = {
        t.priority: (t.response_minutes, t.resolution_minutes, t.calendar.name)
        for t in policy.targets.select_related("calendar")
    }
    assert targets == {
        Priority.P1: (30, 240, "24x7"),
        Priority.P2: (60, 480, "Horario hábil"),
        Priority.P3: (240, 1440, "Horario hábil"),
        Priority.P4: (480, 2400, "Horario hábil"),
    }

    usage = dict(ClosureCode.objects.values_list("code", "usage"))
    assert usage == {
        "RESUELTO": ClosureUsage.RESOLVE,
        "INSTRUCCIONES": ClosureUsage.RESOLVE,
        "SOLUCION_TEMPORAL": ClosureUsage.RESOLVE,
        "NO_REPRODUCIBLE": ClosureUsage.RESOLVE,
        "DUPLICADO": ClosureUsage.CANCEL,
        "IMPROCEDENTE": ClosureUsage.CANCEL,
    }

    types = {t.prefix: (t.name, t.itil_class, t.is_active) for t in TicketType.objects.all()}
    assert types == {
        "INC": ("Incidente", ItilClass.INCIDENT, True),
        "SS": ("Solicitud de servicio", ItilClass.SERVICE_REQUEST, True),
        "SD": ("Solicitud de desarrollo", ItilClass.SERVICE_REQUEST, True),
    }
    numbering = NumberingPolicy.objects.get()
    assert (numbering.year, numbering.mode, numbering.digits) == (2026, NumberingMode.BY_TYPE, 6)

    task = PeriodicTask.objects.select_related("crontab").get(crontab__isnull=False)
    assert (task.name, task.task, task.enabled) == (
        "Cargar festivos del año siguiente",
        "apps.catalog.tasks.load_holidays_next_year",
        True,
    )
    cron = task.crontab
    assert (cron.minute, cron.hour, cron.day_of_month, cron.month_of_year, cron.day_of_week) == (
        "0",
        "6",
        "1",
        "12",
        "*",
    )
    assert str(cron.timezone) == "America/Bogota"


# --- Idempotence -----------------------------------------------------------------------------
def test_cfg02_second_run_creates_nothing() -> None:
    """CFG-02, TKT-01: a second run creates nothing in any section of the report."""
    run()
    before = totals()
    out, err = run()
    assert err == ""
    assert totals() == before
    sections = report(out)
    assert set(sections) == SECTIONS
    assert all(counts.startswith("0 creados,") for counts in sections.values()), sections
    assert "(0 permisos asignados)" in out


def test_cfg02_administrator_changes_are_not_overwritten() -> None:
    run()
    PriorityMatrix.objects.filter(impact=Impact.LOW, urgency=Urgency.LOW).update(
        priority=Priority.P3
    )
    SLATarget.objects.filter(priority=Priority.P2).update(response_minutes=90)
    ClosureCode.objects.filter(code="DUPLICADO").update(is_active=False, name="Repetido")
    BusinessCalendar.objects.filter(name="Horario hábil").update(
        work_hours={"mon": [["08:00", "12:00"]]}
    )
    PeriodicTask.objects.update(enabled=False)

    run()

    assert PriorityMatrix.objects.get(impact=Impact.LOW, urgency=Urgency.LOW).priority == "P3"
    assert SLATarget.objects.get(priority=Priority.P2).response_minutes == 90
    duplicate = ClosureCode.objects.get(code="DUPLICADO")
    assert (duplicate.is_active, duplicate.name) == (False, "Repetido")
    assert BusinessCalendar.objects.get(name="Horario hábil").work_hours == {
        "mon": [["08:00", "12:00"]]
    }
    assert not PeriodicTask.objects.filter(enabled=True).exists()


def test_cfg02_missing_rows_are_completed_without_touching_the_rest() -> None:
    run()
    SLATarget.objects.filter(priority=Priority.P4).delete()  # simulate a partial earlier load
    ClosureCode.objects.filter(code="IMPROCEDENTE").delete()
    out, _err = run()
    assert "Metas de SLA: 1 creados, 3 ya existían" in out
    assert "Códigos de cierre: 1 creados, 5 ya existían" in out


# --- Another default policy ------------------------------------------------------------------
def test_cfg02_existing_active_default_policy_is_kept() -> None:
    """Its own policy is not created; the house policy has no targets, so it exits with 1."""
    SLAPolicy.objects.create(name="Política de la casa", is_default=True)
    out, err = StringIO(), StringIO()
    with pytest.raises(SystemExit) as exit_info:
        call_command("bootstrap", stdout=out, stderr=err)
    assert exit_info.value.code == 1
    assert "Ya existe la política por defecto «Política de la casa» (activa)" in out.getvalue()
    assert "Políticas de SLA: 0 creados, 0 ya existían" in out.getvalue()
    assert list(SLAPolicy.objects.values_list("name", flat=True)) == ["Política de la casa"]
    assert (
        "- La política por defecto «Política de la casa» no tiene meta activa para P1 Crítica."
        in err.getvalue()
    )


def test_cfg02_inactive_default_policy_blocks_and_exits_with_1() -> None:
    SLAPolicy.objects.create(name="Antigua", is_default=True, is_active=False)
    out, err = StringIO(), StringIO()
    with pytest.raises(SystemExit) as exit_info:
        call_command("bootstrap", stdout=out, stderr=err)
    assert exit_info.value.code == 1
    assert "«Antigua» (inactiva)" in out.getvalue()
    assert "- No hay una política de SLA por defecto activa." in err.getvalue()
    # The rest of the load was committed anyway.
    assert PriorityMatrix.objects.count() == 9
    assert not SLAPolicy.objects.filter(name="Política por defecto").exists()


# --- Dry run ---------------------------------------------------------------------------------
def test_cfg02_dry_run_creates_nothing() -> None:
    out, err = run("--dry-run")
    assert set(totals().values()) == {0}
    assert out.startswith("Simulación (--dry-run): no se guardó nada.")
    assert "Roles: 5 se crearían, 0 ya existían" in out
    assert "Matriz de prioridad: 9 se crearían, 0 ya existían" in out
    assert "Configuración ITIL completa" in out
    assert err == ""


def test_cfg02_dry_run_after_a_load_reports_nothing_to_create() -> None:
    run()
    before = totals()
    out, _err = run("--dry-run")
    assert totals() == before
    assert "Matriz de prioridad: 0 se crearían, 9 ya existían" in out


# --- Role permissions ------------------------------------------------------------------------
def test_cfg02_permissions_of_each_role() -> None:
    run()
    full = {f"catalog.{action}_{model}" for model in ITIL for action in ("add", "change", "view")}
    read_edit = {f"catalog.{action}_{model}" for model in ITIL for action in ("change", "view")}
    tickets_read = {  # T41, T45, T46, T49
        "tickets.view_ticket",
        "tickets.view_ticketstatuschange",
        "tickets.view_ticketassignment",
        "tickets.view_ticketmessage",
        "tickets.view_ticketevent",
        "tickets.view_attachment",
    }
    assert codes(Role.ADMINISTRADOR) == full | tickets_read | {
        "accounts.add_user",
        "accounts.change_user",
        "accounts.view_user",
        "core.view_auditevent",
        "core.change_emailtemplate",  # NOT-01: created by bootstrap, never added or deleted
        "core.view_emailtemplate",
        "auth.view_group",
        "django_celery_beat.view_periodictask",
        "django_celery_beat.view_crontabschedule",
    }
    assert codes(Role.COORDINADOR) == read_edit | tickets_read | {
        "accounts.view_user",
        "core.view_auditevent",
    }
    for role in (Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA):
        assert codes(role) == set(), role
    everything = set().union(*(codes(role) for role in Role))
    assert not any(".delete_" in code for code in everything)


def test_cfg02_existing_group_gets_missing_permissions_and_keeps_extra_ones() -> None:
    coordinator = Group.objects.create(name=Role.COORDINADOR)
    extra = Permission.objects.get(codename="delete_holiday")
    coordinator.permissions.add(extra, Permission.objects.get(codename="view_service"))
    result = ensure_role_groups()
    assert (result.created, result.existing) == (4, 1)
    assert "catalog.change_service" in codes(Role.COORDINADOR)
    assert "catalog.delete_holiday" in codes(Role.COORDINADOR)


def test_cfg02_every_permission_in_the_table_exists() -> None:
    for role, models in ROLE_MODEL_PERMISSIONS.items():
        for label, actions in models.items():
            app, model = label.split(".")
            for action in actions:
                assert Permission.objects.filter(
                    content_type__app_label=app, codename=f"{action}_{model}"
                ).exists(), (role, label, action)


def test_cfg02_unknown_permission_in_the_table_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.core.exceptions import ImproperlyConfigured

    from apps.core import permissions

    broken = {**ROLE_MODEL_PERMISSIONS, Role.AGENTE: {"catalog.service": ("approve",)}}
    monkeypatch.setattr(permissions, "ROLE_MODEL_PERMISSIONS", broken)
    monkeypatch.setattr("apps.core.services.ROLE_MODEL_PERMISSIONS", broken)
    with pytest.raises(ImproperlyConfigured, match=r"catalog\.approve_service"):
        ensure_role_groups()
