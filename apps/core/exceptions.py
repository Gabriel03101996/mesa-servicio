"""Business exceptions (spec 12.1).

Services raise only these or Django's ``ValidationError``. They are turned into user
responses by ``apps.core.middleware.DomainErrorMiddleware``; views never catch them.
``code`` is internal (logged, never shown); ``user_message`` is shown to the user.
"""

from django.utils.encoding import force_str
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _


class DomainError(Exception):
    """Base class: a business rule was not met (HTTP 422 on htmx requests)."""

    code: str = "domain_error"
    http_status: int = 422
    default_message = _("No se pudo completar la operación porque no cumple una regla del sistema.")

    def __init__(self, message: str | None = None, *, code: str | None = None) -> None:
        self._message = message
        if code is not None:
            self.code = code
        # Keep str(exc) free of user text: only the internal code is ever logged.
        super().__init__(self.code)

    @property
    def user_message(self) -> str:
        return force_str(self._message if self._message is not None else self.default_message)

    @property
    def action_url(self) -> str | None:
        return None

    @property
    def action_label(self) -> str | None:
        return None


class InvalidTransition(DomainError):
    """A ticket state change that is not allowed."""

    code = "invalid_transition"
    default_message = _("Ese cambio de estado no está permitido.")


class ConcurrencyConflict(DomainError):
    """Stale ticket version (TKT-11)."""

    code = "concurrency_conflict"
    default_message = _("Otra persona modificó este ticket. Revise los cambios y vuelva a guardar.")


class BusinessRuleViolation(DomainError):
    """A rule blocks the action; may link to the action that resolves it."""

    code = "business_rule_violation"
    default_message = _("La operación no es posible por una regla del negocio.")

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        action_url: str | None = None,
        action_label: str | None = None,
    ) -> None:
        super().__init__(message, code=code)
        # Only same-site relative links: avoids open redirects and external links.
        if action_url is not None and (
            not action_url.startswith("/")
            or action_url.startswith("//")
            or not url_has_allowed_host_and_scheme(action_url, allowed_hosts=None)
        ):
            action_url = None
        self._action_url = action_url
        self._action_label = action_label

    @property
    def action_url(self) -> str | None:
        return self._action_url

    @property
    def action_label(self) -> str | None:
        if self._action_url is None:
            return None
        return force_str(self._action_label or _("Resolver"))


class ExternalServiceError(DomainError):
    """Mail, antivirus or storage unavailable (HTTP 503 on htmx requests)."""

    code = "external_service_error"
    http_status = 503
    default_message = _(
        "El servicio no está disponible en este momento. Intente de nuevo en unos minutos."
    )
