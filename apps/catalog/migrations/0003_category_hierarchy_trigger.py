"""Two-level category hierarchy enforced in the database (spec 2.2, 8.1, 8.2; CFG-01).

A CHECK constraint cannot look at other rows, so this trigger rejects:

* a parent that is itself a subcategory (no third level);
* a parent that belongs to another service;
* giving a parent to, or changing the service of, a category that has subcategories.

The parent row is read ``FOR SHARE``: a concurrent UPDATE that would turn it into a
subcategory waits for this transaction and then sees the new child.
Errors use ERRCODE check_violation, which Django raises as IntegrityError.
"""

from django.db import migrations

FORWARD = """
CREATE FUNCTION catalog_category_hierarchy_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    parent_level smallint;
    parent_service bigint;
BEGIN
    IF NEW.parent_id IS NOT NULL THEN
        SELECT level, service_id INTO parent_level, parent_service
            FROM catalog_category WHERE id = NEW.parent_id FOR SHARE;
        IF parent_level <> 1 THEN
            RAISE EXCEPTION 'catalog_category: a subcategory cannot have children'
                USING ERRCODE = 'check_violation';
        END IF;
        IF parent_service <> NEW.service_id THEN
            RAISE EXCEPTION 'catalog_category: the parent must belong to the same service'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF TG_OP = 'UPDATE'
        AND (NEW.parent_id IS NOT NULL OR NEW.service_id <> OLD.service_id)
        AND EXISTS (SELECT 1 FROM catalog_category WHERE parent_id = NEW.id)
    THEN
        RAISE EXCEPTION
            'catalog_category: a category with children cannot get a parent or change service'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER catalog_category_hierarchy
    BEFORE INSERT OR UPDATE ON catalog_category
    FOR EACH ROW EXECUTE FUNCTION catalog_category_hierarchy_guard();
"""

REVERSE = """
DROP TRIGGER catalog_category_hierarchy ON catalog_category;
DROP FUNCTION catalog_category_hierarchy_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_itil_models")]
    operations = [migrations.RunSQL(FORWARD, reverse_sql=REVERSE)]
