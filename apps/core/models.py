"""Base model, append-only audit log, notifications and mail templates (spec 8, 8.2 rows
core.AuditEvent and core.Notification, 9.3, 10.4, 12.5)."""

from __future__ import annotations

from typing import Any, ClassVar, NoReturn

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords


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
    ATTACHMENT_INFECTED = "attachment_infected", _("Anexo bloqueado por antivirus")
    SENSITIVE_DATA_VIEWED = "sensitive_data_viewed", _("Consulta de datos sensibles")
    REJECTED_INBOX_ACTION = "rejected_inbox_action", _("Acción en bandeja de rechazados")
    STAFF_CREATED = "staff_created", _("Creación de ficha de personal")
    STAFF_UPDATED = "staff_updated", _("Edición de ficha de personal")
    STAFF_RETIRED = "staff_retired", _("Retiro de personal")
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
    TICKET_RELEASED = "ticket_released", _("Devolución de ticket a la cola del grupo")
    TICKET_PUBLIC_REPLY = "ticket_public_reply", _("Respuesta pública en ticket")
    TICKET_INTERNAL_NOTE = "ticket_internal_note", _("Nota interna en ticket")
    TICKET_STATUS_CHANGED = "ticket_status_changed", _("Cambio de estado de ticket")
    TICKET_PRIORITY_FORCED = "ticket_priority_forced", _("Prioridad de ticket forzada")
    TICKET_CLASSIFICATION_CHANGED = (
        "ticket_classification_changed",
        _("Cambio de impacto o urgencia de ticket"),
    )
    TICKET_UPDATED = "ticket_updated", _("Edición de datos de ticket")  # TKT-12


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


# --- Notifications (NOT-01; spec 8.2 row core.Notification, 10.4) ---------------------------


class NotificationEvent(models.TextChoices):
    """Events that notify someone (spec 10.4). Each one has a mail template (spec 9.3).

    The SLA events are defined for T48 and not raised yet.
    """

    TICKET_ASSIGNED = "ticket_assigned", _("Ticket asignado a una persona")
    TICKET_GROUP_ASSIGNED = "ticket_group_assigned", _("Ticket en la cola del grupo")
    TICKET_ESCALATED = "ticket_escalated", _("Ticket escalado")
    TICKET_REQUESTER_REPLY = "ticket_requester_reply", _("Respuesta del solicitante")
    TICKET_RESOLVED = "ticket_resolved", _("Ticket resuelto")
    TICKET_PRIORITY_FORCED = "ticket_priority_forced", _("Prioridad forzada")
    TICKET_P1 = "ticket_p1", _("Ticket P1 Crítica")
    USER_DEACTIVATED = "user_deactivated", _("Usuario desactivado")
    SLA_WARNING = "sla_warning", _("SLA al 75 %")
    SLA_BREACHED = "sla_breached", _("SLA incumplido")
    MAILBOX_POLL_FAILED = "mailbox_poll_failed", _("Fallo de lectura de buzón")  # MAIL-01


class Notification(models.Model):
    """One notice for one person: the bell and, if they want it, an email (NOT-01, 10.4).

    Deviation from spec 8.2 asked by task T47: the fields are ``recipient``, ``event`` and
    ``title`` (spec: ``user``, ``kind``, ``text``), and ``context`` keeps the plain-text
    variables of the mail template, because the email task receives only the id (10.1).
    ``url`` is a path inside the site (checked by the database), never an absolute URL.
    Written only by ``apps.core.services.notify`` and the read/unread services.
    """

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("destinatario"),
        on_delete=models.PROTECT,
        related_name="notifications",
    )
    event = models.CharField(_("evento"), max_length=40, choices=NotificationEvent.choices)
    title = models.CharField(_("título"), max_length=255)
    url = models.CharField(_("enlace"), max_length=500)
    context = models.JSONField(_("variables"), default=dict, blank=True)
    created_at = models.DateTimeField(_("creada el"), default=timezone.now, editable=False)
    read_at = models.DateTimeField(_("leída el"), null=True, blank=True)
    email_sent_at = models.DateTimeField(_("correo enviado el"), null=True, blank=True)

    class Meta:
        verbose_name = _("notificación")
        verbose_name_plural = _("notificaciones")
        ordering = ("-created_at", "-id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(url__startswith="/"), name="core_notification_url_internal_ck"
            ),
            models.CheckConstraint(
                condition=Q(event__in=NotificationEvent.values),
                name="core_notification_event_valid_ck",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["recipient", "read_at"], name="core_notif_recip_read_idx"),
            models.Index(fields=["recipient", "-created_at"], name="core_notif_recip_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.event} → {self.recipient_id}"


class EmailTemplate(BaseModel):
    """Mail template editable by the Administrador (spec 9.3, 14.3; NOT-01).

    ``code`` names what it is for (one per ``NotificationEvent``). The bootstrap command
    creates the missing ones; they are edited in the admin and never deleted. Subject and
    bodies are Django templates rendered only with plain-text variables
    (``apps.core.notifications``).
    """

    code = models.CharField(_("código"), max_length=60)
    name = models.CharField(_("nombre"), max_length=150)
    subject = models.CharField(_("asunto"), max_length=200)
    body_text = models.TextField(_("cuerpo en texto plano"))
    body_html = models.TextField(_("cuerpo en HTML"))
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("plantilla de correo")
        verbose_name_plural = _("plantillas de correo")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["code"],
                name="core_emailtemplate_code_uniq",
                violation_error_message=_("Ya existe una plantilla con ese código."),
            ),
        ]

    def __str__(self) -> str:
        return self.name
