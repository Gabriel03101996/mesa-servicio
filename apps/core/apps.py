from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CoreConfig(AppConfig):
    name = "apps.core"
    verbose_name = _("Núcleo")

    def ready(self) -> None:
        from apps.core import celery_signals  # noqa: F401  (connects the signal handlers)
