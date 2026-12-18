"""Base model and append-only audit log (spec 8, 8.2 row core.AuditEvent, 12.5)."""

from __future__ import annotations

from typing import Any, ClassVar, NoReturn

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class BaseModel(models.Model):
    """Abstract base: timestamps plus optional author/editor (spec 8)."""

    created_at = models.DateTimeField(_("creado el"), auto_now_add=True)
    updated_at = models.DateTimeField(_("actualizado el"), auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("creado por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("actualizado por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )

    class Meta:
        abstract = True


class AuditAction(models.TextChoices):
    """Initial audited actions, derived from spec 12.5."""

    LOGIN_SUCCESS = "login_success", _("Inicio de sesión exitoso")
    LOGIN_FAILED = "login_failed", _("Inicio de sesión fallido")
    LOGOUT = "logout", _("Cierre de sesión")
    LOCKOUT = "lockout", _("Bloqueo por intentos")
    MFA_ENABLED = "mfa_enabled", _("Activación de MFA")
    MFA_RESET = "mfa_reset", _("Restablecimiento de MFA")
    USER_CREATED = "user_created", _("Creación de usuario")
    USER_ROLE_CHANGED = "user_role_changed", _("Cambio de rol de usuario")
    USER_EMAIL_CHANGED = "user_email_changed", _("Cambio de correo de usuario")
    ACTIVATION_LINK_RESENT = "activation_link_resent", _("Reenvío de enlace de activación")
    USER_DEACTIVATED = "user_deactivated", _("Desactivación de usuario")
    USER_REACTIVATED = "user_reactivated", _("Reactivación de usuario")
    PASSWORD_RESET_REQUESTED = (
        "password_reset_requested",
        _("Solicitud de restablecimiento de contraseña"),
    )
    PASSWORD_RESET_COMPLETED = "password_reset_completed", _("Restablecimiento de contraseña")
    CONFIG_CHANGED = "config_changed", _("Cambio de configuración")
    REPORT_EXPORTED = "report_exported", _("Exportación de reporte")
    ATTACHMENT_DOWNLOADED = "attachment_downloaded", _("Descarga de anexo")
    SENSITIVE_DATA_VIEWED = "sensitive_data_viewed", _("Consulta de datos sensibles")
    REJECTED_INBOX_ACTION = "rejected_inbox_action", _("Acción en bandeja de rechazados")
    STAFF_CREATED = "staff_created", _("Creación de ficha de personal")
    STAFF_UPDATED = "staff_updated", _("Edición de ficha de personal")
    STAFF_DOCUMENT_SEARCHED = (
        "staff_document_searched",
        _("Búsqueda de personal por documento"),
    )
    ABSENCE_CREATED = "absence_created", _("Registro de ausencia de personal")
    ABSENCE_CANCELLED = "absence_cancelled", _("Cancelación de ausencia de personal")
    TICKET_CREATED = "ticket_created", _("Creación de ticket")
    TICKET_TAKEN = "ticket_taken", _("Toma de ticket")
    TICKET_ASSIGNED = "ticket_assigned", _("Asignación de ticket")
    TICKET_ESCALATED = "ticket_escalated", _("Escalamiento de ticket")
    TICKET_RELEASED = "ticket_released", _("Liberación de ticket de usuario desactivado")
    TICKET_PUBLIC_REPLY = "ticket_public_reply", _("Respuesta pública en ticket")
    TICKET_INTERNAL_NOTE = "ticket_internal_note", _("Nota interna en ticket")
    TICKET_STATUS_CHANGED = "ticket_status_changed", _("Cambio de estado de ticket")
    TICKET_PRIORITY_FORCED = "ticket_priority_forced", _("Prioridad de ticket forzada")
    TICKET_CLASSIFICATION_CHANGED = (
        "ticket_classification_changed",
        _("Cambio de impacto o urgencia de ticket"),
    )


def _append_only() -> NoReturn:
    raise PermissionDenied("AuditEvent es solo de inserción.")


class AuditEventQuerySet(models.QuerySet["AuditEvent"]):
    """Blocks bulk mutation shortcuts; the DB trigger is the second layer."""

    def update(self, **kwargs: Any) -> NoReturn:
        _append_only()

    def delete(self) -> NoReturn:
        _append_only()

    def bulk_update(self, *args: Any, **kwargs: Any) -> NoReturn:
        _append_only()


class AuditEvent(models.Model):
    """Insert-only audit record (spec 12.5). Retained 5 years."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("actor"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_events",
    )
    action = models.CharField(_("acción"), max_length=50, choices=AuditAction.choices)
    object_type = models.CharField(_("tipo de objeto"), max_length=100, blank=True)
    object_id = models.CharField(_("id del objeto"), max_length=64, blank=True)
    ip = models.GenericIPAddressField(_("IP"), null=True, blank=True)
    user_agent = models.CharField(_("agente de usuario"), max_length=500, blank=True)
    detail = models.JSONField(_("detalle"), default=dict, blank=True)
    at = models.DateTimeField(_("fecha y hora"), default=timezone.now, editable=False)

    objects = AuditEventQuerySet.as_manager()

    class Meta:
        verbose_name = _("evento de auditoría")
        verbose_name_plural = _("eventos de auditoría")
        ordering = ("-at", "-id")
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["object_type", "object_id"], name="audit_object_idx"),
            models.Index(fields=["actor", "at"], name="audit_actor_at_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M:%S} {self.action}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            _append_only()
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        _append_only()
