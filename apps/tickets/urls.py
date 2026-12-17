from django.urls import URLPattern, path, re_path

from apps.tickets import views

app_name = "tickets"

urlpatterns: list[URLPattern] = [
    path("nuevo/", views.ticket_create, name="create"),  # TKT-01
    path("nuevo/contactos/", views.contact_search, name="contact_search"),  # TKT-01
    path("nuevo/categorias/", views.category_options, name="category_options"),  # TKT-01
    path("nuevo/prioridad/", views.priority_preview, name="priority_preview"),  # TKT-02
    # TKT-02, spec 6.2: readable routes such as /tickets/SD-2026-000123/.
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/$", views.ticket_detail, name="detail"),
]
