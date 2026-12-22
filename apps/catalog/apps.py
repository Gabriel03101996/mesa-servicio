from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CatalogConfig(AppConfig):
    name = "apps.catalog"
    verbose_name = _("Catálogo")

    def ready(self) -> None:
        from apps.catalog.rules import VIEW_ITIL_CONFIG, register_rules
        from apps.core.admin_home import AdminSection, register_admin_section

        # Spec 7.3 rule 5: the catalog rules live in core's permission registry.
        register_rules()
        # Card of the Administración home page: the ITIL configuration, in the /admin/ panel.
        register_admin_section(
            AdminSection(
                key="itil",
                order=30,
                title=_("Configuración ITIL"),
                description=_(
                    "Servicios, categorías, matriz de prioridad, SLA, calendarios, festivos y "
                    "códigos de cierre, en el panel técnico."
                ),
                icon="sliders",
                url_name="admin:index",
                action=VIEW_ITIL_CONFIG,
            )
        )
