from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = _("Cuentas")

    def ready(self) -> None:
        from apps.accounts.rules import register_rules

        # Spec 7.3 rule 5: the accounts rules live in core's permission registry.
        register_rules()
