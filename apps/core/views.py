"""Core views: component catalog (FND-06), the notifications of the bell (NOT-01) and the home
page of Administración.

Spec 7.3 rule 1: validate, call a selector or service, render. Every notification view works
only on the user's own notifications (``apps.core.selectors``): another person's id is 404.
"""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.core.admin_home import VIEW_ADMIN_HOME, visible_sections
from apps.core.notifications import VIEW_NOTIFICATIONS
from apps.core.permissions import permission_required
from apps.core.selectors import latest_notifications, unread_count, user_notifications
from apps.core.services import mark_all_read, mark_read

NOTIFICATIONS_PER_PAGE = 25
# htmx event that refreshes the bell's counter after reading (topbar.html).
CHANGED_EVENT = "notifications-changed"


def component_catalog(request: HttpRequest) -> HttpResponse:
    """Catalog of UI components (FND-06). Registered only when DEBUG=True (config/urls.py)."""
    return render(request, "core/component_catalog.html")


@never_cache
@login_required
@permission_required(VIEW_ADMIN_HOME)
@require_GET
def admin_home(request: HttpRequest) -> HttpResponse:
    """Home page of Administración: one card per section the user may use (spec 3, 6.2)."""
    return render(request, "core/admin_home.html", {"sections": visible_sections(request.user)})


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


@login_required
@permission_required(VIEW_NOTIFICATIONS)
@require_GET
def notification_list(request: HttpRequest) -> HttpResponse:
    """NOT-01: all the user's notifications, newest first, 25 per page."""
    page_obj = Paginator(user_notifications(request.user), NOTIFICATIONS_PER_PAGE).get_page(
        request.GET.get("page")
    )
    return render(
        request,
        "core/notifications/list.html",
        {
            "page_obj": page_obj,
            "notifications": page_obj.object_list,
            "unread": unread_count(request.user),
        },
    )


@login_required
@permission_required(VIEW_NOTIFICATIONS)
@require_GET
def notification_count(request: HttpRequest) -> HttpResponse:
    """NOT-01: unread counter of the bell (htmx, every 60 s)."""
    return render(request, "core/notifications/_count.html", {"unread": unread_count(request.user)})


@login_required
@permission_required(VIEW_NOTIFICATIONS)
@require_GET
def notification_menu(request: HttpRequest) -> HttpResponse:
    """NOT-01: the bell's menu with the latest 10 (htmx, loaded when it opens)."""
    return render(
        request,
        "core/notifications/_menu.html",
        {
            "notifications": latest_notifications(request.user),
            "unread": unread_count(request.user),
        },
    )


@login_required
@permission_required(VIEW_NOTIFICATIONS)
@require_POST
def notification_open(request: HttpRequest, pk: int) -> HttpResponse:
    """NOT-01: mark as read and go to the object. The stored path is internal (database
    check), and is checked again here before redirecting."""
    notification = mark_read(request.user, pk)
    target = notification.url
    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect("core:notification_list")
    return redirect(target)


@login_required
@permission_required(VIEW_NOTIFICATIONS)
@require_POST
def notification_mark_all(request: HttpRequest) -> HttpResponse:
    """NOT-01 "Marcar todas como leídas": from the bell (htmx) the menu is redrawn and the
    counter refreshed; from the list page, back to the list."""
    mark_all_read(request.user)
    if _is_htmx(request):
        response = render(
            request,
            "core/notifications/_menu.html",
            {"notifications": latest_notifications(request.user), "unread": 0},
        )
        response["HX-Trigger"] = CHANGED_EVENT
        return response
    return redirect("core:notification_list")
