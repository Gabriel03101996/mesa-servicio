"""Read-only admin for tickets, their status history, assignments, thread, attachments and
field events (TKT-06, TKT-03, TKT-04, TKT-05).

Tickets change only through ``apps.tickets.workflow`` and the services (spec 7.3 rule 3),
so the admin can neither add, edit nor delete them.
"""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from apps.tickets.models import (
    Attachment,
    Ticket,
    TicketAssignment,
    TicketEvent,
    TicketMessage,
    TicketStatusChange,
)


class ReadOnlyMixin:
    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class TicketStatusChangeInline(ReadOnlyMixin, admin.TabularInline):
    model = TicketStatusChange
    fields = ("changed_at", "from_status", "to_status", "changed_by", "reason")
    readonly_fields = fields
    ordering = ("changed_at", "id")
    extra = 0


class TicketAssignmentInline(ReadOnlyMixin, admin.TabularInline):
    model = TicketAssignment
    fields = ("at", "kind", "from_group", "to_group", "from_user", "to_user", "by", "reason")
    readonly_fields = fields
    ordering = ("at", "id")
    extra = 0


@admin.register(Ticket)
class TicketAdmin(ReadOnlyMixin, admin.ModelAdmin):
    list_display = (
        "number",
        "subject",
        "status",
        "priority",
        "entity",
        "group",
        "assignee",
        "resolution_due",
        "created_at",
    )
    list_filter = ("status", "priority", "ticket_type", "channel")
    search_fields = ("number", "subject", "requester__email")
    list_select_related = ("entity", "group", "assignee")
    date_hierarchy = "created_at"
    inlines = (TicketStatusChangeInline, TicketAssignmentInline)


@admin.register(TicketStatusChange)
class TicketStatusChangeAdmin(ReadOnlyMixin, admin.ModelAdmin):
    list_display = ("ticket", "from_status", "to_status", "changed_by", "changed_at")
    list_filter = ("to_status",)
    search_fields = ("ticket__number",)
    list_select_related = ("ticket", "changed_by")
    date_hierarchy = "changed_at"


@admin.register(TicketAssignment)
class TicketAssignmentAdmin(ReadOnlyMixin, admin.ModelAdmin):
    list_display = ("ticket", "kind", "from_group", "to_group", "from_user", "to_user", "by", "at")
    list_filter = ("kind",)
    search_fields = ("ticket__number",)
    list_select_related = ("ticket", "from_group", "to_group", "from_user", "to_user", "by")
    date_hierarchy = "at"


@admin.register(TicketMessage)
class TicketMessageAdmin(ReadOnlyMixin, admin.ModelAdmin):
    list_display = ("ticket", "kind", "author", "created_at", "time_spent_minutes", "sent_at")
    list_filter = ("kind",)
    search_fields = ("ticket__number",)
    list_select_related = ("ticket", "author")
    date_hierarchy = "created_at"


@admin.register(TicketEvent)
class TicketEventAdmin(ReadOnlyMixin, admin.ModelAdmin):
    list_display = ("ticket", "kind", "field", "old_value", "new_value", "by", "at")
    list_filter = ("kind", "field")
    search_fields = ("ticket__number",)
    list_select_related = ("ticket", "by")
    date_hierarchy = "at"


@admin.register(Attachment)
class AttachmentAdmin(ReadOnlyMixin, admin.ModelAdmin):
    """TKT-05: metadata only. The content is never served from here: the only download is
    the record's, which checks the permission and the antivirus status and is audited."""

    list_display = (
        "original_name",
        "ticket",
        "scan_status",
        "size",
        "detected_mime",
        "is_inline",
        "uploaded_by",
        "created_at",
    )
    list_filter = ("scan_status", "is_inline")
    search_fields = ("ticket__number", "sha256")
    list_select_related = ("ticket", "uploaded_by")
    date_hierarchy = "created_at"
    exclude = ("stored_name",)
