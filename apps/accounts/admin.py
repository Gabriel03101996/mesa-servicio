"""User admin (USR-01, USR-02).

Role, entity and consult entities change only through the services ``assign_role`` and
``create_user_with_role``; groups, individual permissions and ``is_staff`` are not edited
by hand (spec 3: permissions belong to roles, not to people). A ``DomainError`` raised by
a service rolls back the admin transaction and ``DomainErrorMiddleware`` shows its message.
"""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.forms import ModelForm
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from .forms import UserChangeForm, UserCreationForm
from .models import Contact, User
from .services import assign_role, create_user_with_role

ROLE_FIELDS = ("new_role", "new_entity", "new_consult_entities")


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = UserChangeForm
    add_form = UserCreationForm

    ordering = ("email",)
    list_display = ("email", "full_name", "role", "is_active", "is_staff")
    list_filter = ("role", "is_active", "is_staff", "is_superuser")
    search_fields = ("email", "full_name")
    readonly_fields = ("is_staff", "last_login", "date_joined")

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (_("Datos personales"), {"fields": ("full_name", "phone")}),
        (_("Rol"), {"fields": ROLE_FIELDS}),
        (_("Permisos"), {"fields": ("is_active", "is_staff", "is_superuser")}),
        (_("Fechas importantes"), {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "full_name", "phone", "password1", "password2"),
            },
        ),
        (_("Rol"), {"fields": ROLE_FIELDS}),
    )

    def save_model(self, request: HttpRequest, obj: User, form: ModelForm, change: bool) -> None:
        data: dict[str, Any] = form.cleaned_data
        if not change:
            created = create_user_with_role(
                email=obj.email,
                full_name=obj.full_name,
                password=data.get("password1"),
                phone=obj.phone,
                role=data["new_role"],
                by=request.user,  # type: ignore[arg-type]
                entity=data.get("new_entity"),
                consult_entities=data.get("new_consult_entities"),
            )
            # The admin goes on with ``obj`` (log entry, redirect): point it at the new row.
            obj.pk = created.pk
            obj._state.adding = False
            obj.refresh_from_db()
            return
        super().save_model(request, obj, form, change)
        if form.role_changed() and data.get("new_role"):  # type: ignore[attr-defined]
            assign_role(
                obj,
                data["new_role"],
                by=request.user,  # type: ignore[arg-type]
                entity=data.get("new_entity"),
                consult_entities=data.get("new_consult_entities"),
            )


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    """Ticket requesters (spec 8.2). Deactivated, never deleted."""

    list_display = ("email", "name", "entity", "user", "is_active")
    list_filter = ("is_active",)
    search_fields = ("email", "name", "entity__name")
    autocomplete_fields = ("user",)
    list_select_related = ("entity", "user")

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
