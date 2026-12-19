from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm, SetPasswordForm
from django.contrib.auth.forms import UserChangeForm as BaseUserChangeForm
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.contracts.models import Entity
from apps.core.permissions import Role

from .models import User, UserManager
from .selectors import UserStatus
from .services import DUPLICATE_EMAIL_MESSAGE, validate_role_data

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
        raise forms.ValidationError(DUPLICATE_EMAIL_MESSAGE, code="duplicate")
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


class UserForm(RoleFieldsMixin, forms.ModelForm):
    """USR-01, USR-02: create or edit a user from the application (not the Django admin).

    Never saved directly: the view passes ``cleaned_data`` to ``services.create_user`` or
    ``services.update_user``. The ``roleFields`` Alpine component (static/js/app.js) shows the
    entity only for Solicitante and the consult entities only for Consulta; without
    JavaScript every field is shown and ``validate_role_data`` checks them on the server.
    """

    class Meta:
        model = User
        fields = ("email", "full_name", "phone")
        widgets: ClassVar[dict[str, forms.Widget]] = {
            "email": forms.EmailInput(attrs={"class": "form-control", "autocomplete": "off"}),
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._init_role_fields()
        self.fields["email"].help_text = ""
        self.fields["new_role"].widget.attrs.update(
            {"class": "form-select", "x-ref": "role", "x-on:change": "sync"}
        )
        self.fields["new_entity"].widget.attrs.update({"class": "form-select", "x-ref": "entity"})
        self.fields["new_consult_entities"].widget.attrs.update(
            {"class": "form-select", "x-ref": "consult", "size": "6"}
        )

    def clean_email(self) -> str:
        return _check_email_free(self.cleaned_data["email"], exclude_pk=self.instance.pk)

    def service_kwargs(self) -> dict[str, Any]:
        """Arguments shared by ``create_user`` and ``update_user``."""
        data = self.cleaned_data
        return {
            "email": data["email"],
            "full_name": data["full_name"],
            "phone": data.get("phone", ""),
            "role": data.get("new_role") or "",
            "entity": data.get("new_entity"),
            "consult_entities": list(data.get("new_consult_entities") or []),
        }


class ActivationForm(SetPasswordForm):
    """USR-01, USR-04: the new user chooses a password (Django validators, 12+ characters)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class PasswordResetRequestForm(forms.Form):
    """USR-05: the email that should receive a password reset link."""

    email = forms.EmailField(
        label=_("Correo electrónico"),
        max_length=254,
        widget=forms.EmailInput(
            attrs={"class": "form-control", "autocomplete": "email", "autofocus": True}
        ),
    )


class PasswordResetSetForm(ActivationForm):
    """USR-05, USR-04: the new password chosen through a reset link (same rules as activation)."""


# USR-04: one message for an unknown email, a wrong password and an inactive or pending
# account, so the login never tells whether an email address has an account.
INVALID_LOGIN_MESSAGE = _("El correo o la contraseña no son correctos.")


class LoginForm(AuthenticationForm):
    """USR-04: sign in with email and password (Django's ModelBackend).

    The backend already refuses deactivated users and users pending activation (their
    password is unusable), so every failure ends in the same ``invalid_login`` message.
    """

    username = forms.EmailField(
        label=_("Correo electrónico"),
        max_length=254,
        widget=forms.EmailInput(
            attrs={"class": "form-control", "autocomplete": "email", "autofocus": True}
        ),
    )
    password = forms.CharField(
        label=_("Contraseña"),
        strip=False,
        widget=forms.PasswordInput(
            attrs={"class": "form-control", "autocomplete": "current-password"}
        ),
    )

    error_messages: ClassVar[dict[str, Any]] = {  # type: ignore[misc]
        "invalid_login": INVALID_LOGIN_MESSAGE,
        "inactive": INVALID_LOGIN_MESSAGE,
    }

    def clean_username(self) -> str:
        """Emails are stored lower-cased (USR-01); the lookup of the backend is exact."""
        return UserManager.normalize_email(self.cleaned_data["username"])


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
        choices=[("", _("Todos")), *UserStatus.choices],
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
        entity = data.get("entity")
        return {
            "search": data.get("q", ""),
            "role": data.get("role", ""),
            "status": data.get("status", ""),
            "entity_id": entity.pk if entity is not None else None,
        }

    def query_params(self) -> dict[str, str]:
        """The valid, non-empty filters as query-string values (pagination links)."""
        data = getattr(self, "cleaned_data", {})
        params = {name: data.get(name) for name in ("q", "role", "status")}
        entity = data.get("entity")
        params["entity"] = str(entity.pk) if entity is not None else ""
        return {name: str(value) for name, value in params.items() if value}


class DeactivateUserForm(forms.Form):
    """USR-03: optional reason for the deactivation, kept in the audit log (spec 12.5)."""

    reason = forms.CharField(
        label=_("Motivo (opcional)"),
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )


# --- MFA TOTP (USR-04) -----------------------------------------------------------------------
INVALID_MFA_CODE_MESSAGE = _(
    "El código no es válido. Revise la hora de su teléfono e intente de nuevo."
)


class MFASetupForm(forms.Form):
    """USR-04: confirm the enrollment with the 6-digit code shown by the app."""

    token = forms.RegexField(
        label=_("Código de 6 dígitos"),
        regex=r"^\s*\d{6}\s*$",
        error_messages={"invalid": _("Escriba los 6 dígitos que muestra la aplicación.")},
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "autofocus": True,
            }
        ),
    )


class MFAVerifyForm(forms.Form):
    """USR-04: at login, a 6-digit code from the app or one of the backup codes."""

    token = forms.CharField(
        label=_("Código de verificación"),
        max_length=32,
        help_text=_("Los 6 dígitos de su aplicación o uno de sus códigos de respaldo."),
        widget=forms.TextInput(
            attrs={"class": "form-control", "autocomplete": "one-time-code", "autofocus": True}
        ),
    )


class ProfileNotificationsForm(forms.Form):
    """NOT-01 "Mi perfil": the switch of the email notifications."""

    email_notifications = forms.BooleanField(
        label=_("Recibir avisos por correo"),
        required=False,
        help_text=_(
            "Las notificaciones siempre aparecen en la campana; con esta opción también le "
            "llegan por correo."
        ),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input", "role": "switch"}),
    )
