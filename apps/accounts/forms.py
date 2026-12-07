from __future__ import annotations

from typing import Any

from django import forms
from django.contrib.auth.forms import BaseUserCreationForm
from django.contrib.auth.forms import UserChangeForm as BaseUserChangeForm
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.contracts.models import Entity
from apps.core.permissions import Role

from .models import User, UserManager
from .services import validate_role_data

# Role and entities are form-only fields (not model fields of the form): the admin writes
# them through assign_role / create_user_with_role, never by saving the instance (USR-02).
ROLE_FIELDS = ("new_role", "new_entity", "new_consult_entities")


def _check_email_free(email: str, exclude_pk: int | None = None) -> str:
    """Normalize and reject duplicates ignoring case (model validation skips expression
    constraints, so this is checked by hand; the DB constraint remains the last line)."""
    email = UserManager.normalize_email(email)
    duplicates = User.objects.filter(email__iexact=email)
    if exclude_pk is not None:
        duplicates = duplicates.exclude(pk=exclude_pk)
    if duplicates.exists():
        raise forms.ValidationError(_("Ya existe un usuario con este correo"), code="duplicate")
    return email


class RoleFieldsMixin(forms.Form):
    """Role, entity (Solicitante) and consult entities (Consulta) of a user (spec 8.2)."""

    new_role = forms.ChoiceField(label=_("Rol"), choices=[("", "---------"), *Role.choices])
    new_entity = forms.ModelChoiceField(
        label=_("Entidad"),
        queryset=Entity.objects.none(),
        required=False,
        help_text=_("Obligatoria para el rol Solicitante; vacía para los demás roles."),
    )
    new_consult_entities = forms.ModelMultipleChoiceField(
        label=_("Entidades de consulta"),
        queryset=Entity.objects.none(),
        required=False,
        help_text=_("Al menos una para el rol Consulta; vacías para los demás roles."),
    )

    instance: User

    def _init_role_fields(self) -> None:
        user = self.instance
        current = Q(pk=user.entity_id) if user.entity_id else Q(pk__in=[])
        consult_ids: list[int] = []
        if user.pk:
            consult_ids = list(user.consult_entities.values_list("pk", flat=True))
            current |= Q(pk__in=consult_ids)
        queryset = Entity.objects.filter(Q(is_active=True) | current)
        self.fields["new_entity"].queryset = queryset  # type: ignore[attr-defined]
        self.fields["new_consult_entities"].queryset = queryset  # type: ignore[attr-defined]
        if user.pk:
            self.fields["new_role"].initial = user.role
            self.fields["new_entity"].initial = user.entity_id
            self.fields["new_consult_entities"].initial = consult_ids
            # A superuser may keep an empty role.
            self.fields["new_role"].required = not user.is_superuser

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        role = cleaned.get("new_role")
        if role:
            try:
                validate_role_data(
                    role, cleaned.get("new_entity"), cleaned.get("new_consult_entities")
                )
            except ValidationError as exc:
                field = {
                    "invalid_role": "new_role",
                    "entity_required": "new_entity",
                    "entity_inactive": "new_entity",
                    "entity_not_allowed": "new_entity",
                }.get(exc.code or "", "new_consult_entities")
                self.add_error(field, exc)
        return cleaned

    def role_changed(self) -> bool:
        return any(name in self.changed_data for name in ROLE_FIELDS)


class UserCreationForm(RoleFieldsMixin, BaseUserCreationForm):
    class Meta:
        model = User
        fields = ("email", "full_name", "phone")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._init_role_fields()

    def clean_email(self) -> str:
        return _check_email_free(self.cleaned_data["email"])


class UserChangeForm(RoleFieldsMixin, BaseUserChangeForm):
    class Meta:
        model = User
        fields = ("email", "password", "full_name", "phone", "is_active", "is_superuser")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._init_role_fields()

    def clean_email(self) -> str:
        return _check_email_free(self.cleaned_data["email"], exclude_pk=self.instance.pk)


STATUS_ACTIVE = "activos"
STATUS_INACTIVE = "inactivos"


class UserFilterForm(forms.Form):
    """USR-06: search and filters of the user list; they travel in the query string."""

    q = forms.CharField(
        label=_("Buscar"),
        required=False,
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "type": "search",
                "placeholder": _("Nombre o correo"),
                "autocomplete": "off",
            }
        ),
    )
    role = forms.ChoiceField(
        label=_("Rol"),
        required=False,
        choices=[("", _("Todos")), *Role.choices],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    status = forms.ChoiceField(
        label=_("Estado"),
        required=False,
        choices=[
            ("", _("Todos")),
            (STATUS_ACTIVE, _("Activos")),
            (STATUS_INACTIVE, _("Inactivos")),
        ],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    entity = forms.ModelChoiceField(
        label=_("Entidad"),
        required=False,
        queryset=Entity.objects.order_by("name", "pk"),
        empty_label=_("Todas"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def filters(self) -> dict[str, Any]:
        """Keyword arguments for ``selectors.list_users``; invalid values are ignored.

        Call after ``is_valid()``: ``cleaned_data`` keeps only the fields that validated.
        """
        data = getattr(self, "cleaned_data", {})
        status = data.get("status", "")
        entity = data.get("entity")
        return {
            "search": data.get("q", ""),
            "role": data.get("role", ""),
            "is_active": {STATUS_ACTIVE: True, STATUS_INACTIVE: False}.get(status),
            "entity_id": entity.pk if entity is not None else None,
        }

    def query_params(self) -> dict[str, str]:
        """The valid, non-empty filters as query-string values (pagination links)."""
        data = getattr(self, "cleaned_data", {})
        params = {name: data.get(name) for name in ("q", "role", "status")}
        entity = data.get("entity")
        params["entity"] = str(entity.pk) if entity is not None else ""
        return {name: str(value) for name, value in params.items() if value}
