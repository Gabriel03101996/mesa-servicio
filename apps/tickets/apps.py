from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class TicketsConfig(AppConfig):
    name = "apps.tickets"
    verbose_name = _("Tickets")

    def ready(self) -> None:
        from apps.core.bootstrap import register_bootstrap_step
        from apps.core.events import USER_DEACTIVATED, subscribe
        from apps.core.pending_work import register_pending_work
        from apps.tickets.rules import register_rules
        from apps.tickets.selectors import pending_tickets_of
        from apps.tickets.services import (
            ensure_attachment_periodic_tasks,
            ensure_sla_periodic_tasks,
            on_user_deactivated,
        )

        # Spec 7.3 rule 5: the tickets rules live in core's permission registry.
        register_rules()
        # USR-03: deactivating a user releases their open tickets (accounts does not import
        # tickets, spec 7.3 rule 4).
        subscribe(USER_DEACTIVATED, on_user_deactivated)
        # PER-04: the open tickets assigned to a person are pending work of their
        # retirement (staff does not import tickets, spec 7.3 rule 4).
        register_pending_work("tickets", pending_tickets_of, label=_("Tickets abiertos"))
        # SLA-01, spec 10.2: beat entries of check_sla and auto_close_resolved.
        register_bootstrap_step(
            "tickets.sla_periodic_tasks", _("Tareas periódicas de SLA"), ensure_sla_periodic_tasks
        )
        # TKT-05, spec 12.2: beat entry that rescans quarantined attachments every 5 min.
        register_bootstrap_step(
            "tickets.attachment_periodic_tasks",
            _("Reanálisis antivirus de anexos"),
            ensure_attachment_periodic_tasks,
        )
