from django.urls import URLPattern, path

from apps.staff import views

app_name = "staff"

urlpatterns: list[URLPattern] = [
    path("", views.member_list, name="member_list"),  # PER-03
    path("<int:pk>/", views.member_detail, name="member_detail"),  # PER-03, PER-05
    path("nuevo/", views.member_create, name="member_create"),  # PER-01, PER-05
    path("<int:pk>/editar/", views.member_edit, name="member_edit"),  # PER-01, PER-05
    path(
        "<int:pk>/sensible/<slug:field>/",
        views.member_reveal_sensitive,
        name="member_reveal_sensitive",
    ),  # PER-05
]
