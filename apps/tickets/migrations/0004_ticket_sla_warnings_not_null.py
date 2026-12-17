"""SLA warning instants become mandatory once 0003 filled them (TKT-07).

Separate from 0003 so the ALTER TABLE does not run in the same transaction as the row
updates (PostgreSQL rejects it while deferred trigger events are pending).
The historical table mirrors the model, as django-simple-history does for every column.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tickets", "0003_fill_sla_warnings_search"),
    ]

    operations = [
        migrations.AlterField(
            model_name="ticket",
            name="response_warn_at",
            field=models.DateTimeField(verbose_name="aviso de primera respuesta"),
        ),
        migrations.AlterField(
            model_name="ticket",
            name="resolution_warn_at",
            field=models.DateTimeField(verbose_name="aviso de resolución"),
        ),
        migrations.AlterField(
            model_name="historicalticket",
            name="response_warn_at",
            field=models.DateTimeField(verbose_name="aviso de primera respuesta"),
        ),
        migrations.AlterField(
            model_name="historicalticket",
            name="resolution_warn_at",
            field=models.DateTimeField(verbose_name="aviso de resolución"),
        ),
    ]
