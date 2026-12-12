"""USR-04 (part 1): the application's own login and logout for every role."""

from __future__ import annotations

from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import Client

from apps.accounts.forms import INVALID_LOGIN_MESSAGE
from apps.accounts.models import User
from apps.accounts.tasks import activation_url
from apps.accounts.tests.factories import UserFactory
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

PASSWORD = "clave-segura-12345"  # UserFactory's password
LOGIN_URL = "/ingresar/"
LOGOUT_URL = "/salir/"


def log_in(client: Client, email: str, password: str = PASSWORD, next_url: str = "") -> Any:
    data = {"username": email, "password": password}
    if next_url:
        data["next"] = next_url
    return client.post(LOGIN_URL, data)


def is_logged_in(client: Client) -> bool:
    return SESSION_KEY in client.session


@pytest.mark.parametrize("role", list(Role))
def test_usr04_each_role_can_log_in(client: Client, role: Role) -> None:
    user = UserFactory.create(role=role)
    if role == Role.CONSULTA:
        user.consult_entities.add(EntityFactory.create())

    response = log_in(client, user.email)

    assert response.status_code == 302
    assert response["Location"] == "/"
    assert client.session[SESSION_KEY] == str(user.pk)
    home = client.get("/")
    if role in (Role.ADMINISTRADOR, Role.COORDINADOR):
        # USR-04 (part 3): the password is only the first step for these roles.
        assert home.status_code == 302
        assert home["Location"] == "/ingresar/mfa/configurar/"
    else:
        assert home.status_code == 200


def test_usr04_email_is_case_insensitive(client: Client) -> None:
    user = UserFactory.create(email="ana.ruiz@entidad.gov.co")
    response = log_in(client, "  Ana.Ruiz@Entidad.GOV.co ")
    assert response.status_code == 302
    assert client.session[SESSION_KEY] == str(user.pk)


def test_usr04_deactivated_user_cannot_log_in(client: Client) -> None:
    user = UserFactory.create(is_active=False)
    response = log_in(client, user.email)
    assert response.status_code == 200
    assert str(INVALID_LOGIN_MESSAGE) in response.content.decode()
    assert not is_logged_in(client)


def test_usr04_pending_activation_user_cannot_log_in(client: Client) -> None:
    user = UserFactory.create(password=None)  # unusable password until activation (USR-01)
    assert not user.has_usable_password()
    for password in (PASSWORD, "", "!"):
        response = log_in(client, user.email, password)
        assert response.status_code == 200
        assert not is_logged_in(client)


def test_usr04_error_does_not_reveal_whether_email_exists(client: Client) -> None:
    """Unknown email, wrong password and deactivated account get the same page text."""
    known = UserFactory.create(email="conocido@entidad.gov.co")
    inactive = UserFactory.create(email="inactivo@entidad.gov.co", is_active=False)
    attempts = [
        ("noexiste@entidad.gov.co", PASSWORD),
        (known.email, "otra-clave-12345"),
        (inactive.email, PASSWORD),
    ]
    errors = []
    for email, password in attempts:
        response = log_in(client, email, password)
        assert response.status_code == 200
        form = response.context["form"]
        errors.append(form.non_field_errors())
        assert not form.errors.get("username")
    assert errors[0] == errors[1] == errors[2] == [str(INVALID_LOGIN_MESSAGE)]
    assert str(INVALID_LOGIN_MESSAGE) == "El correo o la contraseña no son correctos."


def test_usr04_internal_next_is_respected(client: Client) -> None:
    user = UserFactory.create(role=Role.ADMINISTRADOR)
    page = client.get(f"{LOGIN_URL}?next=/administracion/usuarios/")
    assert 'name="next" value="/administracion/usuarios/"' in page.content.decode()

    response = log_in(client, user.email, next_url="/administracion/usuarios/")
    assert response["Location"] == "/administracion/usuarios/"


@pytest.mark.parametrize(
    "next_url", ["https://malo.example/", "//malo.example/", "/\\malo.example", "http:/x"]
)
def test_usr04_external_next_is_ignored(client: Client, next_url: str) -> None:
    user = UserFactory.create()
    response = log_in(client, user.email, next_url=next_url)
    assert response.status_code == 302
    assert response["Location"] == "/"


def test_usr04_login_page_is_spanish_without_menu(client: Client) -> None:
    response = client.get(LOGIN_URL)
    html = response.content.decode()
    assert response.status_code == 200
    assert "barra-lateral" not in html
    assert "Cerrar sesión" not in html
    assert "Correo electrónico" in html
    assert "Contraseña" in html
    assert "<span>Ingresar</span>" in html
    assert "¿Olvidó su contraseña?" in html


def test_usr04_authenticated_user_is_redirected_from_login(client: Client) -> None:
    client.force_login(UserFactory.create())
    response = client.get(LOGIN_URL)
    assert response.status_code == 302
    assert response["Location"] == "/"


def test_usr04_logout_requires_post(client: Client) -> None:
    client.force_login(UserFactory.create())

    assert client.get(LOGOUT_URL).status_code == 405
    assert is_logged_in(client)

    response = client.post(LOGOUT_URL)
    assert response.status_code == 302
    assert response["Location"] == LOGIN_URL
    assert not is_logged_in(client)


def test_usr04_user_menu_logs_out_through_new_url(client: Client) -> None:
    client.force_login(UserFactory.create())
    html = client.get("/").content.decode()
    assert f'action="{LOGOUT_URL}"' in html


def test_usr04_admin_keeps_its_own_login(client: Client) -> None:
    response = client.get("/admin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")


def test_usr04_activation_lands_on_login(client: Client) -> None:
    """T30: after activating, the user is sent to the application's login."""
    user: User = UserFactory.create(password=None)
    path = activation_url(user).removeprefix(settings.SITE_URL)
    new_password = "Montaña-Azul-2026"
    response = client.post(
        path, {"new_password1": new_password, "new_password2": new_password}, follow=True
    )
    assert response.redirect_chain[-1][0] == LOGIN_URL
    assert "Su cuenta está activa" in response.content.decode()
