from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StaffConfig(AppConfig):
    name = "apps.staff"
    verbose_name = _("Personal")

    def ready(self) -> None:
        from apps.core.events import USER_DEACTIVATED, subscribe
        from apps.staff.rules import register_rules
        from apps.staff.services import on_user_deactivated

        # Spec 7.3 rule 5: the staff rules live in core's permission registry.
        register_rules()
        # USR-03, NOT-01: the coordinators of a deactivated person's groups are notified
        # (accounts does not import staff, spec 7.3 rule 4).
        subscribe(USER_DEACTIVATED, on_user_deactivated)
