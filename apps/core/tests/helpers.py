"""Shared test helpers for apps.core."""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

from django.urls import clear_url_caches


def reload_root_urls(settings: Any, *, debug: bool) -> ModuleType:
    """Reload config.urls with the given DEBUG so its ``if settings.DEBUG`` block re-runs."""
    settings.ROOT_URLCONF = "config.urls"
    settings.DEBUG = debug
    import config.urls

    clear_url_caches()
    return importlib.reload(config.urls)
