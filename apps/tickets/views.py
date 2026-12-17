"""Views of the tickets app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.forms import Form
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET
from django.views.generic import FormView

from apps.accounts.selectors import search_contacts
from apps.catalog.models import Category, TicketType
from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, permission_required

from .forms import (
    RequesterTicketForm,
    TicketCreateForm,
    active_categories,
    active_subcategories,
)
from .rules import CREATE_FOR_OTHERS, CREATE_TICKET
from .selectors import get_visible_ticket, resolve_priority, sla_indicator, ticket_status_history
from .services import create_requester_ticket, create_ticket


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
