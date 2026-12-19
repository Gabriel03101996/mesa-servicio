"""Catalog models: ITIL configuration, business calendars and holidays (spec 2.1-2.4, 8.2)."""

from __future__ import annotations

import itertools
import re
from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
PREFIX_RE = r"^[A-Z]{2,5}$"
MIN_NUMBER_DIGITS = 3
DEFAULT_NUMBER_DIGITS = 6


def _parse_time(value: Any, day: str) -> str:
    if not isinstance(value, str) or not _TIME_RE.match(value):
        raise ValidationError(
            _("Hora inválida «%(value)s» en %(day)s: use el formato HH:MM."),
            code="invalid_time",
            params={"value": value, "day": day},
        )
    return value


def validate_work_hours(value: Any) -> None:
    """Validate ``{"mon": [["07:00", "17:00"]], ...}`` (spec 8.2, BusinessCalendar)."""
    if not isinstance(value, dict):
        raise ValidationError(
            _("El horario debe ser un objeto por día de la semana."), code="invalid"
        )
    for day, ranges in value.items():
        if day not in WEEKDAYS:
            raise ValidationError(
                _("Día desconocido «%(day)s»; use mon, tue, wed, thu, fri, sat o sun."),
                code="invalid_day",
                params={"day": day},
            )
        if not isinstance(ranges, list):
            raise ValidationError(
                _("El día %(day)s debe ser una lista de franjas."),
                code="invalid",
                params={"day": day},
            )
        parsed: list[tuple[str, str]] = []
        for slot in ranges:
            if not isinstance(slot, list | tuple) or len(slot) != 2:
                raise ValidationError(
                    _("Cada franja de %(day)s debe tener inicio y fin."),
                    code="invalid",
                    params={"day": day},
                )
            start, end = _parse_time(slot[0], day), _parse_time(slot[1], day)
            if start >= end:
                raise ValidationError(
                    _("En %(day)s el inicio (%(start)s) debe ser menor que el fin (%(end)s)."),
                    code="start_after_end",
                    params={"day": day, "start": start, "end": end},
                )
            parsed.append((start, end))
        parsed.sort()
        for (_s1, e1), (s2, _e2) in itertools.pairwise(parsed):
            if s2 < e1:
                raise ValidationError(
                    _("Las franjas de %(day)s se solapan."),
                    code="overlap",
                    params={"day": day},
                )


# Names of the default calendars (spec 2.4), created by the bootstrap.
BUSINESS_CALENDAR_NAME = "Horario hábil"
CALENDAR_24X7_NAME = "24x7"


class BusinessCalendar(BaseModel):
    """Working schedule used to measure SLA time (spec 2.4)."""

    name = models.CharField(_("nombre"), max_length=100)
    is_24x7 = models.BooleanField(_("24x7"), default=False)
    work_hours = models.JSONField(
        _("horario hábil"),
        default=dict,
        blank=True,
        validators=[validate_work_hours],
        help_text=_('Por día: {"mon": [["07:00", "17:00"]]}. Se ignora si es 24x7.'),
    )
    is_active = models.BooleanField(_("activo"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("calendario hábil")
        verbose_name_plural = _("calendarios hábiles")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["name"], name="catalog_calendar_name_uniq"),
        ]

    def __str__(self) -> str:
        return self.name


class Holiday(BaseModel):
    """A non-working day of a calendar (spec 8.2)."""

    calendar = models.ForeignKey(
        BusinessCalendar,
        verbose_name=_("calendario"),
        on_delete=models.PROTECT,
        related_name="holidays",
    )
    date = models.DateField(_("fecha"))
    name = models.CharField(_("nombre"), max_length=150)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("festivo")
        verbose_name_plural = _("festivos")
        ordering = ("date",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["calendar", "date"], name="catalog_holiday_cal_date_uniq"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date:%Y-%m-%d} {self.name}"


# --- ITIL choices (spec 2.1, 2.3) ----------------------------------------------------------
class Impact(models.TextChoices):
    HIGH = "high", _("Alto")
    MEDIUM = "medium", _("Medio")
    LOW = "low", _("Bajo")


class Urgency(models.TextChoices):
    HIGH = "high", _("Alta")
    MEDIUM = "medium", _("Media")
    LOW = "low", _("Baja")


class Priority(models.TextChoices):
    P1 = "P1", _("P1 Crítica")
    P2 = "P2", _("P2 Alta")
    P3 = "P3", _("P3 Media")
    P4 = "P4", _("P4 Baja")


class ItilClass(models.TextChoices):
    """ITIL class of a ticket type: decides the flow of spec 2.1."""

    INCIDENT = "incident", _("Incidente")
    SERVICE_REQUEST = "service_request", _("Solicitud de servicio")


class NumberingMode(models.TextChoices):
    """How ticket numbers are counted within a year (spec 2.1)."""

    BY_TYPE = "by_type", _("Por tipo")
    GENERAL = "general", _("General")


class ClosureScope(models.TextChoices):
    INCIDENT = "incident", _("Incidente")
    SERVICE_REQUEST = "service_request", _("Solicitud de servicio")
    BOTH = "both", _("Ambos")


class ClosureUsage(models.TextChoices):
    """When a closure code is used: resolving or cancelling a ticket (spec 2.5)."""

    RESOLVE = "resolve", _("Al resolver")
    CANCEL = "cancel", _("Al cancelar")


# --- ITIL configuration (spec 2.2-2.4, 8.2) ------------------------------------------------
class Service(BaseModel):
    """First level of the categorization (spec 2.2)."""

    name = models.CharField(_("nombre"), max_length=150)
    description = models.TextField(_("descripción"), blank=True)
    is_active = models.BooleanField(_("activo"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("servicio")
        verbose_name_plural = _("servicios")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["name"], name="catalog_service_name_uniq"),
        ]

    def __str__(self) -> str:
        return self.name


class TicketType(BaseModel):
    """Configurable ticket type with its ITIL class and number prefix (spec 2.1)."""

    name = models.CharField(_("nombre"), max_length=100)
    itil_class = models.CharField(_("clase ITIL"), max_length=20, choices=ItilClass.choices)
    prefix = models.CharField(
        _("sigla"),
        max_length=5,
        validators=[
            RegexValidator(
                PREFIX_RE,
                message=_("La sigla debe tener de 2 a 5 letras mayúsculas sin tildes (A-Z)."),
                code="invalid_prefix",
            )
        ],
        help_text=_("De 2 a 5 letras mayúsculas; encabeza el número del ticket (INC-2027-000001)."),
    )
    is_active = models.BooleanField(_("activo"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("tipo de ticket")
        verbose_name_plural = _("tipos de ticket")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["name"], name="catalog_tickettype_name_uniq"),
            models.UniqueConstraint(fields=["prefix"], name="catalog_tickettype_prefix_uniq"),
            models.CheckConstraint(
                condition=Q(itil_class__in=ItilClass.values),
                name="catalog_tickettype_itil_class_valid",
            ),
            models.CheckConstraint(
                condition=Q(prefix__regex=PREFIX_RE),
                name="catalog_tickettype_prefix_format",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.prefix} · {self.name}"


class NumberingPolicy(BaseModel):
    """How the tickets of one year are numbered (spec 2.1).

    It cannot change once the year has tickets (``selectors.policy_is_locked``).
    """

    year = models.PositiveSmallIntegerField(_("vigencia"))
    mode = models.CharField(
        _("modo"), max_length=10, choices=NumberingMode.choices, default=NumberingMode.BY_TYPE
    )
    digits = models.PositiveSmallIntegerField(
        _("dígitos"),
        default=DEFAULT_NUMBER_DIGITS,
        validators=[MinValueValidator(MIN_NUMBER_DIGITS)],
        help_text=_("Ceros a la izquierda del consecutivo; mínimo 3."),
    )
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("política de numeración")
        verbose_name_plural = _("políticas de numeración")
        ordering = ("-year",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["year"], name="catalog_numberingpolicy_year_uniq"),
            models.CheckConstraint(
                condition=Q(mode__in=NumberingMode.values),
                name="catalog_numberingpolicy_mode_valid",
            ),
            models.CheckConstraint(
                condition=Q(digits__gte=MIN_NUMBER_DIGITS),
                name="catalog_numberingpolicy_digits_min",
            ),
            models.CheckConstraint(
                condition=Q(year__gte=2000), name="catalog_numberingpolicy_year_min"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.year} · {self.get_mode_display()} · {self.digits}"


class Category(BaseModel):
    """Category (level 1, no parent) or subcategory (level 2) of a service (spec 2.2).

    A subcategory cannot have children. The database enforces it with the trigger of
    migration 0003; ``clean`` gives the same rules a readable message.
    """

    LEVEL_CATEGORY = 1
    LEVEL_SUBCATEGORY = 2

    service = models.ForeignKey(
        Service, verbose_name=_("servicio"), on_delete=models.PROTECT, related_name="categories"
    )
    parent = models.ForeignKey(
        "self",
        verbose_name=_("categoría padre"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
    )
    name = models.CharField(_("nombre"), max_length=150)
    level = models.PositiveSmallIntegerField(_("nivel"), default=LEVEL_CATEGORY, editable=False)
    default_ticket_type = models.ForeignKey(
        TicketType,
        verbose_name=_("tipo de ticket sugerido"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="default_for_categories",
    )
    default_priority = models.CharField(
        _("prioridad por defecto"), max_length=2, choices=Priority.choices, blank=True
    )
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("categoría")
        verbose_name_plural = _("categorías")
        ordering = ("service__name", "level", "name")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            # NULLS NOT DISTINCT: two level-1 categories of a service cannot share a name.
            models.UniqueConstraint(
                fields=["service", "parent", "name"],
                name="catalog_category_service_parent_name_uniq",
                nulls_distinct=False,
            ),
            models.CheckConstraint(
                condition=(Q(parent__isnull=True) & Q(level=1))
                | (Q(parent__isnull=False) & Q(level=2)),
                name="catalog_category_level_matches_parent",
            ),
            models.CheckConstraint(
                condition=Q(parent__isnull=True) | ~Q(parent=F("id")),
                name="catalog_category_not_own_parent",
            ),
            models.CheckConstraint(
                condition=Q(default_priority="") | Q(default_priority__in=Priority.values),
                name="catalog_category_default_priority_valid",
            ),
        ]

    def __str__(self) -> str:
        parent = self.parent
        if parent is not None:
            return f"{self.service} / {parent.name} / {self.name}"
        return f"{self.service} / {self.name}"

    def clean(self) -> None:
        super().clean()
        if (
            self.pk is not None
            and self.service_id is not None
            and self.children.exclude(service_id=self.service_id).exists()
        ):
            raise ValidationError(
                {
                    "service": ValidationError(
                        _("Una categoría con subcategorías no puede cambiar de servicio."),
                        code="category_with_children_service",
                    )
                }
            )
        parent = self.parent
        if parent is None:
            return
        if parent.parent_id is not None:
            raise ValidationError(
                {
                    "parent": ValidationError(
                        _("Una subcategoría no puede tener subcategorías."),
                        code="subcategory_with_children",
                    )
                }
            )
        if self.service_id is not None and parent.service_id != self.service_id:
            raise ValidationError(
                {
                    "parent": ValidationError(
                        _("La categoría padre debe pertenecer al mismo servicio."),
                        code="parent_other_service",
                    )
                }
            )
        if self.pk is not None and self.children.exists():
            raise ValidationError(
                {
                    "parent": ValidationError(
                        _("Una categoría con subcategorías no puede volverse subcategoría."),
                        code="category_with_children",
                    )
                }
            )

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.level = self.LEVEL_CATEGORY if self.parent_id is None else self.LEVEL_SUBCATEGORY
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "parent" in update_fields:
            kwargs["update_fields"] = {*update_fields, "level"}
        super().save(*args, **kwargs)


class PriorityMatrix(BaseModel):
    """One cell of the impact x urgency matrix (spec 2.3)."""

    impact = models.CharField(_("impacto"), max_length=10, choices=Impact.choices)
    urgency = models.CharField(_("urgencia"), max_length=10, choices=Urgency.choices)
    priority = models.CharField(_("prioridad"), max_length=2, choices=Priority.choices)
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("celda de la matriz de prioridad")
        verbose_name_plural = _("matriz de prioridad")
        ordering = ("impact", "urgency")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["impact", "urgency"], name="catalog_prioritymatrix_impact_urgency_uniq"
            ),
            models.CheckConstraint(
                condition=Q(impact__in=Impact.values)
                & Q(urgency__in=Urgency.values)
                & Q(priority__in=Priority.values),
                name="catalog_prioritymatrix_values_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_impact_display()} / {self.get_urgency_display()}: {self.priority}"


class SLAPolicy(BaseModel):
    """Set of SLA targets; contracts point to theirs with Contract.sla_policy (spec 7.3)."""

    name = models.CharField(_("nombre"), max_length=150)
    is_default = models.BooleanField(_("por defecto"), default=False)
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("política de SLA")
        verbose_name_plural = _("políticas de SLA")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["name"], name="catalog_slapolicy_name_uniq"),
            models.UniqueConstraint(
                fields=["is_default"],
                condition=Q(is_default=True),
                name="catalog_slapolicy_single_default",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class SLATarget(BaseModel):
    """Response and resolution targets of a policy for one priority (spec 2.4)."""

    policy = models.ForeignKey(
        SLAPolicy, verbose_name=_("política"), on_delete=models.PROTECT, related_name="targets"
    )
    priority = models.CharField(_("prioridad"), max_length=2, choices=Priority.choices)
    response_minutes = models.PositiveIntegerField(_("primera respuesta (minutos)"))
    resolution_minutes = models.PositiveIntegerField(_("resolución (minutos)"))
    calendar = models.ForeignKey(
        BusinessCalendar,
        verbose_name=_("calendario"),
        on_delete=models.PROTECT,
        related_name="sla_targets",
    )
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("meta de SLA")
        verbose_name_plural = _("metas de SLA")
        ordering = ("policy__name", "priority")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["policy", "priority"], name="catalog_slatarget_policy_priority_uniq"
            ),
            models.CheckConstraint(
                condition=Q(priority__in=Priority.values), name="catalog_slatarget_priority_valid"
            ),
            models.CheckConstraint(
                condition=Q(response_minutes__gt=0) & Q(resolution_minutes__gt=0),
                name="catalog_slatarget_minutes_positive",
            ),
            models.CheckConstraint(
                condition=Q(resolution_minutes__gte=F("response_minutes")),
                name="catalog_slatarget_resolution_gte_response",
                violation_error_message=_(
                    "El tiempo de resolución no puede ser menor que el de primera respuesta."
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.policy} · {self.priority}"


class ClosureCode(BaseModel):
    """Code required to resolve or cancel a ticket (spec 2.5)."""

    code = models.CharField(_("código"), max_length=30)
    name = models.CharField(_("nombre"), max_length=150)
    applies_to = models.CharField(
        _("aplica a"), max_length=20, choices=ClosureScope.choices, default=ClosureScope.BOTH
    )
    usage = models.CharField(
        _("uso"), max_length=10, choices=ClosureUsage.choices, default=ClosureUsage.RESOLVE
    )
    is_active = models.BooleanField(_("activo"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("código de cierre")
        verbose_name_plural = _("códigos de cierre")
        ordering = ("code",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(fields=["code"], name="catalog_closurecode_code_uniq"),
            models.CheckConstraint(
                condition=Q(applies_to__in=ClosureScope.values),
                name="catalog_closurecode_applies_to_valid",
            ),
            models.CheckConstraint(
                condition=Q(usage__in=ClosureUsage.values),
                name="catalog_closurecode_usage_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"
