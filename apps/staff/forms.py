"""Staff forms (PER-01, PER-02, PER-03, PER-04, PER-05).

``StaffMemberForm`` is never saved directly: the views pass ``service_kwargs()`` to
``services.create_staff_member`` or ``services.update_staff_member``. The document and the
personal phone are plain fields that are never filled with the stored value (PER-05).
"""

from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Service
from apps.staff.models import AbsenceKind, StaffMember, StaffStatus, SupportGroup, SupportLevel
from apps.staff.selectors import linkable_users
from apps.staff.services import RETIREMENT_REASON_MAX_LENGTH, normalize_document

KEEP_CURRENT_HELP = _("Déjelo vacío para conservar el actual")


class StaffMemberForm(forms.ModelForm):
    """Create or edit a staff record from the application (PER-01, PER-05)."""

    document_number = forms.CharField(
        label=_("Número de documento"),
        max_length=40,
        strip=True,
        widget=forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
    )
    personal_phone = forms.CharField(
        label=_("Teléfono personal"),
        max_length=30,
        required=False,
        strip=True,
        widget=forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
    )

    class Meta:
        model = StaffMember
        fields = (
            "full_name",
            "position",
            "level",
            "hire_date",
            "groups",
            "skills",
            "work_email",
            "work_phone",
            "user",
        )
        widgets: ClassVar[dict[str, forms.Widget]] = {
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
            "position": forms.TextInput(attrs={"class": "form-control"}),
            "level": forms.Select(attrs={"class": "form-select"}),
            "hire_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "groups": forms.SelectMultiple(attrs={"class": "form-select", "size": "5"}),
            "skills": forms.SelectMultiple(attrs={"class": "form-select", "size": "5"}),
            "work_email": forms.EmailInput(attrs={"class": "form-control"}),
            "work_phone": forms.TextInput(attrs={"class": "form-control"}),
            "user": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        is_new = self.instance.pk is None
        self.fields["hire_date"].widget.format = "%Y-%m-%d"
        self.fields["groups"].queryset = SupportGroup.objects.filter(  # type: ignore[attr-defined]
            is_active=True
        ).order_by("name")
        self.fields["skills"].queryset = Service.objects.filter(  # type: ignore[attr-defined]
            is_active=True
        ).order_by("name")
        self.fields["user"].queryset = linkable_users(  # type: ignore[attr-defined]
            None if is_new else self.instance
        )
        self.fields["user"].help_text = _(
            "Opcional. Solo usuarios con rol Agente, Coordinador o Administrador sin otra ficha."
        )
        self.fields["document_number"].help_text = _(
            "Entre 5 y 15 letras o dígitos; puntos, guiones y espacios se ignoran."
        )
        if self.instance.status == StaffStatus.RETIRED:
            # PER-04: the memberships of a retired person stay as they were on retirement.
            self.fields["groups"].disabled = True
            self.fields["groups"].help_text = _(
                "Personal retirado: los grupos se conservan como estaban al retirarse."
            )
        if not is_new:
            # PER-05: the stored values never travel in the page; empty keeps them.
            for name in ("document_number", "personal_phone"):
                self.fields[name].required = False
                self.fields[name].help_text = KEEP_CURRENT_HELP
                self.initial.pop(name, None)

    def clean_document_number(self) -> str:
        value: str = self.cleaned_data.get("document_number", "")
        if not value and self.instance.pk is not None:
            return ""
        try:
            normalized = normalize_document(value)
        except forms.ValidationError as exc:
            raise forms.ValidationError(exc.message_dict["document_number"]) from exc
        # ModelForm runs StaffMember.clean() (document required, duplicate check) on the
        # instance; give it the typed document. The form never saves: the service does.
        self.instance.document_number = normalized
        return normalized

    def service_kwargs(self) -> dict[str, Any]:
        """Arguments shared by ``create_staff_member`` and ``update_staff_member``."""
        data = self.cleaned_data
        return {
            "full_name": data["full_name"],
            "position": data["position"],
            "level": data["level"],
            "hire_date": data["hire_date"],
            "groups": list(data.get("groups") or []),
            "skills": list(data.get("skills") or []),
            "work_email": data.get("work_email", ""),
            "work_phone": data.get("work_phone", ""),
            "user": data.get("user"),
            "document_number": data.get("document_number", ""),
            "personal_phone": data.get("personal_phone", ""),
        }


# PER-04: value of the status filter that lists every record (active and retired).
STATUS_ALL = "all"


def _status_filter(value: str) -> str:
    """``list_staff`` status: "" (every record) for "Todos", else the chosen status."""
    return "" if value == STATUS_ALL else value


class StaffFilterForm(forms.Form):
    """PER-03: search and filters of the staff directory; they travel in the query string."""

    q = forms.CharField(
        label=_("Buscar"),
        required=False,
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "type": "search",
                "placeholder": _("Nombre o cargo"),
                "autocomplete": "off",
            }
        ),
    )
    group = forms.ModelChoiceField(
        label=_("Grupo"),
        required=False,
        queryset=SupportGroup.objects.filter(is_active=True).order_by("name", "pk"),
        empty_label=_("Todos"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    level = forms.ChoiceField(
        label=_("Nivel"),
        required=False,
        choices=[("", _("Todos")), *SupportLevel.choices],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    skill = forms.ModelChoiceField(
        label=_("Especialidad"),
        required=False,
        queryset=Service.objects.filter(is_active=True).order_by("name", "pk"),
        empty_label=_("Todas"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    status = forms.ChoiceField(
        label=_("Estado"),
        required=False,
        choices=[*StaffStatus.choices, (STATUS_ALL, _("Todos"))],
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.is_bound and not self.data.get("status"):
            # PER-04: the directory shows active staff unless another status is chosen.
            # QueryDict: ``get`` gives each parameter's single value, not its list.
            values = {key: self.data.get(key) for key in self.data}
            self.data = {**values, "status": StaffStatus.ACTIVE}

    def filters(self) -> dict[str, Any]:
        """Keyword arguments for ``selectors.list_staff``; invalid values are ignored.

        Call after ``is_valid()``: ``cleaned_data`` keeps only the fields that validated.
        """
        data = getattr(self, "cleaned_data", {})
        group = data.get("group")
        skill = data.get("skill")
        return {
            "search": data.get("q", ""),
            "group": group.pk if group is not None else None,
            "level": data.get("level", ""),
            "skill": skill.pk if skill is not None else None,
            "status": _status_filter(data.get("status") or StaffStatus.ACTIVE),
        }

    def query_params(self) -> dict[str, str]:
        """The valid, non-empty filters as query-string values (pagination links)."""
        data = getattr(self, "cleaned_data", {})
        params: dict[str, Any] = {name: data.get(name) for name in ("q", "level", "status")}
        if params["status"] == StaffStatus.ACTIVE:
            params["status"] = ""  # the default is not a filter ("Limpiar filtros")
        for name in ("group", "skill"):
            choice = data.get(name)
            params[name] = choice.pk if choice is not None else ""
        return {name: str(value) for name, value in params.items() if value}


NOTE_MAX_LENGTH = 500


class AbsenceForm(forms.Form):
    """PER-02: register an absence; ``services.create_absence`` saves it."""

    start_date = forms.DateField(
        label=_("Desde"),
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
    )
    end_date = forms.DateField(
        label=_("Hasta"),
        help_text=_("Incluye el último día de la ausencia."),
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
    )
    kind = forms.ChoiceField(
        label=_("Tipo"),
        choices=AbsenceKind.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    note = forms.CharField(
        label=_("Nota"),
        required=False,
        max_length=NOTE_MAX_LENGTH,
        strip=True,
        help_text=_("Opcional. Solo la ven Administrador y Coordinador."),
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if start and end and end < start:
            self.add_error(
                "end_date", _("La fecha final no puede ser anterior a la fecha inicial.")
            )
        return cleaned


class RetirementForm(forms.Form):
    """PER-04, step 1 of the retirement wizard; ``services.validate_retirement`` checks the
    business rules and ``services.retire_staff_member`` saves. In steps 2 and 3 the same
    values travel as hidden fields and are validated again."""

    retired_on = forms.DateField(
        label=_("Fecha de retiro"),
        help_text=_("Entre la fecha de ingreso y hoy."),
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
    )
    reason = forms.CharField(
        label=_("Motivo del retiro"),
        max_length=RETIREMENT_REASON_MAX_LENGTH,
        strip=True,
        help_text=_("Solo lo ven Administrador y Coordinador."),
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )
