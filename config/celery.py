"""Celery application (spec 7.1, 10.1).

Configuration comes from Django settings with the ``CELERY_`` prefix; see the Celery block in
``config/settings/base.py``. Run with ``celery -A config worker`` / ``celery -A config beat``.
"""

import os

from celery import Celery

# Same fail-safe default as wsgi.py: no explicit settings means production.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

app = Celery("servicedesk")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
