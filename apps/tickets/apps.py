from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class TicketsConfig(AppConfig):
    name = "apps.tickets"
    verbose_name = _("Tickets")

    def ready(self) -> None:
        from apps.tickets.rules import register_rules

        # Spec 7.3 rule 5: the tickets rules live in core's permission registry.
        register_rules()
