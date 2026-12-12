"""USR-04: the /admin/ panel asks for a verified second factor when ADMIN_REQUIRE_OTP is True.

``MFARequiredMiddleware`` already redirects an unverified session away from /admin/; this
site is the second layer, so a view reached by any other route still refuses it.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.admin import AdminSite
from django.contrib.admin.apps import AdminConfig
from django.http import HttpRequest


def is_verified(user: object) -> bool:
    """``user.is_verified()`` from django-otp's OTPMiddleware; False without it."""
    check = getattr(user, "is_verified", None)
    return bool(check()) if callable(check) else False


class MesaAdminSite(AdminSite):
    def has_permission(self, request: HttpRequest) -> bool:
        if settings.ADMIN_REQUIRE_OTP and not is_verified(request.user):
            return False
        return super().has_permission(request)


class MesaAdminConfig(AdminConfig):
    default_site = "apps.accounts.admin_site.MesaAdminSite"
