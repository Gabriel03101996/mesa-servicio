from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from simple_history.admin import SimpleHistoryAdmin

from apps.catalog.admin import AuthorshipMixin, NoDeleteMixin
from apps.contracts.models import Entity, EntityDomain
from apps.contracts.validators import normalize_nit_query


class EntityDomainInline(admin.TabularInline):
    model = EntityDomain
    fields = ("domain",)
    extra = 1


@admin.register(Entity)
class EntityAdmin(AuthorshipMixin, NoDeleteMixin, SimpleHistoryAdmin):
    list_display = ("name", "nit_display", "is_placeholder", "is_active")
    list_filter = ("is_active", "is_placeholder")
    search_fields = ("name", "nit")
    readonly_fields = ("is_placeholder",)
    fields = (
        "name",
        ("nit", "dv"),
        "is_placeholder",
        "main_contact_name",
        "main_contact_email",
        "main_contact_phone",
        "is_active",
    )
    inlines = (EntityDomainInline,)

    @admin.display(description=_("NIT"), ordering="nit")
    def nit_display(self, obj: Entity) -> str:
        return obj.formatted_nit or "—"

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[Entity], search_term: str
    ) -> tuple[QuerySet[Entity], bool]:
        """Accept the NIT as it is usually written: ``800.197.268-4``."""
        results: tuple[QuerySet[Entity], bool] = super().get_search_results(
            request, queryset, normalize_nit_query(search_term)
        )
        return results

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        """Domains removed in the inline are deleted (their history keeps the trace)."""
        super().save_formset(request, form, formset, change)
        for obj in formset.deleted_objects:
            obj.delete()
