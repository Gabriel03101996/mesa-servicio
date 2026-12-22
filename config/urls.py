"""Root URL configuration."""

from django.conf import settings
from django.contrib import admin
from django.urls import URLPattern, URLResolver, include, path

from apps.accounts.views import (
    SignInView,
    activate,
    mfa_backup_codes,
    mfa_setup,
    mfa_verify,
    password_reset,
    password_reset_complete,
    password_reset_confirm,
    password_reset_done,
    profile,
    sign_out,
)
from apps.core.error_views import preview_error
from apps.core.views import admin_home, component_catalog

handler400 = "apps.core.error_views.bad_request"
handler403 = "apps.core.error_views.permission_denied"
handler404 = "apps.core.error_views.page_not_found"
handler500 = "apps.core.error_views.server_error"

urlpatterns: list[URLPattern | URLResolver] = [
    path("admin/", admin.site.urls),
    # USR-04: login and logout of the application, for every role.
    path("ingresar/", SignInView.as_view(), name="login"),
    path("salir/", sign_out, name="logout"),
    # USR-04: second factor (TOTP) of Administrador, Coordinador and superusers.
    path("ingresar/mfa/configurar/", mfa_setup, name="mfa_setup"),
    path("ingresar/mfa/codigos-respaldo/", mfa_backup_codes, name="mfa_backup_codes"),
    path("ingresar/mfa/verificar/", mfa_verify, name="mfa_verify"),
    # Home page of Administración: cards to its sections (spec 3, 6.2).
    path("administracion/", admin_home, name="admin_home"),
    path("administracion/", include("apps.accounts.urls")),
    # MAIL-01: the support mailbox (Administración → Buzón de soporte).
    path("administracion/buzon/", include("apps.mailintake.urls")),
    # PER-01, PER-03, PER-05: staff directory and records.
    path("personal/", include("apps.staff.urls")),
    # TKT-01, TKT-02: new ticket and ticket record.
    path("tickets/", include("apps.tickets.urls")),
    # NOT-01: notifications of the bell.
    path("notificaciones/", include("apps.core.urls")),
    # NOT-01: the user's own profile (email notifications).
    path("perfil/", profile, name="profile"),
    # USR-01: public page of the activation link emailed to a new user.
    path("activar/<str:uidb64>/<str:token>/", activate, name="activate"),
    # USR-05: public password reset (link valid 1 hour, single use).
    path("recuperar/", password_reset, name="password_reset"),
    path("recuperar/enviado/", password_reset_done, name="password_reset_done"),
    path("recuperar/listo/", password_reset_complete, name="password_reset_complete"),
    path(
        "recuperar/<str:uidb64>/<str:token>/",
        password_reset_confirm,
        name="password_reset_confirm",
    ),
    path("", include("apps.dashboard.urls")),
]

if settings.DEBUG:
    urlpatterns += [
        path("__errores__/<int:code>/", preview_error),
        path("__componentes__/", component_catalog, name="component_catalog"),
    ]
