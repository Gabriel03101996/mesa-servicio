"""Administración → Buzón de soporte (MAIL-01; spec 3, 9.1).

The Administrador configures the mailbox and tests the connection; the Coordinador only reads
its state (spec 3: "MAIL Configurar buzones" C L E D / L). The password is write-only: it is
never rendered, and ``sensitive_post_parameters`` keeps it out of error reports.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from apps.core.permissions import can, ensure_can, permission_required
from apps.mailintake.forms import MailboxForm
from apps.mailintake.models import Mailbox
from apps.mailintake.rules import MANAGE_MAILBOX, VIEW_MAILBOX
from apps.mailintake.selectors import FAILURES_BEFORE_ALERT, get_mailbox, inbound_summary
from apps.mailintake.services import check_connection, save_mailbox


def _context(
    mailbox: Mailbox | None, form: MailboxForm | None, can_manage: bool
) -> dict[str, object]:
    return {
        "mailbox": mailbox,
        "form": form,
        "can_manage": can_manage,
        "in_alert": mailbox is not None and mailbox.consecutive_failures >= FAILURES_BEFORE_ALERT,
        "inbound": inbound_summary() if mailbox is not None else None,
    }


@never_cache
@sensitive_post_parameters("password")
@login_required
@require_http_methods(["GET", "POST"])
@permission_required(VIEW_MAILBOX)
def mailbox_view(request: HttpRequest) -> HttpResponse:
    """MAIL-01: the mailbox form (Administrador) and the state of its readings."""
    mailbox = get_mailbox()
    can_manage = can(request.user, MANAGE_MAILBOX)
    form: MailboxForm | None = None
    if request.method == "POST":
        ensure_can(request.user, MANAGE_MAILBOX)
        form = MailboxForm(request.POST, mailbox=mailbox)
        if form.is_valid():
            data = form.cleaned_data
            save_mailbox(mailbox, data, password=data["password"], by=request.user, request=request)  # type: ignore[arg-type]
            messages.success(request, _("Buzón de soporte guardado."))
            return redirect("mailintake:mailbox")
    elif can_manage:
        form = MailboxForm(mailbox=mailbox)
    return render(request, "mailintake/mailbox.html", _context(mailbox, form, can_manage))


@never_cache
@sensitive_post_parameters("password")
@login_required
@require_POST
@permission_required(MANAGE_MAILBOX)
def mailbox_test(request: HttpRequest) -> HttpResponse:
    """MAIL-01 "Probar conexión" (htmx): log in and count the messages of the inbox folder
    with the data typed in the form, without saving them nor reading any message."""
    form = MailboxForm(request.POST, mailbox=get_mailbox())
    context: dict[str, object] = {"form_valid": form.is_valid()}
    if form.is_valid():
        config = form.imap_config()
        # Only the folder names reach the template, never the connection data.
        context.update(
            {
                "check": check_connection(config),
                "folder": config.folder,
                "processed_folder": config.processed_folder,
            }
        )
    return render(request, "mailintake/_connection_result.html", context)
