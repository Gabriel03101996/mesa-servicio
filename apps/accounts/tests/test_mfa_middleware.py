"""USR-04 (part 3): before the second factor, only enrollment, verification and logout."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver
from django.urls.resolvers import RoutePattern

from apps.accounts.middleware import ALLOWED_URL_NAMES
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import login_verified, make_totp_device
from apps.contracts.tests.factories import EntityFactory
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

PASSWORD = "clave-segura-12345"  # UserFactory's password
SETUP_URL = "/ingresar/mfa/configurar/"
VERIFY_URL = "/ingresar/mfa/verificar/"


def log_in(client: Client, user: Any) -> None:
    response = client.post("/ingresar/", {"username": user.email, "password": PASSWORD})
    assert response.status_code == 302


def make_user(role: Role | None) -> Any:
    if role is None:
        return UserFactory.create(role="", is_superuser=True, is_staff=True)
    user = UserFactory.create(role=role, is_staff=role in (Role.ADMINISTRADOR, Role.COORDINADOR))
    if role == Role.CONSULTA:
        user.consult_entities.add(EntityFactory.create())
    return user


def _fill(route: str) -> str:
    """A concrete path for a route: every converter gets a plausible value."""
    return re.sub(r"<(?:(\w+):)?\w+>", lambda m: "1" if m.group(1) == "int" else "x", route)


def _walk(patterns: list[Any], prefix: str = "", ns: str = "") -> Iterator[tuple[str, str]]:
    for item in patterns:
        if not isinstance(item.pattern, RoutePattern):
            continue  # regex routes (a few admin ones): covered by their RoutePattern siblings
        route = prefix + str(item.pattern)
        if isinstance(item, URLResolver):
            sub_ns = f"{ns}{item.namespace}:" if item.namespace else ns
            yield from _walk(item.url_patterns, route, sub_ns)
        elif isinstance(item, URLPattern) and item.name:
            yield f"{ns}{item.name}", "/" + _fill(route)


def all_named_paths() -> list[tuple[str, str]]:
    """Every named route of the project, MFA pages and logout excluded."""
    routes = _walk(get_resolver().url_patterns)
    return sorted({(name, path) for name, path in routes if name not in ALLOWED_URL_NAMES})


@pytest.mark.parametrize("role", [Role.ADMINISTRADOR, Role.COORDINADOR, None], ids=str)
def test_usr04_admin_coordinator_and_superuser_without_mfa_go_to_enrollment(
    client: Client, role: Role | None
) -> None:
    user = make_user(role)
    log_in(client, user)

    response = client.get("/")

    assert response.status_code == 302
    assert response["Location"] == SETUP_URL
    assert client.get(SETUP_URL).status_code == 200


@pytest.mark.parametrize("role", [Role.AGENTE, Role.SOLICITANTE, Role.CONSULTA], ids=str)
def test_usr04_other_roles_are_not_asked_for_mfa(client: Client, role: Role) -> None:
    user = make_user(role)
    log_in(client, user)

    assert client.get("/").status_code == 200
    # The MFA pages send them on instead of offering an enrollment.
    assert client.get(SETUP_URL)["Location"] == "/"
    assert client.get(VERIFY_URL)["Location"] == "/"


def test_usr04_enrolled_user_goes_to_verification_with_next(client: Client) -> None:
    user = make_user(Role.ADMINISTRADOR)
    make_totp_device(user)
    log_in(client, user)

    response = client.get("/administracion/usuarios/?q=ana")

    assert response.status_code == 302
    assert response["Location"] == f"{VERIFY_URL}?next=%2Fadministracion%2Fusuarios%2F%3Fq%3Dana"


@pytest.mark.parametrize("enrolled", [False, True], ids=["sin-enrolar", "enrolado"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_usr04_no_other_page_before_verifying(client: Client, enrolled: bool, method: str) -> None:
    """Every named route of the project (application and /admin/) redirects to the MFA page."""
    user = make_user(Role.ADMINISTRADOR)
    if enrolled:
        make_totp_device(user)
    log_in(client, user)
    target = VERIFY_URL if enrolled else SETUP_URL
    paths = all_named_paths()
    assert len(paths) > 20  # the walk found the project's routes, admin included
    assert any(path.startswith("/admin/") for _name, path in paths)

    wrong = []
    for name, path in paths:
        response = getattr(client, method)(path)
        if response.status_code != 302 or not response["Location"].startswith(target):
            wrong.append((name, path, response.status_code))

    assert wrong == []


def test_usr04_unknown_path_also_redirects(client: Client) -> None:
    log_in(client, make_user(Role.COORDINADOR))
    assert client.get("/no-existe/")["Location"].startswith(SETUP_URL)


def test_usr04_logout_is_allowed_before_verifying(client: Client) -> None:
    log_in(client, make_user(Role.ADMINISTRADOR))

    response = client.post("/salir/")

    assert response.status_code == 302
    assert response["Location"] == "/ingresar/"
    assert client.get("/")["Location"].startswith("/ingresar/")


def test_usr04_htmx_request_gets_hx_redirect(client: Client) -> None:
    log_in(client, make_user(Role.ADMINISTRADOR))

    response = client.get("/administracion/usuarios/", headers={"HX-Request": "true"})

    assert response.status_code == 204
    assert response["HX-Redirect"].startswith(SETUP_URL)


def test_usr04_unverified_session_shows_no_menus(client: Client) -> None:
    log_in(client, make_user(Role.ADMINISTRADOR))

    body = client.get(SETUP_URL).content.decode()

    assert "barra-lateral" not in body
    assert 'role="search"' not in body
    assert "Cerrar sesión" in body  # the MFA page's own logout


def test_usr04_verified_session_passes(client: Client) -> None:
    login_verified(client, make_user(Role.ADMINISTRADOR))
    assert client.get("/administracion/usuarios/").status_code == 200


def test_usr04_admin_panel_requires_otp_when_setting_is_true(client: Client, settings: Any) -> None:
    settings.ADMIN_REQUIRE_OTP = True
    superuser = make_user(None)
    client.post("/admin/login/", {"username": superuser.email, "password": PASSWORD})

    response = client.get("/admin/")

    assert response.status_code == 302
    assert response["Location"].startswith(SETUP_URL)


def test_usr04_admin_panel_open_without_otp_when_setting_is_false(
    client: Client, settings: Any
) -> None:
    settings.ADMIN_REQUIRE_OTP = False
    superuser = make_user(None)
    client.post("/admin/login/", {"username": superuser.email, "password": PASSWORD})

    assert client.get("/admin/").status_code == 200
    # The application itself still asks a superuser for the second factor.
    assert client.get("/")["Location"] == SETUP_URL


def test_usr04_admin_site_refuses_unverified_user_even_without_the_middleware(
    rf: Any, settings: Any
) -> None:
    from django.contrib import admin

    settings.ADMIN_REQUIRE_OTP = True
    request = rf.get("/admin/")
    request.user = make_user(None)
    request.user.is_verified = lambda: False

    assert admin.site.has_permission(request) is False
    request.user.is_verified = lambda: True
    assert admin.site.has_permission(request) is True


def test_usr04_admin_panel_with_verified_session(client: Client) -> None:
    login_verified(client, make_user(None))
    assert client.get("/admin/").status_code == 200
