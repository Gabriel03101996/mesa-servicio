"""Shared test helpers for apps.core."""

from __future__ import annotations

import importlib
import re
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


_SLOT = re.compile(
    r'<div id="(?P<id>limpiar-filtros-[a-z]+)"(?P<attrs>[^>]*)>(?P<body>.*?)</div>', re.S
)
_LINK = re.compile(r'<a href="(?P<href>[^"]*)"[^>]*data-clear-filters')


def clear_filters(html: str) -> dict[str, Any]:
    """The "Limpiar filtros" slot of a list (components/clear_filters.html): its id, whether
    it travels out of band (htmx) and the link's href (None when the link is hidden)."""
    found = _SLOT.findall(html)
    assert len(found) == 1, f"expected one clear-filters slot, found {len(found)}"
    slot_id, attrs, body = found[0]
    link = _LINK.search(body)
    return {
        "id": slot_id,
        "oob": 'hx-swap-oob="true"' in attrs,
        "href": link.group("href").replace("&amp;", "&") if link else None,
    }
