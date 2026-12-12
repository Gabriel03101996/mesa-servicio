"""Production settings (spec 14, RNF-05).

The goal is ``manage.py check --deploy`` without warnings. Production-only rules are checked
at import time so an insecure deployment refuses to start.
"""

from django.core.exceptions import ImproperlyConfigured

from apps.core.observability import init_sentry

from .base import *
from .env import format_production_errors, production_errors

DEBUG = False
ADMIN_REQUIRE_OTP = True  # USR-04: /admin/ only with a verified second factor

_errors = production_errors(
    secret_key=SECRET_KEY,
    allowed_hosts=ALLOWED_HOSTS,
    csrf_trusted_origins=CSRF_TRUSTED_ORIGINS,
    site_url=SITE_URL,
    email_backend=EMAIL_BACKEND,
    # The server as written in EMAIL_URL (base.py falls back to "localhost" when it is absent).
    email_host=env.email_url("EMAIL_URL").get("EMAIL_HOST") or "",
    email_use_tls=EMAIL_USE_TLS,
    email_use_ssl=EMAIL_USE_SSL,
)
if _errors:
    raise ImproperlyConfigured(format_production_errors(_errors))

# --- HTTPS and cookies ---------------------------------------------------------------------
# TLS terminates at Nginx, which must send X-Forwarded-Proto (docker/nginx.conf).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31_536_000  # one year
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Nginx serves collected static files; hashed names allow long cache lifetimes.
STORAGES = {
    **STORAGES,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
}

# --- Error tracking ------------------------------------------------------------------------
# Active only when SENTRY_DSN has a value (spec 14.2); see apps/core/observability.py.
init_sentry(SENTRY_DSN, "production")
