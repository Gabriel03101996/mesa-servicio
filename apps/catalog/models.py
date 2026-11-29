"""Catalog models: business calendars and holidays (spec 2.4, 8.2)."""

from __future__ import annotations

import itertools
import re
from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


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
