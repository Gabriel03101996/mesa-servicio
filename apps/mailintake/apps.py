from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MailintakeConfig(AppConfig):
    name = "apps.mailintake"
    verbose_name = _("Ingesta de correo")

    def ready(self) -> None:
        """Only registrations: no database access and no imap-tools at startup (the beat entry
        is created by the bootstrap command, like those of SLA-01 and TKT-05)."""
        from apps.core.admin_home import AdminSection, register_admin_section
        from apps.core.bootstrap import register_bootstrap_step
        from apps.mailintake.periodic import ensure_mailbox_periodic_task
        from apps.mailintake.rules import VIEW_MAILBOX, register_rules
        from apps.mailintake.selectors import mailbox_section_status

        # Spec 7.3 rule 5: the mailbox rules live in core's permission registry.
        register_rules()
        # Card of the Administración home page, with the state of the readings (computed per
        # request, never here).
        register_admin_section(
            AdminSection(
                key="mailbox",
                order=20,
                title=_("Buzón de correo"),
                description=_("Buzón IMAP de soporte: configuración y estado de la lectura."),
                icon="envelope",
                url_name="mailintake:mailbox",
                action=VIEW_MAILBOX,
                status=mailbox_section_status,
            )
        )
        # MAIL-01, spec 10.2: beat entry of poll_mailbox (every 60 s), created by bootstrap.
        register_bootstrap_step(
            "mailintake.periodic_tasks",
            _("Lectura del buzón de soporte"),
            ensure_mailbox_periodic_task,
        )
