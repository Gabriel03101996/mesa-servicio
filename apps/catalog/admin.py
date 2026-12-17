from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from simple_history.admin import SimpleHistoryAdmin

from apps.catalog.models import (
    BusinessCalendar,
    Category,
    ClosureCode,
    Holiday,
    NumberingPolicy,
    PriorityMatrix,
    Service,
    SLAPolicy,
    SLATarget,
    TicketType,
)
from apps.catalog.selectors import policy_is_locked


class AuthorshipMixin:
    """Fill created_by / updated_by from the logged-in user."""

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)  # type: ignore[misc]

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        """Inline rows get the same authorship as the parent object."""
        for obj in formset.save(commit=False):
            if obj._state.adding:
                obj.created_by = request.user
            obj.updated_by = request.user
            obj.save()
        formset.save_m2m()


class NoDeleteMixin:
    """Business records are deactivated, never deleted (CLAUDE.md)."""

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(BusinessCalendar)
class BusinessCalendarAdmin(AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("name", "is_24x7", "is_active")
    list_filter = ("is_24x7", "is_active")
    search_fields = ("name",)


class HolidayYearFilter(admin.SimpleListFilter):
    title = _("año")
    parameter_name = "year"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        dates = Holiday.objects.dates("date", "year")
        return [(str(d.year), str(d.year)) for d in dates]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Holiday]) -> QuerySet[Holiday]:
        if self.value():
            return queryset.filter(date__year=self.value())
        return queryset


@admin.register(Holiday)
class HolidayAdmin(AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("date", "name", "calendar")
    list_filter = ("calendar", HolidayYearFilter)
    search_fields = ("name",)
    date_hierarchy = "date"


# --- ITIL configuration (CFG-01) -----------------------------------------------------------
@admin.register(Service)
class ServiceAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("name", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name",)


@admin.register(Category)
class CategoryAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    list_display = (
        "name",
        "service",
        "parent",
        "level",
        "default_ticket_type",
        "default_priority",
        "is_active",
    )
    list_filter = ("service", "level", "is_active")
    search_fields = ("name", "parent__name", "service__name")
    readonly_fields = ("level",)
    list_select_related = ("service", "parent__service", "default_ticket_type")

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField | None:
        if db_field.name == "parent":
            kwargs["queryset"] = Category.objects.filter(
                level=Category.LEVEL_CATEGORY
            ).select_related("service")
        field: forms.ModelChoiceField | None = super().formfield_for_foreignkey(
            db_field, request, **kwargs
        )
        return field


@admin.register(PriorityMatrix)
class PriorityMatrixAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("impact", "urgency", "priority", "is_active")
    list_filter = ("impact", "urgency", "priority", "is_active")


class SLATargetInline(admin.TabularInline):
    model = SLATarget
    extra = 0
    can_delete = False
    fields = ("priority", "response_minutes", "resolution_minutes", "calendar", "is_active")


@admin.register(SLAPolicy)
class SLAPolicyAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("name", "is_default", "is_active")
    list_filter = ("is_default", "is_active")
    search_fields = ("name",)
    inlines = (SLATargetInline,)


@admin.register(SLATarget)
class SLATargetAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    """Direct access mainly for its history; targets are edited inside the policy."""

    list_display = (
        "policy",
        "priority",
        "response_minutes",
        "resolution_minutes",
        "calendar",
        "is_active",
    )
    list_filter = ("policy", "priority", "is_active")
    list_select_related = ("policy", "calendar")


@admin.register(ClosureCode)
class ClosureCodeAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("code", "name", "usage", "applies_to", "is_active")
    list_filter = ("usage", "applies_to", "is_active")
    search_fields = ("code", "name")


# --- Ticket types and numbering (TKT-01; spec 2.1) -----------------------------------------
@admin.register(TicketType)
class TicketTypeAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    list_display = ("prefix", "name", "itil_class", "is_active")
    list_filter = ("itil_class", "is_active")
    search_fields = ("name", "prefix")


class NumberingPolicyAdminForm(forms.ModelForm):
    class Meta:
        model = NumberingPolicy
        fields = ("year", "mode", "digits", "is_active")

    def clean_year(self) -> int:
        """A policy cannot be created for, or moved to, a year that already has tickets."""
        year: int = self.cleaned_data["year"]
        if year != self.instance.year and policy_is_locked(year):
            raise forms.ValidationError(
                _("La vigencia %(year)s ya tiene tickets: su numeración no se puede cambiar."),
                code="numbering_policy_locked",
                params={"year": year},
            )
        return year


@admin.register(NumberingPolicy)
class NumberingPolicyAdmin(NoDeleteMixin, AuthorshipMixin, SimpleHistoryAdmin):
    """A locked policy (its year has tickets) is shown read-only; its history stays visible."""

    form = NumberingPolicyAdminForm
    list_display = ("year", "mode", "digits", "is_active")
    list_filter = ("mode", "is_active")

    def get_readonly_fields(
        self, request: HttpRequest, obj: NumberingPolicy | None = None
    ) -> tuple[str, ...]:
        if obj is not None and policy_is_locked(obj.year):
            return ("year", "mode", "digits", "is_active")
        return ()
