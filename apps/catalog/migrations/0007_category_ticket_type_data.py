"""Move Category.default_ticket_type from the ITIL class to a TicketType (TKT-01, spec 2.1).

Only the INC or SS types needed to convert existing rows are created; the bootstrap command
finds them later and does not duplicate them. History rows are converted too, so the
category history keeps its value.
"""

from typing import Any

from django.db import migrations

CLASS_TO_TYPE = {
    "incident": ("Incidente", "INC"),
    "service_request": ("Solicitud de servicio", "SS"),
}
MODELS = ("Category", "HistoricalCategory")


def forward(apps: Any, schema_editor: Any) -> None:
    ticket_type_model = apps.get_model("catalog", "TicketType")
    for model_name in MODELS:
        model = apps.get_model("catalog", model_name)
        for itil_class, (name, prefix) in CLASS_TO_TYPE.items():
            rows = model.objects.filter(default_ticket_type=itil_class)
            if not rows.exists():
                continue
            ticket_type = ticket_type_model.objects.filter(prefix=prefix).first()
            if ticket_type is None:
                ticket_type = ticket_type_model.objects.create(
                    name=name, prefix=prefix, itil_class=itil_class
                )
            rows.update(default_ticket_type_fk=ticket_type)


def backward(apps: Any, schema_editor: Any) -> None:
    """Each row gets back the class of its type; rows without a type keep ""."""
    for model_name in MODELS:
        model = apps.get_model("catalog", model_name)
        for itil_class in CLASS_TO_TYPE:
            model.objects.filter(default_ticket_type_fk__itil_class=itil_class).update(
                default_ticket_type=itil_class
            )


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_tickettype_numberingpolicy"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
