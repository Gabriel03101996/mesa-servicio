"""WSGI entry point (Gunicorn)."""

import os

from django.core.wsgi import get_wsgi_application

# Fail-safe default: a WSGI process without explicit settings runs as production.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

application = get_wsgi_application()
