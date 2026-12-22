from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MailintakeConfig(AppConfig):
    name = "apps.mailintake"
    verbose_name = _("Ingesta de correo")

    def ready(self) -> None:
        """Only registrations: no database access and no imap-tools at startup (the beat entry
        is created by the bootstrap command, like those of SLA-01 and TKT-05)."""
        from apps.core.bootstrap import register_bootstrap_step
        from apps.mailintake.periodic import ensure_mailbox_periodic_task
        from apps.mailintake.rules import register_rules

        # Spec 7.3 rule 5: the mailbox rules live in core's permission registry.
        register_rules()
        # MAIL-01, spec 10.2: beat entry of poll_mailbox (every 60 s), created by bootstrap.
        register_bootstrap_step(
            "mailintake.periodic_tasks",
            _("Lectura del buzón de soporte"),
            ensure_mailbox_periodic_task,
        )
