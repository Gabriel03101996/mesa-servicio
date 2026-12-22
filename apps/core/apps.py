from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CoreConfig(AppConfig):
    name = "apps.core"
    verbose_name = _("Núcleo")

    def ready(self) -> None:
        from apps.core import celery_signals  # noqa: F401  (connects the signal handlers)
        from apps.core.admin_home import register_rules as register_admin_home_rules
        from apps.core.bootstrap import register_bootstrap_step
        from apps.core.notifications import register_rules
        from apps.core.services import ensure_notification_templates

        # NOT-01: every active user has a bell (spec 7.3 rule 5).
        register_rules()
        # Home page of Administración: Administrador and Coordinador (spec 3, 6.2).
        register_admin_home_rules()
        # Spec 9.3, 14.3: the mail templates of the notifications, created if missing.
        register_bootstrap_step(
            "core.notification_templates",
            _("Plantillas de correo de avisos"),
            ensure_notification_templates,
        )
