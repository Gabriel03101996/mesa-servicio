"""``--as-of`` of the SLA commands (SLA-01): run them at another instant, in development.

Only with ``DEBUG=True``: in production the clock of the SLA is always the real one.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.conf import settings
from django.core.management.base import CommandError, CommandParser
from django.utils import timezone

AS_OF_FORMAT = "%Y-%m-%d %H:%M"


def add_as_of_argument(parser: CommandParser) -> None:
    parser.add_argument(
        "--as-of",
        dest="as_of",
        metavar="AAAA-MM-DD HH:MM",
        help=("Ejecuta como si fuera esa fecha y hora de Bogotá. Solo en desarrollo (DEBUG=True)."),
    )


def resolve_now(options: dict[str, Any]) -> dt.datetime | None:
    """The instant to run at: ``None`` (the real clock) without ``--as-of``.

    Raises ``CommandError`` with ``DEBUG=False`` or a malformed value.
    """
    value: str | None = options.get("as_of")
    if value is None:
        return None
    if not settings.DEBUG:
        raise CommandError("--as-of solo se permite con DEBUG=True (desarrollo).")
    try:
        moment = dt.datetime.strptime(value.strip(), AS_OF_FORMAT).replace(
            tzinfo=timezone.get_default_timezone()  # America/Bogota, no daylight saving
        )
    except ValueError as exc:
        raise CommandError(
            f"--as-of debe tener el formato AAAA-MM-DD HH:MM, por ejemplo "
            f"2026-12-21 10:30; se recibió «{value}»."
        ) from exc
    return moment
