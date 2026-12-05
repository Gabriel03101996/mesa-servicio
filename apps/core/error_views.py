"""Error pages (spec 12.3).

400, 403 and 404 extend ``base.html`` and render with the request, so the layout knows
whether there is a session (sessions live in Redis, so this reads no database table).
The 500 and the CSRF failure page must work when everything else is broken: they render
with ``render_to_string`` and no request, so no context processors, session, user or
database.
"""

from __future__ import annotations

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils.translation import gettext as _

from apps.core.logging import get_request_id

CSRF_MESSAGE = "La página expiró por seguridad. Recárguela e intente de nuevo."


def _page(template: str, status: int, **context: object) -> HttpResponse:
    return HttpResponse(render_to_string(template, context), status=status)


def _app_page(request: HttpRequest, template: str, status: int) -> HttpResponse:
    return render(request, template, {"request_id": get_request_id()}, status=status)


def bad_request(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return _app_page(request, "400.html", 400)


def permission_denied(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return _app_page(request, "403.html", 403)


def page_not_found(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return _app_page(request, "404.html", 404)


def server_error(request: HttpRequest) -> HttpResponse:
    return _page("500.html", 500, request_id=get_request_id())


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    # ``reason`` is deliberately not shown: it is a technical detail.
    return _page("csrf_failure.html", 403, message=_(CSRF_MESSAGE))


def preview_error(request: HttpRequest, code: int) -> HttpResponse:
    """Development preview of each error page (registered only when DEBUG=True)."""
    if code == 400:
        return bad_request(request)
    if code == 403:
        return permission_denied(request)
    if code == 404:
        return page_not_found(request)
    if code == 500:
        return server_error(request)
    raise Http404
