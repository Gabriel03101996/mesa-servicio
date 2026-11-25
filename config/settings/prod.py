"""Production settings (spec 14, RNF-05).

The goal is ``manage.py check --deploy`` without warnings. Production-only rules are checked
at import time so an insecure deployment refuses to start.
"""

from django.core.exceptions import ImproperlyConfigured

from .base import *
from .env import format_production_errors, production_errors

DEBUG = False

_errors = production_errors(
    secret_key=SECRET_KEY,
    allowed_hosts=ALLOWED_HOSTS,
    csrf_trusted_origins=CSRF_TRUSTED_ORIGINS,
    site_url=SITE_URL,
    email_backend=EMAIL_BACKEND,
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
if SENTRY_DSN:
    import sentry_sdk

    # sentry-sdk 3.x replaced send_default_pii with data_collection, and fields left out are
    # collected by default. Everything that can carry personal data, credentials, email bodies
    # or attachment content is switched off explicitly (Ley 1581 de 2012, RNF-07; CLAUDE.md).
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment="production",
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
    )
