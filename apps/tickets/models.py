"""Ticket, its status and assignment history, its thread, attachments and field events, and
the yearly number sequences (TKT-01, TKT-02, TKT-03, TKT-04, TKT-05, TKT-06; spec 8.2).

``contract`` (CON-02) and ``csat_score`` (TKT-10) arrive in later tasks. ``search_vector`` is
filled by a PostgreSQL trigger (spec 8.3, migration 0002), never by Python.
State changes happen only in ``apps.tickets.workflow`` (spec 7.3 rule 3); the CHECK
constraints below are the database's second line of defense for what each state requires.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal, NoReturn

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords

from apps.catalog.models import Impact, Priority, Urgency
from apps.core.models import BaseModel

GENERAL_SCOPE = "GENERAL"


class TicketStatus(models.TextChoices):
    """The seven states of spec 2.5."""

    NEW = "new", _("Nuevo")
    ASSIGNED = "assigned", _("Asignado")
    IN_PROGRESS = "in_progress", _("En progreso")
    ON_HOLD = "on_hold", _("En espera")
    RESOLVED = "resolved", _("Resuelto")
    CLOSED = "closed", _("Cerrado")
    CANCELLED = "cancelled", _("Cancelado")


OPEN_STATUSES: tuple[str, ...] = (
    TicketStatus.NEW,
    TicketStatus.ASSIGNED,
    TicketStatus.IN_PROGRESS,
    TicketStatus.ON_HOLD,
)
FINAL_STATUSES: tuple[str, ...] = (TicketStatus.CLOSED, TicketStatus.CANCELLED)
# The resolution clock is stopped in these states (spec 10.3 rules 3 and 5).
PAUSED_STATUSES: tuple[str, ...] = (TicketStatus.ON_HOLD, TicketStatus.RESOLVED)
# The resolution clock runs in these states: the ones SLA-01 checks for the resolution.
RUNNING_STATUSES: tuple[str, ...] = (
    TicketStatus.NEW,
    TicketStatus.ASSIGNED,
    TicketStatus.IN_PROGRESS,
)
# The two SLA targets of a ticket (spec 2.4): first response and resolution.
SlaKind = Literal["response", "resolution"]


class Channel(models.TextChoices):
    WEB = "web", _("Portal web")
    EMAIL = "email", _("Correo")
    PHONE = "phone", _("Teléfono")


class Ticket(BaseModel):
    """Incident or service request (spec 2.1, 8.2)."""

    number = models.CharField(_("número"), max_length=30, editable=False)
    ticket_type = models.ForeignKey(
        "catalog.TicketType",
        verbose_name=_("tipo"),
        on_delete=models.PROTECT,
        related_name="tickets",
    )
    subject = models.CharField(_("asunto"), max_length=255)
    description = models.TextField(_("descripción"), blank=True)
    requester = models.ForeignKey(
        "accounts.Contact",
        verbose_name=_("solicitante"),
        on_delete=models.PROTECT,
        related_name="tickets",
    )
    entity = models.ForeignKey(
        "contracts.Entity",
        verbose_name=_("entidad"),
        on_delete=models.PROTECT,
        related_name="tickets",
    )
    channel = models.CharField(_("canal"), max_length=10, choices=Channel.choices)
    status = models.CharField(
        _("estado"), max_length=20, choices=TicketStatus.choices, default=TicketStatus.NEW
    )
    impact = models.CharField(_("impacto"), max_length=10, choices=Impact.choices)
    urgency = models.CharField(_("urgencia"), max_length=10, choices=Urgency.choices)
    priority = models.CharField(_("prioridad"), max_length=2, choices=Priority.choices)
    priority_overridden = models.BooleanField(_("prioridad forzada"), default=False)
    category = models.ForeignKey(
        "catalog.Category",
        verbose_name=_("categoría"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="tickets",
    )
    group = models.ForeignKey(
        "staff.SupportGroup",
        verbose_name=_("grupo"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="tickets",
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("agente"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="assigned_tickets",
    )
    response_due = models.DateTimeField(_("vence primera respuesta"))
    resolution_due = models.DateTimeField(_("vence resolución"))
    # Spec 2.4: 75 % of each target consumed, in business time (TKT-07, TKT-08 "Por vencer").
    response_warn_at = models.DateTimeField(_("aviso de primera respuesta"))
    resolution_warn_at = models.DateTimeField(_("aviso de resolución"))
    first_response_at = models.DateTimeField(_("primera respuesta"), null=True, blank=True)
    resolved_at = models.DateTimeField(_("resuelto el"), null=True, blank=True)
    closed_at = models.DateTimeField(_("cerrado el"), null=True, blank=True)
    sla_paused_at = models.DateTimeField(_("SLA en pausa desde"), null=True, blank=True)
    paused_seconds = models.PositiveIntegerField(_("segundos hábiles en pausa"), default=0)
    response_breached = models.BooleanField(_("primera respuesta incumplida"), default=False)
    resolution_breached = models.BooleanField(_("resolución incumplida"), default=False)
    # SLA-01: marks of the notices sent. The 75 % warning once per target; the breach keeps
    # the instant of the deadline (not of its detection) and is permanent (spec 10.3 rule 6).
    response_warned_at = models.DateTimeField(
        _("aviso del 75 % de primera respuesta enviado"), null=True, blank=True
    )
    resolution_warned_at = models.DateTimeField(
        _("aviso del 75 % de resolución enviado"), null=True, blank=True
    )
    response_breached_at = models.DateTimeField(
        _("primera respuesta incumplida el"), null=True, blank=True
    )
    resolution_breached_at = models.DateTimeField(
        _("resolución incumplida el"), null=True, blank=True
    )
    closure_code = models.ForeignKey(
        "catalog.ClosureCode",
        verbose_name=_("código de cierre"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="tickets",
    )
    resolution_note = models.TextField(_("nota de solución"), blank=True)
    version = models.PositiveIntegerField(_("versión"), default=1, editable=False)
    # Spec 8.2, 8.3: number, subject and description; maintained by a database trigger.
    search_vector = SearchVectorField(null=True, editable=False)

    history = HistoricalRecords(excluded_fields=["search_vector"])

    # Read by apps that may not import tickets (spec 7.3 rule 4) through ``apps.get_model``.
    OPEN_STATUSES: ClassVar[tuple[str, ...]] = OPEN_STATUSES

    class Meta:
        verbose_name = _("ticket")
        verbose_name_plural = _("tickets")
        ordering = ("-created_at", "-id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["number"], name="tickets_ticket_number_uniq"),
            models.CheckConstraint(
                condition=Q(status__in=TicketStatus.values), name="tickets_ticket_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(channel__in=Channel.values), name="tickets_ticket_channel_valid"
            ),
            models.CheckConstraint(
                condition=Q(impact__in=Impact.values)
                & Q(urgency__in=Urgency.values)
                & Q(priority__in=Priority.values),
                name="tickets_ticket_itil_values_valid",
            ),
            models.CheckConstraint(
                condition=~Q(status=TicketStatus.ASSIGNED)
                | (Q(group__isnull=False) & Q(assignee__isnull=False)),
                name="tickets_ticket_assigned_requires_group_assignee",
            ),
            models.CheckConstraint(
                condition=~Q(status__in=[TicketStatus.RESOLVED, TicketStatus.CLOSED])
                | (
                    Q(category__isnull=False)
                    & Q(closure_code__isnull=False)
                    & ~Q(resolution_note="")
                    & Q(resolved_at__isnull=False)
                ),
                name="tickets_ticket_resolved_requirements",
            ),
            models.CheckConstraint(
                condition=~Q(status=TicketStatus.CANCELLED) | Q(closure_code__isnull=False),
                name="tickets_ticket_cancelled_requires_closure_code",
            ),
            models.CheckConstraint(
                condition=(Q(status__in=FINAL_STATUSES) & Q(closed_at__isnull=False))
                | (~Q(status__in=FINAL_STATUSES) & Q(closed_at__isnull=True)),
                name="tickets_ticket_final_iff_closed_at",
            ),
            models.CheckConstraint(
                condition=(Q(status__in=PAUSED_STATUSES) & Q(sla_paused_at__isnull=False))
                | (~Q(status__in=PAUSED_STATUSES) & Q(sla_paused_at__isnull=True)),
                name="tickets_ticket_paused_iff_waiting",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1), name="tickets_ticket_version_positive"
            ),
            models.CheckConstraint(
                condition=Q(response_breached=True, response_breached_at__isnull=False)
                | Q(response_breached=False, response_breached_at__isnull=True),
                name="tickets_ticket_response_breach_at",
            ),
            models.CheckConstraint(
                condition=Q(resolution_breached=True, resolution_breached_at__isnull=False)
                | Q(resolution_breached=False, resolution_breached_at__isnull=True),
                name="tickets_ticket_resolution_breach_at",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["status", "group"], name="tickets_status_group_idx"),
            models.Index(fields=["assignee", "status"], name="tickets_assignee_status_idx"),
            models.Index(fields=["entity", "created_at"], name="tickets_entity_created_idx"),
            models.Index(
                fields=["resolution_due"],
                condition=Q(status__in=OPEN_STATUSES),
                name="tickets_open_res_due_idx",
            ),
            models.Index(
                fields=["resolution_warn_at"],
                condition=Q(status__in=OPEN_STATUSES),
                name="tickets_open_res_warn_idx",
            ),
            GinIndex(fields=["search_vector"], name="tickets_search_gin"),
            # SLA-01: the batches of check_sla and auto_close_resolved (spec 10.2).
            models.Index(
                fields=["response_warn_at"],
                condition=Q(status__in=OPEN_STATUSES)
                & Q(first_response_at__isnull=True)
                & Q(response_warned_at__isnull=True)
                & Q(response_breached=False),
                name="tickets_sla_resp_warn_idx",
            ),
            models.Index(
                fields=["response_due"],
                condition=Q(status__in=OPEN_STATUSES)
                & Q(first_response_at__isnull=True)
                & Q(response_breached=False),
                name="tickets_sla_resp_due_idx",
            ),
            models.Index(
                fields=["resolution_warn_at"],
                condition=Q(status__in=RUNNING_STATUSES)
                & Q(resolution_warned_at__isnull=True)
                & Q(resolution_breached=False),
                name="tickets_sla_res_warn_idx",
            ),
            models.Index(
                fields=["resolution_due"],
                condition=Q(status__in=RUNNING_STATUSES) & Q(resolution_breached=False),
                name="tickets_sla_res_due_idx",
            ),
            models.Index(
                fields=["resolved_at"],
                condition=Q(status=TicketStatus.RESOLVED),
                name="tickets_resolved_at_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.number} · {self.subject}"

    def get_absolute_url(self) -> str:
        return reverse("tickets:detail", args=[self.number])


def _append_only() -> NoReturn:
    raise PermissionDenied("TicketStatusChange es solo de inserción.")


class TicketStatusChange(models.Model):
    """One state change of a ticket (spec 8.2); base of the time metrics. Insert-only."""

    ticket = models.ForeignKey(
        Ticket, verbose_name=_("ticket"), on_delete=models.PROTECT, related_name="status_changes"
    )
    from_status = models.CharField(
        _("estado anterior"), max_length=20, choices=TicketStatus.choices, blank=True
    )
    to_status = models.CharField(_("estado nuevo"), max_length=20, choices=TicketStatus.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("cambiado por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text=_("Vacío cuando el cambio lo hace el sistema."),
    )
    changed_at = models.DateTimeField(_("fecha del cambio"), default=timezone.now)
    reason = models.TextField(_("motivo"), blank=True)

    class Meta:
        verbose_name = _("cambio de estado")
        verbose_name_plural = _("cambios de estado")
        ordering = ("changed_at", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=(Q(from_status="") | Q(from_status__in=TicketStatus.values))
                & Q(to_status__in=TicketStatus.values),
                name="tickets_statuschange_values_valid",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["ticket", "changed_at"], name="tickets_chg_ticket_at_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.from_status or '—'} → {self.to_status}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            _append_only()
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        _append_only()


class AssignmentKind(models.TextChoices):
    """How a ticket changed hands (TKT-03, USR-03)."""

    TAKE = "take", _("Tomar")
    ASSIGN = "assign", _("Asignar")
    ESCALATE = "escalate", _("Escalar")
    RELEASE = "release", _("Liberar")


def _append_only_assignment() -> NoReturn:
    raise PermissionDenied("TicketAssignment es solo de inserción.")


class TicketAssignment(models.Model):
    """One change of a ticket's group or agent (TKT-03, USR-03). Insert-only.

    Feeds the assignment history of the record and the "resolved in first level without
    escalation" indicator (spec 11.2). ``by`` is empty when the system made the change.
    """

    ticket = models.ForeignKey(
        Ticket, verbose_name=_("ticket"), on_delete=models.PROTECT, related_name="assignments"
    )
    kind = models.CharField(_("tipo"), max_length=10, choices=AssignmentKind.choices)
    from_group = models.ForeignKey(
        "staff.SupportGroup",
        verbose_name=_("grupo anterior"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    to_group = models.ForeignKey(
        "staff.SupportGroup",
        verbose_name=_("grupo nuevo"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    from_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("agente anterior"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    to_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("agente nuevo"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    reason = models.TextField(_("motivo"), blank=True)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("realizado por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text=_("Vacío cuando el cambio lo hace el sistema."),
    )
    at = models.DateTimeField(_("fecha"), default=timezone.now)

    class Meta:
        verbose_name = _("cambio de asignación")
        verbose_name_plural = _("cambios de asignación")
        ordering = ("at", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(kind__in=AssignmentKind.values),
                name="tickets_assignment_kind_valid",
            ),
            models.CheckConstraint(
                condition=~Q(kind=AssignmentKind.ESCALATE) | ~Q(reason=""),
                name="tickets_assignment_escalate_requires_reason",
            ),
            models.CheckConstraint(
                condition=~Q(kind=AssignmentKind.TAKE) | Q(to_user__isnull=False),
                name="tickets_assignment_take_requires_user",
            ),
            models.CheckConstraint(
                condition=~Q(kind=AssignmentKind.RELEASE)
                | (Q(from_user__isnull=False) & Q(to_user__isnull=True)),
                name="tickets_assignment_release_clears_user",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["ticket", "at"], name="tickets_assign_ticket_at_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} · {self.ticket_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            _append_only_assignment()
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        _append_only_assignment()


class TicketSequence(models.Model):
    """Last number given in a (scope, year): ``scope`` is a type prefix or ``GENERAL``.

    Locked with ``select_for_update`` inside the ticket's creation transaction, so a
    rollback gives the number back (no gaps; TKT-01).
    """

    scope = models.CharField(_("alcance"), max_length=10)
    year = models.PositiveSmallIntegerField(_("vigencia"))
    last_number = models.PositiveIntegerField(_("último consecutivo"), default=0)

    class Meta:
        verbose_name = _("consecutivo de tickets")
        verbose_name_plural = _("consecutivos de tickets")
        ordering = ("-year", "scope")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["scope", "year"], name="tickets_sequence_scope_year_uniq"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.scope} {self.year}: {self.last_number}"


class SavedFilter(BaseModel):
    """Filters of the ticket list a user saved under a name (TKT-08; spec 8.2).

    A personal preference, not a business record: deleting it removes the row.
    ``query`` holds the list's URL parameters (view, filters and search).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("usuario"),
        on_delete=models.CASCADE,
        related_name="saved_filters",
    )
    name = models.CharField(_("nombre"), max_length=60)
    query = models.JSONField(_("consulta"), default=dict)

    class Meta:
        verbose_name = _("filtro guardado")
        verbose_name_plural = _("filtros guardados")
        ordering = ("name", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["user", "name"], name="tickets_savedfilter_user_name_uniq"
            ),
            models.CheckConstraint(
                condition=~Q(name=""), name="tickets_savedfilter_name_not_empty"
            ),
        ]

    def __str__(self) -> str:
        return self.name


# --- Thread and timeline (TKT-04, TKT-02) ----------------------------------------------------


class MessageKind(models.TextChoices):
    """TKT-04: a public reply goes to the requester by email; an internal note never does."""

    PUBLIC = "public", _("Respuesta pública")
    INTERNAL = "internal", _("Nota interna")


def _append_only_message() -> NoReturn:
    raise PermissionDenied("TicketMessage es solo de inserción.")


class TicketMessage(models.Model):
    """One message of a ticket's thread (TKT-04). Insert-only except ``sent_at``.

    ``author`` is empty only in internal notes written by the system (TKT-05, T49).

    Deviation from spec 8.2 (``TicketComment``) asked by task T46: the author is always a
    ``User`` (``author_contact`` and ``inbound_email`` arrive with MAIL-03), the body is
    plain text shown escaped with its line breaks, and there is no "sistema" kind (state
    and field changes are ``TicketStatusChange`` and ``TicketEvent``). The Message-ID of
    the outgoing email lives here because ``OutboundEmail`` belongs to mailintake, which
    tickets may not import (spec 7.3 rule 4); it prepares the threading of MAIL-03.
    """

    ticket = models.ForeignKey(
        Ticket, verbose_name=_("ticket"), on_delete=models.PROTECT, related_name="messages"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("autor"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text=_("Vacío en las notas internas que escribe el sistema."),
    )
    kind = models.CharField(_("tipo"), max_length=10, choices=MessageKind.choices)
    body = models.TextField(_("mensaje"))
    time_spent_minutes = models.PositiveIntegerField(
        _("tiempo dedicado (minutos)"), null=True, blank=True
    )
    created_at = models.DateTimeField(_("fecha"), default=timezone.now)
    email_message_id = models.CharField(_("Message-ID del correo"), max_length=255, blank=True)
    sent_at = models.DateTimeField(_("enviado el"), null=True, blank=True)

    class Meta:
        verbose_name = _("mensaje del ticket")
        verbose_name_plural = _("mensajes del ticket")
        ordering = ("created_at", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(kind__in=MessageKind.values), name="tickets_message_kind_valid"
            ),
            models.CheckConstraint(condition=~Q(body=""), name="tickets_message_body_not_empty"),
            models.CheckConstraint(
                condition=Q(time_spent_minutes__isnull=True) | Q(time_spent_minutes__gt=0),
                name="tickets_message_time_spent_positive",
            ),
            models.CheckConstraint(
                condition=~Q(kind=MessageKind.INTERNAL)
                | (Q(email_message_id="") & Q(sent_at__isnull=True)),
                name="tickets_message_internal_never_emailed",
            ),
            models.CheckConstraint(
                condition=Q(sent_at__isnull=True) | ~Q(email_message_id=""),
                name="tickets_message_sent_requires_message_id",
            ),
            models.UniqueConstraint(
                fields=["email_message_id"],
                condition=~Q(email_message_id=""),
                name="tickets_message_email_id_uniq",
            ),
            # TKT-05: only the system writes without author, and only internal notes.
            models.CheckConstraint(
                condition=Q(author__isnull=False) | Q(kind=MessageKind.INTERNAL),
                name="tickets_message_system_only_internal",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["ticket", "created_at"], name="tickets_msg_ticket_at_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} · {self.ticket_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding and set(kwargs.get("update_fields") or ()) != {"sent_at"}:
            _append_only_message()
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        _append_only_message()

    @property
    def is_internal(self) -> bool:
        return self.kind == MessageKind.INTERNAL

    @property
    def is_system(self) -> bool:
        """TKT-05: an internal note written by the system (for example, a blocked file)."""
        return self.author_id is None


class EventKind(models.TextChoices):
    FIELD_CHANGED = "field_changed", _("Cambio de campo")
    PRIORITY_FORCED = "priority_forced", _("Prioridad forzada")


class EventField(models.TextChoices):
    """Ticket fields whose changes the timeline shows (TKT-04, TKT-02)."""

    IMPACT = "impact", _("Impacto")
    URGENCY = "urgency", _("Urgencia")
    PRIORITY = "priority", _("Prioridad")
    CATEGORY = "category", _("Categoría")
    CLOSURE_CODE = "closure_code", _("Código de cierre")
    # TKT-12: data edited from the record.
    SUBJECT = "subject", _("Asunto")
    DESCRIPTION = "description", _("Descripción")
    TICKET_TYPE = "ticket_type", _("Tipo")
    CHANNEL = "channel", _("Canal")
    REQUESTER = "requester", _("Solicitante")
    ENTITY = "entity", _("Entidad")


def _append_only_event() -> NoReturn:
    raise PermissionDenied("TicketEvent es solo de inserción.")


class TicketEvent(models.Model):
    """One change of a ticket field, written only by the services (TKT-04). Insert-only.

    States stay in ``TicketStatusChange`` and assignments in ``TicketAssignment``; the
    timeline joins the three. Values are stored as text (choice codes, primary keys, or the
    whole subject and description of TKT-12).
    ``is_internal`` hides the event from Solicitante and Consulta (all field events are
    internal in T46). ``by`` is empty when the system made the change.
    """

    ticket = models.ForeignKey(
        Ticket, verbose_name=_("ticket"), on_delete=models.PROTECT, related_name="events"
    )
    kind = models.CharField(_("tipo"), max_length=20, choices=EventKind.choices)
    field = models.CharField(_("campo"), max_length=20, choices=EventField.choices)
    # Text, not 255 characters: TKT-12 keeps the whole previous description.
    old_value = models.TextField(_("valor anterior"), blank=True)
    new_value = models.TextField(_("valor nuevo"), blank=True)
    reason = models.TextField(_("justificación"), blank=True)
    is_internal = models.BooleanField(_("interno"), default=True)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("realizado por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text=_("Vacío cuando el cambio lo hace el sistema."),
    )
    at = models.DateTimeField(_("fecha"), default=timezone.now)

    class Meta:
        verbose_name = _("evento del ticket")
        verbose_name_plural = _("eventos del ticket")
        ordering = ("at", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(kind__in=EventKind.values) & Q(field__in=EventField.values),
                name="tickets_event_kind_field_valid",
            ),
            models.CheckConstraint(
                condition=~Q(kind=EventKind.PRIORITY_FORCED)
                | (Q(field=EventField.PRIORITY) & ~Q(reason="")),
                name="tickets_event_forced_requires_reason",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=["ticket", "at"], name="tickets_event_ticket_at_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_field_display()} · {self.ticket_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            _append_only_event()
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        _append_only_event()


# --- Attachments (TKT-05) -----------------------------------------------------------------------

# TKT-05 (T49): 25 MB per file and per message, decimal (also under clamd's StreamMaxLength).
ATTACHMENT_MAX_SIZE = 25_000_000


class AttachmentScanStatus(models.TextChoices):
    """Antivirus status of an attachment (spec 12.2: fail closed)."""

    PENDING = "pending", _("En revisión")
    CLEAN = "clean", _("Limpio")
    INFECTED = "infected", _("Bloqueado por antivirus")
    QUARANTINED = "quarantined", _("En cuarentena")


SCANNED_STATUSES: tuple[str, ...] = (AttachmentScanStatus.CLEAN, AttachmentScanStatus.INFECTED)
RESCAN_STATUSES: tuple[str, ...] = (AttachmentScanStatus.PENDING, AttachmentScanStatus.QUARANTINED)


class Attachment(models.Model):
    """A file of a thread message or of the ticket's description (TKT-05, MAIL-02; spec 8.2).

    ``message`` is empty in the files of the description: those of the email that opened the
    ticket (MAIL-02), whose body is the description and not a message. Those files have no
    ``uploaded_by`` either. ``is_inline`` marks the images embedded in the email's body.

    The content lives in the private ``attachments`` storage under ``storage_path``, never at a
    URL. It can be downloaded only when ``scan_status`` is clean; an infected file loses its
    content and keeps this row. Deviation from spec 8.2 asked by T49: ``message`` instead of
    ``comment`` (TicketMessage, T46) and ``detected_mime`` instead of ``content_type``: the type
    comes from the content (python-magic), never from the browser. ``ticket`` repeats
    ``message.ticket`` (set by the service) for TKT-09 and retention (RNF-08).
    """

    ticket = models.ForeignKey(
        Ticket, verbose_name=_("ticket"), on_delete=models.PROTECT, related_name="attachments"
    )
    message = models.ForeignKey(
        TicketMessage,
        verbose_name=_("mensaje"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="attachments",
        help_text=_("Vacío en los anexos de la descripción del ticket."),
    )
    original_name = models.CharField(_("nombre original"), max_length=255)
    stored_name = models.UUIDField(_("nombre almacenado"), editable=False)
    size = models.PositiveBigIntegerField(_("tamaño (bytes)"))
    sha256 = models.CharField(_("SHA-256"), max_length=64)
    detected_mime = models.CharField(_("tipo detectado"), max_length=100)
    scan_status = models.CharField(
        _("estado del antivirus"),
        max_length=12,
        choices=AttachmentScanStatus.choices,
        default=AttachmentScanStatus.PENDING,
    )
    scanned_at = models.DateTimeField(_("analizado el"), null=True, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("subido por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text=_("Vacío en los anexos que llegan por correo."),
    )
    is_inline = models.BooleanField(_("imagen incrustada"), default=False)
    created_at = models.DateTimeField(_("fecha"), default=timezone.now)

    class Meta:
        verbose_name = _("anexo")
        verbose_name_plural = _("anexos")
        ordering = ("created_at", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["stored_name"], name="tickets_attachment_stored_name_uniq"
            ),
            models.CheckConstraint(
                condition=Q(scan_status__in=AttachmentScanStatus.values),
                name="tickets_attachment_scan_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(size__gt=0) & Q(size__lte=ATTACHMENT_MAX_SIZE),
                name="tickets_attachment_size_range",
            ),
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="tickets_attachment_sha256_hex",
            ),
            models.CheckConstraint(
                condition=~Q(original_name=""), name="tickets_attachment_name_not_empty"
            ),
            models.CheckConstraint(
                condition=(Q(scan_status__in=SCANNED_STATUSES) & Q(scanned_at__isnull=False))
                | (~Q(scan_status__in=SCANNED_STATUSES) & Q(scanned_at__isnull=True)),
                name="tickets_attachment_scanned_iff_final",
            ),
            # MAIL-02: only a file of the description may come without a user.
            models.CheckConstraint(
                condition=Q(message__isnull=True) | Q(uploaded_by__isnull=False),
                name="tickets_attachment_message_has_uploader",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            # The sweep of rescan_attachments (spec 12.2).
            models.Index(
                fields=["created_at"],
                condition=Q(scan_status__in=RESCAN_STATUSES),
                name="tickets_attach_rescan_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.original_name

    def delete(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise PermissionDenied("Los anexos no se borran: se conserva el registro.")

    @property
    def storage_path(self) -> str:
        """Path in the ``attachments`` storage: ``ab/abcdef…`` (no user input in it)."""
        return storage_path_for(self.stored_name.hex)

    @property
    def is_downloadable(self) -> bool:
        return self.scan_status == AttachmentScanStatus.CLEAN


def storage_path_for(stored_hex: str) -> str:
    return f"{stored_hex[:2]}/{stored_hex}"
