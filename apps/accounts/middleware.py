"""USR-04: nothing but the MFA pages and logout before the second factor is verified.

Runs after django-otp's ``OTPMiddleware`` (which installs ``request.user.is_verified()``).
Who must verify is decided by ``apps.core.permissions.requires_mfa`` (Administrador,
Coordinador and superusers); every other role passes untouched. Under ``/admin/`` the
setting ``ADMIN_REQUIRE_OTP`` decides instead, for every user.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import NoReverseMatch, Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme

from apps.accounts.admin_site import is_verified
from apps.accounts.selectors import has_confirmed_mfa
from apps.core.permissions import requires_mfa

# Named routes an unverified session may open (spec: enrollment, verification and logout).
ALLOWED_URL_NAMES: frozenset[str] = frozenset(
    {"mfa_setup", "mfa_backup_codes", "mfa_verify", "logout", "admin:logout"}
)


def _is_admin_path(request: HttpRequest) -> bool:
    try:
        admin_root = reverse("admin:index")
    except NoReverseMatch:  # a URLconf without the admin (some tests)
        return False
    return request.path_info.startswith(admin_root)


def must_verify(request: HttpRequest) -> bool:
    """True if this request needs a verified second factor that the session does not have."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    if is_verified(user):
        return False
    if _is_admin_path(request):
        return bool(settings.ADMIN_REQUIRE_OTP)
    return requires_mfa(user)


def _is_allowed(request: HttpRequest) -> bool:
    static_url = "/" + settings.STATIC_URL.lstrip("/")
    if request.path_info.startswith(static_url):
        return True
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    return match.view_name in ALLOWED_URL_NAMES


def _safe_next(request: HttpRequest) -> str:
    """The page to return to after verifying: only a GET to a local path."""
    if request.method != "GET":
        return ""
    target = request.get_full_path()
    if url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return ""


def mfa_redirect_url(request: HttpRequest) -> str:
    """Verification if the user already enrolled, enrollment otherwise; with ``next``."""
    name = "mfa_verify" if has_confirmed_mfa(request.user) else "mfa_setup"  # type: ignore[arg-type]
    url = reverse(name)
    target = _safe_next(request)
    if target and target != settings.LOGIN_REDIRECT_URL:
        url += "?" + urlencode({"next": target})
    return url


class MFARequiredMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        pending = must_verify(request)
        request.mfa_pending = pending  # type: ignore[attr-defined]  # base.html hides the menus
        if pending and not _is_allowed(request):
            url = mfa_redirect_url(request)
            if request.headers.get("HX-Request") == "true":
                # htmx would swap a redirected page into a fragment: send the whole page there.
                response = HttpResponse(status=204)
                response["HX-Redirect"] = url
                return response
            return HttpResponseRedirect(url)
        return self.get_response(request)
