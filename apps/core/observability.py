"""Error tracking with Sentry (spec 12.4, 14.2, RNF-07).

sentry-sdk 3.x has no ``send_default_pii``; ``data_collection`` replaces it and fields left
out are collected by default, so everything that can carry personal data, credentials, email
bodies or attachment content is switched off explicitly (Ley 1581 de 2012; CLAUDE.md).
"""

from __future__ import annotations

from typing import Any

from apps.core.logging import get_request_id


def add_request_id_tag(event: Any, hint: Any) -> Any:
    """``before_send``: tag the event with the T14 request id (web requests and tasks)."""
    request_id = get_request_id()
    if request_id:
        event.setdefault("tags", {})["request_id"] = request_id
    return event


def init_sentry(dsn: str, environment: str) -> bool:
    """Initialize Sentry only when ``dsn`` has a value. Returns whether it was enabled."""
    if not dsn:
        return False

    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        integrations=[DjangoIntegration(), CeleryIntegration()],
        before_send=add_request_id_tag,
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}},
            "http_bodies": [],
            "url_query_params": {"mode": "off"},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
    )
    return True
