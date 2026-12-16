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
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from django.views.generic import FormView, UpdateView

from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, permission_required

from .forms import StaffFilterForm, StaffMemberForm
from .models import StaffMember
from .rules import CREATE_MEMBER, EDIT_MEMBER, LIST_MEMBERS, VIEW_SENSITIVE
from .selectors import list_staff, mask_sensitive, staff_with_relations
from .services import (
    create_staff_member,
    record_document_search,
    reveal_sensitive_value,
    update_staff_member,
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
    context = {
        "form": form,
        "page_obj": page_obj,
        "members": page_obj.object_list,
        "filter_query": urlencode(form.query_params()),
        "can_create": can(request.user, CREATE_MEMBER),
    }
    template = "staff/_member_table.html" if _is_partial_htmx(request) else "staff/member_list.html"
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response


@login_required
@permission_required(LIST_MEMBERS)
def member_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """PER-03: read-only staff record. Sensitive data (PER-05) only with its permission;
    the current load arrives with T43."""
    member = get_object_or_404(staff_with_relations(), pk=pk)
    context = {
        "member": member,
        "can_edit": can(request.user, EDIT_MEMBER, member),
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
