"""URLconf used only by test_exceptions.py."""

from typing import Any

from django import forms
from django.http import HttpRequest, HttpResponse
from django.urls import path
from django.views.generic import FormView

from apps.core.exceptions import (
    BusinessRuleViolation,
    ConcurrencyConflict,
    DomainError,
    ExternalServiceError,
    InvalidTransition,
)
from apps.core.mixins import DomainErrorFormMixin

INTERNAL = "psycopg boom 10.0.0.5"


def _raiser(exc: Exception) -> Any:
    def view(request: HttpRequest) -> HttpResponse:
        raise exc

    return view


class _Form(forms.Form):
    name = forms.CharField(required=False)


class FormWithHook(DomainErrorFormMixin, FormView):
    form_class = _Form

    def form_valid(self, form: forms.Form) -> HttpResponse:
        raise DomainError("No se puede guardar.")

    def form_invalid(self, form: forms.Form) -> HttpResponse:
        errors = " ".join(str(e) for e in form.non_field_errors())
        return HttpResponse(f"FORM:{form.data.get('name')}:{errors}", status=200)


def _crash(request: HttpRequest) -> HttpResponse:
    raise RuntimeError("boom")


urlpatterns = [
    path("domain/", _raiser(DomainError())),
    path("transition/", _raiser(InvalidTransition("No se puede pasar de Cerrado a En progreso."))),
    path("conflict/", _raiser(ConcurrencyConflict())),
    path(
        "rule/",
        _raiser(
            BusinessRuleViolation(
                "Tiene tickets abiertos.", action_url="/staff/1/", action_label="Ver tickets"
            )
        ),
    ),
    path("rule-external/", _raiser(BusinessRuleViolation(action_url="https://evil.example/x"))),
    path("external/", _raiser(ExternalServiceError())),
    path(
        "leak/",
        _raiser(DomainError(code="secret_internal_code_42")),
    ),
    path("crash/", _crash),
    path("form/", FormWithHook.as_view()),
]
