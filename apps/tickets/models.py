"""Ticket, its status and assignment history and the yearly number sequences
(TKT-01, TKT-03, TKT-06; spec 8.2).

``contract`` (CON-02) and ``csat_score`` (TKT-10) arrive in later tasks. ``search_vector`` is
filled by a PostgreSQL trigger (spec 8.3, migration 0002), never by Python.
State changes happen only in ``apps.tickets.workflow`` (spec 7.3 rule 3); the CHECK
constraints below are the database's second line of defense for what each state requires.
"""

from __future__ import annotations

from typing import Any, ClassVar, NoReturn

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Q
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
        ]

    def __str__(self) -> str:
        return f"{self.number} · {self.subject}"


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
