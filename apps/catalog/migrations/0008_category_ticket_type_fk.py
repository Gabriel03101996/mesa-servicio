"""Drop the old class column and give the TicketType FK its final name (TKT-01)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0007_category_ticket_type_data"),
    ]

    operations = [
        migrations.RemoveField(model_name="category", name="default_ticket_type"),
        migrations.RemoveField(model_name="historicalcategory", name="default_ticket_type"),
        migrations.RenameField(
            model_name="category", old_name="default_ticket_type_fk", new_name="default_ticket_type"
        ),
        migrations.RenameField(
            model_name="historicalcategory",
            old_name="default_ticket_type_fk",
            new_name="default_ticket_type",
        ),
        migrations.AlterField(
            model_name="category",
            name="default_ticket_type",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="default_for_categories",
                to="catalog.tickettype",
                verbose_name="tipo de ticket sugerido",
            ),
        ),
        migrations.AlterField(
            model_name="historicalcategory",
            name="default_ticket_type",
            field=models.ForeignKey(
                blank=True,
                db_constraint=False,
                null=True,
                on_delete=django.db.models.deletion.DO_NOTHING,
                related_name="+",
                to="catalog.tickettype",
                verbose_name="tipo de ticket sugerido",
            ),
        ),
    ]
