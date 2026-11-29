from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import BusinessCalendar, Holiday


class AuthorshipMixin:
    """Fill created_by / updated_by from the logged-in user."""

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        if not change:
            obj.created_by = request.user
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)  # type: ignore[misc]


@admin.register(BusinessCalendar)
class BusinessCalendarAdmin(AuthorshipMixin, admin.ModelAdmin):
    list_display = ("name", "is_24x7")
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
class HolidayAdmin(AuthorshipMixin, admin.ModelAdmin):
    list_display = ("date", "name", "calendar")
    list_filter = ("calendar", HolidayYearFilter)
    search_fields = ("name",)
    date_hierarchy = "date"
