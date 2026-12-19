"""USR-03 + NOT-01: deactivating a person notifies the coordinators of their groups."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from apps.accounts.models import User
from apps.accounts.services import deactivate_user
from apps.accounts.tests.factories import UserFactory
from apps.core.models import Notification, NotificationEvent
from apps.core.permissions import Role
from apps.staff.tests.factories import StaffMemberFactory, SupportGroupFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def mocked_task() -> Iterator[MagicMock]:
    with patch("apps.core.services.send_notification_email") as task:
        yield task


@pytest.fixture
def admin() -> User:
    return UserFactory.create(role=Role.ADMINISTRADOR, full_name="Adriana Admin")


def agent_in(*groups: Any, name: str = "Ana Agente") -> User:
    user = UserFactory.create(role=Role.AGENTE, full_name=name)
    member = StaffMemberFactory.create(user=user, full_name=name)
    member.groups.add(*groups)
    return user


def test_usr03_not01_deactivating_an_agent_tells_their_coordinator(
    admin: User,
    mocked_task: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    group = SupportGroupFactory.create()
    agent = agent_in(group)
    with django_capture_on_commit_callbacks(execute=True):
        deactivate_user(agent, admin, "Terminó su contrato")
    notification = Notification.objects.get(event=NotificationEvent.USER_DEACTIVATED)
    assert notification.recipient == group.coordinator
    assert notification.url == f"/personal/{agent.staff_member.pk}/"
    assert "Ana Agente" in notification.title
    assert not Notification.objects.filter(recipient__in=[admin, agent]).exists()
    mocked_task.delay.assert_called_once_with(notification.pk)


def test_usr03_not01_each_coordinator_once_and_never_the_one_who_deactivated(
    admin: User, mocked_task: MagicMock
) -> None:
    shared = SupportGroupFactory.create()
    first, second = SupportGroupFactory.create(), SupportGroupFactory.create(coordinator=admin)
    same_coordinator = SupportGroupFactory.create(coordinator=first.coordinator)
    inactive = SupportGroupFactory.create(is_active=False)
    agent = agent_in(shared, first, second, same_coordinator, inactive)
    deactivate_user(agent, admin)
    recipients = list(
        Notification.objects.filter(event=NotificationEvent.USER_DEACTIVATED).values_list(
            "recipient_id", flat=True
        )
    )
    assert sorted(recipients) == sorted([shared.coordinator.pk, first.coordinator.pk])


def test_usr03_not01_a_user_without_staff_record_notifies_nobody(
    admin: User, mocked_task: MagicMock
) -> None:
    deactivate_user(UserFactory.create(role=Role.SOLICITANTE), admin)
    assert not Notification.objects.exists()
