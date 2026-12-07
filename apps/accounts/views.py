"""Views of the accounts app (spec 7.3 rule 1: validate, call a selector or service, render)."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils.cache import patch_vary_headers

from apps.core.permissions import permission_required

from .forms import UserFilterForm
from .rules import LIST_USERS
from .selectors import list_users

USERS_PER_PAGE = 25  # USR-06


def _is_partial_htmx(request: HttpRequest) -> bool:
    """htmx swap of the table only; a history restore needs the full page."""
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


@login_required
@permission_required(LIST_USERS)
def user_list(request: HttpRequest) -> HttpResponse:
    """USR-06: user list with search, filters (role, status, entity) and 25 per page."""
    form = UserFilterForm(request.GET)
    form.is_valid()  # invalid values are ignored, not reported (UserFilterForm.filters)
    page_obj = Paginator(list_users(**form.filters()), USERS_PER_PAGE).get_page(
        request.GET.get("page")
    )
    context = {
        "form": form,
        "page_obj": page_obj,
        "users": page_obj.object_list,
        "filter_query": urlencode(form.query_params()),
    }
    template = (
        "accounts/_user_table.html" if _is_partial_htmx(request) else "accounts/user_list.html"
    )
    response = render(request, template, context)
    patch_vary_headers(response, ["HX-Request"])
    return response
