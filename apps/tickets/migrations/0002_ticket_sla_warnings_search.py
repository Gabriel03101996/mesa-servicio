"""SLA warning instants, full-text search and saved filters (TKT-07, TKT-08; spec 8.2, 8.3).

``response_warn_at`` / ``resolution_warn_at`` are added nullable; 0003 fills them for the
existing tickets and 0004 makes them NOT NULL.

Search (spec 8.3): a BEFORE INSERT/UPDATE trigger keeps ``search_vector`` up to date, so the
search also works for bulk loads that bypass Django. The text search configuration
``public.es_unaccent`` is ``spanish`` with the ``unaccent`` dictionary in front of the
stemmer: "conexión" and "conexion" give the same lexeme, at index and at query time.
Needs the unaccent extension (accounts 0003). Weights: number A, subject B, description C.
"""

import django.contrib.postgres.indexes
import django.contrib.postgres.search
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

FORWARD = """
CREATE TEXT SEARCH CONFIGURATION public.es_unaccent (COPY = pg_catalog.spanish);
ALTER TEXT SEARCH CONFIGURATION public.es_unaccent
    ALTER MAPPING FOR hword, hword_part, word WITH unaccent, spanish_stem;

CREATE FUNCTION tickets_ticket_search_vector_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('public.es_unaccent', coalesce(NEW.number, '')), 'A')
        || setweight(to_tsvector('public.es_unaccent', coalesce(NEW.subject, '')), 'B')
        || setweight(to_tsvector('public.es_unaccent', coalesce(NEW.description, '')), 'C');
    RETURN NEW;
END
$$;

CREATE TRIGGER tickets_ticket_search_vector_trg
    BEFORE INSERT OR UPDATE OF number, subject, description ON tickets_ticket
    FOR EACH ROW EXECUTE FUNCTION tickets_ticket_search_vector_update();
"""

BACKWARD = """
DROP TRIGGER IF EXISTS tickets_ticket_search_vector_trg ON tickets_ticket;
DROP FUNCTION IF EXISTS tickets_ticket_search_vector_update();
DROP TEXT SEARCH CONFIGURATION IF EXISTS public.es_unaccent;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_contact'),  # after 0003_unaccent_extension
        ('catalog', '0008_category_ticket_type_fk'),
        ('contracts', '0001_initial'),
        ('staff', '0004_absence'),
        ('tickets', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='SavedFilter',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='creado el')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='actualizado el')),
                ('name', models.CharField(max_length=60, verbose_name='nombre')),
                ('query', models.JSONField(default=dict, verbose_name='consulta')),
            ],
            options={
                'verbose_name': 'filtro guardado',
                'verbose_name_plural': 'filtros guardados',
                'ordering': ('name', 'id'),
            },
        ),
        migrations.AddField(
            model_name='historicalticket',
            name='resolution_warn_at',
            field=models.DateTimeField(null=True, verbose_name='aviso de resolución'),
        ),
        migrations.AddField(
            model_name='historicalticket',
            name='response_warn_at',
            field=models.DateTimeField(null=True, verbose_name='aviso de primera respuesta'),
        ),
        migrations.AddField(
            model_name='ticket',
            name='resolution_warn_at',
            field=models.DateTimeField(null=True, verbose_name='aviso de resolución'),
        ),
        migrations.AddField(
            model_name='ticket',
            name='response_warn_at',
            field=models.DateTimeField(null=True, verbose_name='aviso de primera respuesta'),
        ),
        migrations.AddField(
            model_name='ticket',
            name='search_vector',
            field=django.contrib.postgres.search.SearchVectorField(editable=False, null=True),
        ),
        migrations.AddIndex(
            model_name='ticket',
            index=models.Index(condition=models.Q(('status__in', ('new', 'assigned', 'in_progress', 'on_hold'))), fields=['resolution_warn_at'], name='tickets_open_res_warn_idx'),
        ),
        migrations.AddIndex(
            model_name='ticket',
            index=django.contrib.postgres.indexes.GinIndex(fields=['search_vector'], name='tickets_search_gin'),
        ),
        migrations.AddField(
            model_name='savedfilter',
            name='created_by',
            field=models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='creado por'),
        ),
        migrations.AddField(
            model_name='savedfilter',
            name='updated_by',
            field=models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='actualizado por'),
        ),
        migrations.AddField(
            model_name='savedfilter',
            name='user',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='saved_filters', to=settings.AUTH_USER_MODEL, verbose_name='usuario'),
        ),
        migrations.AddConstraint(
            model_name='savedfilter',
            constraint=models.UniqueConstraint(fields=('user', 'name'), name='tickets_savedfilter_user_name_uniq'),
        ),
        migrations.AddConstraint(
            model_name='savedfilter',
            constraint=models.CheckConstraint(condition=models.Q(('name', ''), _negated=True), name='tickets_savedfilter_name_not_empty'),
        ),
        migrations.RunSQL(FORWARD, BACKWARD),
    ]
