from django.urls import URLPattern, path

from apps.accounts import views

app_name = "accounts"

urlpatterns: list[URLPattern] = [
    path("usuarios/", views.user_list, name="user_list"),  # USR-06
]
