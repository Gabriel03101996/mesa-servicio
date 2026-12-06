from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class ContractsConfig(AppConfig):
    name = "apps.contracts"
    verbose_name = _("Contratos")

    def ready(self) -> None:
        from apps.contracts.services import ensure_placeholder_entity
        from apps.core.bootstrap import register_bootstrap_step

        # MAIL-04: entity assigned when the sender's domain is unknown (CON-01).
        register_bootstrap_step(
            "contracts.placeholder_entity", _("Entidad por identificar"), ensure_placeholder_entity
        )
