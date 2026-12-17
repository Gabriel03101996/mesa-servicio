"""Forms of the new ticket screen (TKT-01, TKT-02; spec 6.4).

Forms only validate input; ``apps.tickets.services`` creates the ticket. The category
cascade (servicio -> categoría -> subcategoría) is filtered by the submitted parent, so
only consistent combinations validate.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Contact
from apps.catalog.models import Category, Impact, Service, TicketType, Urgency
from apps.contracts.models import Entity
from apps.contracts.selectors import active_entities
from apps.tickets.models import Channel
from apps.tickets.services import MANUAL_CHANNELS, NewContact

SELECT = {"class": "form-select"}
TEXT = {"class": "form-control"}


def active_ticket_types() -> QuerySet[TicketType]:
    return TicketType.objects.filter(is_active=True).order_by("name")


def active_categories(service_id: Any) -> QuerySet[Category]:
    """Active level-1 categories of the service (none without a service)."""
    if not str(service_id or "").isdigit():
        return Category.objects.none()
    return Category.objects.filter(
        service_id=service_id, parent__isnull=True, is_active=True
    ).order_by("name")


def active_subcategories(category_id: Any) -> QuerySet[Category]:
    """Active subcategories of the category (none without a category)."""
    if not str(category_id or "").isdigit():
        return Category.objects.none()
    return Category.objects.filter(parent_id=category_id, is_active=True).order_by("name")


class _TicketBaseForm(forms.Form):
    ticket_type = forms.ModelChoiceField(
        label=_("Tipo de ticket"),
        queryset=TicketType.objects.none(),
        empty_label=None,
        widget=forms.Select(attrs=SELECT),
    )
    subject = forms.CharField(label=_("Asunto"), max_length=255, widget=forms.TextInput(attrs=TEXT))
    description = forms.CharField(
        label=_("Descripción"),
        widget=forms.Textarea(attrs={**TEXT, "rows": 6}),
        help_text=_("Qué ocurre, desde cuándo y a quién afecta."),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        ticket_type: Any = self.fields["ticket_type"]
        ticket_type.queryset = active_ticket_types()


class RequesterTicketForm(_TicketBaseForm):
    """TKT-01: the reduced form of the Solicitante (type, subject and description)."""


class TicketCreateForm(_TicketBaseForm):
    """TKT-01: the full one-screen form of Administrador, Coordinador and Agente."""

    requester = forms.ModelChoiceField(
        label=_("Solicitante"),
        queryset=Contact.objects.filter(is_active=True),
        required=False,
        widget=forms.HiddenInput(attrs={"x-ref": "requester"}),
    )
    new_contact_email = forms.EmailField(
        label=_("Correo del solicitante nuevo"),
        required=False,
        widget=forms.EmailInput(attrs={**TEXT, "autocomplete": "off"}),
    )
    new_contact_name = forms.CharField(
        label=_("Nombre del solicitante nuevo"),
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={**TEXT, "autocomplete": "off"}),
    )
    new_contact_entity = forms.ModelChoiceField(
        label=_("Entidad del solicitante nuevo"),
        queryset=Entity.objects.none(),
        required=False,
        widget=forms.Select(attrs=SELECT),
    )
    impact = forms.ChoiceField(
        label=_("Impacto"),
        choices=Impact.choices,
        initial=Impact.MEDIUM,
        widget=forms.Select(attrs=SELECT),
    )
    urgency = forms.ChoiceField(
        label=_("Urgencia"),
        choices=Urgency.choices,
        initial=Urgency.MEDIUM,
        widget=forms.Select(attrs=SELECT),
    )
    service = forms.ModelChoiceField(
        label=_("Servicio"),
        queryset=Service.objects.none(),
        required=False,
        widget=forms.Select(attrs=SELECT),
    )
    category = forms.ModelChoiceField(
        label=_("Categoría"),
        queryset=Category.objects.none(),
        required=False,
        widget=forms.Select(attrs=SELECT),
    )
    subcategory = forms.ModelChoiceField(
        label=_("Subcategoría"),
        queryset=Category.objects.none(),
        required=False,
        widget=forms.Select(attrs=SELECT),
    )
    channel = forms.ChoiceField(
        label=_("Canal"),
        choices=[(value, Channel(value).label) for value in MANUAL_CHANNELS],
        initial=Channel.WEB,
        widget=forms.Select(attrs=SELECT),
    )

    NEW_CONTACT_FIELDS: ClassVar[tuple[str, ...]] = (
        "new_contact_email",
        "new_contact_name",
        "new_contact_entity",
    )
    # Errors of accounts.services.create_contact, by the service's field name.
    _SERVICE_FIELDS: ClassVar[dict[str, str]] = {
        "email": "new_contact_email",
        "entity": "new_contact_entity",
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        fields: Any = self.fields
        fields["new_contact_entity"].queryset = active_entities()
        fields["service"].queryset = Service.objects.filter(is_active=True).order_by("name")
        # The cascade validates against the submitted parent (bound form) or the initial one.
        source = self.data if self.is_bound else self.initial
        fields["category"].queryset = active_categories(source.get("service"))
        fields["subcategory"].queryset = active_subcategories(source.get("category"))

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        if cleaned.get("requester") is None:
            self._clean_new_contact(cleaned)
        if cleaned.get("subcategory") is not None and cleaned.get("category") is None:
            self.add_error("category", _("Elija la categoría de la subcategoría."))
        return cleaned

    def _clean_new_contact(self, cleaned: dict[str, Any]) -> None:
        typed = [name for name in self.NEW_CONTACT_FIELDS if self.data.get(name)]
        if not typed:
            self.add_error(
                "requester",
                _("Busque el solicitante o registre uno nuevo con correo, nombre y entidad."),
            )
            return
        for name in self.NEW_CONTACT_FIELDS:
            if not cleaned.get(name) and name not in self.errors:
                self.add_error(name, _("Este dato es obligatorio para registrar el solicitante."))

    @property
    def selected_requester(self) -> Contact | NewContact:
        """The picked Contact, or the new one to register with the ticket."""
        data = self.cleaned_data
        if data.get("requester") is not None:
            return data["requester"]  # type: ignore[no-any-return]
        return NewContact(
            email=data["new_contact_email"],
            name=data["new_contact_name"],
            entity=data["new_contact_entity"],
        )

    @property
    def requester_label(self) -> str:
        """Label of the picked requester, to show it again when the form comes back."""
        contact = getattr(self, "cleaned_data", {}).get("requester")
        return str(contact) if contact is not None else ""

    @property
    def selected_category(self) -> Category | None:
        """The deepest level chosen: subcategory, else category, else none."""
        data = self.cleaned_data
        return data.get("subcategory") or data.get("category")

    def add_service_error(self, exc: ValidationError) -> None:
        """Show a ``ValidationError`` of the contact service under the matching field."""
        if not hasattr(exc, "error_dict"):
            self.add_error(None, exc)
            return
        for name, errors in exc.error_dict.items():
            self.add_error(self._SERVICE_FIELDS.get(name), errors)
