"""Views of the staff app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Field
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import FormView, UpdateView

from apps.core.exceptions import BusinessRuleViolation
from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, permission_required

from .forms import AbsenceForm, RetirementForm, StaffFilterForm, StaffMemberForm
from .models import Absence, StaffMember, StaffStatus
from .rules import (
    CREATE_MEMBER,
    EDIT_MEMBER,
    LIST_MEMBERS,
    MANAGE_ABSENCES,
    PREPARE_RETIREMENT,
    RETIRE_MEMBER,
    VIEW_SENSITIVE,
)
from .selectors import (
    bogota_date,
    list_staff,
    mask_sensitive,
    pending_work_of,
    staff_with_relations,
    upcoming_absences,
    with_absent_until,
    with_open_ticket_count,
)
from .services import (
    cancel_absence,
    create_absence,
    create_staff_member,
    record_document_search,
    retire_staff_member,
    reveal_sensitive_value,
    update_staff_member,
    validate_retirement,
)

MEMBERS_PER_PAGE = 25  # PER-03
# PER-03: name and value of the directory's submit button. Only an explicit submit (Enter or
# the "Buscar" button) sends it; the live htmx search while typing never does.
EXPLICIT_SEARCH_PARAM = "buscar"

# PER-05: URL slug of each sensitive field (readable routes, spec 6.2).
SENSITIVE_SLUGS: dict[str, str] = {
    "documento": "document_number",
    "telefono-personal": "personal_phone",
}
_SLUG_OF = {field: slug for slug, field in SENSITIVE_SLUGS.items()}


def _label(field: str) -> Any:
    """Verbose name of a concrete StaffMember field."""
    return cast("Field[Any, Any]", StaffMember._meta.get_field(field)).verbose_name


_SENSITIVE_POST = sensitive_post_parameters("document_number", "personal_phone")


def sensitive_items(request: HttpRequest, member: StaffMember) -> list[dict[str, Any]]:
    """Masked sensitive values for the sensitive-value component (PER-05)."""
    allowed = can(request.user, VIEW_SENSITIVE, member)
    return [
        {
            "member_pk": member.pk,
            "slug": _SLUG_OF[field],
            "label": _label(field),
            "masked": mask_sensitive(getattr(member, field)),
            "can_view": allowed,
        }
        for field in ("document_number", "personal_phone")
    ]


def _is_partial_htmx(request: HttpRequest) -> bool:
    """htmx swap of the table only; a history restore needs the full page."""
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


@login_required
@permission_required(LIST_MEMBERS)
def member_list(request: HttpRequest) -> HttpResponse:
    """PER-03: staff directory with search, filters (group, level, skill, status) and 25 per
    page. A search by document (PER-05 permission only) runs only on an explicit submit and is
    audited; the live search leaves a document-like text unsearched and the table as it is."""
    form = StaffFilterForm(request.GET)
    form.is_valid()  # invalid values are ignored, not reported (StaffFilterForm.filters)
    explicit = request.GET.get(EXPLICIT_SEARCH_PARAM) == "1"
    result = list_staff(**form.filters(), by_document=explicit, user=request.user)
    if result.document_deferred and _is_partial_htmx(request):
        # 204: htmx keeps the table, so a late live request cannot hide the explicit result.
        response = HttpResponse(status=204)
        patch_vary_headers(response, ["HX-Request"])
        return response
    if result.document_tail:
        record_document_search(
            by=request.user,  # type: ignore[arg-type]
            document_tail=result.document_tail,
            request=request,
        )
    page_obj = Paginator(result.members, MEMBERS_PER_PAGE).get_page(request.GET.get("page"))
    partial = _is_partial_htmx(request)
    params = form.query_params()
    context = {
        "form": form,
        "page_obj": page_obj,
        "members": page_obj.object_list,
        "filter_query": urlencode(params),
        "has_filters": bool(params),  # "Limpiar filtros" in the filter row
        "clear_url": reverse("staff:member_list"),
        "partial": partial,
        "can_create": can(request.user, CREATE_MEMBER),
    }
    template = "staff/_member_table.html" if partial else "staff/member_list.html"
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


@login_required
@permission_required(LIST_MEMBERS)
def member_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """PER-03: read-only staff record with the current load (open tickets assigned).
    Sensitive data (PER-05) only with its permission. PER-02: everyone sees "Ausente hasta";
    the absences section only with ``staff.manage_absences``, its kind and note only with
    ``staff.view_sensitive``."""
    members = with_open_ticket_count(with_absent_until(staff_with_relations()))
    member = get_object_or_404(members, pk=pk)
    can_manage_absences = can(request.user, MANAGE_ABSENCES, member)
    context = {
        "member": member,
        "can_edit": can(request.user, EDIT_MEMBER, member),
        "can_retire": (
            member.status == StaffStatus.ACTIVE and can(request.user, PREPARE_RETIREMENT, member)
        ),
        "can_manage_absences": can_manage_absences,
        "can_add_absence": can_manage_absences and member.status == StaffStatus.ACTIVE,
        "absences": list(upcoming_absences(member)) if can_manage_absences else [],
        "show_absence_details": can(request.user, VIEW_SENSITIVE, member),
        "show_retirement_reason": can(request.user, VIEW_SENSITIVE, member),
        "sensitive_items": (
            sensitive_items(request, member) if can(request.user, VIEW_SENSITIVE, member) else []
        ),
    }
    return render(request, "staff/member_detail.html", context)


@method_decorator([login_required, _SENSITIVE_POST], name="dispatch")
class StaffMemberCreateView(PermissionRequiredMixin, DomainErrorFormMixin, FormView):
    """PER-01, PER-05: Administrador and Coordinador create a staff record."""

    permission_action = CREATE_MEMBER
    form_class = StaffMemberForm
    template_name = "staff/member_form.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        return super().get_context_data(is_new=True, **kwargs)

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = StaffMember()
        return kwargs

    def form_valid(self, form: StaffMemberForm) -> HttpResponse:
        try:
            member = create_staff_member(by=self.request.user, **form.service_kwargs())  # type: ignore[arg-type]
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, _("Guardado."))
        return redirect("staff:member_edit", pk=member.pk)


@method_decorator([login_required, _SENSITIVE_POST], name="dispatch")
class StaffMemberEditView(PermissionRequiredMixin, DomainErrorFormMixin, UpdateView):
    """PER-01, PER-05: edit a staff record; document and personal phone are only replaced
    when written."""

    permission_action = EDIT_MEMBER
    model = StaffMember
    form_class = StaffMemberForm
    template_name = "staff/member_form.html"
    context_object_name = "member"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        # Masked values come from the database, not from the (possibly mutated) form instance.
        stored = StaffMember.objects.get(pk=self.object.pk)
        return super().get_context_data(
            is_new=False, sensitive_items=sensitive_items(self.request, stored), **kwargs
        )

    def form_valid(self, form: Any) -> HttpResponse:
        form = cast(StaffMemberForm, form)
        try:
            update_staff_member(self.object, by=self.request.user, **form.service_kwargs())  # type: ignore[arg-type]
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, _("Guardado."))
        return redirect("staff:member_edit", pk=self.object.pk)


member_create = StaffMemberCreateView.as_view()
member_edit = StaffMemberEditView.as_view()


@login_required
@require_POST
@never_cache
@permission_required(VIEW_SENSITIVE)
def member_reveal_sensitive(request: HttpRequest, pk: int, field: str) -> HttpResponse:
    """PER-05: htmx POST that returns the full value of one sensitive field, audited."""
    field_name = SENSITIVE_SLUGS.get(field)
    if field_name is None:
        raise Http404
    member = get_object_or_404(StaffMember, pk=pk)
    value = reveal_sensitive_value(member, field_name, by=request.user, request=request)  # type: ignore[arg-type]
    context = {
        "value": value,
        "slug": field,
        "label": _label(field_name),
    }
    return render(request, "staff/_sensitive_revealed.html", context)


@method_decorator(login_required, name="dispatch")
class AbsenceCreateView(PermissionRequiredMixin, DomainErrorFormMixin, FormView):
    """PER-02: Administrador and Coordinador register an absence from the staff record."""

    permission_action = MANAGE_ABSENCES
    form_class = AbsenceForm
    template_name = "staff/absence_form.html"

    def setup(self, request: HttpRequest, *args: Any, **kwargs: Any) -> None:
        # setup(), not dispatch(): DomainErrorMiddleware calls it before handle_domain_error.
        super().setup(request, *args, **kwargs)
        self.member = get_object_or_404(StaffMember, pk=kwargs["pk"])

    def get_permission_object(self) -> StaffMember:
        return self.member

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        return super().get_context_data(member=self.member, **kwargs)

    def form_valid(self, form: AbsenceForm) -> HttpResponse:
        try:
            create_absence(self.member, by=self.request.user, **form.cleaned_data)  # type: ignore[arg-type]
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, _("Ausencia registrada."))
        return redirect("staff:member_detail", pk=self.member.pk)


absence_create = AbsenceCreateView.as_view()


@login_required
@permission_required(MANAGE_ABSENCES)
def absence_cancel(request: HttpRequest, pk: int, absence_pk: int) -> HttpResponse:
    """PER-02: confirmation page (GET) and cancellation (POST) of an absence."""
    absence = get_object_or_404(
        Absence.objects.select_related("staff_member"), pk=absence_pk, staff_member_id=pk
    )
    if request.method == "POST":
        cancel_absence(absence, by=request.user)  # type: ignore[arg-type]
        messages.success(request, _("Ausencia cancelada."))
        return redirect("staff:member_detail", pk=pk)
    context = {
        "absence": absence,
        "member": absence.staff_member,
        "show_absence_details": can(request.user, VIEW_SENSITIVE, absence.staff_member),
    }
    return render(request, "staff/absence_cancel.html", context)


# --- Retirement wizard (PER-04) -------------------------------------------------------------

# Name of the submit button of each step: what the posted form asks for.
RETIRE_REVIEW = "revisar"  # step 1 → step 2
RETIRE_CONTINUE = "continuar"  # step 2 → step 3
RETIRE_CONFIRM = "confirmar"  # step 3 → retirement
RETIRE_BACK = "volver"  # back to step 1, keeping the values


def _retire_context(
    request: HttpRequest, member: StaffMember, form: RetirementForm, step: int, error: str = ""
) -> dict[str, Any]:
    pending = pending_work_of(member) if step == 2 else []
    return {
        "member": member,
        "form": form,
        "step": step,
        "pending": pending,
        "error": error,
        "can_confirm": can(request.user, RETIRE_MEMBER, member),
        "show_reason": can(request.user, VIEW_SENSITIVE, member),
    }


@login_required
@never_cache
@permission_required(PREPARE_RETIREMENT)
def member_retire(request: HttpRequest, pk: int) -> HttpResponse:
    """PER-04: retirement wizard. Stateless: date and reason travel as hidden fields and are
    validated again in every step.

    1. Date and reason (``validate_retirement``, nothing is written).
    2. Open work per provider (``collect_pending_work``); each item loads, in place, the
       provider's action that resolves it. "Continuar" only without pending work.
    3. Summary; "Confirmar" only for the Administrador (``staff.retire_member``), who calls
       ``retire_staff_member``. That service checks the pending work again.
    """
    member = get_object_or_404(StaffMember.objects.select_related("user"), pk=pk)
    if member.status != StaffStatus.ACTIVE:
        messages.info(request, _("Esta ficha ya está retirada."))
        return redirect("staff:member_detail", pk=member.pk)
    if request.method != "POST":
        form = RetirementForm(initial={"retired_on": bogota_date()})
        return render(
            request, "staff/member_retire.html", _retire_context(request, member, form, 1)
        )

    form = RetirementForm(request.POST)
    action = request.POST.get("accion", RETIRE_REVIEW)
    if action == RETIRE_BACK or not form.is_valid():
        form.is_valid()  # show the errors, if any, in step 1
        return render(
            request, "staff/member_retire.html", _retire_context(request, member, form, 1)
        )
    try:
        validate_retirement(member, **form.cleaned_data)
    except ValidationError as exc:
        form.add_error(None, exc)
        return render(
            request, "staff/member_retire.html", _retire_context(request, member, form, 1)
        )

    step = 2
    error = ""
    if action in (RETIRE_CONTINUE, RETIRE_CONFIRM) and not pending_work_of(member):
        step = 3
    elif action != RETIRE_REVIEW:
        error = _("Todavía hay trabajo pendiente: reasígnelo antes de continuar.")
    if step == 3 and action == RETIRE_CONFIRM:
        try:
            retire_staff_member(
                member,
                by=request.user,  # type: ignore[arg-type]
                request=request,
                **form.cleaned_data,
            )
        except BusinessRuleViolation as exc:
            # A business refusal keeps the wizard and its values: pending work that
            # appeared meanwhile goes back to step 2; any other refusal stays in step 3.
            step = 2 if exc.code == "pending_work" else 3
            error = exc.user_message
        else:
            messages.success(
                request,
                _("%(name)s quedó retirado.") % {"name": member.full_name},
            )
            return redirect("staff:member_detail", pk=member.pk)
    context = _retire_context(request, member, form, step, error)
    return render(request, "staff/member_retire.html", context)


@login_required
@require_GET
@never_cache
@permission_required(PREPARE_RETIREMENT)
def member_retire_pending(request: HttpRequest, pk: int) -> HttpResponse:
    """PER-04: htmx fragment of step 2, reloaded after each item is resolved."""
    member = get_object_or_404(StaffMember.objects.select_related("user"), pk=pk)
    context = {"member": member, "pending": pending_work_of(member), "oob": True}
    return render(request, "staff/_pending_work.html", context)
