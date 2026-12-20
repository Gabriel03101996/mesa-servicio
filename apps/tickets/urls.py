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
    path("agentes/", views.agent_options, name="agent_options"),  # TKT-03
    # TKT-02, spec 6.2: readable routes such as /tickets/SD-2026-000123/.
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/$", views.ticket_detail, name="detail"),
    # TKT-03: take, assign and escalate.
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/tomar/$", views.ticket_take, name="take"),
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/asignar/$", views.ticket_assign, name="assign"),
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/escalar/$", views.ticket_escalate, name="escalate"),
    # PER-04: hand over an open ticket from the staff retirement wizard.
    re_path(
        r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/traspaso/$", views.ticket_handover, name="handover"
    ),
    # TKT-04, TKT-02, TKT-06: thread, classification, forced priority and state.
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/mensajes/$", views.ticket_message, name="message"),
    re_path(
        r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/clasificacion/$",
        views.ticket_classification,
        name="classification",
    ),
    re_path(
        r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/prioridad/$",
        views.ticket_force_priority,
        name="force_priority",
    ),
    re_path(r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/estado/$", views.ticket_status, name="status"),
    # TKT-05: download of an attachment, after the permission and antivirus checks.
    re_path(
        r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/anexos/(?P<pk>\d+)/$",
        views.attachment_download,
        name="attachment_download",
    ),
    # TKT-05: status of an attachment, polled by htmx while the antivirus reviews it.
    re_path(
        r"^(?P<number>[A-Z]{2,5}-\d{4}-\d+)/anexos/(?P<pk>\d+)/estado/$",
        views.attachment_status,
        name="attachment_status",
    ),
]
