"""USR-01: the Administrador creates users pending activation (spec 3, 4.1, 7.3 rule 2)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.services import create_user
from apps.accounts.tasks import send_activation_email
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified
from apps.contracts.tests.factories import EntityFactory
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

URL = "/administracion/usuarios/nuevo/"
LIST_URL = "/administracion/usuarios/"
DUPLICATE = "Ya existe un usuario con este correo"


@pytest.fixture
def mocked_send() -> Iterator[MagicMock]:
    with patch("apps.accounts.services.send_activation_email") as task:
        yield task


@pytest.fixture
def admin() -> User:
    return UserFactory.create(role=Role.ADMINISTRADOR)


@pytest.fixture
def admin_client(client: Client, admin: User) -> Client:
    login_verified(client, admin)
    return client


def form_data(**extra: Any) -> dict[str, Any]:
    data = {
        "email": "Nuevo.Usuario@Entidad.gov.co",
        "full_name": "Nuevo Usuario",
        "phone": "3001234567",
        "new_role": Role.AGENTE,
    }
    data.update(extra)
    return data


def test_usr01_admin_creates_user_with_unusable_password_and_audit(
    admin_client: Client,
    admin: User,
    mocked_send: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.post(URL, form_data())
    assert response.status_code == 302
    assert response["Location"] == LIST_URL
    user = User.objects.get(email="nuevo.usuario@entidad.gov.co")
    assert user.full_name == "Nuevo Usuario"
    assert user.phone == "3001234567"
    assert user.role == Role.AGENTE
    assert user.is_active
    assert not user.has_usable_password()
    assert list(user.groups.values_list("name", flat=True)) == [Role.AGENTE]
    event = AuditEvent.objects.get(action=AuditAction.USER_CREATED)
    assert event.actor == admin
    assert event.object_id == str(user.pk)
    mocked_send.delay.assert_called_once_with(user.pk)


def test_usr01_create_solicitante_and_consulta_with_entities(
    admin: User, mocked_send: MagicMock
) -> None:
    alcaldia, gobernacion = EntityFactory.create(), EntityFactory.create()
    requester = create_user(
        "sol@entidad.gov.co", "Sol", "", Role.SOLICITANTE, alcaldia, None, by=admin
    )
    viewer = create_user(
        "con@entidad.gov.co", "Con", "", Role.CONSULTA, None, [alcaldia, gobernacion], by=admin
    )
    assert requester.entity == alcaldia
    assert set(viewer.consult_entities.all()) == {alcaldia, gobernacion}


@pytest.mark.parametrize("role", [Role.COORDINADOR, Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA])
def test_usr01_other_roles_cannot_create(
    client: Client, role: Role, mocked_send: MagicMock
) -> None:
    other = UserFactory.create(role=role)
    login_verified(client, other)
    assert client.get(URL).status_code == 403
    assert client.post(URL, form_data()).status_code == 403
    with pytest.raises(PermissionDenied):
        create_user("x@entidad.gov.co", "X", "", Role.AGENTE, None, None, by=other)
    assert not User.objects.filter(email="x@entidad.gov.co").exists()
    mocked_send.delay.assert_not_called()


def test_usr01_anonymous_is_sent_to_login(client: Client) -> None:
    response = client.get(URL)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))


def test_usr01_duplicate_email_is_rejected(
    admin_client: Client, admin: User, mocked_send: MagicMock
) -> None:
    """Unique ignoring case, with the exact message of the acceptance criterion."""
    UserFactory.create(email="ana@entidad.gov.co")
    response = admin_client.post(URL, form_data(email="ANA@Entidad.gov.co"))
    assert response.status_code == 200
    assert DUPLICATE in response.content.decode()
    assert response.context["form"].data["email"] == "ANA@Entidad.gov.co"  # input kept
    with pytest.raises(ValidationError) as exc:
        create_user("Ana@ENTIDAD.gov.co", "Ana", "", Role.AGENTE, None, None, by=admin)
    assert exc.value.message_dict == {"email": [DUPLICATE]}
    assert User.objects.filter(email__iexact="ana@entidad.gov.co").count() == 1
    mocked_send.delay.assert_not_called()


def test_usr01_solicitante_without_entity_is_rejected_by_the_server(
    admin_client: Client, mocked_send: MagicMock
) -> None:
    """Without JavaScript every field is shown; the server validates the role's entities."""
    response = admin_client.post(URL, form_data(new_role=Role.SOLICITANTE))
    assert response.status_code == 200
    assert "Un Solicitante debe tener entidad." in response.content.decode()
    assert not User.objects.filter(email="nuevo.usuario@entidad.gov.co").exists()


def test_usr01_activation_email_enqueued_only_after_commit(
    admin: User,
    mocked_send: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        user = create_user("a@entidad.gov.co", "A", "", Role.AGENTE, None, None, by=admin)
        mocked_send.delay.assert_not_called()  # not inside the transaction
    assert len(callbacks) == 1
    callbacks[0]()
    mocked_send.delay.assert_called_once_with(user.pk)


def test_usr01_activation_email_not_enqueued_on_rollback(
    admin: User,
    mocked_send: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    with (
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        create_user("a@entidad.gov.co", "A", "", Role.AGENTE, None, None, by=admin)
        raise RuntimeError("later step of the same transaction fails")
    assert callbacks == []
    mocked_send.delay.assert_not_called()
    assert not User.objects.filter(email="a@entidad.gov.co").exists()


def test_usr01_activation_task_runs_on_the_mail_queue() -> None:
    route = settings.CELERY_TASK_ROUTES["apps.accounts.tasks.send_activation_email"]
    assert route == {"queue": "mail"}
    assert send_activation_email.name == "apps.accounts.tasks.send_activation_email"


def test_usr01_activation_email_html_and_text_with_site_url() -> None:
    user = UserFactory.create(full_name="Nora Nueva", email="nora@entidad.gov.co", password=None)
    assert send_activation_email(user.pk) is True
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["nora@entidad.gov.co"]
    assert message.subject == "Active su cuenta de la Mesa de servicio"
    assert message.extra_headers["Auto-Submitted"] == "auto-generated"
    link_prefix = f"{settings.SITE_URL}/activar/"
    assert link_prefix in message.body
    assert "Nora Nueva" in message.body
    assert "48 horas" in message.body
    html, mimetype = message.alternatives[0]  # type: ignore[attr-defined]
    assert mimetype == "text/html"
    assert f'href="{link_prefix}' in str(html)
    assert "Activar mi cuenta" in str(html)


@pytest.mark.parametrize("state", ["active", "inactive", "missing"])
def test_usr01_activation_task_is_idempotent(state: str) -> None:
    """Re-run, or run after activation or deactivation: nothing is sent."""
    if state == "active":
        user_id = UserFactory.create().pk
    elif state == "inactive":
        user_id = UserFactory.create(password=None, is_active=False).pk
    else:
        user_id = 999_999
    assert send_activation_email(user_id) is False
    assert mail.outbox == []


def test_usr01_list_shows_create_button_only_to_admin(admin_client: Client) -> None:
    assert f'href="{URL}"' in admin_client.get(LIST_URL).content.decode()
    coordinator = Client()
    login_verified(coordinator, UserFactory.create(role=Role.COORDINADOR))
    html = coordinator.get(LIST_URL).content.decode()
    assert f'href="{URL}"' not in html
    assert "Editar" not in html
    assert "Reenviar enlace" not in html
