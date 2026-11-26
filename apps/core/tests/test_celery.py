"""Celery configuration tests (T04). No requirement ID: docstrings cite spec 10.1 and 14.1."""

from __future__ import annotations

from django.conf import settings

from config.celery import app


def test_celery_app_is_exposed_from_the_config_package() -> None:
    """Spec 7.1: the app loads with Django so @shared_task binds to it."""
    from config import celery_app

    assert celery_app is app


def test_queues_are_mail_default_and_reports_with_default_as_fallback() -> None:
    """Spec 10.1: three queues; default is the default queue."""
    assert {q.name for q in app.conf.task_queues} == {"mail", "default", "reports"}
    assert app.conf.task_default_queue == "default"


def test_each_queue_has_its_own_routing_key() -> None:
    """Spec 10.1: a mail message must not be delivered to the default or reports queues."""
    keys = {q.name: q.routing_key for q in app.amqp.queues.values()}
    assert keys == {"mail": "mail", "default": "default", "reports": "reports"}


def test_tasks_are_acknowledged_late_and_rejected_when_the_worker_is_lost() -> None:
    """Spec 10.1: task_acks_late and task_reject_on_worker_lost."""
    assert app.conf.task_acks_late is True
    assert app.conf.task_reject_on_worker_lost is True


def test_time_limits_are_ten_minutes_and_thirty_for_reports() -> None:
    """Spec 10.1: 10 min per task, 30 min on reports."""
    assert app.conf.task_time_limit == 600
    assert app.conf.task_soft_time_limit < app.conf.task_time_limit
    assert settings.REPORTS_TASK_TIME_LIMIT == 1800


def test_routes_send_mail_and_reports_tasks_to_their_queues() -> None:
    """Spec 10.1: dedicated queues so a heavy report cannot delay mail."""
    routes = app.conf.task_routes
    assert routes["apps.mailintake.tasks.*"] == {"queue": "mail"}
    assert routes["apps.reports.tasks.*"] == {"queue": "reports"}


def test_ping_is_registered_and_returns_pong() -> None:
    """T04: smoke-test task."""
    from apps.core.tasks import ping

    app.loader.import_default_modules()
    assert "apps.core.tasks.ping" in app.tasks
    assert ping.apply().get() == "pong"


def test_beat_schedule_is_in_code_and_empty_for_now() -> None:
    """Spec 10.2 tasks arrive later; django-celery-beat waits for T09."""
    assert app.conf.beat_schedule == {}
