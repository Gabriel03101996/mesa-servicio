"""Form of the support mailbox (MAIL-01; Administración → Buzón de soporte)."""

from __future__ import annotations

from typing import Any

from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apps.catalog.models import TicketType
from apps.mailintake.imap import ImapConfig
from apps.mailintake.models import (
    DEFAULT_FOLDER,
    DEFAULT_PROCESSED_FOLDER,
    IMAPS_PORT,
    Mailbox,
)

TLS_REQUIRED_MESSAGE = _("La conexión sin TLS solo se permite en desarrollo.")


def _text(**attrs: Any) -> forms.TextInput:
    return forms.TextInput(attrs={"class": "form-control", "autocomplete": "off", **attrs})


class MailboxForm(forms.Form):
    """Data of the mailbox. A plain form (not a ModelForm) so that the mailbox is changed
    only by ``services.save_mailbox``.

    The password is write-only: the field never renders a value (``render_value=False``), it
    is required only for a new mailbox, and left empty it keeps the stored one.
    """

    address = forms.EmailField(
        label=_("Dirección del buzón"),
        max_length=254,
        widget=forms.EmailInput(attrs={"class": "form-control", "autocomplete": "off"}),
        help_text=_("La dirección a la que escriben los solicitantes."),
    )
    host = forms.CharField(label=_("Servidor IMAP"), max_length=255, widget=_text())
    port = forms.IntegerField(
        label=_("Puerto"),
        min_value=1,
        max_value=65535,
        initial=IMAPS_PORT,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
        help_text=_("993 para IMAP con TLS."),
    )
    username = forms.CharField(label=_("Usuario"), max_length=255, widget=_text())
    password = forms.CharField(
        label=_("Contraseña de aplicación"),
        required=False,
        strip=False,
        widget=forms.PasswordInput(
            render_value=False, attrs={"class": "form-control", "autocomplete": "new-password"}
        ),
    )
    folder = forms.CharField(
        label=_("Carpeta de entrada"), max_length=200, initial=DEFAULT_FOLDER, widget=_text()
    )
    processed_folder = forms.CharField(
        label=_("Carpeta de procesados"),
        max_length=200,
        initial=DEFAULT_PROCESSED_FOLDER,
        widget=_text(),
        help_text=_("Se crea en el servidor si no existe."),
    )
    use_tls = forms.BooleanField(
        label=_("Usar TLS (verificando el certificado del servidor)"),
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    default_ticket_type = forms.ModelChoiceField(
        label=_("Tipo de ticket por defecto"),
        queryset=TicketType.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text=_("Tipo de los tickets que se crean desde el correo."),
    )
    is_active = forms.BooleanField(
        label=_("Buzón activo (se lee cada minuto)"),
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args: Any, mailbox: Mailbox | None = None, **kwargs: Any) -> None:
        if mailbox is not None and "initial" not in kwargs:
            kwargs["initial"] = {
                "address": mailbox.address,
                "host": mailbox.host,
                "port": mailbox.port,
                "username": mailbox.username,
                "folder": mailbox.folder,
                "processed_folder": mailbox.processed_folder,
                "use_tls": mailbox.use_tls,
                "default_ticket_type": mailbox.default_ticket_type_id,
                "is_active": mailbox.is_active,
            }
        super().__init__(*args, **kwargs)
        self.mailbox = mailbox
        self.fields["default_ticket_type"].queryset = TicketType.objects.filter(  # type: ignore[attr-defined]
            is_active=True
        ).order_by("name")
        if mailbox is None:
            self.fields["password"].required = True
        else:
            self.fields["password"].help_text = _(
                "Déjela en blanco para conservar la contraseña guardada."
            )

    def clean_address(self) -> str:
        address: str = self.cleaned_data["address"].strip().lower()
        others = Mailbox.objects.filter(address__iexact=address)
        if self.mailbox is not None:
            others = others.exclude(pk=self.mailbox.pk)
        if others.exists():
            raise forms.ValidationError(_("Ya existe un buzón con esta dirección."))
        return address

    def clean_use_tls(self) -> bool:
        use_tls: bool = self.cleaned_data["use_tls"]
        if not use_tls and not settings.DEBUG:
            raise forms.ValidationError(TLS_REQUIRED_MESSAGE)
        return use_tls

    def clean_is_active(self) -> bool:
        is_active: bool = self.cleaned_data["is_active"]
        if is_active:
            others = Mailbox.objects.filter(is_active=True)
            if self.mailbox is not None:
                others = others.exclude(pk=self.mailbox.pk)
            if others.exists():
                raise forms.ValidationError(_("Ya hay otro buzón activo."))
        return is_active

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        folder, processed = data.get("folder"), data.get("processed_folder")
        if folder and processed and folder == processed:
            self.add_error(
                "processed_folder",
                _("La carpeta de procesados debe ser distinta de la carpeta de entrada."),
            )
        return data

    def imap_config(self) -> ImapConfig:
        """The connection data typed in the form (for "Probar conexión", unsaved); an empty
        password falls back to the stored one."""
        data = self.cleaned_data
        password = data["password"] or (self.mailbox.credentials if self.mailbox else "")
        return ImapConfig(
            host=data["host"],
            port=data["port"],
            username=data["username"],
            password=password,
            use_tls=data["use_tls"],
            folder=data["folder"],
            processed_folder=data["processed_folder"],
        )
