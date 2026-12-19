"""Views of the accounts app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from base64 import b32encode
from typing import Any, cast
from urllib.parse import urlencode

import segno
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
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
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from django.views.generic import FormView, UpdateView

from apps.core.exceptions import DomainError
from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import (
    PermissionRequiredMixin,
    can,
    permission_required,
    requires_mfa,
)

from .forms import (
    INVALID_MFA_CODE_MESSAGE,
    ActivationForm,
    DeactivateUserForm,
    LoginForm,
    MFASetupForm,
    MFAVerifyForm,
    PasswordResetRequestForm,
    PasswordResetSetForm,
    ProfileNotificationsForm,
    UserFilterForm,
    UserForm,
)
from .lockout import lockout_response
from .models import User
from .rules import (
    CREATE_USER,
    DEACTIVATE_USER,
    EDIT_OWN_PROFILE,
    EDIT_USER,
    LIST_USERS,
    RESET_MFA,
)
from .selectors import has_confirmed_mfa, list_users, user_from_uidb64
from .services import (
    activate_user,
    confirm_mfa_enrollment,
    create_user,
    deactivate_user,
    is_locked_out,
    reactivate_user,
    record_failed_code,
    request_password_reset,
    resend_activation,
    reset_mfa,
    reset_password,
    set_email_notifications,
    start_mfa_enrollment,
    update_user,
    verify_mfa,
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
    partial = _is_partial_htmx(request)
    params = form.query_params()
    context = {
        "form": form,
        "page_obj": page_obj,
        "users": page_obj.object_list,
        "filter_query": urlencode(params),
        "has_filters": bool(params),  # "Limpiar filtros" in the filter row
        "clear_url": reverse("accounts:user_list"),
        "partial": partial,
        # USR-01, USR-02: the Coordinador sees the list without these actions (spec 3).
        "can_create": can(request.user, CREATE_USER),
        "can_edit": can(request.user, EDIT_USER),
        "can_deactivate": can(request.user, DEACTIVATE_USER),  # USR-03
    }
    template = "accounts/_user_table.html" if partial else "accounts/user_list.html"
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
            # USR-04: another user's MFA, once enrolled (never one's own nor a superuser's).
            can_reset_mfa=can(self.request.user, RESET_MFA, self.object)
            and has_confirmed_mfa(self.object),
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


# --- MFA TOTP (USR-04) -----------------------------------------------------------------------
# Session key of the backup codes between the confirmation and the page that shows them once.
BACKUP_CODES_SESSION_KEY = "mfa_backup_codes"
NEXT_SESSION_KEY = "mfa_next"


def _mfa_next(request: HttpRequest) -> str:
    """Where to go after the second factor: a local ``next`` or LOGIN_REDIRECT_URL."""
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return resolve_url(settings.LOGIN_REDIRECT_URL)


def _locked_out(request: HttpRequest, user: User) -> HttpResponse:
    """USR-04: the account is locked (T34): close the session and show the login page with
    the lockout message, as a 429 (the same answer as a locked password login)."""
    email = user.email
    logout(request)
    response = TemplateResponse(
        request, "accounts/login.html", {"form": LoginForm(request, initial={"username": email})}
    )
    response.render()
    return lockout_response(request, response)


def _secret_for_humans(key: bytes) -> str:
    """The TOTP secret in base32, in groups of 4, to type it by hand into the app."""
    secret = b32encode(key).decode().rstrip("=")
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


@never_cache
@login_required
@sensitive_post_parameters("token")
def mfa_setup(request: HttpRequest) -> HttpResponse:
    """USR-04: scan the QR (or type the secret) and confirm with a code.

    On success the 10 backup codes go to the session and the next page shows them once.
    """
    user = cast(User, request.user)
    if not requires_mfa(user):
        return redirect(_mfa_next(request))  # other roles do not use a second factor
    if has_confirmed_mfa(user):
        return redirect(f"{resolve_url('mfa_verify')}?{urlencode({'next': _mfa_next(request)})}")
    if is_locked_out(user, request):
        return _locked_out(request, user)
    form = MFASetupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        codes = confirm_mfa_enrollment(user, form.cleaned_data["token"], request)
        if codes is not None:
            request.session[BACKUP_CODES_SESSION_KEY] = codes
            request.session[NEXT_SESSION_KEY] = _mfa_next(request)
            return redirect("mfa_backup_codes")
        if record_failed_code(user, request):
            return _locked_out(request, user)
        form.add_error("token", INVALID_MFA_CODE_MESSAGE)
    device = start_mfa_enrollment(user)
    qr = segno.make(device.config_url, error="m")
    context = {
        "form": form,
        # segno builds the SVG from the otpauth URL only: no user-supplied markup.
        "qr_svg": mark_safe(qr.svg_inline(scale=5, title=_("Código QR para la Mesa de servicio"))),  # noqa: S308
        "secret": _secret_for_humans(device.bin_key),
        "next": request.POST.get("next") or request.GET.get("next") or "",
    }
    return TemplateResponse(request, "accounts/mfa_setup.html", context)


@never_cache
@login_required
def mfa_backup_codes(request: HttpRequest) -> HttpResponse:
    """USR-04: the 10 backup codes, shown only once (they leave the session here)."""
    codes = request.session.pop(BACKUP_CODES_SESSION_KEY, None)
    next_url = request.session.pop(NEXT_SESSION_KEY, None) or resolve_url(
        settings.LOGIN_REDIRECT_URL
    )
    if not codes:
        return redirect(next_url)
    return render(request, "accounts/mfa_backup_codes.html", {"codes": codes, "next": next_url})


@never_cache
@login_required
@sensitive_post_parameters("token")
def mfa_verify(request: HttpRequest) -> HttpResponse:
    """USR-04: second step of the login: a 6-digit code or a backup code.

    Each wrong code counts for the lockout of T34; at the 5th the session is closed.
    """
    user = cast(User, request.user)
    if user.is_verified() or not requires_mfa(user):  # type: ignore[attr-defined]
        return redirect(_mfa_next(request))
    if not has_confirmed_mfa(user):
        return redirect(f"{resolve_url('mfa_setup')}?{urlencode({'next': _mfa_next(request)})}")
    if is_locked_out(user, request):
        return _locked_out(request, user)
    form = MFAVerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if verify_mfa(user, form.cleaned_data["token"], request):
            return redirect(_mfa_next(request))
        if record_failed_code(user, request):
            return _locked_out(request, user)
        form.add_error("token", INVALID_MFA_CODE_MESSAGE)
    context = {"form": form, "next": request.POST.get("next") or request.GET.get("next") or ""}
    return TemplateResponse(request, "accounts/mfa_verify.html", context)


@login_required
@permission_required(RESET_MFA)
def user_reset_mfa(request: HttpRequest, pk: int) -> HttpResponse:
    """USR-04: an Administrador forces another user to enroll MFA again (confirmation page)."""
    target = get_object_or_404(User, pk=pk)
    if request.method == "POST":
        reset_mfa(target, by=request.user, request=request)  # type: ignore[arg-type]
        messages.success(
            request,
            _(
                "Se restableció la verificación en dos pasos. "
                "%(name)s deberá configurarla de nuevo al ingresar."
            )
            % {"name": target.full_name},
        )
        return redirect("accounts:user_edit", pk=target.pk)
    return render(request, "accounts/user_reset_mfa.html", {"target": target})


@login_required
@permission_required(EDIT_OWN_PROFILE)
def profile(request: HttpRequest) -> HttpResponse:
    """NOT-01 "Mi perfil": the user's data (read only) and the email notifications switch."""
    user = cast(User, request.user)
    if request.method == "POST":
        form = ProfileNotificationsForm(request.POST)
        if form.is_valid():
            set_email_notifications(user, form.cleaned_data["email_notifications"])
            messages.success(request, _("Guardado"))
            return redirect("profile")
    else:
        form = ProfileNotificationsForm(initial={"email_notifications": user.email_notifications})
    return render(request, "accounts/profile.html", {"form": form})
