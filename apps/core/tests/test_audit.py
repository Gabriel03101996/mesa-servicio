"""FND-04: insert-only audit log (application layer, PostgreSQL trigger, admin)."""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test import RequestFactory

from apps.accounts.models import User
from apps.accounts.tests.mfa import login_verified
from apps.core.audit import record_event
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return User.objects.create_user(
        "admin@example.com", "pw-12345-xyz", full_name="Admin", role=Role.ADMINISTRADOR
    )


@pytest.fixture
def event() -> AuditEvent:
    return record_event(AuditAction.LOGIN_FAILED, detail={"email": "x@y.co"})


def test_fnd04_event_can_be_created(user: User) -> None:
    event = record_event(AuditAction.USER_CREATED, actor=user, obj=user)
    event.refresh_from_db()
    assert event.actor == user
    assert (event.object_type, event.object_id) == ("accounts.user", str(user.pk))


def test_fnd04_event_without_actor_for_unknown_login() -> None:
    event = record_event(AuditAction.LOGIN_FAILED, detail={"email": "nobody@example.com"})
    assert event.actor is None
    assert event.ip is None
    assert event.user_agent == ""


def test_fnd04_record_event_takes_ip_and_user_agent_from_request(user: User) -> None:
    request = RequestFactory().get("/", REMOTE_ADDR="10.1.2.3", HTTP_USER_AGENT="UA/1.0")
    request.user = user
    event = record_event(AuditAction.LOGIN_SUCCESS, request=request)
    assert event.ip == "10.1.2.3"
    assert event.user_agent == "UA/1.0"
    assert event.actor == user


def test_fnd04_repeated_save_fails(event: AuditEvent) -> None:
    event.detail = {"changed": True}
    with pytest.raises(PermissionDenied):
        event.save()


def test_fnd04_delete_fails(event: AuditEvent) -> None:
    with pytest.raises(PermissionDenied):
        event.delete()
    with pytest.raises(PermissionDenied):
        AuditEvent.objects.all().delete()
    with pytest.raises(PermissionDenied):
        AuditEvent.objects.all().update(action=AuditAction.LOGOUT)
    assert AuditEvent.objects.filter(pk=event.pk).exists()


def test_fnd04_direct_sql_update_fails(event: AuditEvent) -> None:
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE core_auditevent SET action = 'logout'")
    assert AuditEvent.objects.get(pk=event.pk).action == AuditAction.LOGIN_FAILED


def test_fnd04_direct_sql_delete_fails(event: AuditEvent) -> None:
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("DELETE FROM core_auditevent")
    assert AuditEvent.objects.filter(pk=event.pk).exists()


def test_fnd04_sql_delete_with_purge_key_works(event: AuditEvent) -> None:
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL app.audit_purge = 'on'")
        cur.execute("DELETE FROM core_auditevent")
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_fnd04_purge_key_does_not_outlive_its_transaction() -> None:
    # Real COMMIT needed: inside pytest-django's wrapper transaction SET LOCAL would persist.
    record_event(AuditAction.LOGOUT)
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL app.audit_purge = 'on'")
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("DELETE FROM core_auditevent")


def test_fnd04_update_is_rejected_even_with_purge_key(event: AuditEvent) -> None:
    with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL app.audit_purge = 'on'")
        cur.execute("UPDATE core_auditevent SET action = 'logout'")


def test_fnd04_admin_allows_neither_add_change_nor_delete(event: AuditEvent) -> None:
    model_admin = admin.site._registry[AuditEvent]
    superuser = User.objects.create_superuser("root@example.com", "pw-12345-xyz", full_name="R")
    request = RequestFactory().get("/")
    request.user = superuser
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request, event)
    assert not model_admin.has_delete_permission(request, event)
    assert model_admin.has_view_permission(request, event)


def test_fnd04_admin_urls_return_403(client, event: AuditEvent) -> None:  # type: ignore[no-untyped-def]
    superuser = User.objects.create_superuser("root@example.com", "pw-12345-xyz", full_name="R")
    login_verified(client, superuser)
    base = "/admin/core/auditevent/"
    assert client.get(base).status_code == 200
    assert client.get(f"{base}add/").status_code == 403
    assert client.post(f"{base}{event.pk}/change/", {"action": "logout"}).status_code == 403
    assert client.post(f"{base}{event.pk}/delete/", {"post": "yes"}).status_code == 403
    assert AuditEvent.objects.get(pk=event.pk).action == AuditAction.LOGIN_FAILED
