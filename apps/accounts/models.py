"""Custom user model: the email is the login identifier (spec 8.1, 8.2, USR-01).

The single role of spec 3 lives in ``User.role``; it is changed only through
``apps.accounts.services.assign_role`` (USR-02), which also keeps the role group in step.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel
from apps.core.permissions import Role


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    @staticmethod
    def normalize_email(email: str | None) -> str:
        """Lower-case the whole address (local part included) so uniqueness is case-blind."""
        return (email or "").strip().lower()

    def _create_user(self, email: str | None, password: str | None, **extra: Any) -> User:
        email = self.normalize_email(email)
        if not email:
            raise ValueError("El correo es obligatorio.")
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str | None, password: str | None = None, **extra: Any) -> User:
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(
        self, email: str | None, password: str | None = None, **extra: Any
    ) -> User:
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        if extra["is_staff"] is not True:
            raise ValueError("Un superusuario debe tener is_staff=True.")
        if extra["is_superuser"] is not True:
            raise ValueError("Un superusuario debe tener is_superuser=True.")
        return self._create_user(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    # unique=True only satisfies Django's check auth.E003 (it does not accept an expression
    # constraint); the case-insensitive rule of USR-01 is the Lower("email") constraint below.
    email = models.EmailField(_("correo electrónico"), max_length=254, unique=True)
    full_name = models.CharField(_("nombre completo"), max_length=150)
    is_active = models.BooleanField(_("activo"), default=True)
    is_staff = models.BooleanField(_("acceso al administrador"), default=False)
    date_joined = models.DateTimeField(_("fecha de registro"), default=timezone.now)
    phone = models.CharField(_("teléfono"), max_length=30, blank=True)
    # NOT-01, spec 10.4: the user's own choice in "Mi perfil"; the bell is always on.
    email_notifications = models.BooleanField(
        _("avisos por correo"),
        default=True,
        help_text=_("Recibir por correo los avisos de la campana."),
    )
    # Empty only for superusers (role_required_ck). Changed only through assign_role.
    role = models.CharField(_("rol"), max_length=20, choices=Role.choices, blank=True, default="")
    entity = models.ForeignKey(
        "contracts.Entity",
        verbose_name=_("entidad"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="users",
        help_text=_("Entidad del Solicitante."),
    )
    # At least one active entity for Consulta, empty for every other role: a M2M cannot be
    # checked by the database, so assign_role enforces it (spec 8.2).
    consult_entities = models.ManyToManyField(
        "contracts.Entity",
        verbose_name=_("entidades de consulta"),
        blank=True,
        related_name="consult_users",
        help_text=_("Entidades que puede consultar un usuario con rol Consulta."),
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = ["full_name"]

    class Meta:
        verbose_name = _("usuario")
        verbose_name_plural = _("usuarios")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(Lower("email"), name="accounts_user_email_ci_unique"),
            models.CheckConstraint(
                condition=Q(role__in=["", *Role.values]),
                name="accounts_user_role_valid_ck",
                violation_error_message=_("El rol no es válido."),
            ),
            models.CheckConstraint(
                condition=Q(is_superuser=True) | ~Q(role=""),
                name="accounts_user_role_required_ck",
                violation_error_message=_("El usuario debe tener un rol."),
            ),
            models.CheckConstraint(
                condition=~Q(role=Role.SOLICITANTE) | Q(entity__isnull=False),
                name="accounts_user_requester_entity_ck",
                violation_error_message=_("Un Solicitante debe tener entidad."),
            ),
            models.CheckConstraint(
                condition=Q(role=Role.SOLICITANTE) | Q(entity__isnull=True),
                name="accounts_user_entity_only_requester_ck",
                violation_error_message=_("Solo un Solicitante puede tener entidad."),
            ),
        ]

    def __str__(self) -> str:
        return self.email


class Contact(BaseModel):
    """Person who requests tickets; every ticket requester is a Contact (spec 8.2).

    A contact may exist without a user (people who only write by email). Deactivated,
    never deleted.
    """

    email = models.EmailField(_("correo electrónico"), max_length=254)
    name = models.CharField(_("nombre"), max_length=150)
    entity = models.ForeignKey(
        "contracts.Entity",
        verbose_name=_("entidad"),
        on_delete=models.PROTECT,
        related_name="contacts",
    )
    user = models.ForeignKey(
        User,
        verbose_name=_("usuario"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="contacts",
    )
    is_active = models.BooleanField(_("activo"), default=True)

    class Meta:
        verbose_name = _("contacto")
        verbose_name_plural = _("contactos")
        ordering = ("email",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                Lower("email"),
                name="accounts_contact_email_ci_unique",
                violation_error_message=_("Ya existe un contacto con ese correo."),
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(user__isnull=False),
                name="accounts_contact_user_unique",
                violation_error_message=_("Ese usuario ya tiene un contacto."),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} <{self.email}>"

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.email = UserManager.normalize_email(self.email)
        super().save(*args, **kwargs)
