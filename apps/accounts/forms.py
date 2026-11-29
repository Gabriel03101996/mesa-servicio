from __future__ import annotations

from django import forms
from django.contrib.auth.forms import BaseUserCreationForm
from django.contrib.auth.forms import UserChangeForm as BaseUserChangeForm
from django.utils.translation import gettext_lazy as _

from .models import User, UserManager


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


class UserCreationForm(BaseUserCreationForm):
    class Meta:
        model = User
        fields = ("email", "full_name")

    def clean_email(self) -> str:
        return _check_email_free(self.cleaned_data["email"])


class UserChangeForm(BaseUserChangeForm):
    class Meta:
        model = User
        fields = "__all__"

    def clean_email(self) -> str:
        return _check_email_free(self.cleaned_data["email"], exclude_pk=self.instance.pk)
