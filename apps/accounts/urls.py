from django.urls import URLPattern, path

from apps.accounts import views

app_name = "accounts"

urlpatterns: list[URLPattern] = [
    path("usuarios/", views.user_list, name="user_list"),  # USR-06
    path("usuarios/nuevo/", views.user_create, name="user_create"),  # USR-01
    path("usuarios/<int:pk>/editar/", views.user_edit, name="user_edit"),  # USR-02
    path(
        "usuarios/<int:pk>/reenviar-enlace/",
        views.user_resend_activation,
        name="user_resend_activation",
    ),  # USR-01
    path("usuarios/<int:pk>/fila/", views.user_row, name="user_row"),  # USR-03
    path("usuarios/<int:pk>/desactivar/", views.user_deactivate, name="user_deactivate"),  # USR-03
    path("usuarios/<int:pk>/reactivar/", views.user_reactivate, name="user_reactivate"),  # USR-03
    path(
        "usuarios/<int:pk>/restablecer-mfa/", views.user_reset_mfa, name="user_reset_mfa"
    ),  # USR-04
]
