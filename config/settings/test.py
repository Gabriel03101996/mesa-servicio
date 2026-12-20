"""Test settings.

Tests run against a real PostgreSQL (DATABASE_URL is still required and comes from the
environment) but never touch Redis, SMTP, S3 or ClamAV. Secrets and hosts get throwaway
values *before* base is imported, so ``pytest`` needs no .env file; the service-related
variables are forced so a developer's real .env cannot leak into the test run.
"""

import base64
import os
import tempfile
from pathlib import Path

# Throwaway values: only used if the environment does not already provide them.
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-0123456789-0123456789-0123456789-abcdef")
os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost")
os.environ.setdefault("CSRF_TRUSTED_ORIGINS", "http://testserver")
os.environ.setdefault("FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(b"t" * 32).decode())
os.environ.setdefault("BLIND_INDEX_KEY", base64.urlsafe_b64encode(b"b" * 32).decode())
os.environ.setdefault("DEFAULT_FROM_EMAIL", "soporte@example.test")
os.environ.setdefault("SITE_URL", "http://testserver")
os.environ.setdefault("CLAMD_PORT", "3310")

# Forced: tests must not reach real services.
os.environ["REDIS_URL"] = "redis://localhost:6379/0"
os.environ["EMAIL_URL"] = "memorymail://"
os.environ["STORAGE_BACKEND"] = "filesystem"
os.environ["CLAMD_HOST"] = "localhost"
os.environ["MEDIA_ROOT"] = str(Path(tempfile.gettempdir()) / "servicedesk-test-media")
os.environ["ATTACHMENTS_ROOT"] = str(Path(tempfile.gettempdir()) / "servicedesk-test-attachments")

from .base import *

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast, tests only
