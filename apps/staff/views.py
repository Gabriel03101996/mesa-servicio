"""Views of the staff app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Field
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from django.views.generic import FormView, UpdateView

from apps.core.mixins import DomainErrorFormMixin
from apps.core.permissions import PermissionRequiredMixin, can, permission_required

from .forms import StaffMemberForm
from .models import StaffMember
from .rules import CREATE_MEMBER, EDIT_MEMBER, VIEW_SENSITIVE
from .selectors import mask_sensitive
from .services import create_staff_member, reveal_sensitive_value, update_staff_member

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
