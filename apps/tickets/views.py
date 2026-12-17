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

from .forms import (
    RequesterTicketForm,
    SavedFilterForm,
    TicketCreateForm,
    TicketFilterForm,
    active_categories,
    active_subcategories,
)
from .rules import CREATE_FOR_OTHERS, CREATE_TICKET, SAVE_FILTERS, VIEW_TICKET
from .selectors import (
    TicketView,
    available_views,
    get_visible_ticket,
    list_tickets,
    resolve_priority,
    saved_filters_for,
    sla_indicator,
    ticket_rows,
    ticket_status_history,
)
from .services import (
    FILTER_PARAMS,
    create_requester_ticket,
    create_ticket,
    delete_filter,
    save_filter,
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
    """TKT-02, TKT-07: read-only record of a ticket; 404 when the user may not see it.

    The thread and the actions arrive with TKT-04.
    """
    ticket = get_visible_ticket(request.user, number)
    context = {
        "ticket": ticket,
        "response_sla": sla_indicator(ticket, "response"),
        "resolution_sla": sla_indicator(ticket, "resolution"),
        "history": ticket_status_history(ticket),
    }
    return render(request, "tickets/ticket_detail.html", context)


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
