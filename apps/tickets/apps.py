from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class TicketsConfig(AppConfig):
    name = "apps.tickets"
    verbose_name = _("Tickets")

    def ready(self) -> None:
        from apps.core.events import USER_DEACTIVATED, subscribe
        from apps.tickets.rules import register_rules
        from apps.tickets.services import on_user_deactivated

        # Spec 7.3 rule 5: the tickets rules live in core's permission registry.
        register_rules()
        # USR-03: deactivating a user releases their open tickets (accounts does not import
        # tickets, spec 7.3 rule 4).
        subscribe(USER_DEACTIVATED, on_user_deactivated)
