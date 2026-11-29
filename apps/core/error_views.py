"""Standalone error pages (spec 12.3).

These views must work when everything else is broken, so they render with
``render_to_string`` and no request: no context processors, session, user or database.
The shared look arrives with FND-06 (``base.html``).
"""

from __future__ import annotations

from django.http import Http404, HttpRequest, HttpResponse
from django.template.loader import render_to_string
from django.utils.translation import gettext as _

from apps.core.logging import get_request_id

CSRF_MESSAGE = "La página expiró por seguridad. Recárguela e intente de nuevo."


def _page(template: str, status: int, **context: object) -> HttpResponse:
    return HttpResponse(render_to_string(template, context), status=status)


def bad_request(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return _page("400.html", 400)


def permission_denied(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return _page("403.html", 403)


def page_not_found(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return _page("404.html", 404)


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
