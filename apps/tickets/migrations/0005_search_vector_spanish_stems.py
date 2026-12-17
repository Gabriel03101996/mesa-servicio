"""Index the ticket text with two text search configurations (TKT-08; spec 8.3).

0002 indexes with ``public.es_unaccent`` (unaccent, then the Spanish stemmer), so the same
word matches with or without accents ("conexión" / "conexion"). Removing the accent first
hides some suffixes from the stemmer: "autorización" stays ``autorizacion`` while
"autorizar" becomes ``autoriz``. ``pg_catalog.spanish`` stems both to ``autoriz``.

The vector now holds the lexemes of both configurations, with the same weights (number A,
subject B, description C), and ``apps.tickets.selectors`` searches with both, so either
match is a hit. Nothing a search found before is lost.

The trigger of 0002 stays as it is; only its function changes. The existing tickets are
refreshed by touching ``subject``. The reverse restores the function of 0002 and refreshes
the vectors again.
"""

from django.db import migrations

FUNCTION = """
CREATE OR REPLACE FUNCTION tickets_ticket_search_vector_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.search_vector :=
        setweight(to_tsvector('public.es_unaccent', coalesce(NEW.number, '')), 'A')
        || setweight(to_tsvector('public.es_unaccent', coalesce(NEW.subject, '')), 'B')
        || setweight(to_tsvector('public.es_unaccent', coalesce(NEW.description, '')), 'C')
        {spanish};
    RETURN NEW;
END
$$;
UPDATE tickets_ticket SET subject = subject;
"""

SPANISH = """
        || setweight(to_tsvector('pg_catalog.spanish', coalesce(NEW.number, '')), 'A')
        || setweight(to_tsvector('pg_catalog.spanish', coalesce(NEW.subject, '')), 'B')
        || setweight(to_tsvector('pg_catalog.spanish', coalesce(NEW.description, '')), 'C')"""

FORWARD = FUNCTION.replace("{spanish}", SPANISH.strip())
BACKWARD = FUNCTION.replace("\n        {spanish}", "")


class Migration(migrations.Migration):
    dependencies = [
        ("tickets", "0004_ticket_sla_warnings_not_null"),
    ]

    operations = [
        migrations.RunSQL(FORWARD, BACKWARD),
    ]
