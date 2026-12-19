from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.contrib import admin
from django.http import HttpRequest
from django.template import TemplateSyntaxError
from django.utils.translation import gettext_lazy as _
from simple_history.admin import SimpleHistoryAdmin

from apps.core.audit import record_event
from apps.core.models import AuditAction, AuditEvent, EmailTemplate
from apps.core.notifications import check_template_syntax


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only: no add, change or delete for anyone (spec 12.5)."""

    list_display = ("at", "action", "actor", "object_type", "object_id", "ip")
    list_filter = ("action",)
    search_fields = ("object_type", "object_id", "actor__email")
    date_hierarchy = "at"
    actions = None

    def get_readonly_fields(self, request: HttpRequest, obj: AuditEvent | None = None) -> list[str]:
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: AuditEvent | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: AuditEvent | None = None) -> bool:
        return False


class EmailTemplateForm(forms.ModelForm):
    class Meta:
        model = EmailTemplate
        fields = ("name", "subject", "body_text", "body_html", "is_active")
        help_texts: ClassVar[dict[str, Any]] = {
            "body_text": _(
                "Variables: {{ titulo }}, {{ enlace }}, {{ destinatario.nombre }}, "
                "{{ ticket.number }}, {{ ticket.subject }}, {{ solicitante.nombre }}."
            ),
        }

    def _clean_body(self, name: str) -> str:
        """Browsers send CRLF from a textarea: keep plain LF, as the bootstrap stores it."""
        return str(self.cleaned_data.get(name, "")).replace("\r\n", "\n")

    def clean_body_text(self) -> str:
        return self._clean_body("body_text")

    def clean_body_html(self) -> str:
        return self._clean_body("body_html")

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        try:
            check_template_syntax(
                data.get("subject", ""), data.get("body_text", ""), data.get("body_html", "")
            )
        except TemplateSyntaxError as exc:
            raise forms.ValidationError(
                _("La plantilla tiene un error de sintaxis: %(error)s") % {"error": exc},
                code="template_syntax",
            ) from exc
        return data


@admin.register(EmailTemplate)
class EmailTemplateAdmin(SimpleHistoryAdmin):
    """Spec 9.3: the Administrador edits the mail templates; the bootstrap command creates
    them (no add) and they are deactivated, never deleted. Every change is audited (12.5)."""

    form = EmailTemplateForm
    list_display = ("name", "code", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("name", "code")
    readonly_fields = ("code",)
    actions = None

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
        record_event(
            AuditAction.CONFIG_CHANGED,
            obj=obj,
            request=request,
            detail={"code": obj.code, "fields": sorted(form.changed_data)},
        )
