"""Contracts models: client entities and their email domains (CON-01; spec 4.5, 8.2)."""

from __future__ import annotations

from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords

from apps.contracts.validators import (
    DOMAIN_MAX_LENGTH,
    NIT_MAX_DIGITS,
    format_nit,
    normalize_domain,
    validate_email_domain,
    validate_nit,
    validate_nit_check_digit,
)
from apps.core.models import BaseModel


class Entity(BaseModel):
    """Public entity served by the company (CON-01).

    ``is_placeholder`` marks the single "Por identificar" entity that mail intake assigns
    when the sender's domain is unknown (MAIL-04); it has no NIT.
    """

    nit = models.CharField(
        _("NIT"),
        max_length=NIT_MAX_DIGITS,
        blank=True,
        help_text=_("Solo dígitos, sin puntos ni dígito de verificación."),
    )
    dv = models.PositiveSmallIntegerField(_("dígito de verificación"), null=True, blank=True)
    name = models.CharField(_("nombre"), max_length=255)
    is_placeholder = models.BooleanField(
        _("entidad por identificar"),
        default=False,
        help_text=_("Entidad que se asigna cuando el dominio del correo es desconocido."),
    )
    main_contact_name = models.CharField(
        _("nombre del contacto principal"), max_length=150, blank=True
    )
    main_contact_email = models.EmailField(_("correo del contacto principal"), blank=True)
    main_contact_phone = models.CharField(
        _("teléfono del contacto principal"), max_length=30, blank=True
    )
    is_active = models.BooleanField(_("activa"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("entidad")
        verbose_name_plural = _("entidades")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["nit"],
                condition=Q(is_placeholder=False),
                name="contracts_entity_nit_uniq",
                violation_error_message=_("Ya existe una entidad con ese NIT."),
            ),
            models.CheckConstraint(
                condition=Q(is_placeholder=True)
                | (Q(nit__regex=r"^[0-9]{6,10}$") & Q(dv__isnull=False) & Q(dv__lte=9)),
                name="contracts_entity_nit_required_ck",
                violation_error_message=_("El NIT y su dígito de verificación son obligatorios."),
            ),
            models.CheckConstraint(
                condition=Q(is_placeholder=False) | (Q(nit="") & Q(dv__isnull=True)),
                name="contracts_entity_placeholder_no_nit_ck",
                violation_error_message=_("La entidad por identificar no tiene NIT."),
            ),
            models.UniqueConstraint(
                fields=["is_placeholder"],
                condition=Q(is_placeholder=True),
                name="contracts_entity_single_placeholder",
                violation_error_message=_("Ya existe la entidad por identificar."),
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def formatted_nit(self) -> str:
        return format_nit(self.nit, self.dv)

    def clean(self) -> None:
        super().clean()
        if self.is_placeholder:
            return
        validate_nit(self.nit)
        try:
            validate_nit_check_digit(self.nit, self.dv)
        except ValidationError as exc:
            raise ValidationError({"dv": exc}) from exc


class EntityDomain(BaseModel):
    """Email domain that identifies an entity (CON-01, MAIL-04).

    Unique across the whole table, so a domain always points to one entity. Rows are
    deleted when a domain is removed; ``history`` keeps who removed it and when.
    """

    entity = models.ForeignKey(
        Entity,
        verbose_name=_("entidad"),
        on_delete=models.PROTECT,
        related_name="domains",
    )
    domain = models.CharField(
        _("dominio"),
        max_length=DOMAIN_MAX_LENGTH,
        validators=[validate_email_domain],
        help_text=_("Ejemplo: alcaldia.gov.co"),
    )

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("dominio de correo")
        verbose_name_plural = _("dominios de correo")
        ordering = ("domain",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["domain"],
                name="contracts_entitydomain_domain_uniq",
                violation_error_message=_("Ese dominio ya pertenece a una entidad."),
            ),
            models.CheckConstraint(
                condition=Q(domain=Lower("domain")),
                name="contracts_entitydomain_lowercase_ck",
                violation_error_message=_("El dominio debe estar en minúsculas."),
            ),
        ]

    def __str__(self) -> str:
        return self.domain

    def clean_fields(self, exclude: Any = None) -> None:
        self.domain = normalize_domain(self.domain or "")
        super().clean_fields(exclude=exclude)

    def clean(self) -> None:
        super().clean()
        if self.entity_id is not None and self.entity.is_placeholder:
            raise ValidationError(
                _("La entidad por identificar no puede tener dominios de correo."),
                code="placeholder_domain",
            )

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.domain = normalize_domain(self.domain)
        super().save(*args, **kwargs)
