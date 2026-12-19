"""Notifications of the bell (NOT-01), mounted at /notificaciones/."""

from django.urls import URLPattern, path

from apps.core import views

app_name = "core"

urlpatterns: list[URLPattern] = [
    path("", views.notification_list, name="notification_list"),
    path("contador/", views.notification_count, name="notification_count"),
    path("menu/", views.notification_menu, name="notification_menu"),
    path("<int:pk>/abrir/", views.notification_open, name="notification_open"),
    path("marcar-todas/", views.notification_mark_all, name="notification_mark_all"),
]
