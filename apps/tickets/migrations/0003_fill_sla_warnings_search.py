"""Fill the SLA warning instants and the search vector of existing tickets (TKT-07, TKT-08).

Uses the historical models and the pure functions of ``apps.core.business_time``; the
formula is frozen here on purpose (a migration must not change when the service does):

    response_warn_at   = created_at + ceil(75 % of the response target)
    resolution_warn_at = created_at + ceil(75 % of the resolution target) + paused minutes

with the target of the default policy for the ticket's priority, active or not (the ticket
was created with it). Without a target the warning equals the deadline. Historical rows
(django-simple-history) get the same values from their own snapshot. The search vector is
filled by touching ``subject``, which fires the trigger of 0002.
"""

import datetime as dt

from django.db import migrations

from apps.core.business_time import WorkSchedule, add_business_minutes

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
BATCH = 500


def warn_minutes(total):
    return -(-total * 3 // 4)  # ceil(0.75 * total) in integers


def build_schedule(calendar):
    slots = tuple(
        tuple(
            sorted(
                (dt.time.fromisoformat(begin), dt.time.fromisoformat(end))
                for begin, end in calendar.work_hours.get(day, [])
            )
        )
        for day in WEEKDAYS
    )
    holidays = frozenset(calendar.holidays.values_list("date", flat=True))
    return WorkSchedule(slots=slots, holidays=holidays, is_24x7=calendar.is_24x7)


def default_targets(apps):
    """Target of the default policy per priority; an active one wins over an inactive one."""
    SLATarget = apps.get_model("catalog", "SLATarget")
    targets = {}
    for target in SLATarget.objects.filter(policy__is_default=True).select_related("calendar"):
        if target.priority not in targets or target.is_active:
            targets[target.priority] = target
    return targets


def fill_model(model, targets, schedules):
    fields = ["response_warn_at", "resolution_warn_at"]
    batch = []
    for row in model.objects.order_by("pk").iterator(chunk_size=BATCH):
        target = targets.get(row.priority)
        if target is None:
            row.response_warn_at = row.response_due
            row.resolution_warn_at = row.resolution_due
        else:
            if target.calendar_id not in schedules:
                schedules[target.calendar_id] = build_schedule(target.calendar)
            schedule = schedules[target.calendar_id]
            row.response_warn_at = add_business_minutes(
                row.created_at, warn_minutes(target.response_minutes), schedule
            )
            row.resolution_warn_at = add_business_minutes(
                row.created_at,
                warn_minutes(target.resolution_minutes) + row.paused_seconds // 60,
                schedule,
            )
        batch.append(row)
        if len(batch) >= BATCH:
            model.objects.bulk_update(batch, fields)
            batch = []
    if batch:
        model.objects.bulk_update(batch, fields)


def fill(apps, schema_editor):
    targets = default_targets(apps)
    schedules = {}
    for name in ("Ticket", "HistoricalTicket"):
        fill_model(apps.get_model("tickets", name), targets, schedules)
    schema_editor.execute("UPDATE tickets_ticket SET subject = subject")


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_category_ticket_type_fk"),
        ("tickets", "0002_ticket_sla_warnings_search"),
    ]

    operations = [
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
