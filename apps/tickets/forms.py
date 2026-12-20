"""Forms of the new ticket screen, the ticket list, the assignment panel and the record's
actions (TKT-01, TKT-02, TKT-03, TKT-04, TKT-05, TKT-06, TKT-08; spec 6.4).

Forms only validate input; ``apps.tickets.services`` creates the ticket. The category
cascade (servicio -> categoría -> subcategoría) is filtered by the submitted parent, so
only consistent combinations validate.
"""

from __future__ import annotations

from typing import Any, ClassVar, cast

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q, QuerySet
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import Contact, User
from apps.catalog.models import (
    Category,
    ClosureCode,
    ClosureScope,
    ClosureUsage,
    Impact,
    Priority,
    Service,
    TicketType,
    Urgency,
)
from apps.contracts.models import Entity
from apps.contracts.selectors import active_entities
from apps.staff.models import LINKABLE_ROLES, SupportGroup
from apps.tickets.attachments import ACCEPT_ATTRIBUTE, ALLOWED_EXTENSIONS, MAX_FILES
from apps.tickets.models import Channel, MessageKind, Ticket, TicketStatus
from apps.tickets.selectors import (
    TicketFilters,
    assignable_agents,
    assignment_groups,
    escalation_groups,
    handover_targets,
)
from apps.tickets.services import (
    FILTER_NAME_MAX_LENGTH,
    MANUAL_CHANNELS,
    MESSAGE_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    NewContact,
)

SELECT = {"class": "form-select"}
TEXT = {"class": "form-control"}


def active_ticket_types() -> QuerySet[TicketType]:
    return TicketType.objects.filter(is_active=True).order_by("name")


def _version_field() -> forms.IntegerField:
    """The ticket version the user saw (TKT-11 optimistic locking)."""
    return forms.IntegerField(min_value=1, widget=forms.HiddenInput)


def active_services(include: int | None = None) -> QuerySet[Service]:
    """Active services, plus ``include`` (the ticket's current one) even if inactive."""
    condition = Q(is_active=True) | Q(pk=include) if include else Q(is_active=True)
    return Service.objects.filter(condition).order_by("name")


def active_categories(service_id: Any, include: int | None = None) -> QuerySet[Category]:
    """Active level-1 categories of the service (none without a service), plus ``include``
    (the ticket's current one, TKT-12) even if inactive."""
    if not str(service_id or "").isdigit():
        return Category.objects.none()
    condition = Q(is_active=True) | Q(pk=include) if include else Q(is_active=True)
    return Category.objects.filter(condition, service_id=service_id, parent__isnull=True).order_by(
        "name"
    )


def active_subcategories(category_id: Any, include: int | None = None) -> QuerySet[Category]:
    """Active subcategories of the category (none without a category), plus ``include``."""
    if not str(category_id or "").isdigit():
        return Category.objects.none()
    condition = Q(is_active=True) | Q(pk=include) if include else Q(is_active=True)
    return Category.objects.filter(condition, parent_id=category_id).order_by("name")


def cascade_initial(category: Category | None) -> dict[str, Any]:
    """Initial service, category and subcategory of the cascade for ``category``."""
    if category is None:
        return {"service": None, "category": None, "subcategory": None}
    if category.parent_id is None:
        return {"service": category.service_id, "category": category.pk, "subcategory": None}
    return {
        "service": category.service_id,
        "category": category.parent_id,
        "subcategory": category.pk,
    }


class _CategoryCascadeForm(forms.Form):
    """Servicio -> categoría -> subcategoría (spec 2.2), shared by the creation (TKT-01) and
    the edition (TKT-12). Each level is filtered by the submitted parent, so only consistent
    combinations validate."""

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

    def setup_cascade(self, current: Category | None = None) -> None:
        """Querysets of the three levels for the submitted (or initial) parents; the
        ticket's ``current`` category stays selectable even if it was deactivated."""
        fields: Any = self.fields
        source = self.data if self.is_bound else self.initial
        keep = cascade_initial(current)
        fields["service"].queryset = active_services(keep["service"])
        fields["category"].queryset = active_categories(source.get("service"), keep["category"])
        fields["subcategory"].queryset = active_subcategories(
            source.get("category"), keep["subcategory"]
        )

    def clean_cascade(self, cleaned: dict[str, Any], *, require_service: bool = False) -> None:
        if cleaned.get("subcategory") is not None and cleaned.get("category") is None:
            self.add_error("category", _("Elija la categoría de la subcategoría."))
        if require_service and cleaned.get("category") is not None and not cleaned.get("service"):
            self.add_error("service", _("Elija el servicio de la categoría."))

    @property
    def selected_category(self) -> Category | None:
        """The deepest level chosen: subcategory, else category, else none."""
        data = self.cleaned_data
        return data.get("subcategory") or data.get("category")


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


class TicketCreateForm(_TicketBaseForm, _CategoryCascadeForm):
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
        self.setup_cascade()

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        if cleaned.get("requester") is None:
            self._clean_new_contact(cleaned)
        self.clean_cascade(cleaned)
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

    def add_service_error(self, exc: ValidationError) -> None:
        """Show a ``ValidationError`` of the contact service under the matching field."""
        if not hasattr(exc, "error_dict"):
            self.add_error(None, exc)
            return
        for name, errors in exc.error_dict.items():
            self.add_error(self._SERVICE_FIELDS.get(name), errors)


class TicketEditForm(_CategoryCascadeForm):
    """TKT-12: the ticket's data edited from its record. Rendered with ids ``edit_*``
    (``auto_id``) so it does not clash with the other forms of the record.

    Unbound, it starts from the ticket; the values in ``initial`` (a draft kept after an
    error, TKT-11) win. The ticket's current type, category and requester stay selectable
    even if deactivated, so a field nobody touches always validates; the service checks the
    values that change. In Resuelto the type is locked (spec 2.1).
    """

    ticket_type = forms.ModelChoiceField(
        label=_("Tipo de ticket"),
        queryset=TicketType.objects.none(),
        empty_label=None,
        widget=forms.Select(attrs=SELECT),
    )
    subject = forms.CharField(
        label=_("Asunto"), max_length=SUBJECT_MAX_LENGTH, widget=forms.TextInput(attrs=TEXT)
    )
    description = forms.CharField(
        label=_("Descripción"), widget=forms.Textarea(attrs={**TEXT, "rows": 6})
    )
    requester = forms.ModelChoiceField(
        label=_("Solicitante"),
        queryset=Contact.objects.none(),
        widget=forms.HiddenInput(attrs={"x-ref": "requester"}),
        error_messages={"required": _("Busque y elija el solicitante.")},
    )
    impact = forms.ChoiceField(
        label=_("Impacto"), choices=Impact.choices, widget=forms.Select(attrs=SELECT)
    )
    urgency = forms.ChoiceField(
        label=_("Urgencia"), choices=Urgency.choices, widget=forms.Select(attrs=SELECT)
    )
    channel = forms.ChoiceField(
        label=_("Canal"), choices=Channel.choices, widget=forms.Select(attrs=SELECT)
    )
    version = _version_field()

    field_order = (
        "subject",
        "description",
        "ticket_type",
        "requester",
        "service",
        "category",
        "subcategory",
        "impact",
        "urgency",
        "channel",
        "version",
    )

    def __init__(self, *args: Any, ticket: Ticket, **kwargs: Any) -> None:
        kwargs.setdefault("auto_id", "edit_%s")
        super().__init__(*args, **kwargs)
        self.ticket = ticket
        defaults: dict[str, Any] = {
            "ticket_type": ticket.ticket_type_id,
            "subject": ticket.subject,
            "description": ticket.description,
            "requester": ticket.requester_id,
            "impact": ticket.impact,
            "urgency": ticket.urgency,
            "channel": ticket.channel,
            "version": ticket.version,
            **cascade_initial(ticket.category),
        }
        for name, value in defaults.items():
            self.initial.setdefault(name, value)
        fields: Any = self.fields
        fields["ticket_type"].queryset = TicketType.objects.filter(
            Q(is_active=True) | Q(pk=ticket.ticket_type_id)
        ).order_by("name")
        fields["requester"].queryset = Contact.objects.filter(
            Q(is_active=True) | Q(pk=ticket.requester_id)
        ).select_related("entity")
        self.setup_cascade(ticket.category)
        self.type_locked = ticket.status == TicketStatus.RESOLVED
        if self.type_locked:
            fields["ticket_type"].disabled = True
            fields["ticket_type"].help_text = _(
                "El tipo de un ticket resuelto no cambia (se reclasifica antes de resolver)."
            )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        self.clean_cascade(cleaned, require_service=True)
        return cleaned

    @property
    def requester_label(self) -> str:
        """Label of the chosen requester, as the search shows it (``requesterPicker``)."""
        value = self["requester"].value()
        contact = Contact.objects.filter(pk=value).first() if str(value or "").isdigit() else None
        return f"{contact.name} <{contact.email}>" if contact is not None else ""

    def changes(self) -> dict[str, Any]:
        """The values for ``services.update_ticket`` (all of them: it keeps the changed)."""
        data = self.cleaned_data
        values = {
            name: data[name]
            for name in ("ticket_type", "subject", "description", "impact", "urgency", "channel")
        }
        values |= {
            "requester": data["requester"],
            "service": data.get("service"),
            "category": self.selected_category,
        }
        if self.type_locked:
            del values["ticket_type"]
        return values


def rebase_edit_draft(draft: dict[str, Any], seen: Ticket) -> dict[str, Any]:
    """TKT-11: after a conflict, the fields of the edition draft that the user left as they
    were in the version they saw take the current value (so retrying does not undo what
    the other person changed); what the user changed is kept as they wrote it."""
    seen_values = TicketEditForm(ticket=seen).initial
    return {
        name: value
        for name, value in draft.items()
        if str(value or "") != str(seen_values.get(name) or "")
    }


# --- Ticket list (TKT-08) -------------------------------------------------------------------


class TicketFilterForm(forms.Form):
    """Search and combinable filters of the ticket list; they travel in the query string.

    Invalid values are ignored, not reported (as in the staff directory). A Solicitante
    (``full=False``) only searches and filters by state.
    """

    q = forms.CharField(
        label=_("Buscar"),
        required=False,
        max_length=150,
        widget=forms.TextInput(
            attrs={
                **TEXT,
                "type": "search",
                "placeholder": _("Número, asunto, descripción o solicitante"),
                "autocomplete": "off",
            }
        ),
    )
    status = forms.ChoiceField(
        label=_("Estado"),
        required=False,
        choices=[("", _("Todos")), *TicketStatus.choices],
        widget=forms.Select(attrs=SELECT),
    )
    priority = forms.ChoiceField(
        label=_("Prioridad"),
        required=False,
        choices=[("", _("Todas")), *Priority.choices],
        widget=forms.Select(attrs=SELECT),
    )
    type = forms.ModelChoiceField(
        label=_("Tipo"),
        required=False,
        queryset=TicketType.objects.none(),
        empty_label=_("Todos"),
        widget=forms.Select(attrs=SELECT),
    )
    group = forms.ModelChoiceField(
        label=_("Grupo"),
        required=False,
        queryset=SupportGroup.objects.none(),
        empty_label=_("Todos"),
        widget=forms.Select(attrs=SELECT),
    )
    entity = forms.ModelChoiceField(
        label=_("Entidad"),
        required=False,
        queryset=Entity.objects.none(),
        empty_label=_("Todas"),
        widget=forms.Select(attrs=SELECT),
    )
    assignee = forms.ModelChoiceField(
        label=_("Asignado"),
        required=False,
        queryset=User.objects.none(),
        empty_label=_("Todos"),
        widget=forms.Select(attrs=SELECT),
    )

    SELECTS: ClassVar[tuple[str, ...]] = ("type", "group", "entity", "assignee")
    REQUESTER_FIELDS: ClassVar[tuple[str, ...]] = ("q", "status")

    def __init__(self, *args: Any, full: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not full:
            for name in [name for name in self.fields if name not in self.REQUESTER_FIELDS]:
                del self.fields[name]
            return
        self.fields["type"].queryset = active_ticket_types()  # type: ignore[attr-defined]
        self.fields["group"].queryset = SupportGroup.objects.filter(  # type: ignore[attr-defined]
            is_active=True
        ).order_by("name", "pk")
        self.fields["entity"].queryset = active_entities()  # type: ignore[attr-defined]
        self.fields["assignee"].queryset = User.objects.filter(  # type: ignore[attr-defined]
            is_active=True, role__in=LINKABLE_ROLES
        ).order_by("full_name", "pk")

    def _data(self) -> dict[str, Any]:
        return getattr(self, "cleaned_data", {})

    def filters(self) -> TicketFilters:
        """Filters for ``selectors.list_tickets``. Call after ``is_valid()``."""
        data = self._data()

        def pk(name: str) -> int | None:
            choice = data.get(name)
            return choice.pk if choice is not None else None

        return TicketFilters(
            status=data.get("status", ""),
            priority=data.get("priority", ""),
            ticket_type=pk("type"),
            group=pk("group"),
            entity=pk("entity"),
            assignee=pk("assignee"),
            search=data.get("q", ""),
        )

    def query_params(self) -> dict[str, str]:
        """The valid, non-empty filters as query-string values."""
        data = self._data()
        params: dict[str, Any] = {}
        for name in self.fields:
            value = data.get(name)
            if name in self.SELECTS:
                value = value.pk if value is not None else ""
            params[name] = value
        return {name: str(value) for name, value in params.items() if value}


class SavedFilterForm(forms.Form):
    """TKT-08: name under which the current filters are saved."""

    name = forms.CharField(
        label=_("Nombre del filtro"),
        max_length=FILTER_NAME_MAX_LENGTH,
        widget=forms.TextInput(attrs={**TEXT, "autocomplete": "off"}),
    )


# --- Assignment panel (TKT-03) ---------------------------------------------------------------


class AgentChoiceField(forms.ModelChoiceField):
    """People are shown by name (the email when they have none)."""

    def label_from_instance(self, obj: Any) -> str:
        return str(obj.full_name or obj.email)


def _agent_field() -> forms.ModelChoiceField:
    return AgentChoiceField(
        label=_("Agente"),
        queryset=User.objects.none(),
        required=False,
        empty_label=_("Sin agente (queda en la cola del grupo)"),
        widget=forms.Select(attrs=SELECT),
        help_text=_("Solo aparecen las personas del grupo disponibles hoy."),
    )


def _picked_group(groups: QuerySet[SupportGroup], value: Any) -> SupportGroup | None:
    if not str(value or "").isdigit():
        return None
    return groups.filter(pk=value).first()


class TakeForm(forms.Form):
    """TKT-03 "Tomar": only the version."""

    version = _version_field()


class AssignForm(forms.Form):
    """TKT-03: group and, optionally, an agent available today in that group."""

    group = forms.ModelChoiceField(
        label=_("Grupo"),
        queryset=SupportGroup.objects.none(),
        widget=forms.Select(attrs=SELECT),
    )
    user = _agent_field()
    version = _version_field()

    group_field = "group"

    def __init__(self, *args: Any, ticket: Ticket, by: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        groups = self.group_choices(ticket, by)
        cast(forms.ModelChoiceField, self.fields[self.group_field]).queryset = groups
        selected = _picked_group(groups, self.data.get(self.group_field)) if self.is_bound else None
        if not self.is_bound:
            self.initial.setdefault("version", ticket.version)
            # TKT-11: a draft kept after a conflict brings the group the user had chosen.
            selected = _picked_group(groups, self.initial.get(self.group_field))
            if selected is None:
                selected = self.initial_group(ticket, groups)
            if selected is not None:
                self.initial[self.group_field] = selected.pk
        cast(forms.ModelChoiceField, self.fields["user"]).queryset = (
            assignable_agents(selected) if selected is not None else User.objects.none()
        )

    def group_choices(self, ticket: Ticket, by: User) -> QuerySet[SupportGroup]:
        return assignment_groups()

    def initial_group(self, ticket: Ticket, groups: QuerySet[SupportGroup]) -> SupportGroup | None:
        return groups.filter(pk=ticket.group_id).first() if ticket.group_id else None


class EscalateForm(AssignForm):
    """TKT-03, spec 6.4 "Escalar": target group, reason and an optional agent."""

    group = None  # type: ignore[assignment]
    to_group = forms.ModelChoiceField(
        label=_("Grupo de destino"),
        queryset=SupportGroup.objects.none(),
        widget=forms.Select(attrs=SELECT),
    )
    reason = forms.CharField(
        label=_("Motivo del escalamiento"),
        widget=forms.Textarea(attrs={**TEXT, "rows": 3}),
    )

    group_field = "to_group"
    field_order = ("to_group", "user", "reason", "version")

    def group_choices(self, ticket: Ticket, by: User) -> QuerySet[SupportGroup]:
        allowed = [group.pk for group in escalation_groups(by, ticket)]
        return SupportGroup.objects.filter(pk__in=allowed).order_by("name")

    def initial_group(self, ticket: Ticket, groups: QuerySet[SupportGroup]) -> SupportGroup | None:
        return None


# PER-04: value of the handover choice that returns the ticket to its group's queue.
HANDOVER_QUEUE = "cola"


class HandoverForm(forms.Form):
    """PER-04: hand a ticket of a person being retired over to an available agent of its
    group, or back to the group's queue. ``cleaned_data["user"]`` is the agent or ``None``."""

    target = forms.ChoiceField(label=_("Reasignar a"), widget=forms.Select(attrs=SELECT))
    version = _version_field()

    def __init__(self, *args: Any, ticket: Ticket, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.agents = {str(agent.pk): agent for agent in handover_targets(ticket)}
        group = ticket.group.name if ticket.group is not None else ""
        choices = [
            (HANDOVER_QUEUE, _("Devolver a la cola del grupo «%(group)s»") % {"group": group}),
            *((pk, str(agent.full_name or agent.email)) for pk, agent in self.agents.items()),
        ]
        cast(forms.ChoiceField, self.fields["target"]).choices = choices
        self.fields["target"].widget.attrs["aria-label"] = _("Reasignar %(number)s a") % {
            "number": ticket.number
        }
        if not self.is_bound:
            self.initial.setdefault("version", ticket.version)

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        target = cleaned.get("target")
        cleaned["user"] = None if target in (None, HANDOVER_QUEUE) else self.agents[target]
        return cleaned


# --- Record actions (TKT-04, TKT-02, TKT-06) --------------------------------------------------


class MultipleFileInput(forms.FileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Several files in one input (pattern of Django's documentation). Returns a list; the
    count, sizes and types are checked by the service (TKT-05)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data: Any, initial: Any = None) -> list[Any]:
        single = super().clean
        if isinstance(data, list | tuple):
            return [single(item, initial) for item in data]
        return [single(data, initial)] if data else []


class MessageForm(forms.Form):
    """TKT-04: reply box. The staff choose "Respuesta pública" or "Nota interna" (internal
    by default) and may log minutes; a Solicitante only writes public replies."""

    kind = forms.ChoiceField(
        label=_("Tipo de mensaje"),
        choices=MessageKind.choices,
        initial=MessageKind.INTERNAL,
        widget=forms.RadioSelect,
    )
    body = forms.CharField(
        label=_("Mensaje"),
        max_length=MESSAGE_MAX_LENGTH,
        widget=forms.Textarea(attrs={**TEXT, "rows": 5}),
    )
    time_spent = forms.IntegerField(
        label=_("Tiempo dedicado (minutos)"),
        min_value=1,
        max_value=10_000,
        required=False,
        widget=forms.NumberInput(attrs={**TEXT, "inputmode": "numeric"}),
    )
    attachments = MultipleFileField(
        label=_("Anexos"),
        required=False,
        help_text=_("Hasta %(max)d archivos, máximo 25 MB en total. Tipos permitidos: %(types)s.")
        % {"max": MAX_FILES, "types": ", ".join(ALLOWED_EXTENSIONS)},
        widget=MultipleFileInput(
            attrs={**TEXT, "accept": ACCEPT_ATTRIBUTE, "aria-describedby": "id_attachments_help"}
        ),
    )
    version = _version_field()

    def __init__(self, *args: Any, staff: bool, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.staff = staff
        if not staff:
            kind = cast(forms.ChoiceField, self.fields["kind"])
            kind.choices = [(MessageKind.PUBLIC.value, MessageKind.PUBLIC.label)]
            kind.initial = MessageKind.PUBLIC
            kind.widget = forms.HiddenInput()
            del self.fields["time_spent"]


class ForcePriorityForm(forms.Form):
    """TKT-02: Coordinador and Administrador force the priority with a justification."""

    priority = forms.ChoiceField(
        label=_("Prioridad"), choices=Priority.choices, widget=forms.Select(attrs=SELECT)
    )
    justification = forms.CharField(
        label=_("Justificación"),
        max_length=2000,
        widget=forms.Textarea(attrs={**TEXT, "rows": 3}),
    )
    version = _version_field()


def closure_codes(usage: ClosureUsage, ticket: Ticket) -> QuerySet[ClosureCode]:
    """Active closure codes of ``usage`` valid for the ticket's ITIL class (spec 2.5)."""
    return ClosureCode.objects.filter(
        is_active=True,
        usage=usage,
        applies_to__in=(ClosureScope.BOTH, ticket.ticket_type.itil_class),
    ).order_by("name")


def resolution_categories() -> QuerySet[Category]:
    """Active categories and subcategories of active services, by path."""
    return (
        Category.objects.filter(is_active=True, service__is_active=True)
        .select_related("service", "parent")
        .order_by("service__name", "parent__name", "name")
    )


NO_CATEGORIES_MESSAGE = _(
    "No hay categorías configuradas. Pide al Administrador que registre el catálogo de servicios."
)


class StatusChangeForm(forms.Form):
    """TKT-06: one manual transition with the data it may need. The workflow decides what
    each target requires (reason, category, closure code, solution note)."""

    no_categories_message = NO_CATEGORIES_MESSAGE
    to_status = forms.ChoiceField(label=_("Nuevo estado"), widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Motivo"),
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={**TEXT, "rows": 3}),
    )
    category = forms.ModelChoiceField(
        label=_("Categoría"),
        queryset=Category.objects.none(),
        required=False,
        empty_label=_("Seleccione…"),
        widget=forms.Select(attrs=SELECT),
    )
    closure_code = forms.ModelChoiceField(
        label=_("Código de cierre"),
        queryset=ClosureCode.objects.none(),
        required=False,
        empty_label=_("Seleccione…"),
        widget=forms.Select(attrs=SELECT),
    )
    resolution_note = forms.CharField(
        label=_("Nota de solución"),
        max_length=MESSAGE_MAX_LENGTH,
        required=False,
        help_text=_("La verá el solicitante y se le envía por correo."),
        widget=forms.Textarea(attrs={**TEXT, "rows": 4}),
    )
    version = _version_field()

    def __init__(
        self, *args: Any, ticket: Ticket, targets: list[TicketStatus], **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.initial.setdefault("version", ticket.version)
        self.initial.setdefault("category", ticket.category_id)
        cast(forms.ChoiceField, self.fields["to_status"]).choices = [
            (target.value, target.label) for target in targets
        ]
        category = cast(forms.ModelChoiceField, self.fields["category"])
        category.queryset = resolution_categories()
        # Spec 2.2: the category is required to resolve; without a catalog, say why.
        self.has_resolution_categories = category.queryset.exists()
        if not self.has_resolution_categories:
            category.error_messages["invalid_choice"] = NO_CATEGORIES_MESSAGE
        target = self.data.get("to_status") if self.is_bound else None
        usage = ClosureUsage.CANCEL if target == TicketStatus.CANCELLED else ClosureUsage.RESOLVE
        cast(forms.ModelChoiceField, self.fields["closure_code"]).queryset = closure_codes(
            usage, ticket
        )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        if (
            cleaned.get("to_status") == TicketStatus.RESOLVED
            and not self.has_resolution_categories
            and "category" not in self.errors
        ):
            self.add_error("category", ValidationError(NO_CATEGORIES_MESSAGE, code="no_categories"))
        return cleaned
