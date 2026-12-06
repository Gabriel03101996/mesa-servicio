from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.core.handlers.exception import response_for_exception
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.test import RequestFactory
from django.views import View

from apps.core.permissions import (
    PermissionRequiredMixin,
    Role,
    can,
    ensure_can,
    has_role,
    permission_required,
    register_rule,
)

pytestmark = pytest.mark.django_db


def test_fnd04_can_denies_by_default(make_user: Any) -> None:
    assert can(make_user(), "tickets.view") is False


def test_fnd04_anonymous_and_inactive_always_denied(make_user: Any) -> None:
    register_rule("tickets.view", lambda user, obj: True)
    assert can(AnonymousUser(), "tickets.view") is False
    assert can(make_user(is_active=False), "tickets.view") is False


def test_fnd04_superuser_allowed(make_user: Any) -> None:
    admin = make_user(is_superuser=True)
    assert can(admin, "anything.at_all") is True
    register_rule("tickets.view", lambda user, obj: False)
    assert can(admin, "tickets.view") is True
    assert can(make_user(is_superuser=True, is_active=False), "tickets.view") is False


def test_fnd04_usr02_has_role_with_and_without_the_role(make_user: Any) -> None:
    from django.contrib.auth import get_user_model

    agent = make_user(role=Role.AGENTE)
    assert has_role(agent, Role.AGENTE) is True
    assert has_role(agent, Role.COORDINADOR, Role.AGENTE) is True
    assert has_role(agent, Role.ADMINISTRADOR) is False
    assert has_role(make_user(role=Role.CONSULTA), Role.AGENTE) is False
    # Without a role: a superuser (the only saved case) and an unsaved instance.
    assert has_role(make_user(is_superuser=True), Role.AGENTE) is False
    assert has_role(get_user_model()(email="x@example.com", role=""), *Role) is False
    assert has_role(agent) is False
    assert has_role(AnonymousUser(), Role.AGENTE) is False
    assert has_role(make_user(role=Role.AGENTE, is_active=False), Role.AGENTE) is False


def test_fnd04_object_rule_example(make_user: Any) -> None:
    register_rule("tickets.edit", lambda user, obj: obj is not None and obj.owner_id == user.pk)
    user, other = make_user(), make_user()
    assert can(user, "tickets.edit", SimpleNamespace(owner_id=user.pk)) is True
    assert can(user, "tickets.edit", SimpleNamespace(owner_id=other.pk)) is False
    assert can(user, "tickets.edit") is False


def test_fnd04_ensure_can_raises_permission_denied(make_user: Any) -> None:
    user = make_user()
    with pytest.raises(PermissionDenied):
        ensure_can(user, "tickets.view")
    register_rule("tickets.view", lambda u, obj: True)
    ensure_can(user, "tickets.view")


def test_fnd04_register_rule_duplicate_rejected() -> None:
    register_rule("tickets.view", lambda u, obj: True)
    with pytest.raises(ImproperlyConfigured):
        register_rule("tickets.view", lambda u, obj: False)


def _respond(view: Callable[..., HttpResponseBase], request: HttpRequest) -> HttpResponseBase:
    """Run a view the way Django's handler does: PermissionDenied becomes a 403 response."""
    try:
        return view(request)
    except PermissionDenied as exc:
        return response_for_exception(request, exc)


def _request(user: Any) -> HttpRequest:
    request = RequestFactory().get("/x/")
    request.user = user
    return request


def test_fnd04_decorator_returns_403(make_user: Any) -> None:
    @permission_required("tickets.view")
    def view(request: HttpRequest) -> HttpResponse:
        return HttpResponse("ok")

    assert _respond(view, _request(make_user())).status_code == 403
    register_rule("tickets.view", lambda u, obj: True)
    assert _respond(view, _request(make_user())).status_code == 200


def test_fnd04_mixin_returns_403(make_user: Any) -> None:
    class Demo(PermissionRequiredMixin, View):
        permission_action = "tickets.view"

        def get(self, request: HttpRequest) -> HttpResponse:
            return HttpResponse("ok")

    view = Demo.as_view()
    assert _respond(view, _request(make_user())).status_code == 403
    register_rule("tickets.view", lambda u, obj: True)
    assert _respond(view, _request(make_user())).status_code == 200


def test_fnd04_mixin_requires_action() -> None:
    class Demo(PermissionRequiredMixin, View):
        pass

    with pytest.raises(ImproperlyConfigured):
        Demo.as_view()(_request(AnonymousUser()))


def test_fnd04_usr02_has_role_reads_role_without_queries(
    make_user: Any, role_groups: Any, django_assert_num_queries: Any
) -> None:
    """has_role reads User.role: no query, and the groups are not consulted."""
    user = make_user(role=Role.AGENTE)
    user.groups.add(role_groups[Role.ADMINISTRADOR])  # a stray group does not grant the role
    user = type(user).objects.get(pk=user.pk)  # fresh instance
    with django_assert_num_queries(0):
        assert has_role(user, Role.AGENTE) is True
        assert has_role(user, Role.ADMINISTRADOR, Role.CONSULTA) is False
