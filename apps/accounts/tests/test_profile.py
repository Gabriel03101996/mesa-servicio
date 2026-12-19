"""NOT-01 "Mi perfil": the switch of the email notifications (spec 10.4)."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import set_email_notifications
from apps.accounts.tests.factories import UserFactory
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


@pytest.fixture
def agent() -> User:
    return UserFactory.create(role=Role.AGENTE, full_name="Ana Agente")


def test_not01_email_notifications_are_on_by_default(agent: User) -> None:
    assert agent.email_notifications is True


def test_not01_profile_shows_data_and_the_switch_on(client: Client, agent: User) -> None:
    client.force_login(agent)
    page = client.get(reverse("profile")).content.decode()
    assert "Mi perfil" in page
    assert "Ana Agente" in page and agent.email in page
    assert "Recibir avisos por correo" in page
    assert 'role="switch"' in page and "checked" in page


def test_not01_profile_turns_the_emails_off_and_on(client: Client, agent: User) -> None:
    client.force_login(agent)
    response = client.post(reverse("profile"), {})
    assert response.status_code == 302
    agent.refresh_from_db()
    assert agent.email_notifications is False
    assert "checked" not in client.get(reverse("profile")).content.decode()

    client.post(reverse("profile"), {"email_notifications": "on"})
    agent.refresh_from_db()
    assert agent.email_notifications is True


def test_not01_anonymous_profile_goes_to_login(client: Client) -> None:
    response = client.get(reverse("profile"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))


def test_not01_inactive_user_cannot_change_preferences() -> None:
    inactive = UserFactory.create(is_active=False)
    with pytest.raises(PermissionDenied):
        set_email_notifications(inactive, enabled=False)
