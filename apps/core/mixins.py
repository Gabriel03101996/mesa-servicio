"""Optional view mixins."""

from typing import Any

from django.http import HttpRequest, HttpResponse

from apps.core.exceptions import DomainError


class DomainErrorFormMixin:
    """Re-render the form with the business error instead of redirecting.

    Add to a FormView/UpdateView/CreateView. ``DomainErrorMiddleware`` calls the hook; the
    view itself still catches nothing.
    """

    def handle_domain_error(self, request: HttpRequest, exc: DomainError) -> HttpResponse:
        view: Any = self
        if hasattr(view, "get_object"):
            view.object = view.get_object()
        elif hasattr(view, "object"):
            view.object = None
        form = view.get_form()
        form.add_error(None, exc.user_message)
        response: HttpResponse = view.form_invalid(form)
        return response
