"""PER-04: staff retirement wizard and service (spec 4.4, 3, 7.3, 12.1, 12.5).

The open work comes from ``apps.core.pending_work``; these tests register a fake provider,
so staff is checked without tickets (the real tickets provider is covered in
``apps/tickets/tests/test_retirement_handover.py``).
"""

from __future__ import annotations

import ast
import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core import pending_work
from apps.core.events import _SUBSCRIBERS, STAFF_RETIRED, subscribe
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.pending_work import PendingItem, register_pending_work
from apps.core.permissions import Role, can
from apps.staff.models import StaffMember, StaffStatus, SupportGroup
from apps.staff.rules import PREPARE_RETIREMENT, RETIRE_MEMBER
from apps.staff.selectors import available_members
from apps.staff.services import retire_staff_member, update_staff_member
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}
REASON = "Terminación del contrato"
HIRED = dt.date(2025, 1, 15)  # StaffMemberFactory.hire_date


def today() -> dt.date:
    return timezone.localdate()


@pytest.fixture(autouse=True)
def mocked_notification_email() -> Iterator[MagicMock]:
    """Deactivating the linked user notifies coordinators (NOT-01); no broker needed."""
    with patch("apps.core.services.send_notification_email") as task:
        yield task


class FakeWork:
    """A pending-work provider whose items the test adds and removes."""

    def __init__(self) -> None:
        self.items: dict[int, list[PendingItem]] = {}

    def add(self, user: User, item_id: int = 1) -> None:
        self.items.setdefault(user.pk, []).append(
            PendingItem(id=item_id, label=f"Caso {item_id}", url=f"/casos/{item_id}/resolver/")
        )

    def clear(self) -> None:
        self.items.clear()

    def __call__(self, user: Any) -> list[PendingItem]:
        return list(self.items.get(user.pk, []))


@pytest.fixture
def work() -> Iterator[FakeWork]:
    fake = FakeWork()
    register_pending_work("casos", fake, label="Casos abiertos")
    try:
        yield fake
    finally:
        pending_work._PROVIDERS.pop("casos", None)


@pytest.fixture
def groups() -> list[SupportGroup]:
    return [
        SupportGroupFactory.create(name="Mesa N1"),
        SupportGroupFactory.create(name="Aplicaciones N2"),
    ]


@pytest.fixture
def member(groups: list[SupportGroup]) -> StaffMember:
    user = UserFactory.create(role=Role.AGENTE, full_name="Ana Agente")
    member = StaffMemberFactory.create(user=user, full_name="Ana Agente")
    member.groups.set(groups)
    return member


@pytest.fixture
def admin() -> User:
    return UserFactory.create(role=Role.ADMINISTRADOR, full_name="Adriana Admin")


def fresh(member: StaffMember) -> StaffMember:
    return StaffMember.objects.select_related("user").get(pk=member.pk)


def wizard_url(member: StaffMember) -> str:
    return f"/personal/{member.pk}/retiro/"


def step_data(action: str, **extra: Any) -> dict[str, Any]:
    return {"retired_on": today().isoformat(), "reason": REASON, "accion": action, **extra}


def logged(client: Client, role: str) -> User:
    user = UserFactory.create(role=role)
    login_verified(client, user)
    return user


# --- Service ----------------------------------------------------------------------------------


def test_per04_retire_sets_status_deactivates_user_audits_and_publishes(
    member: StaffMember, admin: User, groups: list[SupportGroup], work: FakeWork
) -> None:
    published: list[dict[str, Any]] = []

    def spy(**data: Any) -> None:
        published.append(data)

    subscribe(STAFF_RETIRED, spy)
    try:
        retire_staff_member(member, by=admin, retired_on=today(), reason=f"  {REASON}  ")
    finally:
        _SUBSCRIBERS[STAFF_RETIRED].remove(spy)

    retired = fresh(member)
    assert (retired.status, retired.retired_on, retired.retirement_reason) == (
        StaffStatus.RETIRED,
        today(),
        REASON,
    )
    assert retired.updated_by == admin
    assert retired.history.first().status == StaffStatus.RETIRED
    assert retired.user is not None and not retired.user.is_active  # T31 deactivate_user
    assert AuditEvent.objects.filter(action=AuditAction.USER_DEACTIVATED).count() == 1

    event = AuditEvent.objects.get(action=AuditAction.STAFF_RETIRED)
    assert event.actor == admin
    assert event.object_id == str(member.pk)
    assert event.detail == {
        "retired_on": today().isoformat(),
        "groups": [{"id": g.pk, "name": g.name} for g in sorted(groups, key=lambda g: g.name)],
        "user_id": member.user_id,
    }
    assert REASON not in str(event.detail)  # the reason may be sensitive (spec 12.4)
    assert published == [
        {"staff_member_id": member.pk, "user_id": member.user_id, "by_id": admin.pk}
    ]


def test_per04_memberships_are_kept_not_deleted(
    member: StaffMember, admin: User, groups: list[SupportGroup], work: FakeWork
) -> None:
    through = StaffMember.groups.through
    rows_before = set(through.objects.filter(staffmember=member).values_list("pk", flat=True))
    retire_staff_member(member, by=admin, retired_on=today(), reason=REASON)
    assert set(through.objects.filter(staffmember=member).values_list("pk", flat=True)) == (
        rows_before
    )
    assert set(fresh(member).groups.all()) == set(groups)


def test_per04_retired_with_memberships_is_not_available(
    member: StaffMember, admin: User, groups: list[SupportGroup], work: FakeWork
) -> None:
    assert member in available_members(groups[0])
    retire_staff_member(member, by=admin, retired_on=today(), reason=REASON)
    assert member not in available_members(groups[0])
    assert member in groups[0].members.all()  # the membership itself is still there


def test_per04_cannot_retire_with_pending_work(
    member: StaffMember, admin: User, work: FakeWork
) -> None:
    assert member.user is not None
    work.add(member.user)
    with pytest.raises(BusinessRuleViolation) as exc_info:
        retire_staff_member(member, by=admin, retired_on=today(), reason=REASON)
    exc = exc_info.value
    assert exc.code == "pending_work"
    assert "Ana Agente" in exc.user_message and "Casos abiertos: 1" in exc.user_message
    assert exc.action_url == wizard_url(member)
    retired = fresh(member)
    assert retired.status == StaffStatus.ACTIVE and retired.retired_on is None
    assert retired.user is not None and retired.user.is_active
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_RETIRED).exists()


def test_per04_member_without_linked_user_has_no_pending_work(admin: User, work: FakeWork) -> None:
    member = StaffMemberFactory.create(user=None)
    retire_staff_member(member, by=admin, retired_on=today(), reason=REASON)
    assert fresh(member).status == StaffStatus.RETIRED


@pytest.mark.parametrize(
    ("retired_on", "reason", "field"),
    [
        (HIRED - dt.timedelta(days=1), REASON, "retired_on"),
        (None, REASON, "retired_on"),  # tomorrow, computed in the test
        (HIRED, "   ", "reason"),
        (HIRED, "x" * 501, "reason"),
    ],
)
def test_per04_invalid_date_or_reason_is_rejected(
    member: StaffMember,
    admin: User,
    work: FakeWork,
    retired_on: dt.date | None,
    reason: str,
    field: str,
) -> None:
    day = retired_on or today() + dt.timedelta(days=1)
    with pytest.raises(ValidationError) as exc_info:
        retire_staff_member(member, by=admin, retired_on=day, reason=reason)
    assert list(exc_info.value.message_dict) == [field]
    assert fresh(member).status == StaffStatus.ACTIVE


def test_per04_hire_date_and_today_are_both_allowed(admin: User, work: FakeWork) -> None:
    first, second = StaffMemberFactory.create_batch(2)
    retire_staff_member(first, by=admin, retired_on=HIRED, reason=REASON)
    retire_staff_member(second, by=admin, retired_on=today(), reason=REASON)
    assert [fresh(m).retired_on for m in (first, second)] == [HIRED, today()]


def test_per04_already_retired_is_rejected(admin: User) -> None:
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED)
    with pytest.raises(BusinessRuleViolation) as exc_info:
        retire_staff_member(member, by=admin, retired_on=today(), reason=REASON)
    assert exc_info.value.code == "already_retired"


def test_per04_refused_deactivation_rolls_back_the_retirement(admin: User, work: FakeWork) -> None:
    """T31 refuses deactivating one's own account: nothing of the retirement stays."""
    own = StaffMemberFactory.create(user=admin)
    with pytest.raises(BusinessRuleViolation) as exc_info:
        retire_staff_member(own, by=admin, retired_on=today(), reason=REASON)
    assert exc_info.value.code == "self_deactivation"
    assert fresh(own).status == StaffStatus.ACTIVE
    admin.refresh_from_db()
    assert admin.is_active
    assert not AuditEvent.objects.filter(action=AuditAction.STAFF_RETIRED).exists()


@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.AGENTE])
def test_per04_only_the_administrador_confirms_in_the_service(
    member: StaffMember, work: FakeWork, role: str
) -> None:
    with pytest.raises(PermissionDenied):
        retire_staff_member(
            member, by=UserFactory.create(role=role), retired_on=today(), reason=REASON
        )
    assert fresh(member).status == StaffStatus.ACTIVE


@pytest.mark.parametrize(
    ("role", "prepare", "retire"),
    [
        (Role.ADMINISTRADOR, True, True),
        (Role.COORDINADOR, True, False),
        (Role.AGENTE, False, False),
        (Role.SOLICITANTE, False, False),
        (Role.CONSULTA, False, False),
    ],
)
def test_per04_permission_rules(role: str, prepare: bool, retire: bool) -> None:
    user = UserFactory.create(role=role)
    assert (can(user, PREPARE_RETIREMENT), can(user, RETIRE_MEMBER)) == (prepare, retire)


def test_per04_database_rejects_inconsistent_retirement() -> None:
    member = StaffMemberFactory.create()
    member.status = StaffStatus.RETIRED  # without date nor reason
    with pytest.raises(IntegrityError), transaction.atomic():
        member.save(update_fields=["status"])
    member.retired_on = HIRED - dt.timedelta(days=1)
    member.retirement_reason = REASON
    with pytest.raises(IntegrityError), transaction.atomic():
        member.save(update_fields=["status", "retired_on", "retirement_reason"])


def test_per04_groups_of_a_retired_record_cannot_change(
    admin: User, groups: list[SupportGroup]
) -> None:
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED)
    member.groups.set(groups[:1])
    kwargs: dict[str, Any] = {
        "by": admin,
        "full_name": member.full_name,
        "position": "Nuevo cargo",
        "level": member.level,
        "hire_date": member.hire_date,
    }
    with pytest.raises(BusinessRuleViolation) as exc_info:
        update_staff_member(member, groups=groups, **kwargs)
    assert exc_info.value.code == "retired_groups_locked"
    # Other fields may still be corrected, with the same groups.
    update_staff_member(member, groups=groups[:1], **kwargs)
    assert fresh(member).position == "Nuevo cargo"


def test_per04_groups_of_an_active_record_still_change(
    admin: User, groups: list[SupportGroup]
) -> None:
    member = StaffMemberFactory.create()
    member.groups.set(groups[:1])
    update_staff_member(
        member,
        by=admin,
        full_name=member.full_name,
        position=member.position,
        level=member.level,
        hire_date=member.hire_date,
        groups=groups[1:],
    )
    assert list(fresh(member).groups.all()) == groups[1:]
    event = AuditEvent.objects.get(action=AuditAction.STAFF_UPDATED)
    assert event.detail == {"changed": ["groups"]}


def test_per04_edit_form_disables_groups_of_a_retired_record(client: Client) -> None:
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED)
    logged(client, Role.COORDINADOR)
    html = client.get(f"/personal/{member.pk}/editar/").content.decode()
    assert "los grupos se conservan como estaban al retirarse" in html


# --- Wizard ------------------------------------------------------------------------------------


def test_per04_administrador_completes_the_three_steps(
    client: Client, member: StaffMember, admin: User, work: FakeWork
) -> None:
    login_verified(client, admin)
    url = wizard_url(member)
    step1 = client.get(url).content.decode()
    assert "Fecha y motivo" in step1 and f'value="{today().isoformat()}"' in step1

    step2 = client.post(url, step_data("revisar")).content.decode()
    assert 'aria-current="step"' in step2 and "No hay trabajo pendiente" in step2
    assert (
        'id="retire-continue"' in step2
        and "disabled" not in step2.split('id="retire-continue"')[1].split(">")[0]
    )

    step3 = client.post(url, step_data("continuar")).content.decode()
    assert "Resumen" in step3 and 'value="confirmar"' in step3 and REASON in step3

    response = client.post(url, step_data("confirmar"))
    assert response.status_code == 302 and response["Location"] == f"/personal/{member.pk}/"
    assert fresh(member).status == StaffStatus.RETIRED


def test_per04_step2_lists_pending_work_and_blocks_continue(
    client: Client, member: StaffMember, admin: User, work: FakeWork
) -> None:
    assert member.user is not None
    work.add(member.user, 41)
    login_verified(client, admin)
    html = client.post(wizard_url(member), step_data("revisar")).content.decode()
    assert "Casos abiertos (1)" in html and "Caso 41" in html
    assert 'hx-get="/casos/41/resolver/"' in html  # the provider's action, loaded in place
    button = html.split('id="retire-continue"')[1].split(">")[0]
    assert "disabled" in button

    # Continuing anyway stays in step 2 with a message; nothing is written.
    html = client.post(wizard_url(member), step_data("continuar")).content.decode()
    assert "Todavía hay trabajo pendiente" in html and "Resumen" not in html
    assert fresh(member).status == StaffStatus.ACTIVE


def test_per04_pending_fragment_refreshes_list_and_continue_button(
    client: Client, member: StaffMember, work: FakeWork
) -> None:
    assert member.user is not None
    work.add(member.user)
    logged(client, Role.COORDINADOR)
    url = f"{wizard_url(member)}pendiente/"
    html = client.get(url, headers=HTMX).content.decode()
    assert "Caso 1" in html and 'hx-swap-oob="true"' in html
    assert "disabled" in html.split('id="retire-continue"')[1].split(">")[0]

    work.clear()
    html = client.get(url, headers=HTMX).content.decode()
    assert "No hay trabajo pendiente" in html
    assert "disabled" not in html.split('id="retire-continue"')[1].split(">")[0]


def test_per04_work_appearing_after_step2_blocks_the_confirmation(
    client: Client, member: StaffMember, admin: User, work: FakeWork
) -> None:
    login_verified(client, admin)
    url = wizard_url(member)
    assert "No hay trabajo pendiente" in client.post(url, step_data("revisar")).content.decode()
    assert "Resumen" in client.post(url, step_data("continuar")).content.decode()

    assert member.user is not None
    work.add(member.user, 99)  # assigned while the summary was on screen
    response = client.post(url, step_data("confirmar"))
    html = response.content.decode()
    assert response.status_code == 200
    assert "Caso 99" in html and "Todavía hay trabajo pendiente" in html
    assert fresh(member).status == StaffStatus.ACTIVE


def test_per04_service_refusal_keeps_the_wizard_with_its_message(
    client: Client, member: StaffMember, admin: User, work: FakeWork
) -> None:
    """The service's own check (inside the transaction) also reaches the page."""
    login_verified(client, admin)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise BusinessRuleViolation("Apareció trabajo pendiente nuevo.", code="pending_work")

    with patch("apps.staff.views.retire_staff_member", refuse):
        html = client.post(wizard_url(member), step_data("confirmar")).content.decode()
    assert "Apareció trabajo pendiente nuevo." in html and "Trabajo pendiente" in html


def test_per04_step1_errors_and_back_keep_the_values(
    client: Client, member: StaffMember, admin: User
) -> None:
    login_verified(client, admin)
    url = wizard_url(member)
    tomorrow = (today() + dt.timedelta(days=1)).isoformat()
    html = client.post(url, step_data("revisar", retired_on=tomorrow)).content.decode()
    assert "La fecha de retiro no puede ser posterior a hoy." in html
    html = client.post(url, step_data("revisar", reason="")).content.decode()
    assert "Fecha y motivo" in html and "Trabajo pendiente</h2>" not in html
    html = client.post(url, step_data("volver")).content.decode()
    assert REASON in html and 'name="reason"' in html


def test_per04_coordinador_prepares_but_cannot_confirm(
    client: Client, member: StaffMember, work: FakeWork
) -> None:
    logged(client, Role.COORDINADOR)
    url = wizard_url(member)
    assert client.get(url).status_code == 200
    assert client.post(url, step_data("revisar")).status_code == 200
    step3 = client.post(url, step_data("continuar")).content.decode()
    assert "Solo un Administrador puede confirmar el retiro" in step3
    assert 'value="confirmar"' not in step3
    assert client.post(url, step_data("confirmar")).status_code == 403
    assert fresh(member).status == StaffStatus.ACTIVE


@pytest.mark.parametrize("role", [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_per04_other_roles_cannot_open_the_wizard(
    client: Client, member: StaffMember, role: str
) -> None:
    logged(client, role)
    assert client.get(wizard_url(member)).status_code == 403
    assert client.post(wizard_url(member), step_data("confirmar")).status_code == 403
    assert client.get(f"{wizard_url(member)}pendiente/").status_code == 403
    assert fresh(member).status == StaffStatus.ACTIVE


def test_per04_retired_record_goes_back_to_its_page(client: Client, admin: User) -> None:
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED)
    login_verified(client, admin)
    response = client.get(wizard_url(member))
    assert response.status_code == 302 and response["Location"] == f"/personal/{member.pk}/"


@pytest.mark.parametrize(
    ("role", "visible"),
    [(Role.ADMINISTRADOR, True), (Role.COORDINADOR, True), (Role.AGENTE, False)],
)
def test_per04_retire_button_on_the_record(
    client: Client, member: StaffMember, role: str, visible: bool
) -> None:
    logged(client, role)
    html = client.get(f"/personal/{member.pk}/").content.decode()
    assert (f'href="{wizard_url(member)}"' in html) is visible


@pytest.mark.parametrize(("role", "sees_reason"), [(Role.COORDINADOR, True), (Role.AGENTE, False)])
def test_per04_record_shows_retirement_date_and_reason_to_managers(
    client: Client, role: str, sees_reason: bool
) -> None:
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED, retirement_reason=REASON)
    logged(client, role)
    html = client.get(f"/personal/{member.pk}/").content.decode()
    assert f"data-retired-on>{HIRED:%d/%m/%Y}<" in html
    assert (REASON in html) is sees_reason
    assert f'href="{wizard_url(member)}"' not in html


# --- Directory ---------------------------------------------------------------------------------


def directory_names(client: Client, params: dict[str, str] | None = None) -> list[str]:
    response = client.get("/personal/", params or {})
    return [m.full_name for m in response.context["members"]]


def test_per04_directory_hides_retired_by_default(client: Client) -> None:
    StaffMemberFactory.create(full_name="Activa")
    StaffMemberFactory.create(full_name="Retirada", status=StaffStatus.RETIRED)
    logged(client, Role.AGENTE)
    assert directory_names(client) == ["Activa"]
    assert directory_names(client, {"status": "retired"}) == ["Retirada"]
    assert directory_names(client, {"status": "all"}) == ["Activa", "Retirada"]
    html = client.get("/personal/").content.decode()
    assert '<option value="active" selected>' in html


# --- Dependencies (spec 7.3 rule 4) -------------------------------------------------------------


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_per04_staff_never_imports_tickets() -> None:
    """Staff is to the left of tickets: it learns of open tickets through
    ``apps.core.pending_work``. Its tests are excluded: they may build tickets."""
    staff = Path(settings.BASE_DIR) / "apps" / "staff"
    offenders = {
        str(path.relative_to(staff))
        for path in staff.rglob("*.py")
        if "tests" not in path.parts
        and any(
            name == "apps.tickets" or name.startswith("apps.tickets.")
            for name in _imported_modules(path)
        )
    }
    assert offenders == set()
