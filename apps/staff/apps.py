from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class StaffConfig(AppConfig):
    name = "apps.staff"
    verbose_name = _("Personal")

    def ready(self) -> None:
        from apps.staff.rules import register_rules

        # Spec 7.3 rule 5: the staff rules live in core's permission registry.
        register_rules()
