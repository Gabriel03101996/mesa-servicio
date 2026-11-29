"""Central handling of business exceptions (spec 12.1).

A middleware (not a mixin) so that function views, admin and third-party views are
covered too and no view has to catch ``DomainError``.

NOTE: htmx discards 4xx/5xx responses by default. The browser configuration must accept
422 and 503 (``htmx:beforeSwap`` -> ``shouldSwap = true``); that arrives with FND-06.
"""

import logging
from collections.abc import Callable
from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme

from apps.core.exceptions import DomainError

logger = logging.getLogger(__name__)

HOOK_NAME = "handle_domain_error"


class DomainErrorMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        if not isinstance(exception, DomainError):
            return None
        # Only the internal code: never the message, str(exc) or the traceback.
        logger.warning("domain_error code=%s", exception.code)

        if request.headers.get("HX-Request") == "true":
            return render(
                request,
                "components/error_message.html",
                {
                    "message": exception.user_message,
                    "action_url": exception.action_url,
                    "action_label": exception.action_label,
                },
                status=exception.http_status,
            )

        response = self._view_hook(request, exception)
        if response is not None:
            return response

        self._add_message(request, exception)
        return redirect(self._back_url(request))

    @staticmethod
    def _view_hook(request: HttpRequest, exception: DomainError) -> HttpResponse | None:
        """Optional ``handle_domain_error`` on the view class (e.g. re-render the form)."""
        match = request.resolver_match
        if match is None:
            return None
        view_class = getattr(match.func, "view_class", None)
        if view_class is None or not hasattr(view_class, HOOK_NAME):
            return None
        view = view_class(**getattr(match.func, "view_initkwargs", {}))
        view.setup(request, *match.args, **match.kwargs)
        result: Any = getattr(view, HOOK_NAME)(request, exception)
        return result if isinstance(result, HttpResponse) else None

    @staticmethod
    def _add_message(request: HttpRequest, exception: DomainError) -> None:
        if exception.action_url:
            text = format_html(
                '{} <a href="{}">{}</a>',
                exception.user_message,
                exception.action_url,
                exception.action_label,
            )
            messages.error(request, text)
        else:
            messages.error(request, exception.user_message)

    @staticmethod
    def _back_url(request: HttpRequest) -> str:
        referer = request.headers.get("Referer", "")
        if referer and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return referer
        return "/"
