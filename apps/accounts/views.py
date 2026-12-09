"""Views of the accounts app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import (
    INTERNAL_RESET_SESSION_TOKEN,
    LoginView,
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render, resolve_url
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from django.views.generic import FormView, UpdateView

from apps.core.exceptions import DomainError
from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, permission_required

from .forms import (
    ActivationForm,
    DeactivateUserForm,
    LoginForm,
    PasswordResetRequestForm,
    PasswordResetSetForm,
    UserFilterForm,
    UserForm,
)
from .models import User
from .rules import CREATE_USER, DEACTIVATE_USER, EDIT_USER, LIST_USERS
from .selectors import list_users, user_from_uidb64
from .services import (
    activate_user,
    create_user,
    deactivate_user,
    reactivate_user,
    request_password_reset,
    resend_activation,
    reset_password,
    update_user,
)
from .tokens import activation_token_generator, password_reset_token_generator

USERS_PER_PAGE = 25  # USR-06


def _is_partial_htmx(request: HttpRequest) -> bool:
    """htmx swap of the table only; a history restore needs the full page."""
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


@login_required
@permission_required(LIST_USERS)
def user_list(request: HttpRequest) -> HttpResponse:
    """USR-06: user list with search, filters (role, status, entity) and 25 per page."""
    form = UserFilterForm(request.GET)
    form.is_valid()  # invalid values are ignored, not reported (UserFilterForm.filters)
    page_obj = Paginator(list_users(**form.filters()), USERS_PER_PAGE).get_page(
        request.GET.get("page")
    )
    context = {
        "form": form,
        "page_obj": page_obj,
        "users": page_obj.object_list,
        "filter_query": urlencode(form.query_params()),
        # USR-01, USR-02: the Coordinador sees the list without these actions (spec 3).
        "can_create": can(request.user, CREATE_USER),
        "can_edit": can(request.user, EDIT_USER),
        "can_deactivate": can(request.user, DEACTIVATE_USER),  # USR-03
    }
    template = (
        "accounts/_user_table.html" if _is_partial_htmx(request) else "accounts/user_list.html"
    )
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


def _form_with_service_errors(form: UserForm, exc: ValidationError) -> None:
    """Show a service ValidationError (e.g. a duplicate email) in the form, keeping its data."""
    form.add_error(None, exc)


@method_decorator(login_required, name="dispatch")
class UserCreateView(PermissionRequiredMixin, DomainErrorFormMixin, FormView):
    """USR-01: the Administrador creates a user; it receives an activation link."""

    permission_action = CREATE_USER
    form_class = UserForm
    template_name = "accounts/user_form.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        return super().get_context_data(is_new=True, **kwargs)

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = User()
        return kwargs

    def form_valid(self, form: UserForm) -> HttpResponse:
        try:
            user = create_user(**form.service_kwargs(), by=self.request.user)  # type: ignore[arg-type]
        except ValidationError as exc:
            _form_with_service_errors(form, exc)
            return self.form_invalid(form)
        messages.success(
            self.request,
            _("Usuario creado. Se envió el enlace de activación a %(email)s.")
            % {"email": user.email},
        )
        return redirect("accounts:user_list")


@method_decorator(login_required, name="dispatch")
class UserEditView(PermissionRequiredMixin, DomainErrorFormMixin, UpdateView):
    """USR-02: the Administrador edits name, phone, email, role and entities."""

    permission_action = EDIT_USER
    model = User
    form_class = UserForm
    template_name = "accounts/user_form.html"
    context_object_name = "edited_user"  # "user" is the logged-in user in templates

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        return super().get_context_data(
            is_new=False,
            can_deactivate=can(self.request.user, DEACTIVATE_USER),  # USR-03
            **kwargs,
        )

    def form_valid(self, form: Any) -> HttpResponse:
        form = cast(UserForm, form)  # form_class is UserForm; the stubs type it as ModelForm
        try:
            update_user(self.object, by=self.request.user, **form.service_kwargs())  # type: ignore[arg-type]
        except ValidationError as exc:
            _form_with_service_errors(form, exc)
            return self.form_invalid(form)
        messages.success(self.request, _("Guardado."))
        return redirect("accounts:user_list")


user_create = UserCreateView.as_view()
user_edit = UserEditView.as_view()


@login_required
@require_POST
@permission_required(EDIT_USER)
def user_resend_activation(request: HttpRequest, pk: int) -> HttpResponse:
    """USR-01: a new activation link for a user still pending activation."""
    user = resend_activation(get_object_or_404(User, pk=pk), by=request.user)  # type: ignore[arg-type]
    messages.success(
        request,
        _("Se envió un nuevo enlace de activación a %(email)s.") % {"email": user.email},
    )
    return redirect("accounts:user_list")


# USR-03: where a deactivation or reactivation returns without htmx. A fixed choice, never a
# URL taken from the request, so it cannot become an open redirect.
NEXT_EDIT = "edit"
NEXT_LIST = "list"


def _next_choice(request: HttpRequest) -> str:
    value = request.POST.get("next") or request.GET.get("next")
    return NEXT_EDIT if value == NEXT_EDIT else NEXT_LIST


def _row_response(request: HttpRequest, user: User, template: str, **extra: Any) -> HttpResponse:
    """An htmx fragment that replaces the whole row of ``user`` in the user table (USR-03).

    The forms in the row target its error slot, where DomainErrorMiddleware's 422 message
    lands; a successful response retargets the row itself.
    """
    context = {
        "u": user,
        "can_edit": can(request.user, EDIT_USER),
        "can_deactivate": can(request.user, DEACTIVATE_USER),
        **extra,
    }
    response = render(request, template, context)
    response["HX-Retarget"] = f"#usuario-{user.pk}"
    response["HX-Reswap"] = "outerHTML"
    patch_vary_headers(response, ["HX-Request"])
    return response


def _after_status_change(request: HttpRequest, user: User, message: str) -> HttpResponse:
    if _is_partial_htmx(request):
        return _row_response(request, user, "accounts/_user_row.html")
    messages.success(request, message)
    if _next_choice(request) == NEXT_EDIT:
        return redirect("accounts:user_edit", pk=user.pk)
    return redirect("accounts:user_list")


@login_required
@permission_required(LIST_USERS)
def user_row(request: HttpRequest, pk: int) -> HttpResponse:
    """USR-03: one row of the user table; "Cancelar" of the htmx confirmation restores it."""
    return _row_response(request, get_object_or_404(User, pk=pk), "accounts/_user_row.html")


@login_required
@permission_required(DEACTIVATE_USER)
def user_deactivate(request: HttpRequest, pk: int) -> HttpResponse:
    """USR-03: confirm with the user's name and an optional reason, then deactivate.

    Without JavaScript the confirmation is a page; with htmx it replaces the user's row.
    """
    target = get_object_or_404(User, pk=pk)
    # Bound on every POST, even one without fields: ``request.POST or None`` would treat an
    # empty POST as a GET and show the confirmation again without calling the service.
    form = DeactivateUserForm(request.POST if request.method == "POST" else None)
    context = {"target": target, "form": form, "next": _next_choice(request)}
    if request.method == "POST" and form.is_valid():
        try:
            user = deactivate_user(target, by=request.user, reason=form.cleaned_data["reason"])  # type: ignore[arg-type]
        except DomainError as exc:
            if request.headers.get("HX-Request") == "true":
                raise  # DomainErrorMiddleware: 422 message in the row's error slot
            # Spec 12.1: without htmx the business message goes in the form.
            form.add_error(None, exc.user_message)
            return render(request, "accounts/user_deactivate.html", context, status=exc.http_status)
        return _after_status_change(request, user, _("Usuario desactivado."))
    if _is_partial_htmx(request):
        return _row_response(request, target, "accounts/_user_deactivate_row.html", **context)
    return render(request, "accounts/user_deactivate.html", context)


@login_required
@require_POST
@permission_required(DEACTIVATE_USER)
def user_reactivate(request: HttpRequest, pk: int) -> HttpResponse:
    """USR-03: reactivate without confirmation (it is reversible, spec 6.1.6)."""
    user = reactivate_user(get_object_or_404(User, pk=pk), by=request.user)  # type: ignore[arg-type]
    return _after_status_change(request, user, _("Usuario reactivado."))


@never_cache
@sensitive_post_parameters("new_password1", "new_password2")
def activate(request: HttpRequest, uidb64: str, token: str) -> HttpResponse:
    """USR-01: the new user chooses a password through the emailed link (valid 48 h, once).

    An unknown user, a tampered, expired or used link and a deactivated user all get the same
    page, so the response never tells whether an email address has an account.
    """
    user = user_from_uidb64(uidb64)
    if user is None or not activation_token_generator.check_token(user, token):
        return render(request, "accounts/activate_invalid.html")
    form = ActivationForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        activate_user(user, form.cleaned_data["new_password1"])
        messages.success(
            request,
            _("Su cuenta está activa. Ya puede iniciar sesión con su correo y su contraseña."),
        )
        return HttpResponseRedirect(resolve_url(settings.LOGIN_URL))
    return render(request, "accounts/activate.html", {"form": form, "activated_user": user})


class SignInView(LoginView):
    """USR-04: the application's own login for every role (``/admin/`` keeps its own).

    ``next`` is followed only when it points to this site (Django's
    ``url_has_allowed_host_and_scheme``); otherwise the user lands on LOGIN_REDIRECT_URL.
    """

    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


# USR-04: Django 5 logs out only by POST (a GET gets 405); then LOGOUT_REDIRECT_URL.
sign_out = LogoutView.as_view()


class PasswordResetRequestView(PasswordResetView):
    """USR-05: ask for a reset link. The answer is the same whether or not the email has an
    account, is deactivated or pending activation; the email is sent by a Celery task, never
    inside this request (``PasswordResetForm.save`` is not used)."""

    template_name = "accounts/password_reset_form.html"
    form_class = PasswordResetRequestForm  # type: ignore[assignment]

    def form_valid(self, form: Any) -> HttpResponse:
        request_password_reset(form.cleaned_data["email"], request=self.request)
        return HttpResponseRedirect(self.get_success_url())


class PasswordResetSentView(PasswordResetDoneView):
    """USR-05: "if the email has an account, a link was sent"."""

    template_name = "accounts/password_reset_done.html"


class PasswordResetSetView(PasswordResetConfirmView):
    """USR-05: choose a new password through the emailed link (valid 1 h, single use).

    Django moves the token from the URL to the session (``set-password``) so it does not leak
    through the Referer header. An unknown user, a tampered, expired or used link and a
    deactivated user all get the same "invalid link" page.
    """

    template_name = "accounts/password_reset_confirm.html"
    form_class = PasswordResetSetForm
    token_generator = password_reset_token_generator

    def form_valid(self, form: Any) -> HttpResponse:
        # The form is only shown and posted for a valid link, so ``self.user`` is set.
        user = cast(User, self.user)
        token = self.request.session.get(INTERNAL_RESET_SESSION_TOKEN, "")
        reset_password(user, token, form.cleaned_data["new_password1"], request=self.request)
        del self.request.session[INTERNAL_RESET_SESSION_TOKEN]
        return HttpResponseRedirect(self.get_success_url())


class PasswordResetDoneSetView(PasswordResetCompleteView):
    """USR-05: the password changed; link to the login page."""

    template_name = "accounts/password_reset_complete.html"


password_reset = PasswordResetRequestView.as_view()
password_reset_done = PasswordResetSentView.as_view()
password_reset_confirm = PasswordResetSetView.as_view()
password_reset_complete = PasswordResetDoneSetView.as_view()
