"""MAIL-02, MAIL-06: one inbound email never generates two tickets, enforced in the database.

The ticket is created and linked to its ``InboundEmail`` in one transaction. Once ``ticket``
is set this trigger rejects any other value, so a second creation for the same email fails
and its ticket is rolled back. A unique constraint on ``ticket`` would not do: several emails
(the first one and its answers, MAIL-03) belong to the same ticket.
Errors use ERRCODE check_violation, which Django raises as IntegrityError.
"""

from django.db import migrations

FORWARD = """
CREATE FUNCTION mailintake_inbound_ticket_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'mailintake_inboundemail: the ticket cannot change once set'
        USING ERRCODE = 'check_violation';
END;
$$;

CREATE TRIGGER mailintake_inbound_ticket_immutable
    BEFORE UPDATE ON mailintake_inboundemail
    FOR EACH ROW
    WHEN (OLD.ticket_id IS NOT NULL AND NEW.ticket_id IS DISTINCT FROM OLD.ticket_id)
    EXECUTE FUNCTION mailintake_inbound_ticket_guard();
"""

REVERSE = """
DROP TRIGGER mailintake_inbound_ticket_immutable ON mailintake_inboundemail;
DROP FUNCTION mailintake_inbound_ticket_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("mailintake", "0002_inbound_processing")]
    operations = [migrations.RunSQL(FORWARD, reverse_sql=REVERSE)]
