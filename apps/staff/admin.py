"""Staff admin (PER-01).

Until the staff screens of T38 apply PER-05 in full, the stored document and personal phone
are shown here only to superusers: other admin users get the change form without those
fields, cannot search by document and cannot open the history (whose versions carry them).
On the add form the fields are inputs with nothing stored yet, so everyone can fill them.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import ForeignKey, QuerySet
from django.forms import ModelChoiceField
from django.http import HttpRequest, HttpResponse
from simple_history.admin import SimpleHistoryAdmin

from apps.catalog.admin import AuthorshipMixin, NoDeleteMixin
from apps.core.fields import blind_index, normalize_for_index
from apps.staff.models import CategoryRouting, StaffMember, SupportGroup
from apps.staff.selectors import eligible_coordinators

SENSITIVE_FIELDS: tuple[str, ...] = ("document_number", "personal_phone")


def can_see_sensitive(request: HttpRequest) -> bool:
    return bool(request.user.is_superuser)


@admin.register(SupportGroup)
class SupportGroupAdmin(AuthorshipMixin, NoDeleteMixin, SimpleHistoryAdmin):
    list_display = ("name", "level", "coordinator", "is_active")
    list_filter = ("level", "is_active")
    search_fields = ("name",)
    fields = ("name", "level", "coordinator", "is_active")

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> ModelChoiceField | None:
        if db_field.name == "coordinator":
            kwargs["queryset"] = eligible_coordinators()
        field: ModelChoiceField | None = super().formfield_for_foreignkey(
            db_field, request, **kwargs
        )
        return field


@admin.register(StaffMember)
class StaffMemberAdmin(AuthorshipMixin, NoDeleteMixin, SimpleHistoryAdmin):
    list_display = ("full_name", "position", "level", "status", "user")
    list_filter = ("status", "level", "groups")
    search_fields = ("full_name", "position", "work_email")
    autocomplete_fields = ("user",)
    filter_horizontal = ("groups", "skills")
    fields = (
        "full_name",
        "document_number",
        "position",
        "level",
        "groups",
        "skills",
        "work_email",
        "work_phone",
        "personal_phone",
        "hire_date",
        "status",
        "retired_on",
        "retirement_reason",
        "user",
    )
    # PER-04: retiring goes only through the wizard (pending work, user deactivation, audit).
    readonly_fields = ("status", "retired_on", "retirement_reason")

    def get_fields(self, request: HttpRequest, obj: Any = None) -> Sequence[Any]:
        fields: Sequence[Any] = super().get_fields(request, obj)
        if obj is None or can_see_sensitive(request):
            return fields
        return [field for field in fields if field not in SENSITIVE_FIELDS]

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[StaffMember], search_term: str
    ) -> tuple[QuerySet[StaffMember], bool]:
        """Superusers also find a record by document, written in any format."""
        results, may_have_duplicates = super().get_search_results(request, queryset, search_term)
        if can_see_sensitive(request) and normalize_for_index(search_term):
            results = results | queryset.filter(document_hash=blind_index(search_term))
        return results, may_have_duplicates

    def history_view(
        self, request: HttpRequest, object_id: str, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        if not can_see_sensitive(request):
            raise PermissionDenied
        response: HttpResponse = super().history_view(request, object_id, extra_context)
        return response

    def history_form_view(
        self,
        request: HttpRequest,
        object_id: str,
        version_id: str,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if not can_see_sensitive(request):
            raise PermissionDenied
        response: HttpResponse = super().history_form_view(
            request, object_id, version_id, extra_context
        )
        return response


@admin.register(CategoryRouting)
class CategoryRoutingAdmin(AuthorshipMixin, SimpleHistoryAdmin):
    """A removed routing is deleted (its history keeps the trace); the category then
    falls back to its parent's group (``get_default_group``)."""

    list_display = ("category", "group")
    list_filter = ("group",)
    search_fields = ("category__name", "category__service__name", "group__name")
    autocomplete_fields = ("category", "group")
    fields = ("category", "group")
