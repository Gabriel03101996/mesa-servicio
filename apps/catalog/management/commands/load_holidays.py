"""Ensure the default calendars and load Colombian holidays (spec 2.4, 10.2)."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone

from apps.catalog import services


class Command(BaseCommand):
    help = "Asegura los calendarios por defecto y carga los festivos de Colombia."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--year",
            type=int,
            action="append",
            dest="years",
            help="Año a cargar; se puede repetir. Por defecto, el año actual y el siguiente.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        current = timezone.localdate().year
        years: list[int] = sorted(set(options["years"] or [current, current + 1]))
        business, _always = services.ensure_default_calendars()
        for year in years:
            created = services.load_colombian_holidays(business, year)
            self.stdout.write(f"{year}: {created} festivos creados")
