"""MAIL-01: ``MailintakeConfig.ready()`` only registers; the beat entry comes from bootstrap
(spec 10.2, 14.3)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from django.apps import apps
from django.conf import settings
from django_celery_beat.models import IntervalSchedule, PeriodicTask
from pytest_django import DjangoAssertNumQueries

from apps.core import bootstrap, permissions
from apps.mailintake.models import Mailbox
from apps.mailintake.rules import MANAGE_MAILBOX, VIEW_MAILBOX

pytestmark = pytest.mark.django_db


def test_mail01_ready_makes_no_queries_and_creates_nothing(
    monkeypatch: pytest.MonkeyPatch, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    # Fresh registries: ready() already ran at startup and a rule cannot be registered twice.
    monkeypatch.setattr(permissions, "_RULES", {})
    monkeypatch.setattr(bootstrap, "_steps", {})

    with django_assert_num_queries(0):
        apps.get_app_config("mailintake").ready()

    assert not PeriodicTask.objects.exists()
    assert not IntervalSchedule.objects.exists()
    assert not Mailbox.objects.exists()
    assert {VIEW_MAILBOX, MANAGE_MAILBOX} <= set(permissions._RULES)
    assert [str(label) for label, _step in bootstrap.get_bootstrap_steps()] == [
        "Lectura del buzón de soporte"
    ]


def test_mail01_startup_does_not_import_imap_tools() -> None:
    """A fresh process: ``django.setup()`` runs every ready() without loading imap-tools; it is
    loaded only by what reads the mailbox."""
    code = (
        "import sys, django; django.setup(); "
        "print('imap_tools' in sys.modules, 'apps.mailintake.services' in sys.modules)"
    )
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.test"}
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert result.stdout.strip().splitlines()[-1] == "False False"
