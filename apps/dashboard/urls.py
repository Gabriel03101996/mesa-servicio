from django.urls import URLPattern, path

from apps.dashboard import views

urlpatterns: list[URLPattern] = [
    path("", views.home, name="home"),
]
