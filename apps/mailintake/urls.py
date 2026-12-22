from django.urls import URLPattern, path

from apps.mailintake import views

app_name = "mailintake"

urlpatterns: list[URLPattern] = [
    path("", views.mailbox_view, name="mailbox"),  # MAIL-01
    path("probar/", views.mailbox_test, name="mailbox_test"),  # MAIL-01
]
