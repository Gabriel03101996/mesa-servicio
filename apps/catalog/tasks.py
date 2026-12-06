"""Catalog Celery tasks (spec 10.2)."""

from celery import shared_task
from django.utils import timezone

from apps.catalog import services


# Scheduled by the bootstrap command (services.ensure_holiday_task, 1 December).
@shared_task(name="apps.catalog.tasks.load_holidays_next_year")
def load_holidays_next_year() -> int:
    """Load next year's Colombian holidays into "Horario hábil" for review. Idempotent."""
    business, _always = services.ensure_default_calendars()
    return services.load_colombian_holidays(business, timezone.localdate().year + 1)
