"""PER-02: staff absences (spec 4.4, 8.2 staff.Absence, 12.5).

Every date is relative to ``timezone.localdate()`` (Bogotá); the only frozen-time test keeps
all its checks inside the ``time_machine`` block.
"""

from __future__ import annotations

import datetime as dt

import pytest
import time_machine
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role, can
from apps.staff.models import Absence, AbsenceKind, StaffMember, StaffStatus
from apps.staff.rules import MANAGE_ABSENCES
from apps.staff.selectors import available_members, is_available, upcoming_absences
from apps.staff.services import cancel_absence, create_absence
from apps.staff.tests.factories import AbsenceFactory, StaffMemberFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db

OVERLAP = "Ya existe una ausencia en esas fechas"
SECRET_NOTE = "Cirugía de rodilla"
OTHERS = (Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA)
MANAGERS = (Role.ADMINISTRADOR, Role.COORDINADOR)


def today() -> dt.date:
    return timezone.localdate()


def days(n: int) -> dt.date:
    return today() + dt.timedelta(days=n)


def coordinator() -> User:
    return UserFactory.create(role=Role.COORDINADOR)


def logged(client: Client, role: str) -> User:
    user = UserFactory.create(role=role)
    login_verified(client, user)
    return user


def register(member: StaffMember, start: dt.date, end: dt.date, **kwargs: object) -> Absence:
    return create_absence(
        member,
        by=kwargs.pop("by", None) or coordinator(),  # type: ignore[arg-type]
        start_date=start,
        end_date=end,
        kind=kwargs.pop("kind", AbsenceKind.VACATION),  # type: ignore[arg-type]
        note=kwargs.pop("note", ""),  # type: ignore[arg-type]
    )


def create_url(member: StaffMember) -> str:
    return f"/personal/{member.pk}/ausencias/nueva/"


def cancel_url(absence: Absence) -> str:
    return f"/personal/{absence.staff_member_id}/ausencias/{absence.pk}/cancelar/"


# --- Database constraints ---------------------------------------------------------------------


def _raw_insert(member: StaffMember, start: dt.date, end: dt.date) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO staff_absence (created_at, updated_at, staff_member_id, start_date, "
            "end_date, kind, note, is_cancelled) "
            "VALUES (now(), now(), %s, %s, %s, 'vacation', '', false)",
            [member.pk, start, end],
        )


def test_per02_overlap_rejected_by_database_raw_sql() -> None:
    member = StaffMemberFactory.create()
    _raw_insert(member, days(1), days(5))
    with pytest.raises(IntegrityError, match="staff_absence_no_overlap"), transaction.atomic():
        _raw_insert(member, days(3), days(8))


def test_per02_touching_endpoints_overlap_in_database() -> None:
    member = StaffMemberFactory.create()
    _raw_insert(member, days(1), days(5))
    with pytest.raises(IntegrityError, match="staff_absence_no_overlap"), transaction.atomic():
        _raw_insert(member, days(5), days(9))


def test_per02_database_allows_same_dates_for_other_person() -> None:
    _raw_insert(StaffMemberFactory.create(), days(1), days(5))
    _raw_insert(StaffMemberFactory.create(), days(1), days(5))
    assert Absence.objects.count() == 2


def test_per02_end_before_start_rejected_by_database() -> None:
    member = StaffMemberFactory.create()
    with (
        pytest.raises(IntegrityError, match="staff_absence_end_after_start"),
        transaction.atomic(),
    ):
        _raw_insert(member, days(5), days(1))


# --- Services ---------------------------------------------------------------------------------


def test_per02_overlap_rejected_by_service() -> None:
    member = StaffMemberFactory.create()
    register(member, days(1), days(5))
    with pytest.raises(ValidationError, match=OVERLAP) as excinfo:
        register(member, days(4), days(10))
    assert excinfo.value.code == "absence_overlap"
    assert Absence.objects.count() == 1


@pytest.mark.parametrize(("start", "end"), [(5, 9), (-3, 1), (2, 3), (0, 10)])
def test_per02_touching_or_containing_ranges_overlap(start: int, end: int) -> None:
    member = StaffMemberFactory.create()
    register(member, days(1), days(5))
    with pytest.raises(ValidationError, match=OVERLAP):
        register(member, days(start), days(end))


def test_per02_adjacent_days_allowed() -> None:
    member = StaffMemberFactory.create()
    register(member, days(1), days(5))
    register(member, days(6), days(9))
    register(member, days(-3), days(0))
    assert Absence.objects.filter(staff_member=member).count() == 3


def test_per02_cancelled_absence_does_not_block_new_one() -> None:
    member = StaffMemberFactory.create()
    user = coordinator()
    first = register(member, days(1), days(5), by=user)
    cancel_absence(first, by=user)
    second = register(member, days(1), days(5), by=user)
    assert second.pk != first.pk
    first.refresh_from_db()
    assert first.is_cancelled and first.cancelled_by == user and first.cancelled_at is not None


def test_per02_end_before_start_rejected_by_service() -> None:
    member = StaffMemberFactory.create()
    with pytest.raises(ValidationError) as excinfo:
        register(member, days(5), days(1))
    assert "end_date" in excinfo.value.message_dict
    assert not Absence.objects.exists()


def test_per02_single_day_absence_allowed() -> None:
    absence = register(StaffMemberFactory.create(), days(2), days(2))
    assert absence.start_date == absence.end_date


def test_per02_past_dates_allowed() -> None:
    absence = register(StaffMemberFactory.create(), days(-10), days(-8))
    assert absence.pk is not None


def test_per02_retired_member_rejected() -> None:
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED)
    with pytest.raises(BusinessRuleViolation):
        register(member, days(1), days(2))
    assert not Absence.objects.exists()


def test_per02_cancel_finished_absence_rejected() -> None:
    absence = AbsenceFactory.create(start_date=days(-5), end_date=days(-1))
    with pytest.raises(BusinessRuleViolation):
        cancel_absence(absence, by=coordinator())
    absence.refresh_from_db()
    assert not absence.is_cancelled


def test_per02_cancel_absence_ending_today_allowed() -> None:
    absence = AbsenceFactory.create(start_date=days(-3), end_date=today())
    assert cancel_absence(absence, by=coordinator()).is_cancelled


def test_per02_cancel_twice_rejected() -> None:
    user = coordinator()
    absence = AbsenceFactory.create(start_date=days(1), end_date=days(2))
    cancel_absence(absence, by=user)
    with pytest.raises(BusinessRuleViolation):
        cancel_absence(absence, by=user)


def test_per02_audit_event_without_kind_or_note() -> None:
    user = coordinator()
    member = StaffMemberFactory.create()
    absence = register(
        member, days(1), days(3), by=user, kind=AbsenceKind.SICK_LEAVE, note=SECRET_NOTE
    )
    cancel_absence(absence, by=user)
    for action in (AuditAction.ABSENCE_CREATED, AuditAction.ABSENCE_CANCELLED):
        event = AuditEvent.objects.get(action=action)
        assert event.actor == user
        assert event.object_id == str(absence.pk)
        assert event.detail == {
            "staff_member_id": member.pk,
            "start_date": days(1).isoformat(),
            "end_date": days(3).isoformat(),
        }
        text = str(event.detail)
        assert "sick_leave" not in text and "Incapacidad" not in text
        assert SECRET_NOTE not in text


# --- Selectors --------------------------------------------------------------------------------


def test_per02_is_available_first_and_last_day() -> None:
    member = StaffMemberFactory.create()
    AbsenceFactory.create(staff_member=member, start_date=days(2), end_date=days(4))
    assert is_available(member, days(1))
    assert not is_available(member, days(2))
    assert not is_available(member, days(3))
    assert not is_available(member, days(4))
    assert is_available(member, days(5))


def test_per02_is_available_today_by_default() -> None:
    member = StaffMemberFactory.create()
    assert is_available(member)
    AbsenceFactory.create(staff_member=member, start_date=today(), end_date=today())
    assert not is_available(member)


def test_per02_cancelled_absence_keeps_member_available() -> None:
    member = StaffMemberFactory.create()
    absence = AbsenceFactory.create(staff_member=member, start_date=today(), end_date=days(1))
    cancel_absence(absence, by=coordinator())
    assert is_available(member)


def test_per02_retired_member_not_available() -> None:
    assert not is_available(StaffMemberFactory.create(status=StaffStatus.RETIRED))


def test_per02_is_available_uses_bogota_date() -> None:
    # 2027-03-10 03:00 UTC is 2027-03-09 22:00 in Bogotá. Every check stays in the block.
    with time_machine.travel(dt.datetime(2027, 3, 10, 3, 0, tzinfo=dt.UTC), tick=False):
        member = StaffMemberFactory.create()
        AbsenceFactory.create(
            staff_member=member, start_date=dt.date(2027, 3, 10), end_date=dt.date(2027, 3, 12)
        )
        assert timezone.localdate() == dt.date(2027, 3, 9)
        assert is_available(member)
        assert is_available(member, timezone.now())
        assert not is_available(member, timezone.now() + dt.timedelta(hours=3))


def test_per02_available_members_excludes_absent_and_retired() -> None:
    group = SupportGroupFactory.create()
    present = StaffMemberFactory.create(full_name="Ana")
    absent = StaffMemberFactory.create(full_name="Beto")
    retired = StaffMemberFactory.create(full_name="Carla", status=StaffStatus.RETIRED)
    outsider = StaffMemberFactory.create(full_name="Dora")
    for member in (present, absent, retired):
        member.groups.add(group)
    AbsenceFactory.create(staff_member=absent, start_date=days(-1), end_date=days(1))
    assert list(available_members(group)) == [present]
    assert list(available_members(group, days(2))) == [present, absent]
    assert outsider not in available_members(group)


def test_per02_upcoming_absences_skips_past_and_cancelled() -> None:
    member = StaffMemberFactory.create()
    AbsenceFactory.create(staff_member=member, start_date=days(-5), end_date=days(-2))
    current = AbsenceFactory.create(staff_member=member, start_date=days(-1), end_date=days(1))
    cancelled = AbsenceFactory.create(staff_member=member, start_date=days(3), end_date=days(4))
    cancel_absence(cancelled, by=coordinator())
    future = AbsenceFactory.create(staff_member=member, start_date=days(10), end_date=days(12))
    assert list(upcoming_absences(member)) == [current, future]


# --- Permissions --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (Role.ADMINISTRADOR, True),
        (Role.COORDINADOR, True),
        (Role.AGENTE, False),
        (Role.SOLICITANTE, False),
        (Role.CONSULTA, False),
    ],
)
def test_per02_manage_absences_rule_by_role(role: Role, allowed: bool) -> None:
    assert can(UserFactory.create(role=role), MANAGE_ABSENCES) is allowed


@pytest.mark.parametrize("role", OTHERS)
def test_per02_service_rejects_other_roles(role: Role) -> None:
    member = StaffMemberFactory.create()
    absence = AbsenceFactory.create(staff_member=member, start_date=days(5), end_date=days(6))
    user = UserFactory.create(role=role)
    with pytest.raises(PermissionDenied):
        register(member, days(1), days(2), by=user)
    with pytest.raises(PermissionDenied):
        cancel_absence(absence, by=user)
    assert Absence.objects.count() == 1
    absence.refresh_from_db()
    assert not absence.is_cancelled


@pytest.mark.parametrize("role", MANAGERS)
def test_per02_managers_register_and_cancel_through_views(client: Client, role: Role) -> None:
    logged(client, role)
    member = StaffMemberFactory.create()
    assert client.get(create_url(member)).status_code == 200
    response = client.post(
        create_url(member),
        {"start_date": days(1), "end_date": days(3), "kind": AbsenceKind.PERMIT, "note": ""},
    )
    assert response.status_code == 302
    assert response["Location"] == f"/personal/{member.pk}/"
    absence = Absence.objects.get(staff_member=member)
    assert client.get(cancel_url(absence)).status_code == 200
    assert client.post(cancel_url(absence)).status_code == 302
    absence.refresh_from_db()
    assert absence.is_cancelled


@pytest.mark.parametrize("role", OTHERS)
def test_per02_other_roles_get_403_on_views(client: Client, role: Role) -> None:
    logged(client, role)
    member = StaffMemberFactory.create()
    absence = AbsenceFactory.create(staff_member=member, start_date=days(1), end_date=days(2))
    assert client.get(create_url(member)).status_code == 403
    data = {"start_date": days(5), "end_date": days(6), "kind": AbsenceKind.OTHER}
    assert client.post(create_url(member), data).status_code == 403
    assert client.get(cancel_url(absence)).status_code == 403
    assert client.post(cancel_url(absence)).status_code == 403
    assert Absence.objects.count() == 1
    absence.refresh_from_db()
    assert not absence.is_cancelled


def test_per02_view_shows_overlap_message_and_keeps_input(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    member = StaffMemberFactory.create()
    AbsenceFactory.create(staff_member=member, start_date=days(1), end_date=days(5))
    response = client.post(
        create_url(member),
        {"start_date": days(5), "end_date": days(7), "kind": AbsenceKind.OTHER, "note": "x"},
    )
    assert response.status_code == 200
    assert OVERLAP in response.content.decode()
    assert days(7).isoformat() in response.content.decode()


def test_per02_view_rejects_end_before_start(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    member = StaffMemberFactory.create()
    response = client.post(
        create_url(member),
        {"start_date": days(5), "end_date": days(1), "kind": AbsenceKind.OTHER},
    )
    assert response.status_code == 200
    assert "La fecha final no puede ser anterior" in response.content.decode()
    assert not Absence.objects.exists()


def test_per02_cancel_absence_of_another_member_is_404(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    absence = AbsenceFactory.create(start_date=days(1), end_date=days(2))
    other = StaffMemberFactory.create()
    assert client.post(f"/personal/{other.pk}/ausencias/{absence.pk}/cancelar/").status_code == 404


def test_per02_retired_member_has_no_register_button(client: Client) -> None:
    logged(client, Role.COORDINADOR)
    member = StaffMemberFactory.create(status=StaffStatus.RETIRED)
    html = client.get(f"/personal/{member.pk}/").content.decode()
    assert "Ausencias" in html
    assert create_url(member) not in html


# --- Privacy (PER-02 + PER-05) ------------------------------------------------------------------


def test_per02_agent_html_has_no_kind_or_note(client: Client) -> None:
    member = StaffMemberFactory.create(full_name="Persona Ausente")
    AbsenceFactory.create(
        staff_member=member,
        start_date=days(-1),
        end_date=days(3),
        kind=AbsenceKind.SICK_LEAVE,
        note=SECRET_NOTE,
    )
    logged(client, Role.AGENTE)
    label = f"Ausente hasta {days(3):%d/%m/%Y}"
    for url in (f"/personal/{member.pk}/", "/personal/"):
        html = client.get(url).content.decode()
        assert label in html
        assert "Incapacidad" not in html
        assert SECRET_NOTE not in html
        assert "sick_leave" not in html
    assert create_url(member) not in client.get(f"/personal/{member.pk}/").content.decode()


def test_per02_coordinator_sees_kind_and_note(client: Client) -> None:
    member = StaffMemberFactory.create()
    absence = AbsenceFactory.create(
        staff_member=member,
        start_date=days(1),
        end_date=days(3),
        kind=AbsenceKind.SICK_LEAVE,
        note=SECRET_NOTE,
    )
    logged(client, Role.COORDINADOR)
    html = client.get(f"/personal/{member.pk}/").content.decode()
    assert "Incapacidad" in html and SECRET_NOTE in html
    assert cancel_url(absence) in html
    assert create_url(member) in html
    # A future absence does not mark the person as absent today.
    assert "Ausente hasta" not in html


def test_per02_directory_badge_without_extra_queries_per_row(client: Client) -> None:
    logged(client, Role.AGENTE)
    StaffMemberFactory.create()
    with CaptureQueriesContext(connection) as small:
        client.get("/personal/")
    for _ in range(5):
        AbsenceFactory.create(start_date=today(), end_date=days(1))
    with CaptureQueriesContext(connection) as big:
        html = client.get("/personal/").content.decode()
    assert html.count("data-absent-badge") == 5
    assert len(big.captured_queries) == len(small.captured_queries)
