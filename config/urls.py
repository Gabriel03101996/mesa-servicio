"""Root URL configuration."""

from django.conf import settings
from django.contrib import admin
from django.urls import URLPattern, URLResolver, include, path

from apps.accounts.views import activate
from apps.core.error_views import preview_error
from apps.core.views import component_catalog

handler400 = "apps.core.error_views.bad_request"
handler403 = "apps.core.error_views.permission_denied"
handler404 = "apps.core.error_views.page_not_found"
handler500 = "apps.core.error_views.server_error"

urlpatterns: list[URLPattern | URLResolver] = [
    path("admin/", admin.site.urls),
    path("administracion/", include("apps.accounts.urls")),
    # USR-01: public page of the activation link emailed to a new user.
    path("activar/<str:uidb64>/<str:token>/", activate, name="activate"),
    path("", include("apps.dashboard.urls")),
]

if settings.DEBUG:
    urlpatterns += [
        path("__errores__/<int:code>/", preview_error),
        path("__componentes__/", component_catalog, name="component_catalog"),
    ]
