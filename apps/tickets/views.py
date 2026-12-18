"""Views of the tickets app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.forms import Form
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import FormView

from apps.accounts.selectors import search_contacts
from apps.catalog.models import Category, TicketType
from apps.core.exceptions import BusinessRuleViolation
from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, permission_required
from apps.staff.models import SupportGroup

from .forms import (
    AssignForm,
    EscalateForm,
    RequesterTicketForm,
    SavedFilterForm,
    TakeForm,
    TicketCreateForm,
    TicketFilterForm,
    active_categories,
    active_subcategories,
)
from .models import Ticket
from .rules import (
    ASSIGN_TICKET,
    CREATE_FOR_OTHERS,
    CREATE_TICKET,
    ESCALATE_TICKET,
    SAVE_FILTERS,
    TAKE_TICKET,
    VIEW_TICKET,
)
from .selectors import (
    TicketRow,
    TicketView,
    assignable_agents,
    assignment_groups,
    available_views,
    get_visible_ticket,
    list_tickets,
    resolve_priority,
    saved_filters_for,
    sla_indicator,
    ticket_assignment_history,
    ticket_rows,
    ticket_status_history,
)
from .services import (
    FILTER_PARAMS,
    assign_ticket,
    create_requester_ticket,
    create_ticket,
    delete_filter,
    escalate_ticket,
    save_filter,
    take_ticket,
)

TICKETS_PER_PAGE = 25  # TKT-08


@method_decorator(login_required, name="dispatch")
class TicketCreateView(PermissionRequiredMixin, DomainErrorFormMixin, FormView):
    """TKT-01: one-screen ticket creation (spec 6.4).

    Administrador, Coordinador and Agente fill the full form; a Solicitante the reduced one
    (type, subject, description) for themself.
    """

    permission_action = CREATE_TICKET
    template_name = "tickets/ticket_form.html"

    @property
    def full_form(self) -> bool:
        return can(self.request.user, CREATE_FOR_OTHERS)

    def get_form_class(self) -> type[Form]:
        return TicketCreateForm if self.full_form else RequesterTicketForm

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        return super().get_context_data(full_form=self.full_form, **kwargs)

    def form_valid(self, form: Form) -> HttpResponse:
        data = form.cleaned_data
        if isinstance(form, TicketCreateForm):
            try:
                ticket = create_ticket(
                    ticket_type=data["ticket_type"],
                    subject=data["subject"],
                    description=data["description"],
                    requester=form.selected_requester,
                    impact=data["impact"],
                    urgency=data["urgency"],
                    channel=data["channel"],
                    category=form.selected_category,
                    by=self.request.user,  # type: ignore[arg-type]
                    request=self.request,
                )
            except ValidationError as exc:
                form.add_service_error(exc)
                return self.form_invalid(form)
        else:
            ticket = create_requester_ticket(
                user=self.request.user,  # type: ignore[arg-type]
                ticket_type=data["ticket_type"],
                subject=data["subject"],
                description=data["description"],
                request=self.request,
            )
        messages.success(self.request, _("Ticket %(number)s creado") % {"number": ticket.number})
        return redirect("tickets:detail", number=ticket.number)


ticket_create = TicketCreateView.as_view()


@login_required
@require_GET
@permission_required(CREATE_FOR_OTHERS)
def contact_search(request: HttpRequest) -> HttpResponse:
    """TKT-01: htmx search of requesters by email or name."""
    query = request.GET.get("q", "")
    context = {"contacts": search_contacts(query), "query": query.strip()}
    return render(request, "tickets/_contact_results.html", context)


@login_required
@require_GET
@permission_required(CREATE_FOR_OTHERS)
def category_options(request: HttpRequest) -> HttpResponse:
    """TKT-01: htmx options of the cascade.

    ``?service=`` gives its categories (and empties the subcategories); ``?category=`` gives
    its subcategories.
    """
    if "category" in request.GET:
        options = active_subcategories(request.GET.get("category"))
        return render(request, "tickets/_category_options.html", {"options": options})
    options = active_categories(request.GET.get("service"))
    context = {"options": options, "clear_subcategories": True}
    return render(request, "tickets/_category_options.html", context)


def _picked(model: type[Any], value: str | None) -> Any:
    if not str(value or "").isdigit():
        return None
    return model.objects.filter(pk=value, is_active=True).first()


@login_required
@require_GET
@permission_required(CREATE_FOR_OTHERS)
def priority_preview(request: HttpRequest) -> HttpResponse:
    """TKT-02: live priority of the form being filled (same rule as the service)."""
    params = request.GET
    ticket_type: TicketType | None = _picked(TicketType, params.get("ticket_type"))
    category: Category | None = _picked(Category, params.get("subcategory")) or _picked(
        Category, params.get("category")
    )
    priority = None
    if ticket_type is not None and params.get("impact") and params.get("urgency"):
        priority = resolve_priority(ticket_type, params["impact"], params["urgency"], category)
    return render(request, "tickets/_priority_preview.html", {"priority": priority})


@login_required
@require_GET
def ticket_detail(request: HttpRequest, number: str) -> HttpResponse:
    """TKT-02, TKT-07, TKT-03: record of a ticket with its assignment panel; 404 when the
    user may not see it. The thread and the other actions arrive with TKT-04.
    """
    ticket = get_visible_ticket(request.user, number)
    user = request.user
    can_assign = can(user, ASSIGN_TICKET, ticket)
    can_escalate = can(user, ESCALATE_TICKET, ticket)
    context = {
        "ticket": ticket,
        "response_sla": sla_indicator(ticket, "response"),
        "resolution_sla": sla_indicator(ticket, "resolution"),
        "history": ticket_status_history(ticket),
        "assignments": ticket_assignment_history(ticket),
        "can_take": can(user, TAKE_TICKET, ticket),
        "can_assign": can_assign,
        "can_escalate": can_escalate,
        "take_form": TakeForm(initial={"version": ticket.version}),
        "assign_form": AssignForm(ticket=ticket, by=user) if can_assign else None,  # type: ignore[arg-type]
        "escalate_form": (
            EscalateForm(ticket=ticket, by=user) if can_escalate else None  # type: ignore[arg-type]
        ),
    }
    return render(request, "tickets/ticket_detail.html", context)


# --- Take, assign and escalate (TKT-03) -----------------------------------------------------


def _invalid_form(request: HttpRequest, form: Form, ticket_number: str) -> HttpResponse:
    """Back to the record with the form's first error (the panel is on the same page)."""
    for name, field_errors in form.errors.items():
        field = form.fields.get(name)
        label = f"{field.label}: " if field is not None and field.label else ""
        messages.error(request, f"{label}{field_errors[0]}")
        break
    else:
        messages.error(request, _("Revise los datos del formulario."))
    return redirect("tickets:detail", number=ticket_number)


def _after_action(
    request: HttpRequest, ticket: Ticket, *, visible_message: str, hidden_message: str
) -> HttpResponse:
    """T45: back to the record if the user still sees the ticket; otherwise (it left their
    groups) to the list, so the action does not end in a 404. Visibility is unchanged."""
    if can(request.user, VIEW_TICKET, ticket):
        messages.success(request, visible_message)
        return _go_to(request, reverse("tickets:detail", args=[ticket.number]))
    messages.success(request, hidden_message)
    return _go_to(request, reverse("tickets:list"))


@login_required
@require_POST
@permission_required(TAKE_TICKET)
def ticket_take(request: HttpRequest, number: str) -> HttpResponse:
    """TKT-03 "Tomar". From a row of the list (htmx) it answers with the updated row;
    otherwise it goes back to the record. Business errors: DomainErrorMiddleware."""
    ticket = get_visible_ticket(request.user, number)
    form = TakeForm(request.POST)
    version = form.cleaned_data["version"] if form.is_valid() else None
    taken = take_ticket(ticket, request.user, expected_version=version, request=request)  # type: ignore[arg-type]
    if not can(request.user, VIEW_TICKET, taken):
        # T45: out of the user's sight after the action; the list instead of a 404.
        message = _("Tomó el ticket %(number)s. Ya no está en tus grupos.")
        messages.success(request, message % {"number": taken.number})
        return _go_to(request, reverse("tickets:list"))
    if request.headers.get("HX-Request") == "true":
        row = TicketRow(taken, sla_indicator(taken, "resolution"))
        response = render(
            request, "tickets/_ticket_row.html", {"row": row, "can_take": False, "show_group": True}
        )
        # The form targets the agent cell (where errors go); a success replaces the row.
        response["HX-Retarget"] = f"#fila-{taken.pk}"
        response["HX-Reswap"] = "outerHTML"
        return response
    messages.success(request, _("Tomó el ticket %(number)s") % {"number": taken.number})
    return redirect("tickets:detail", number=taken.number)


@login_required
@require_POST
@permission_required(ASSIGN_TICKET)
def ticket_assign(request: HttpRequest, number: str) -> HttpResponse:
    """TKT-03: assign to a group and, optionally, to an agent available today."""
    ticket = get_visible_ticket(request.user, number)
    form = AssignForm(request.POST, ticket=ticket, by=request.user)  # type: ignore[arg-type]
    if not form.is_valid():
        return _invalid_form(request, form, ticket.number)
    data = form.cleaned_data
    assigned = assign_ticket(
        ticket,
        data["group"],
        data["user"],
        by=request.user,  # type: ignore[arg-type]
        expected_version=data["version"],
        request=request,
    )
    names = {"number": assigned.number, "group": data["group"].name}
    return _after_action(
        request,
        assigned,
        visible_message=_("Ticket %(number)s asignado") % names,
        hidden_message=_("Ticket %(number)s asignado a %(group)s. Ya no está en tus grupos.")
        % names,
    )


@login_required
@require_POST
@permission_required(ESCALATE_TICKET)
def ticket_escalate(request: HttpRequest, number: str) -> HttpResponse:
    """TKT-03, spec 6.4: escalate to another group with a reason."""
    ticket = get_visible_ticket(request.user, number)
    form = EscalateForm(request.POST, ticket=ticket, by=request.user)  # type: ignore[arg-type]
    if not form.is_valid():
        return _invalid_form(request, form, ticket.number)
    data = form.cleaned_data
    escalated = escalate_ticket(
        ticket,
        data["to_group"],
        data["reason"],
        data["user"],
        by=request.user,  # type: ignore[arg-type]
        expected_version=data["version"],
        request=request,
    )
    names = {"number": escalated.number, "group": data["to_group"].name}
    return _after_action(
        request,
        escalated,
        visible_message=_("Ticket %(number)s escalado") % names,
        hidden_message=_("Ticket %(number)s escalado a %(group)s. Ya no está en tus grupos.")
        % names,
    )


@login_required
@require_GET
def agent_options(request: HttpRequest) -> HttpResponse:
    """TKT-03: htmx options of the agent select: people of the chosen group available today."""
    if not (can(request.user, ASSIGN_TICKET) or can(request.user, ESCALATE_TICKET)):
        raise PermissionDenied
    value = request.GET.get("group") or request.GET.get("to_group") or ""
    group: SupportGroup | None = (
        assignment_groups().filter(pk=value).first() if value.isdigit() else None
    )
    agents = assignable_agents(group) if group is not None else []
    return render(request, "tickets/_agent_options.html", {"agents": agents})


# --- Ticket list (TKT-08, TKT-07; spec 6.3) -------------------------------------------------


def _is_partial_htmx(request: HttpRequest) -> bool:
    """htmx swap of the table only; a history restore needs the full page."""
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


def _list_url(query: dict[str, str]) -> str:
    base = reverse("tickets:list")
    return f"{base}?{urlencode(query)}" if query else base


@login_required
@require_GET
@permission_required(VIEW_TICKET)
def ticket_list(request: HttpRequest) -> HttpResponse:
    """TKT-08: work lists in tabs, combinable filters and search in the URL, 25 per page.

    htmx requests get only the table. A Solicitante has the single tab "Mis solicitudes".
    """
    views = available_views(request.user)
    if not views:
        raise PermissionDenied
    requested = request.GET.get("view", "")
    current = TicketView(requested) if requested in views else views[0]
    form = TicketFilterForm(request.GET, full=TicketView.REQUESTS not in views)
    form.is_valid()  # invalid values are ignored (TicketFilterForm)
    params = form.query_params()

    now = timezone.now()
    tickets = list_tickets(request.user, current, form.filters(), now)
    page_obj = Paginator(tickets, TICKETS_PER_PAGE).get_page(request.GET.get("page"))
    can_save = can(request.user, SAVE_FILTERS)
    context = {
        "form": form,
        "current_view": current,
        "tabs": [
            {"view": view, "label": view.label, "url": _list_url({"view": view, **params})}
            for view in views
        ],
        "page_obj": page_obj,
        "rows": ticket_rows(page_obj.object_list, now),
        # TKT-03: "Tomar" in each row of the Sin asignar tab the user may take.
        "takeable": (
            {t.pk for t in page_obj.object_list if can(request.user, TAKE_TICKET, t)}
            if current == TicketView.UNASSIGNED and can(request.user, TAKE_TICKET)
            else set()
        ),
        "filter_query": urlencode({"view": current, **params}),
        "has_filters": bool(params),
        "clear_url": _list_url({"view": current}),
        "current_params": {"view": current, **params},
        "can_save_filters": can_save,
        "saved_filters": (
            [(saved, _list_url(saved.query)) for saved in saved_filters_for(request.user)]
            if can_save
            else []
        ),
        "save_form": SavedFilterForm(),
        "can_create": can(request.user, CREATE_TICKET),
        # The "Grupo" column is for internal staff, not for "Mis solicitudes".
        "show_group": TicketView.REQUESTS not in views,
    }
    partial = _is_partial_htmx(request)
    context["partial"] = partial
    template = "tickets/_ticket_table.html" if partial else "tickets/ticket_list.html"
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


def _posted_query(request: HttpRequest) -> dict[str, str]:
    return {key: request.POST[key] for key in FILTER_PARAMS if request.POST.get(key)}


def _go_to(request: HttpRequest, url: str) -> HttpResponse:
    """Redirect; to an htmx request, a full navigation (HX-Redirect) so the page reloads with
    its controls and messages."""
    if request.headers.get("HX-Request") == "true":
        response = HttpResponse(status=204)
        response["HX-Redirect"] = url
        return response
    return redirect(url)


@login_required
@require_POST
@permission_required(SAVE_FILTERS)
def saved_filter_create(request: HttpRequest) -> HttpResponse:
    """TKT-08: save the list's current filters under a name and go back to them.

    The screen sends the filter row's values at the moment of the click (htmx
    ``hx-include``); without JavaScript, the copy the page rendered.
    """
    query = _posted_query(request)
    form = SavedFilterForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Escriba un nombre de hasta 60 caracteres para el filtro."))
        return _go_to(request, _list_url(query))
    try:
        saved = save_filter(
            user=request.user,  # type: ignore[arg-type]
            name=form.cleaned_data["name"],
            query=query,
        )
    except BusinessRuleViolation as exc:
        messages.error(request, exc.user_message)
        return _go_to(request, _list_url(query))
    messages.success(request, _("Filtro «%(name)s» guardado") % {"name": saved.name})
    return _go_to(request, _list_url(saved.query))


@login_required
@require_POST
@permission_required(SAVE_FILTERS)
def saved_filter_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """TKT-08: delete one of the user's saved filters; another user's answers 404."""
    delete_filter(user=request.user, pk=pk)  # type: ignore[arg-type]
    messages.success(request, _("Filtro eliminado"))
    return redirect("tickets:list")
