"""Ticket numbers ``PREFIX-YYYY-NNNNNN`` with the yearly policy of T41a (TKT-01; spec 2.1).

The year is the local year in America/Bogota. The sequence row is locked inside the
caller's transaction, so concurrent creations queue up and a rollback leaves no gap.
"""

from __future__ import annotations

import datetime as dt

from django.db import connection

from apps.catalog.models import NumberingMode, TicketType
from apps.catalog.selectors import format_ticket_number, get_numbering_policy
from apps.core.business_time import BOGOTA
from apps.tickets.models import GENERAL_SCOPE, TicketSequence


def numbering_year(moment: dt.datetime) -> int:
    """Year of ``moment`` in Bogotá: 2026-12-31 23:30 -05:00 is still 2026."""
    return moment.astimezone(BOGOTA).year


def next_ticket_number(ticket_type: TicketType, moment: dt.datetime) -> str:
    """Take the next number of ``ticket_type`` for the year of ``moment``.

    Must run inside the transaction that inserts the ticket.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("next_ticket_number must run inside transaction.atomic")
    year = numbering_year(moment)
    policy = get_numbering_policy(year)
    scope = ticket_type.prefix if policy.mode == NumberingMode.BY_TYPE else GENERAL_SCOPE
    # INSERT ... ON CONFLICT DO NOTHING: two first tickets of a year cannot both create it.
    TicketSequence.objects.bulk_create(
        [TicketSequence(scope=scope, year=year, last_number=0)], ignore_conflicts=True
    )
    sequence = TicketSequence.objects.select_for_update().get(scope=scope, year=year)
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    return format_ticket_number(ticket_type.prefix, year, sequence.last_number, policy.digits)
