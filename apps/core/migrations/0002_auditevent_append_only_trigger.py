"""Second layer of the insert-only guarantee (spec 12.5, FND-04).

UPDATE is always rejected. DELETE is rejected unless the transaction ran
``SET LOCAL app.audit_purge = 'on'`` (reserved for the retention purge of phase F6).
TRUNCATE is deliberately not guarded: Django's test flush truncates every table.
"""

from django.db import migrations

FORWARD = """
CREATE FUNCTION core_auditevent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'core_auditevent is insert-only: UPDATE is not allowed'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF coalesce(current_setting('app.audit_purge', true), '') <> 'on' THEN
        RAISE EXCEPTION 'core_auditevent is insert-only: % requires app.audit_purge', TG_OP
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN OLD;
END;
$$;

CREATE TRIGGER core_auditevent_no_update_delete
    BEFORE UPDATE OR DELETE ON core_auditevent
    FOR EACH ROW EXECUTE FUNCTION core_auditevent_guard();
"""

REVERSE = """
DROP TRIGGER core_auditevent_no_update_delete ON core_auditevent;
DROP FUNCTION core_auditevent_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [migrations.RunSQL(FORWARD, reverse_sql=REVERSE)]
