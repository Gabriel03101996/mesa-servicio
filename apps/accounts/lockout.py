"""USR-04: integration with django-axes (lockout after 5 failed logins, for 15 minutes).

The settings in ``config/settings/base.py`` point axes at the callables below. Nothing here
decides who is locked out (axes does) or what is audited (``services.record_lockout``).
"""

from __future__ import annotations

from typing import Any

from axes.helpers import get_username_from_data
from django.core.exceptions import NON_FIELD_ERRORS
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import UserManager
from apps.accounts.services import complete_login, record_lockout
from apps.core.permissions import requires_mfa

# USR-04: the same text whether or not the email has an account.
LOCKOUT_MESSAGE = _("Demasiados intentos. Intente de nuevo en 15 minutos.")


def lockout_username(request: HttpRequest, credentials: dict[str, Any] | None = None) -> str | None:
    """The lockout key: the email, lower-cased like the stored one (USR-01).

    The application's LoginForm already normalizes it, but ``/admin/login/`` does not, so
    ``ANA@X.CO`` and ``ana@x.co`` must count as the same user here. ``None`` for an empty
    username, so axes records nothing for it.
    """
    raw = get_username_from_data(credentials) if credentials else None
    if raw is None:
        raw = get_username_from_data(request.POST)
    return UserManager.normalize_email(raw) or None


def lockout_response(
    request: HttpRequest,
    original_response: HttpResponse | None = None,
    credentials: dict[str, Any] | None = None,
) -> HttpResponse:
    """The login page again, with the lockout message in place of the form errors, as 429.

    Works for both ``/ingresar/`` and ``/admin/login/``: each returns a TemplateResponse
    whose context has the bound ``form``, and both templates show its non-field errors.
    """
    context = getattr(original_response, "context_data", None) or {}
    form = context.get("form")
    template = getattr(original_response, "template_name", None)
    if form is None or template is None:
        return HttpResponse(LOCKOUT_MESSAGE, status=429, content_type="text/plain; charset=utf-8")
    form.errors.clear()  # never hint whether the password or the email was right
    form.errors[NON_FIELD_ERRORS] = form.error_class([LOCKOUT_MESSAGE], error_class="nonfield")
    response = TemplateResponse(request, template, context, status=429)
    response.render()
    return response


def on_user_locked_out(
    sender: Any, request: HttpRequest, username: str | None, **kwargs: Any
) -> None:
    """Receiver of ``axes.signals.user_locked_out``: audit the moment an account is locked.

    axes also sends the signal for every attempt on an account already locked; only the
    attempt that reached the limit has ``axes_failures_since_start`` set, so the lockout is
    audited once.
    """
    if getattr(request, "axes_failures_since_start", None) is None or not username:
        return
    record_lockout(username, request=request)


def on_user_logged_in(sender: Any, request: HttpRequest, user: Any, **kwargs: Any) -> None:
    """Receiver of ``user_logged_in``: a correct password resets the failure counter only for
    users without MFA; for the others ``services.verify_mfa`` resets it after the second
    factor, so wrong codes keep counting (USR-04)."""
    if not requires_mfa(user):
        complete_login(user)
