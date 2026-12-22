"""Settings shared by every environment (spec 7.1, 7.3 and 14.2).

Nothing secret lives here: every value comes from the environment. Variables from the 14.2
table are validated up front by ``validate_env`` so a bad deployment fails at startup with
one message that lists everything that is wrong.
"""

import os
from datetime import timedelta
from pathlib import Path

import environ
from django.contrib.messages import constants as message_constants
from kombu import Queue

from .env import split_key_list, validate_env

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# Optional local .env file. read_env never overwrites variables already present in the
# process environment, so injected secrets (14.2) always win. DJANGO_ENV_FILE lets tests and
# tooling point at another file, or at none.
_env_file = Path(os.environ.get("DJANGO_ENV_FILE", BASE_DIR / ".env"))
if _env_file.is_file():
    environ.Env.read_env(_env_file)

validate_env(os.environ)

# --- Core ----------------------------------------------------------------------------------
SECRET_KEY = env("SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS: list[str] = env.list("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS: list[str] = env.list("CSRF_TRUSTED_ORIGINS")
SITE_URL: str = env("SITE_URL").rstrip("/")  # absolute links in emails

# --- Applications --------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"  # spec 8.1: custom user from the first migration

DJANGO_APPS = [
    "apps.accounts.admin_site.MesaAdminConfig",  # django.contrib.admin + USR-04 (MFA)
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",  # USR-06: unaccent lookup (extension created in accounts 0003)
    "django_celery_beat",  # spec 7.1: periodic tasks stored in the database
    "simple_history",  # spec 8.1, 12.5: change history of business models
    "axes",  # USR-04: lockout after repeated failed logins
    "django_otp",  # USR-04: MFA TOTP for Administrador and Coordinador
    "django_otp.plugins.otp_totp",
    "django_otp.plugins.otp_static",  # USR-04: single-use backup codes
]

# Order follows the dependency direction of spec 7.3, rule 4.
LOCAL_APPS = [
    "apps.core",
    "apps.catalog",
    "apps.accounts",
    "apps.staff",
    "apps.contracts",
    "apps.tickets",
    "apps.tasks",
    "apps.agenda",
    "apps.mailintake",
    "apps.reports",
    "apps.dashboard",
]

INSTALLED_APPS = DJANGO_APPS + LOCAL_APPS

MIDDLEWARE = [
    "apps.core.middleware.RequestIdMiddleware",  # first: the request id covers everything below
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",  # USR-04: request.user.is_verified()
    "simple_history.middleware.HistoryRequestMiddleware",  # after auth: records history_user
    "django.contrib.messages.middleware.MessageMiddleware",
    "apps.accounts.middleware.MFARequiredMiddleware",  # USR-04: second factor before anything
    "apps.core.middleware.DomainErrorMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",  # last, as axes requires: turns a lockout into a 429
]

ROOT_URLCONF = "config.urls"
CSRF_FAILURE_VIEW = "apps.core.error_views.csrf_failure"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --- Database ------------------------------------------------------------------------------
# PostgreSQL only (spec 7.1); the scheme is enforced by validate_env.
DATABASES = {"default": env.db("DATABASE_URL")}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Cache and sessions: Redis (spec 7.1) --------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env("REDIS_URL"),
        "KEY_PREFIX": "servicedesk",
    },
}
SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "default"

# --- Authentication ------------------------------------------------------------------------
# Django's standard validators with a 12-character minimum (USR-04).
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
        "OPTIONS": {"user_attributes": ("email", "full_name")},
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
# USR-04: the application's own login; the /admin/ panel keeps its own.
LOGIN_URL = "/ingresar/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/ingresar/"
# USR-05: a password reset link is valid 1 hour (the activation link keeps its own 48 h,
# apps.accounts.tokens.ACTIVATION_TIMEOUT).
PASSWORD_RESET_TIMEOUT = 60 * 60

# --- Lockout after failed logins (USR-04): django-axes -------------------------------------
# The axes backend goes first: it refuses a locked-out user before ModelBackend checks the
# password. It applies to /ingresar/ and /admin/login/ alike (both call authenticate()).
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]
# 5 failures lock the user (the lower-cased email), not the IP, for 15 minutes.
AXES_LOCKOUT_PARAMETERS = ["username"]
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
# A correct password alone does not reset the counter: with MFA (USR-04) the 6-digit codes
# also count, and resetting at the password step would allow 4 guesses per login forever.
# apps.accounts.lockout resets it when the login is complete (password, plus MFA if required).
AXES_RESET_ON_SUCCESS = False
# Attempts during a lockout neither count nor extend it: it ends 15 minutes after the 5th
# failure, as the message says. Unlock earlier with: manage.py axes_reset_username <email>.
AXES_RESET_COOL_OFF_ON_FAILURE_DURING_LOCKOUT = False
# Both login forms (LoginForm and the admin one) post the email as "username".
AXES_USERNAME_FORM_FIELD = "username"
AXES_USERNAME_CALLABLE = "apps.accounts.lockout.lockout_username"
AXES_LOCKOUT_CALLABLE = "apps.accounts.lockout.lockout_response"
AXES_HTTP_RESPONSE_CODE = 429
# axes stores the POST data of each failed attempt; the MFA code (USR-04) is masked like the
# password (CLAUDE.md: never store tokens).
AXES_SENSITIVE_PARAMETERS = ["token"]
# axes.W006 asks for the IP in AXES_LOCKOUT_PARAMETERS. USR-04 locks by user on purpose: the
# key is only the email, so rotating IPs, user agents or cookies does not reset the counter.
SILENCED_SYSTEM_CHECKS = ["axes.W006"]

# --- MFA TOTP (USR-04): django-otp ---------------------------------------------------------
# Required for Administrador, Coordinador and superusers (apps.core.permissions.requires_mfa).
OTP_TOTP_ISSUER = "Mesa de servicio"  # name shown by the authenticator app; label = email
# django-otp's own growing delays are off: failed codes count for the axes lockout instead,
# so there is one policy (5 failures, 15 minutes) with one message.
OTP_TOTP_THROTTLE_FACTOR = 0
OTP_STATIC_THROTTLE_FACTOR = 0
MFA_BACKUP_CODE_COUNT = 10
# /admin/ requires a verified second factor for every user (dev.py turns it off).
ADMIN_REQUIRE_OTP = True

# --- Messages ------------------------------------------------------------------------------
# Bootstrap names the error style "danger".
MESSAGE_TAGS = {message_constants.ERROR: "danger"}

# --- Internationalization: stored in UTC, shown in Bogotá (spec 7.3, rule 6) ---------------
LANGUAGE_CODE = "es-co"
TIME_ZONE = "America/Bogota"
USE_I18N = True
USE_TZ = True
LOCALE_PATHS = [BASE_DIR / "locale"]

# --- Files: attachments, .eml and generated reports (spec 7.1, 14.2) -----------------------
# Attachments are never served from a public URL (Django checks permissions first and Nginx
# delivers with X-Accel-Redirect), so MEDIA_URL is intentionally left unset.
STORAGE_BACKEND: str = env("STORAGE_BACKEND")
MEDIA_ROOT = env("MEDIA_ROOT", default=str(BASE_DIR / "var" / "media"))

_default_storage: dict[str, object]
if STORAGE_BACKEND == "s3":
    # django-storages reads the AWS_* names straight from the settings module.
    AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("AWS_STORAGE_BUCKET_NAME")
    AWS_S3_ENDPOINT_URL = env("AWS_S3_ENDPOINT_URL", default=None)  # S3-compatible stores
    AWS_S3_REGION_NAME = env("AWS_S3_REGION_NAME", default=None)
    AWS_DEFAULT_ACL = None
    AWS_S3_FILE_OVERWRITE = False
    AWS_QUERYSTRING_AUTH = True
    _default_storage = {"BACKEND": "storages.backends.s3.S3Storage"}
else:
    _default_storage = {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": MEDIA_ROOT},
    }

# TKT-05: ticket attachments live in their own private storage, never under MEDIA_ROOT nor
# any URL: the only way out is the download view, after the permission check and the scan.
ATTACHMENTS_ROOT: str = env("ATTACHMENTS_ROOT", default="/var/lib/servicedesk/attachments")
_attachments_storage: dict[str, object]
if STORAGE_BACKEND == "s3":
    _attachments_storage = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {"location": "attachments", "default_acl": "private", "file_overwrite": False},
    }
else:
    _attachments_storage = {
        "BACKEND": "apps.core.storage.PrivateFileSystemStorage",
        "OPTIONS": {"location": ATTACHMENTS_ROOT},
    }

STORAGES = {
    "default": _default_storage,
    "attachments": _attachments_storage,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# --- Email: SMTP out (IMAP credentials are stored encrypted in Mailbox, not here) ----------
_email = env.email_url("EMAIL_URL")
EMAIL_BACKEND: str = _email["EMAIL_BACKEND"]
# django-environ returns None (not a missing key) for parts the scheme does not carry,
# e.g. consolemail://, so fall back with `or` to Django's own defaults.
EMAIL_HOST: str = _email.get("EMAIL_HOST") or "localhost"
EMAIL_PORT: int = _email.get("EMAIL_PORT") or 25
EMAIL_HOST_USER: str = _email.get("EMAIL_HOST_USER") or ""
EMAIL_HOST_PASSWORD: str = _email.get("EMAIL_HOST_PASSWORD") or ""
EMAIL_USE_TLS: bool = bool(_email.get("EMAIL_USE_TLS"))
EMAIL_USE_SSL: bool = bool(_email.get("EMAIL_USE_SSL"))
DEFAULT_FROM_EMAIL: str = env("DEFAULT_FROM_EMAIL")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# --- Security-related integrations ---------------------------------------------------------
# Fernet keys (spec 8.1, PER-01): comma-separated; the first encrypts, all of them decrypt.
FIELD_ENCRYPTION_KEYS: list[str] = split_key_list(env("FIELD_ENCRYPTION_KEY"))
# HMAC key of the blind indexes (StaffMember.document_hash). Never rotates with the above.
BLIND_INDEX_KEY: str = env("BLIND_INDEX_KEY")
CLAMD_HOST: str = env("CLAMD_HOST")
CLAMD_PORT: int = env.int("CLAMD_PORT")
# TKT-05: seconds to wait for clamd on connect and on each read; then the file is quarantined.
CLAMD_TIMEOUT = 60
# MAIL-01: seconds to wait for the IMAP server on connect and on each later operation.
MAILBOX_IMAP_TIMEOUT = 30
SENTRY_DSN: str = env("SENTRY_DSN", default="")

# --- Client entities (CON-01, MAIL-04) -----------------------------------------------------
# Public mailbox providers: their domains never identify an entity. Edit here to extend.
PUBLIC_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "aol.com",
        "gmail.com",
        "gmx.com",
        "googlemail.com",
        "hotmail.com",
        "hotmail.es",
        "icloud.com",
        "live.com",
        "mail.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "outlook.es",
        "proton.me",
        "protonmail.com",
        "yahoo.com",
        "yahoo.es",
        "zoho.com",
    }
)

# --- Logging (spec 12.4, RNF-12) ----------------------------------------------------------
# JSON to stdout by default; LOG_FORMAT=text gives a readable format (dev.py defaults to it).
LOG_FORMAT: str = env("LOG_FORMAT", default="json")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "context": {"()": "apps.core.logging.RequestContextFilter"},
        "masking": {"()": "apps.core.logging.MaskingFilter"},
    },
    "formatters": {
        "json": {"()": "apps.core.logging.ContextJsonFormatter"},
        "text": {"()": "apps.core.logging.ContextTextFormatter"},
    },
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": LOG_FORMAT,
            # Order matters: context first, then masking of the final message.
            "filters": ["context", "masking"],
        },
    },
    "root": {"handlers": ["stdout"], "level": "INFO"},
}

# --- Celery (spec 7.1, 10.1, 14.1) ---------------------------------------------------------
# Redis is the broker; no result backend yet. Beat uses django-celery-beat's DatabaseScheduler:
# periodic tasks live in the database and are created by the bootstrap command (CFG-02), not here.
CELERY_BROKER_URL: str = env("REDIS_URL")
# Rule 6: Celery keeps working in UTC internally (enable_utc stays True); this is the zone in
# which crontab schedules (spec 10.2, e.g. "6:00") are interpreted. Same as TIME_ZONE.
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_TASK_DEFAULT_QUEUE = "default"
# Each queue needs its own routing key: Celery fills a missing one with the default queue's, and
# on the Redis transport every queue would then receive every message.
CELERY_TASK_QUEUES = (
    Queue("mail", routing_key="mail"),
    Queue("default", routing_key="default"),
    Queue("reports", routing_key="reports"),
)
CELERY_TASK_DEFAULT_ROUTING_KEY = "default"
CELERY_TASK_ROUTES = {
    "apps.accounts.tasks.send_activation_email": {"queue": "mail"},  # USR-01
    "apps.accounts.tasks.send_password_reset_email": {"queue": "mail"},  # USR-05
    "apps.tickets.tasks.send_public_reply_email": {"queue": "mail"},  # TKT-04
    "apps.core.tasks.send_notification_email": {"queue": "mail"},  # NOT-01
    "apps.mailintake.tasks.*": {"queue": "mail"},
    "apps.reports.tasks.*": {"queue": "reports"},
}
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_TIME_LIMIT = 10 * 60
CELERY_TASK_SOFT_TIME_LIMIT = 9 * 60 + 30  # lets a task catch SoftTimeLimitExceeded and clean up
# Tasks on the reports queue pass time_limit=REPORTS_TASK_TIME_LIMIT in @shared_task (spec 10.1).
REPORTS_TASK_TIME_LIMIT = 30 * 60
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
