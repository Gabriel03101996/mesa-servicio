from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    verbose_name = _("Cuentas")

    def ready(self) -> None:
        from axes.signals import user_locked_out

        from apps.accounts.lockout import on_user_locked_out
        from apps.accounts.rules import register_rules

        # Spec 7.3 rule 5: the accounts rules live in core's permission registry.
        register_rules()
        # USR-04, spec 12.5: audit each lockout after repeated failed logins.
        user_locked_out.connect(on_user_locked_out, dispatch_uid="accounts.audit_lockout")
