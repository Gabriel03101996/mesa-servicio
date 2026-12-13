"""Staff forms (PER-01, PER-05).

``StaffMemberForm`` is never saved directly: the views pass ``service_kwargs()`` to
``services.create_staff_member`` or ``services.update_staff_member``. The document and the
personal phone are plain fields that are never filled with the stored value (PER-05).
"""

from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import Service
from apps.staff.models import StaffMember, SupportGroup
from apps.staff.selectors import linkable_users
from apps.staff.services import normalize_document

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
