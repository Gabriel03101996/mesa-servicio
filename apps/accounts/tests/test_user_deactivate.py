"""USR-03: the Administrador deactivates and reactivates users (spec 3, 4.1, 6.1, 12.5)."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.rules import DEACTIVATE_USER
from apps.accounts.selectors import UserStatus, user_status
from apps.accounts.services import deactivate_user, reactivate_user
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.accounts.tokens import activation_token_generator
from apps.core.exceptions import BusinessRuleViolation
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role, can

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}
OTHER_ROLES = [Role.COORDINADOR, Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA]


def deactivate_url(user: User) -> str:
    return reverse("accounts:user_deactivate", args=[user.pk])


def reactivate_url(user: User) -> str:
    return reverse("accounts:user_reactivate", args=[user.pk])


@pytest.fixture
def admin() -> User:
    return UserFactory.create(role=Role.ADMINISTRADOR, email="admin@empresa.com.co")


@pytest.fixture
def admin_client(client: Client, admin: User) -> Client:
    login_verified(client, admin)
    return client


def events(action: str, user: User) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action, object_id=str(user.pk)).order_by("pk"))


def test_usr03_admin_deactivates_user(admin_client: Client, admin: User) -> None:
    user = UserFactory.create(full_name="Laura Gómez")
    page = admin_client.get(deactivate_url(user))
    assert page.status_code == 200
    content = page.content.decode()
    assert "Laura Gómez" in content
    assert 'name="reason"' in content

    response = admin_client.post(deactivate_url(user), {"reason": "Retiro", "next": "list"})
    assert response.status_code == 302
    assert response["Location"] == reverse("accounts:user_list")
    user.refresh_from_db()
    assert user.is_active is False
    listing = admin_client.get(response["Location"]).content.decode()
    assert "Usuario desactivado." in listing


def test_usr03_deactivate_from_edit_page_returns_to_it(admin_client: Client) -> None:
    user = UserFactory.create()
    edit = admin_client.get(reverse("accounts:user_edit", args=[user.pk])).content.decode()
    assert f"{deactivate_url(user)}?next=edit" in edit

    response = admin_client.post(deactivate_url(user), {"next": "edit"})
    assert response["Location"] == reverse("accounts:user_edit", args=[user.pk])
    edit = admin_client.get(response["Location"]).content.decode()
    assert reactivate_url(user) in edit


def test_usr03_next_cannot_redirect_elsewhere(admin_client: Client) -> None:
    user = UserFactory.create()
    response = admin_client.post(deactivate_url(user), {"next": "https://malo.example"})
    assert response["Location"] == reverse("accounts:user_list")


def test_usr03_admin_reactivates_user(admin_client: Client, admin: User) -> None:
    user = UserFactory.create(is_active=False)
    response = admin_client.post(reactivate_url(user), {"next": "list"})
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.is_active is True
    assert user_status(user) == UserStatus.ACTIVE
    assert "Usuario reactivado." in admin_client.get(response["Location"]).content.decode()


def test_usr03_reactivate_requires_post(admin_client: Client) -> None:
    user = UserFactory.create(is_active=False)
    assert admin_client.get(reactivate_url(user)).status_code == 405


def test_usr03_htmx_deactivate_and_reactivate_update_the_row(admin_client: Client) -> None:
    user = UserFactory.create(full_name="Pedro Ruiz")
    listing = admin_client.get(reverse("accounts:user_list")).content.decode()
    assert f'id="usuario-{user.pk}"' in listing
    assert f'hx-get="{deactivate_url(user)}"' in listing

    confirm = admin_client.get(deactivate_url(user), headers=HTMX)
    body = confirm.content.decode()
    assert confirm.status_code == 200
    assert "<tr" in body and "Pedro Ruiz" in body and "<html" not in body
    assert reverse("accounts:user_row", args=[user.pk]) in body  # Cancelar restores the row

    done = admin_client.post(deactivate_url(user), {"reason": "Licencia"}, headers=HTMX)
    assert done.status_code == 200
    assert done["HX-Retarget"] == f"#usuario-{user.pk}"
    assert done["HX-Reswap"] == "outerHTML"
    row = done.content.decode()
    assert "Desactivado" in row and reactivate_url(user) in row and "<html" not in row

    back = admin_client.post(reactivate_url(user), headers=HTMX)
    assert back.status_code == 200
    assert back["HX-Retarget"] == f"#usuario-{user.pk}"
    assert "Activo" in back.content.decode()
    user.refresh_from_db()
    assert user.is_active is True


def test_usr03_htmx_business_error_goes_to_the_row_error_slot(
    admin_client: Client, admin: User
) -> None:
    superuser = User.objects.create_superuser("root@empresa.com.co", "clave-segura-12345")
    response = admin_client.post(deactivate_url(superuser), headers=HTMX)
    assert response.status_code == 422
    assert "HX-Retarget" not in response
    assert "superusuarios" in response.content.decode()


@pytest.mark.parametrize("htmx", [True, False], ids=["htmx", "sin-htmx"])
@pytest.mark.parametrize(
    "data", [{}, {"reason": "Prueba", "next": "list"}], ids=["sin-datos", "con-datos"]
)
def test_usr03_superuser_stays_active_after_deactivation_attempt(
    admin_client: Client, admin: User, htmx: bool, data: dict[str, str]
) -> None:
    """The service rejects it (422) with and without htmx; the superuser stays active."""
    superuser = User.objects.create_superuser("root@empresa.com.co", "clave-segura-12345")
    response = admin_client.post(deactivate_url(superuser), data, headers=HTMX if htmx else {})
    assert response.status_code == 422
    content = response.content.decode()
    assert "Los superusuarios no se desactivan desde la aplicación." in content
    if not htmx:
        assert 'name="reason"' in content  # the confirmation form, with the message in it
    superuser.refresh_from_db()
    assert superuser.is_active is True
    assert events(AuditAction.USER_DEACTIVATED, superuser) == []


def test_usr03_row_view_returns_the_row(admin_client: Client) -> None:
    user = UserFactory.create()
    response = admin_client.get(reverse("accounts:user_row", args=[user.pk]), headers=HTMX)
    assert response.status_code == 200
    assert f'id="usuario-{user.pk}"' in response.content.decode()


@pytest.mark.parametrize("role", OTHER_ROLES)
def test_usr03_other_roles_rejected(client: Client, role: Role) -> None:
    actor = UserFactory.create(role=role)
    user = UserFactory.create()
    inactive = UserFactory.create(is_active=False)
    login_verified(client, actor)

    assert not can(actor, DEACTIVATE_USER)
    assert client.get(deactivate_url(user)).status_code == 403
    assert client.post(deactivate_url(user)).status_code == 403
    assert client.post(reactivate_url(inactive)).status_code == 403
    with pytest.raises(PermissionDenied):
        deactivate_user(user, by=actor)
    with pytest.raises(PermissionDenied):
        reactivate_user(inactive, by=actor)
    user.refresh_from_db()
    inactive.refresh_from_db()
    assert user.is_active is True
    assert inactive.is_active is False


def test_usr03_coordinator_sees_no_status_buttons(client: Client) -> None:
    user = UserFactory.create()
    UserFactory.create(is_active=False)
    login_verified(client, UserFactory.create(role=Role.COORDINADOR))
    listing = client.get(reverse("accounts:user_list")).content.decode()
    assert deactivate_url(user) not in listing
    assert "/reactivar/" not in listing


def test_usr03_self_deactivation_rejected(admin_client: Client, admin: User) -> None:
    UserFactory.create(role=Role.ADMINISTRADOR)  # not the last one: only the self rule applies
    with pytest.raises(BusinessRuleViolation) as exc:
        deactivate_user(admin, by=admin)
    assert exc.value.code == "self_deactivation"
    listing = admin_client.get(reverse("accounts:user_list")).content.decode()
    assert deactivate_url(admin) not in listing
    admin.refresh_from_db()
    assert admin.is_active is True


def test_usr03_last_admin_protected(admin: User) -> None:
    other = UserFactory.create(role=Role.ADMINISTRADOR)
    UserFactory.create(role=Role.ADMINISTRADOR, is_active=False)  # inactive: does not count
    superuser = User.objects.create_superuser("root@empresa.com.co", "clave-segura-12345")

    deactivate_user(other, by=admin)  # two active Administradores: allowed
    with pytest.raises(BusinessRuleViolation) as exc:
        deactivate_user(admin, by=superuser)
    assert exc.value.code == "last_admin"
    admin.refresh_from_db()
    assert admin.is_active is True


def test_usr03_superuser_protected(admin: User) -> None:
    superuser = User.objects.create_superuser("root@empresa.com.co", "clave-segura-12345")
    with pytest.raises(BusinessRuleViolation) as exc:
        deactivate_user(superuser, by=admin)
    assert exc.value.code == "superuser"
    superuser.refresh_from_db()
    assert superuser.is_active is True
    assert events(AuditAction.USER_DEACTIVATED, superuser) == []


def test_usr03_audit_records_reason(admin: User) -> None:
    user = UserFactory.create()
    deactivate_user(user, by=admin, reason="Terminó su contrato")
    reactivate_user(user, by=admin, reason="Nuevo contrato")

    (off,) = events(AuditAction.USER_DEACTIVATED, user)
    assert off.actor == admin
    assert off.object_type == "accounts.user"
    assert off.detail == {"reason": "Terminó su contrato"}
    (on,) = events(AuditAction.USER_REACTIVATED, user)
    assert on.actor == admin
    assert on.detail == {"reason": "Nuevo contrato"}


def test_usr03_view_audits_the_reason(admin_client: Client, admin: User) -> None:
    user = UserFactory.create()
    admin_client.post(deactivate_url(user), {"reason": "  Vacaciones  "})
    (event,) = events(AuditAction.USER_DEACTIVATED, user)
    assert event.detail == {"reason": "Vacaciones"}


def test_usr03_already_inactive_or_active_is_noop(admin: User) -> None:
    user = UserFactory.create()
    deactivate_user(user, by=admin)
    deactivate_user(user, by=admin)
    assert len(events(AuditAction.USER_DEACTIVATED, user)) == 1
    reactivate_user(user, by=admin)
    reactivate_user(user, by=admin)
    assert len(events(AuditAction.USER_REACTIVATED, user)) == 1


def test_usr03_reactivating_pending_user_keeps_it_pending(admin: User) -> None:
    pending = UserFactory.create(password=None)
    pending.set_unusable_password()
    pending.save()
    old_token = activation_token_generator.make_token(pending)
    assert user_status(pending) == UserStatus.PENDING

    deactivate_user(pending, by=admin)
    reactivate_user(pending, by=admin)
    pending.refresh_from_db()
    assert user_status(pending) == UserStatus.PENDING
    # Links issued before the deactivation do not come back to life.
    assert not activation_token_generator.check_token(pending, old_token)


def test_usr03_open_session_redirects_to_login_after_deactivation(
    client: Client, admin: User
) -> None:
    coordinator = UserFactory.create(role=Role.COORDINADOR)
    login_verified(client, coordinator)
    list_url = reverse("accounts:user_list")
    assert client.get(list_url).status_code == 200

    deactivate_user(coordinator, by=admin)

    response = client.get(list_url)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))
