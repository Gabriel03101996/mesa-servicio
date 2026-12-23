"""Views of the tickets app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.forms import Form
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import FormView, View

from apps.accounts.selectors import search_contacts
from apps.catalog.models import Category, ClosureUsage, TicketType
from apps.core.exceptions import BusinessRuleViolation, ConcurrencyConflict, DomainError
from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, ensure_can, permission_required
from apps.staff.models import SupportGroup

from .forms import (
    AssignForm,
    EscalateForm,
    ForcePriorityForm,
    HandoverForm,
    MessageForm,
    RequesterTicketForm,
    SavedFilterForm,
    StatusChangeForm,
    TakeForm,
    TicketCreateForm,
    TicketEditForm,
    TicketFilterForm,
    active_categories,
    active_subcategories,
    closure_codes,
    rebase_edit_draft,
)
from .models import AttachmentScanStatus, MessageKind, Ticket
from .rules import (
    ADD_INTERNAL_NOTE,
    ASSIGN_TICKET,
    CREATE_FOR_OTHERS,
    CREATE_TICKET,
    DOWNLOAD_ATTACHMENT,
    EDIT_TICKET,
    ESCALATE_TICKET,
    FORCE_PRIORITY,
    REPLY_PUBLIC,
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
    changes_since,
    description_attachments,
    get_ticket_attachment,
    get_visible_ticket,
    list_tickets,
    resolve_priority,
    saved_filters_for,
    sla_indicator,
    ticket_at_version,
    ticket_rows,
    ticket_timeline,
)
from .services import (
    FILTER_PARAMS,
    add_internal_note,
    add_public_reply,
    assign_ticket,
    attachment_storage,
    change_status,
    create_requester_ticket,
    create_ticket,
    delete_filter,
    escalate_ticket,
    force_priority,
    record_attachment_download,
    release_ticket,
    save_filter,
    take_ticket,
    update_ticket,
)
from .workflow import allowed_manual_transitions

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
    # The edition form (TKT-12) has its own ids: empty its subcategory, not the creation's.
    target = request.GET.get("target", "")
    context = {
        "options": options,
        "clear_subcategories": True,
        "subcategory_id": target if target in SUBCATEGORY_TARGETS else "id_subcategory",
    }
    return render(request, "tickets/_category_options.html", context)


SUBCATEGORY_TARGETS = frozenset({"id_subcategory", "edit_subcategory"})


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


def _draft_key(number: str) -> str:
    return f"tickets:draft:{number}"


@login_required
@require_GET
def ticket_detail(request: HttpRequest, number: str) -> HttpResponse:
    """TKT-02, TKT-03, TKT-04, TKT-06, TKT-07: record of a ticket with its timeline, reply
    box and actions; 404 when the user may not see it. Consulta only reads.

    A form that failed (invalid data, business rule or version conflict, TKT-11) comes back
    with what the user wrote, kept in the session by ``_RecordActionView``, on the current
    version; after a conflict, ``conflict`` lists what changed since the user's version.
    """
    ticket = get_visible_ticket(request.user, number)
    user: Any = request.user
    draft = request.session.pop(_draft_key(ticket.number), None) or {}
    drafted = draft.get("data", {}) if isinstance(draft.get("data"), dict) else {}
    open_form = draft.get("form", "")
    can_edit = can(user, EDIT_TICKET, ticket)
    if not open_form and can_edit and request.GET.get("editar"):
        open_form = "edit"  # TKT-12: the "Editar" button without JavaScript
    # TKT-11: the version the user had saved over; what changed since then is listed.
    conflict_version = draft.get("conflict_version")
    conflict = None
    if isinstance(conflict_version, int):
        conflict = changes_since(user, ticket, conflict_version)
        seen = ticket_at_version(ticket, conflict_version) if open_form == "edit" else None
        if seen is not None:
            drafted = rebase_edit_draft(drafted, seen)

    def initial(form_key: str, **defaults: Any) -> dict[str, Any]:
        values = dict(defaults, version=ticket.version)
        if open_form == form_key:
            values |= {k: v for k, v in drafted.items() if k != "version"}
        return values

    can_assign = can(user, ASSIGN_TICKET, ticket)
    can_escalate = can(user, ESCALATE_TICKET, ticket)
    can_note = can(user, ADD_INTERNAL_NOTE, ticket)
    can_reply = can(user, REPLY_PUBLIC, ticket)
    transitions = allowed_manual_transitions(user, ticket)
    can_force = can(user, FORCE_PRIORITY, ticket)
    default_kind = MessageKind.INTERNAL if can_note else MessageKind.PUBLIC
    context = {
        "ticket": ticket,
        "response_sla": sla_indicator(ticket, "response"),
        "resolution_sla": sla_indicator(ticket, "resolution"),
        "description_attachments": description_attachments(ticket),
        "timeline": ticket_timeline(user, ticket),
        "open_form": open_form,
        "conflict": conflict,
        "can_edit": can_edit,
        "edit_form": (
            TicketEditForm(ticket=ticket, initial=initial("edit"))
            if can_edit and open_form == "edit"
            else None
        ),
        "can_take": can(user, TAKE_TICKET, ticket),
        "can_create": can(user, CREATE_TICKET),  # SLA-01: link of the closed-ticket notice
        "can_assign": can_assign,
        "can_escalate": can_escalate,
        "take_form": TakeForm(initial={"version": ticket.version}),
        "assign_form": (
            AssignForm(ticket=ticket, by=user, initial=initial("assign")) if can_assign else None
        ),
        "escalate_form": (
            EscalateForm(ticket=ticket, by=user, initial=initial("escalate"))
            if can_escalate
            else None
        ),
        "message_form": (
            MessageForm(staff=can_note, initial=initial("message", kind=default_kind))
            if can_reply or can_note
            else None
        ),
        "transitions": transitions,
        "resolve_codes": closure_codes(ClosureUsage.RESOLVE, ticket) if transitions else [],
        "cancel_codes": closure_codes(ClosureUsage.CANCEL, ticket) if transitions else [],
        "status_form": (
            StatusChangeForm(ticket=ticket, targets=transitions, initial=initial("status"))
            if transitions
            else None
        ),
        "force_form": (
            ForcePriorityForm(initial=initial("priority", priority=ticket.priority))
            if can_force
            else None
        ),
    }
    return render(request, "tickets/ticket_detail.html", context)


# --- Thread, data, priority and state from the record (TKT-04, TKT-12, TKT-02, TKT-06) ---


@method_decorator(login_required, name="dispatch")
class _RecordActionView(View):
    """POST of one form of the record. Thin: validate, call the service, go back.

    Business errors are raised to ``DomainErrorMiddleware``, which calls
    ``handle_domain_error``: what the user wrote is kept in the session and shown again in
    the record with the error (spec 12: errors without losing what was written; TKT-11).
    """

    http_method_names = ["post"]  # noqa: RUF012 (declared by View)
    form_key = ""
    draft_fields: tuple[str, ...] = ()

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        # A new submission replaces any draft left by an earlier failed one (TKT-11).
        if request.method == "POST" and hasattr(request, "session"):
            request.session.pop(_draft_key(kwargs.get("number", "")), None)
        return super().dispatch(request, *args, **kwargs)

    def ticket(self) -> Ticket:
        return get_visible_ticket(self.request.user, self.kwargs["number"])

    def keep_draft(self, ticket_number: str, conflict_version: int | None = None) -> None:
        data = {name: self.request.POST.get(name, "") for name in self.draft_fields}
        draft: dict[str, Any] = {"form": self.form_key, "data": data}
        if conflict_version is not None:
            draft["conflict_version"] = conflict_version
        self.request.session[_draft_key(ticket_number)] = draft

    def invalid(self, form: Form, ticket: Ticket) -> HttpResponse:
        self.keep_draft(ticket.number)
        return _invalid_form(self.request, form, ticket.number)

    def handle_domain_error(self, request: HttpRequest, exc: DomainError) -> HttpResponse:
        """TKT-11: on a version conflict the record lists what changed since the version
        the user had (its panel carries the message); any other error is a message."""
        number = self.kwargs["number"]
        posted = request.POST.get("version", "")
        if isinstance(exc, ConcurrencyConflict) and posted.isdigit():
            self.keep_draft(number, int(posted))
        else:
            self.keep_draft(number)
            messages.error(request, exc.user_message)
        return redirect("tickets:detail", number=number)


class TicketMessageView(_RecordActionView):
    """TKT-04, TKT-05: public reply or internal note, with attachments."""

    form_key = "message"
    draft_fields = ("kind", "body", "time_spent")

    def keep_draft(self, ticket_number: str, conflict_version: int | None = None) -> None:
        super().keep_draft(ticket_number, conflict_version)
        if self.request.FILES:  # a browser cannot get the chosen files back
            messages.warning(
                self.request,
                _("El mensaje no se guardó: seleccione de nuevo los archivos que quiere adjuntar."),
            )

    def post(self, request: HttpRequest, number: str) -> HttpResponse:
        ticket = self.ticket()
        user: Any = request.user
        form = MessageForm(request.POST, request.FILES, staff=can(user, ADD_INTERNAL_NOTE, ticket))
        if not form.is_valid():
            return self.invalid(form, ticket)
        data = form.cleaned_data
        add = add_public_reply if data["kind"] == MessageKind.PUBLIC else add_internal_note
        add(
            ticket,
            user,
            data["body"],
            data.get("time_spent"),
            attachments=data.get("attachments") or [],
            expected_version=data["version"],
            request=request,
        )
        if data["kind"] == MessageKind.PUBLIC:
            messages.success(request, _("Respuesta enviada"))
        else:
            messages.success(request, _("Nota interna guardada"))
        if data.get("attachments"):
            messages.info(
                request, _("Los anexos se podrán descargar cuando el antivirus los revise.")
            )
        return redirect("tickets:detail", number=ticket.number)


# htmx stops polling an element when its request answers 286 (and still swaps the content).
HTMX_STOP_POLLING = 286


@login_required
@require_GET
def attachment_status(request: HttpRequest, number: str, pk: int) -> HttpResponse:
    """TKT-05: the attachment's line of the timeline, polled with htmx while it is pending.

    Same permission as the download (ticket and message; 404 otherwise) but any antivirus
    status: 200 while pending (the line keeps polling), 286 once clean, infected or
    quarantined, which stops the polling (a quarantined file is rescanned every 5 min, spec
    12.2, and shows its new status on reload). Not audited: it returns no content.
    """
    ticket = get_visible_ticket(request.user, number)
    attachment = get_ticket_attachment(ticket, pk)
    if attachment is None or not can(request.user, DOWNLOAD_ATTACHMENT, attachment):
        raise Http404
    pending = attachment.scan_status == AttachmentScanStatus.PENDING
    response = render(
        request,
        "tickets/_attachment.html",
        {"ticket": ticket, "attachment": attachment},
        status=200 if pending else HTMX_STOP_POLLING,
    )
    response["Cache-Control"] = "private, no-store"
    return response


@login_required
@require_GET
def attachment_download(request: HttpRequest, number: str, pk: int) -> FileResponse:
    """TKT-05: download one attachment. 404 for a ticket the user may not see, a file of
    another ticket, a file of an internal note for Solicitante or Consulta, and a file that
    is not clean (pending, quarantined or infected). Audited (spec 12.5)."""
    ticket = get_visible_ticket(request.user, number)
    attachment = get_ticket_attachment(ticket, pk)
    if (
        attachment is None
        or not can(request.user, DOWNLOAD_ATTACHMENT, attachment)
        or not attachment.is_downloadable
    ):
        raise Http404
    content = attachment_storage().open(attachment.storage_path, "rb")
    record_attachment_download(request.user, attachment, request)  # type: ignore[arg-type]
    response = FileResponse(
        content,
        as_attachment=True,
        filename=attachment.original_name,
        content_type=attachment.detected_mime,
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


class TicketEditView(_RecordActionView):
    """TKT-12: the ticket's data. GET (htmx) gives the form that replaces the subject and
    description of the record; without htmx, the record with the form open. POST saves it
    with ``update_ticket`` on the version the user saw (TKT-11)."""

    http_method_names = ["get", "post"]  # noqa: RUF012 (declared by View)
    form_key = "edit"
    draft_fields = (
        "ticket_type",
        "subject",
        "description",
        "requester",
        "service",
        "category",
        "subcategory",
        "impact",
        "urgency",
        "channel",
    )

    def get(self, request: HttpRequest, number: str) -> HttpResponse:
        ticket = self.ticket()
        ensure_can(request.user, EDIT_TICKET, ticket)
        if request.headers.get("HX-Request") != "true":
            return redirect(f"{reverse('tickets:detail', args=[ticket.number])}?editar=1")
        context = {"ticket": ticket, "edit_form": TicketEditForm(ticket=ticket)}
        return render(request, "tickets/_edit_form.html", context)

    def post(self, request: HttpRequest, number: str) -> HttpResponse:
        # The rule on the ticket is checked by the service after the version: whoever saved
        # over a ticket closed meanwhile gets the conflict and keeps the text (TKT-11).
        ensure_can(request.user, EDIT_TICKET)
        ticket = self.ticket()
        form = TicketEditForm(request.POST, ticket=ticket)
        if not form.is_valid():
            return self.invalid(form, ticket)
        update_ticket(
            ticket,
            form.changes(),
            request.user,  # type: ignore[arg-type]
            form.cleaned_data["version"],
            request=request,
        )
        messages.success(request, _("Datos del ticket guardados"))
        return redirect("tickets:detail", number=ticket.number)


class TicketForcePriorityView(_RecordActionView):
    """TKT-02: forced priority with justification (Coordinador and Administrador)."""

    form_key = "priority"
    draft_fields = ("priority", "justification")

    def post(self, request: HttpRequest, number: str) -> HttpResponse:
        ticket = self.ticket()
        ensure_can(request.user, FORCE_PRIORITY, ticket)
        form = ForcePriorityForm(request.POST)
        if not form.is_valid():
            return self.invalid(form, ticket)
        data = form.cleaned_data
        force_priority(
            ticket,
            data["priority"],
            data["justification"],
            request.user,  # type: ignore[arg-type]
            expected_version=data["version"],
            request=request,
        )
        messages.success(request, _("Prioridad forzada"))
        return redirect("tickets:detail", number=ticket.number)


class TicketStatusView(_RecordActionView):
    """TKT-06: one of the transitions the user may make from the record."""

    form_key = "status"
    draft_fields = ("to_status", "reason", "category", "closure_code", "resolution_note")

    def post(self, request: HttpRequest, number: str) -> HttpResponse:
        ticket = self.ticket()
        user: Any = request.user
        targets = allowed_manual_transitions(user, ticket)
        if not targets:
            raise PermissionDenied
        form = StatusChangeForm(request.POST, ticket=ticket, targets=targets)
        if not form.is_valid():
            return self.invalid(form, ticket)
        data = form.cleaned_data
        changed = change_status(
            ticket,
            data["to_status"],
            user,
            expected_version=data["version"],
            reason=data["reason"],
            category=data["category"],
            closure_code=data["closure_code"],
            resolution_note=data["resolution_note"],
            request=request,
        )
        label = changed.get_status_display()
        messages.success(request, _("Estado cambiado a %(status)s") % {"status": label})
        return redirect("tickets:detail", number=changed.number)


ticket_message = TicketMessageView.as_view()
ticket_edit = TicketEditView.as_view()
ticket_force_priority = TicketForcePriorityView.as_view()
ticket_status = TicketStatusView.as_view()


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


class TicketAssignView(_RecordActionView):
    """TKT-03: assign to a group and, optionally, to an agent available today. On an error
    the choice is kept (TKT-11)."""

    form_key = "assign"
    draft_fields = ("group", "user")

    def post(self, request: HttpRequest, number: str) -> HttpResponse:
        ensure_can(request.user, ASSIGN_TICKET)
        ticket = self.ticket()
        form = AssignForm(request.POST, ticket=ticket, by=request.user)  # type: ignore[arg-type]
        if not form.is_valid():
            return self.invalid(form, ticket)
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


class TicketEscalateView(_RecordActionView):
    """TKT-03, spec 6.4: escalate to another group with a reason, kept on an error (TKT-11)."""

    form_key = "escalate"
    draft_fields = ("to_group", "user", "reason")

    def post(self, request: HttpRequest, number: str) -> HttpResponse:
        ensure_can(request.user, ESCALATE_TICKET)
        ticket = self.ticket()
        form = EscalateForm(request.POST, ticket=ticket, by=request.user)  # type: ignore[arg-type]
        if not form.is_valid():
            return self.invalid(form, ticket)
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


ticket_assign = TicketAssignView.as_view()
ticket_escalate = TicketEscalateView.as_view()


# PER-04: event that tells the retirement wizard to reload its pending list.
PENDING_WORK_CHANGED = "pendingWorkChanged"


def _safe_next(request: HttpRequest) -> str:
    """The ``next`` parameter when it is a link of this site, else ""."""
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return ""


@login_required
@never_cache
@permission_required(ASSIGN_TICKET)
def ticket_handover(request: HttpRequest, number: str) -> HttpResponse:
    """PER-04: the action of an open ticket in the retirement wizard (``PendingItem.url``).

    GET: the handover form (a fragment for htmx, a page otherwise). POST: to an available
    agent of the ticket's group with ``assign_ticket`` (kind assign), or back to the group's
    queue with ``release_ticket`` (kind release); both stay in the ticket's history. To htmx
    it answers 204 with the event ``pendingWorkChanged``; otherwise it goes to ``next``.
    Business errors: DomainErrorMiddleware (422 to htmx).
    """
    ticket = get_visible_ticket(request.user, number)
    is_htmx = request.headers.get("HX-Request") == "true"
    next_url = _safe_next(request)
    if request.method == "POST":
        form = HandoverForm(request.POST, ticket=ticket)
        if form.is_valid():
            data = form.cleaned_data
            names = {"number": ticket.number, "group": ticket.group.name if ticket.group else ""}
            if data["user"] is None:
                release_ticket(
                    ticket,
                    by=request.user,  # type: ignore[arg-type]
                    reason=_("Retiro de personal"),
                    expected_version=data["version"],
                    request=request,
                )
                message = _("Ticket %(number)s devuelto a la cola de %(group)s") % names
            else:
                assign_ticket(
                    ticket,
                    ticket.group,  # type: ignore[arg-type]
                    data["user"],
                    by=request.user,  # type: ignore[arg-type]
                    expected_version=data["version"],
                    request=request,
                )
                names["name"] = data["user"].full_name or data["user"].email
                message = _("Ticket %(number)s reasignado a %(name)s") % names
            if is_htmx:
                response = HttpResponse(status=204)
                response["HX-Trigger"] = PENDING_WORK_CHANGED
                return response
            messages.success(request, message)
            return redirect(next_url or reverse("tickets:detail", args=[ticket.number]))
    else:
        form = HandoverForm(ticket=ticket)
    # Inline (htmx, inside the wizard) the form posts with htmx; on its own page, normally.
    context = {"ticket": ticket, "form": form, "next": next_url, "inline": is_htmx}
    template = "tickets/_handover_form.html" if is_htmx else "tickets/handover.html"
    return render(request, template, context)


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
