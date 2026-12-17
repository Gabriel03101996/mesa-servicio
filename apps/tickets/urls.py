from django.urls import URLPattern, path, re_path

from apps.tickets import views

app_name = "tickets"

urlpatterns: list[URLPattern] = [
    path("", views.ticket_list, name="list"),  # TKT-08
    path("filtros/", views.saved_filter_create, name="saved_filter_create"),  # TKT-08
    path(
        "filtros/<int:pk>/eliminar/", views.saved_filter_delete, name="saved_filter_delete"
    ),  # TKT-08
    path("nuevo/", views.ticket_create, name="create"),  # TKT-01
    path("nuevo/contactos/", views.contact_search, name="contact_search"),  # TKT-01
    path("nuevo/categorias/", views.category_options, name="category_options"),  # TKT-01
    path("nuevo/prioridad/", views.priority_preview, name="priority_preview"),  # TKT-02
    # TKT-02, spec 6.2: readable routes such as /tickets/SD-2026-000123/.
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/$", views.ticket_detail, name="detail"),
]
