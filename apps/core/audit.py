"""Audit service: the only entry point to write AuditEvent rows (spec 12.5)."""

from __future__ import annotations

from typing import Any

from django.db import models
from django.http import HttpRequest

from apps.core.models import AuditEvent

USER_AGENT_MAX = 500


def record_event(
    action: str,
    *,
    actor: Any = None,
    obj: models.Model | None = None,
    object_type: str = "",
    object_id: str | int = "",
    detail: dict[str, Any] | None = None,
    request: HttpRequest | None = None,
) -> AuditEvent:
    """Insert an audit event inside the caller's transaction.

    ``ip`` and ``user_agent`` come from ``request`` when given; ``actor`` defaults to the
    authenticated ``request.user``. Never pass passwords, tokens or message bodies in
    ``detail``. Rows are insert-only, so nothing here updates or deletes.
    """
    ip: str | None = None
    user_agent = ""
    if request is not None:
        ip = request.META.get("REMOTE_ADDR") or None
        user_agent = request.META.get("HTTP_USER_AGENT", "")[:USER_AGENT_MAX]
        user = getattr(request, "user", None)
        if actor is None and user is not None and user.is_authenticated:
            actor = user
    if obj is not None:
        object_type = obj._meta.label_lower
        object_id = obj.pk if obj.pk is not None else ""
    return AuditEvent.objects.create(
        actor=actor,
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        ip=ip,
        user_agent=user_agent,
        detail=detail or {},
    )
