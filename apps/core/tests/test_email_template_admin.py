"""NOT-01, spec 9.3 and 12.5: the Administrador edits the mail templates in the admin."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.mfa import login_verified
from apps.core.models import AuditAction, AuditEvent, EmailTemplate, NotificationEvent
from apps.core.services import ensure_notification_templates

pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser_client() -> Client:
    user = get_user_model().objects.create_superuser(
        "root@example.co", "pass-12345-xyz", full_name="Root"
    )
    return login_verified(Client(), user)


@pytest.fixture
def template() -> EmailTemplate:
    ensure_notification_templates()
    return EmailTemplate.objects.get(code=NotificationEvent.TICKET_ASSIGNED)


def _data(template: EmailTemplate, **changes: str) -> dict[str, str]:
    data = {
        "name": template.name,
        "subject": template.subject,
        "body_text": template.body_text,
        "body_html": template.body_html,
        "is_active": "on",
    }
    return data | changes


def test_not01_editing_a_template_is_audited_without_its_texts(
    superuser_client: Client, template: EmailTemplate
) -> None:
    url = reverse("admin:core_emailtemplate_change", args=[template.pk])
    response = superuser_client.post(url, _data(template, subject="Nuevo: {{ ticket.number }}"))
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.subject == "Nuevo: {{ ticket.number }}"
    event = AuditEvent.objects.get(action=AuditAction.CONFIG_CHANGED)
    assert event.object_type == "core.emailtemplate"
    assert event.detail == {"code": "ticket_assigned", "fields": ["subject"]}
    assert template.history.count() == 2  # created + changed (django-simple-history)


def test_not01_template_with_syntax_error_is_rejected(
    superuser_client: Client, template: EmailTemplate
) -> None:
    url = reverse("admin:core_emailtemplate_change", args=[template.pk])
    response = superuser_client.post(url, _data(template, body_text="{% if %}"))
    assert response.status_code == 200
    assert "error de sintaxis" in response.content.decode()
    template.refresh_from_db()
    assert template.body_text != "{% if %}"
    assert not AuditEvent.objects.filter(action=AuditAction.CONFIG_CHANGED).exists()


def test_not01_templates_cannot_be_added_or_deleted(
    superuser_client: Client, template: EmailTemplate
) -> None:
    assert superuser_client.get(reverse("admin:core_emailtemplate_add")).status_code == 403
    delete = reverse("admin:core_emailtemplate_delete", args=[template.pk])
    assert superuser_client.get(delete).status_code == 403
