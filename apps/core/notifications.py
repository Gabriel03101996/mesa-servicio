"""Notification events, their default texts and the restricted template renderer (NOT-01;
spec 9.3, 10.4).

Each ``NotificationEvent`` has a definition: the title shown in the bell (code, translated)
and the default mail template (subject, plain text and HTML) that the bootstrap command
copies into ``EmailTemplate`` when it is missing; the Administrador edits it there.

Templates are rendered by an engine of their own, without loaders or extra libraries, and
only with dictionaries of plain text (spec 9.3 "variables limitadas"): an edited template can
neither include files nor reach model attributes. The variables are ``titulo``, ``enlace``,
``destinatario.nombre`` and what the caller of ``notify`` puts in ``context``:
``ticket.number``, ``ticket.subject``, ``ticket.priority``, ``solicitante.nombre``,
``grupo.nombre``, ``usuario.nombre``, ``sla.meta`` ("primera respuesta" or "resolución") and
``buzon.direccion``, ``buzon.fallos`` and ``buzon.error`` (MAIL-01).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template import Context, Engine, Template
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from apps.core.models import EmailTemplate, Notification, NotificationEvent
from apps.core.permissions import UserLike, is_active_user, register_rule

logger = logging.getLogger(__name__)

TITLE_MAX_LENGTH = 255
SUBJECT_MAX_LENGTH = 200

# Spec 9.3: automatic messages carry this header, so other systems do not answer them.
AUTO_SUBMITTED_HEADERS: dict[str, str] = {"Auto-Submitted": "auto-replied"}

# --- Permissions (spec 7.3 rule 5) ------------------------------------------------------------

VIEW_NOTIFICATIONS = "core.view_notifications"


def _own_notifications(user: UserLike, obj: Any = None) -> bool:
    """Every active user has a bell; which notifications they see is the selectors' filter."""
    return is_active_user(user)


def register_rules() -> None:
    register_rule(VIEW_NOTIFICATIONS, _own_notifications)


# --- Definitions -----------------------------------------------------------------------------


@dataclass(frozen=True)
class EventDefinition:
    name: str | Promise
    title: str | Promise
    subject: str | Promise
    body_text: str | Promise
    body_html: str | Promise


DEFAULT_SUBJECT = "{{ titulo }}"
DEFAULT_BODY_TEXT = _(
    "Hola, {{ destinatario.nombre }}:\n"
    "\n"
    "{{ titulo }}\n"
    "\n"
    "Véalo en la Mesa de servicio: {{ enlace }}\n"
    "\n"
    "Para dejar de recibir estos avisos por correo, desactívelos en «Mi perfil».\n"
    "\n"
    "Mesa de servicio\n"
)
DEFAULT_BODY_HTML = _(
    "<p>Hola, {{ destinatario.nombre }}:</p>\n"
    "<p>{{ titulo }}</p>\n"
    '<p><a href="{{ enlace }}">Ver en la Mesa de servicio</a></p>\n'
    "<p><small>Para dejar de recibir estos avisos por correo, desactívelos en "
    "«Mi perfil».</small></p>\n"
    "<p>Mesa de servicio</p>\n"
)


def _definition(name: str | Promise, title: str | Promise) -> EventDefinition:
    return EventDefinition(name, title, DEFAULT_SUBJECT, DEFAULT_BODY_TEXT, DEFAULT_BODY_HTML)


E = NotificationEvent
EVENTS: dict[str, EventDefinition] = {
    E.TICKET_ASSIGNED: _definition(
        _("Aviso: ticket asignado"),
        _("Se le asignó el ticket {{ ticket.number }}: {{ ticket.subject }}"),
    ),
    E.TICKET_GROUP_ASSIGNED: _definition(
        _("Aviso: ticket en la cola del grupo"),
        _(
            "El ticket {{ ticket.number }} llegó sin agente a la cola de {{ grupo.nombre }}: "
            "{{ ticket.subject }}"
        ),
    ),
    E.TICKET_ESCALATED: _definition(
        _("Aviso: ticket escalado"),
        _("Se escaló a {{ grupo.nombre }} el ticket {{ ticket.number }}: {{ ticket.subject }}"),
    ),
    E.TICKET_REQUESTER_REPLY: _definition(
        _("Aviso: respuesta del solicitante"),
        _("{{ solicitante.nombre }} respondió en el ticket {{ ticket.number }}"),
    ),
    E.TICKET_RESOLVED: _definition(
        _("Aviso: ticket resuelto"),
        _("Su solicitud {{ ticket.number }} fue resuelta: {{ ticket.subject }}"),
    ),
    E.TICKET_PRIORITY_FORCED: _definition(
        _("Aviso: prioridad forzada"),
        _("La prioridad del ticket {{ ticket.number }} cambió a {{ ticket.priority }}"),
    ),
    E.TICKET_P1: _definition(
        _("Aviso: ticket P1 Crítica"),
        _("Ticket {{ ticket.number }} con prioridad P1 Crítica: {{ ticket.subject }}"),
    ),
    E.USER_DEACTIVATED: _definition(
        _("Aviso: usuario desactivado"),
        _(
            "Se desactivó a {{ usuario.nombre }}; sus tickets abiertos volvieron a la cola "
            "de su grupo"
        ),
    ),
    E.SLA_WARNING: _definition(
        _("Aviso: SLA al 75 %"),
        _("El ticket {{ ticket.number }} consumió el 75 % de su tiempo de SLA de {{ sla.meta }}"),
    ),
    E.SLA_BREACHED: _definition(
        _("Aviso: SLA incumplido"),
        _("El ticket {{ ticket.number }} incumplió su SLA de {{ sla.meta }}"),
    ),
    E.MAILBOX_POLL_FAILED: _definition(
        _("Aviso: fallo de lectura del buzón"),
        _(
            "La lectura del buzón {{ buzon.direccion }} falló {{ buzon.fallos }} veces "
            "seguidas: {{ buzon.error }}"
        ),
    ),
}


# --- Restricted rendering ----------------------------------------------------------------------

# No loaders and no libraries: {% include %}, {% extends %} and {% load %} cannot reach files
# or code. One engine escapes (HTML), the other does not (subject and plain text).
_HTML_ENGINE = Engine(loaders=[], libraries={}, autoescape=True, string_if_invalid="")
_TEXT_ENGINE = Engine(loaders=[], libraries={}, autoescape=False, string_if_invalid="")

type PlainContext = Mapping[str, Any]


def plain_context(value: Any) -> Any:
    """Only dictionaries of text reach a template, never model objects."""
    if isinstance(value, Mapping):
        return {str(key): plain_context(item) for key, item in value.items()}
    return "" if value is None else str(value)


def compile_template(source: str, *, html: bool = False) -> Template:
    """Compile ``source`` with the restricted engine; raises ``TemplateSyntaxError``."""
    return (_HTML_ENGINE if html else _TEXT_ENGINE).from_string(source)


def render(source: str, context: PlainContext, *, html: bool = False) -> str:
    return compile_template(source, html=html).render(Context(plain_context(context)))


def single_line(text: str, max_length: int) -> str:
    """One line (no header injection in a subject), cut at ``max_length``."""
    line = " ".join(text.split())
    return line if len(line) <= max_length else line[: max_length - 1] + "…"


def render_title(event: str, context: PlainContext) -> str:
    """Title of the bell for ``event``, in the active language (es-CO)."""
    return single_line(render(str(EVENTS[event].title), context), TITLE_MAX_LENGTH)


def check_template_syntax(subject: str, body_text: str, body_html: str) -> None:
    """Raise ``django.template.TemplateSyntaxError`` if a part of the template is invalid."""
    compile_template(subject)
    compile_template(body_text)
    compile_template(body_html, html=True)


# --- Email --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MailParts:
    subject: str
    body_text: str
    body_html: str


def mail_parts(event: str) -> MailParts:
    """The active ``EmailTemplate`` of ``event``; if it is missing or inactive, the default
    of ``EVENTS`` (logged with the code only, never the texts)."""
    template = EmailTemplate.objects.filter(code=event, is_active=True).first()
    if template is not None:
        return MailParts(template.subject, template.body_text, template.body_html)
    logger.warning("notification_template_missing event=%s", event)
    definition = EVENTS[event]
    return MailParts(str(definition.subject), str(definition.body_text), str(definition.body_html))


def mail_context(notification: Notification) -> dict[str, Any]:
    """Variables of the mail template: the stored context plus title, link and recipient."""
    recipient = notification.recipient
    return {
        **notification.context,
        "titulo": notification.title,
        "enlace": f"{settings.SITE_URL}{notification.url}",
        "destinatario": {"nombre": getattr(recipient, "full_name", "") or recipient.email},
    }


def build_email(notification: Notification) -> EmailMultiAlternatives:
    """The email of ``notification`` (plain text and HTML), to its recipient."""
    parts = mail_parts(notification.event)
    context = mail_context(notification)
    email = EmailMultiAlternatives(
        subject=single_line(render(parts.subject, context), SUBJECT_MAX_LENGTH),
        body=render(parts.body_text, context),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[notification.recipient.email],
        headers=dict(AUTO_SUBMITTED_HEADERS),
    )
    email.attach_alternative(render(parts.body_html, context, html=True), "text/html")
    return email
