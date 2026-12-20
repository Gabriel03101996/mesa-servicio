"""Staff models: support groups, staff records and category routing (PER-01; spec 8.2).

The identity document and the personal phone are encrypted at rest (spec 8.1). The
document's uniqueness is enforced on ``document_hash``, a blind index of the normalized
number, so ``1.234.567`` and ``1 234 567`` are the same document for the database.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateRangeField, RangeOperators
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Func, Q, Value
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from simple_history.models import HistoricalRecords

from apps.core.fields import EncryptedTextField, blind_index, normalize_for_index
from apps.core.models import BaseModel
from apps.core.permissions import Role

COORDINATOR_ROLES: tuple[str, ...] = (Role.ADMINISTRADOR, Role.COORDINADOR)
# PER-05: roles whose user may be linked to a staff record.
LINKABLE_ROLES: tuple[str, ...] = (Role.AGENTE, Role.COORDINADOR, Role.ADMINISTRADOR)


class SupportLevel(models.TextChoices):
    """Functional support levels (spec 2.5 rule 5, PER-01)."""

    N1 = "N1", _("Nivel 1")
    N2 = "N2", _("Nivel 2")
    N3 = "N3", _("Nivel 3")


class StaffStatus(models.TextChoices):
    ACTIVE = "active", _("Activo")
    RETIRED = "retired", _("Retirado")


class AbsenceKind(models.TextChoices):
    """Kinds of staff absence (PER-02). The kind may reveal health data: it is shown only
    with ``staff.view_sensitive`` and never audited."""

    VACATION = "vacation", _("Vacaciones")
    SICK_LEAVE = "sick_leave", _("Incapacidad")
    PERMIT = "permit", _("Permiso")
    TRAINING = "training", _("Capacitación")
    OTHER = "other", _("Otro")


class DateRange(Func):
    """PostgreSQL ``daterange(lower, upper, bounds)``, used by the absence exclusion."""

    function = "daterange"
    output_field = DateRangeField()


class SupportGroup(BaseModel):
    """Support group a ticket is routed to (spec 8.2). Deactivated, never deleted."""

    name = models.CharField(_("nombre"), max_length=150)
    level = models.CharField(_("nivel"), max_length=2, choices=SupportLevel.choices)
    coordinator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("coordinador"),
        on_delete=models.PROTECT,
        related_name="coordinated_groups",
        help_text=_("Usuario activo con rol Coordinador o Administrador."),
    )
    is_active = models.BooleanField(_("activo"), default=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("grupo de soporte")
        verbose_name_plural = _("grupos de soporte")
        ordering = ("name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["name"],
                name="staff_supportgroup_name_uniq",
                violation_error_message=_("Ya existe un grupo de soporte con ese nombre."),
            ),
            models.CheckConstraint(
                condition=Q(level__in=SupportLevel.values),
                name="staff_supportgroup_level_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def clean(self) -> None:
        """The coordinator rule lives here, not in ``limit_choices_to``: that one would fail
        first with Django's generic "instance does not exist" message."""
        super().clean()
        if self.coordinator_id is None:
            return
        coordinator = self.coordinator
        if not coordinator.is_active or coordinator.role not in COORDINATOR_ROLES:
            raise ValidationError(
                {
                    "coordinator": ValidationError(
                        _(
                            "El coordinador debe ser un usuario activo con rol Coordinador o "
                            "Administrador."
                        ),
                        code="invalid_coordinator",
                    )
                }
            )


class StaffMember(BaseModel):
    """Staff record (PER-01). Retired through ``status``, never deleted."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name=_("usuario vinculado"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="staff_member",
    )
    full_name = models.CharField(_("nombre completo"), max_length=150)
    document_number = EncryptedTextField(
        _("número de documento"), help_text=_("Se guarda cifrado.")
    )
    # Blind index of the normalized document (apps.core.fields.blind_index); set in save().
    document_hash = models.CharField(_("índice del documento"), max_length=64, editable=False)
    position = models.CharField(_("cargo"), max_length=150)
    level = models.CharField(_("nivel"), max_length=2, choices=SupportLevel.choices)
    groups = models.ManyToManyField(
        SupportGroup, verbose_name=_("grupos de soporte"), blank=True, related_name="members"
    )
    skills = models.ManyToManyField(
        "catalog.Service",
        verbose_name=_("especialidades"),
        blank=True,
        related_name="skilled_staff",
    )
    work_email = models.EmailField(_("correo laboral"), blank=True)
    work_phone = models.CharField(_("teléfono laboral"), max_length=30, blank=True)
    personal_phone = EncryptedTextField(
        _("teléfono personal"), blank=True, help_text=_("Se guarda cifrado.")
    )
    hire_date = models.DateField(_("fecha de ingreso"))
    status = models.CharField(
        _("estado"), max_length=10, choices=StaffStatus.choices, default=StaffStatus.ACTIVE
    )
    # PER-04: set only by ``services.retire_staff_member``, together with the status.
    retired_on = models.DateField(_("fecha de retiro"), null=True, blank=True)
    retirement_reason = models.TextField(_("motivo del retiro"), blank=True)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("ficha de personal")
        verbose_name_plural = _("fichas de personal")
        ordering = ("full_name",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=["document_hash"],
                name="staff_staffmember_document_hash_uniq",
                violation_error_message=_("Ya existe una ficha con este documento."),
            ),
            models.CheckConstraint(
                condition=Q(document_hash__regex=r"^[0-9a-f]{64}$"),
                name="staff_staffmember_document_hash_format",
            ),
            models.CheckConstraint(
                condition=Q(level__in=SupportLevel.values),
                name="staff_staffmember_level_valid",
            ),
            models.CheckConstraint(
                condition=Q(status__in=StaffStatus.values),
                name="staff_staffmember_status_valid",
            ),
            # PER-04: a retired record has a date and a reason; an active one has neither.
            models.CheckConstraint(
                condition=(
                    Q(status=StaffStatus.ACTIVE, retired_on__isnull=True, retirement_reason="")
                    | (
                        Q(status=StaffStatus.RETIRED, retired_on__isnull=False)
                        & ~Q(retirement_reason="")
                    )
                ),
                name="staff_staffmember_retirement_consistent",
                violation_error_message=_(
                    "Un retiro necesita fecha y motivo; una ficha activa no los tiene."
                ),
            ),
            models.CheckConstraint(
                condition=Q(retired_on__isnull=True) | Q(retired_on__gte=F("hire_date")),
                name="staff_staffmember_retired_after_hire",
                violation_error_message=_(
                    "La fecha de retiro no puede ser anterior a la fecha de ingreso."
                ),
            ),
        ]

    def __str__(self) -> str:
        return self.full_name

    def get_absolute_url(self) -> str:
        return reverse("staff:member_detail", args=[self.pk])

    def clean(self) -> None:
        super().clean()
        if not normalize_for_index(self.document_number or ""):
            raise ValidationError(
                {
                    "document_number": ValidationError(
                        _("El número de documento debe tener letras o dígitos."),
                        code="document_required",
                    )
                }
            )
        # The hash field is not on any form, so ModelForm validation skips its constraint:
        # check here for a readable message; the unique constraint stays as the backstop.
        self.document_hash = blind_index(self.document_number)
        duplicates = StaffMember.objects.filter(document_hash=self.document_hash)
        if self.pk is not None:
            duplicates = duplicates.exclude(pk=self.pk)
        if duplicates.exists():
            raise ValidationError(
                {
                    "document_number": ValidationError(
                        _("Ya existe una ficha con este documento."),
                        code="document_duplicate",
                    )
                }
            )

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.document_hash = blind_index(self.document_number)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "document_number" in update_fields:
            kwargs["update_fields"] = {*update_fields, "document_hash"}
        super().save(*args, **kwargs)


class CategoryRouting(BaseModel):
    """Default support group of a category or subcategory (spec 2.2, 8.2 note on Category).

    Lives in staff, not catalog, because catalog cannot depend on staff (spec 7.3). The
    one-to-one keeps a single rule per category in the database.
    """

    category = models.OneToOneField(
        "catalog.Category",
        verbose_name=_("categoría"),
        on_delete=models.PROTECT,
        related_name="routing",
    )
    group = models.ForeignKey(
        SupportGroup,
        verbose_name=_("grupo de soporte"),
        on_delete=models.PROTECT,
        related_name="routings",
    )

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("enrutamiento de categoría")
        verbose_name_plural = _("enrutamientos de categorías")
        ordering = ("category__service__name", "category__name")

    def __str__(self) -> str:
        return f"{self.category} → {self.group}"


ABSENCE_OVERLAP_MESSAGE = _("Ya existe una ausencia en esas fechas")


class Absence(BaseModel):
    """Absence of a staff member (PER-02; spec 8.2). Cancelled, never deleted.

    Both dates are inclusive. The database rejects two non-cancelled absences of the same
    person whose ranges share any day, including touching ends (GiST exclusion, btree_gist).
    """

    staff_member = models.ForeignKey(
        StaffMember,
        verbose_name=_("integrante"),
        on_delete=models.PROTECT,
        related_name="absences",
    )
    start_date = models.DateField(_("desde"))
    end_date = models.DateField(_("hasta"))
    kind = models.CharField(_("tipo"), max_length=20, choices=AbsenceKind.choices)
    note = models.TextField(_("nota"), blank=True)
    is_cancelled = models.BooleanField(_("cancelada"), default=False)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("cancelada por"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )
    cancelled_at = models.DateTimeField(_("cancelada el"), null=True, blank=True, editable=False)

    history = HistoricalRecords()

    class Meta:
        verbose_name = _("ausencia")
        verbose_name_plural = _("ausencias")
        ordering = ("start_date", "pk")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(end_date__gte=F("start_date")),
                name="staff_absence_end_after_start",
                violation_error_message=_(
                    "La fecha final no puede ser anterior a la fecha inicial."
                ),
            ),
            models.CheckConstraint(
                condition=Q(kind__in=AbsenceKind.values),
                name="staff_absence_kind_valid",
            ),
            models.CheckConstraint(
                condition=(
                    Q(is_cancelled=False, cancelled_at__isnull=True, cancelled_by__isnull=True)
                    | Q(is_cancelled=True, cancelled_at__isnull=False, cancelled_by__isnull=False)
                ),
                name="staff_absence_cancel_consistent",
            ),
            ExclusionConstraint(
                name="staff_absence_no_overlap",
                index_type="GIST",
                expressions=[
                    ("staff_member", RangeOperators.EQUAL),
                    (
                        DateRange("start_date", "end_date", Value("[]")),
                        RangeOperators.OVERLAPS,
                    ),
                ],
                condition=Q(is_cancelled=False),
                violation_error_message=ABSENCE_OVERLAP_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return f"{self.staff_member} {self.start_date:%d/%m/%Y} - {self.end_date:%d/%m/%Y}"
