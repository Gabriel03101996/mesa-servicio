"""Core Celery tasks."""

from celery import shared_task


@shared_task(name="apps.core.tasks.ping")
def ping() -> str:
    """Smoke-test task: proves that a worker consumes the default queue."""
    return "pong"
