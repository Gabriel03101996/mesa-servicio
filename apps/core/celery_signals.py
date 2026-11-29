"""Carry the request id from the web request to the Celery worker (spec 12.4, rule 7).

The id travels in the message headers, so task signatures keep receiving only ids.
"""

from __future__ import annotations

from contextvars import Token
from typing import Any

from celery.signals import before_task_publish, task_postrun, task_prerun

from apps.core.logging import (
    LogContext,
    clean_request_id,
    get_request_id,
    new_request_id,
    reset_context,
    set_context,
)

HEADER = "request_id"
_tokens: dict[str, Token[LogContext | None]] = {}


@before_task_publish.connect(weak=False)
def propagate_request_id(headers: dict[str, Any] | None = None, **_: Any) -> None:
    request_id = get_request_id()
    if request_id and headers is not None:
        headers[HEADER] = request_id


@task_prerun.connect(weak=False)
def restore_request_id(task_id: str | None = None, task: Any = None, **_: Any) -> None:
    incoming = None
    if task is not None:
        request = task.request
        incoming = getattr(request, HEADER, None) or (getattr(request, "headers", None) or {}).get(
            HEADER
        )
    request_id = clean_request_id(incoming) or new_request_id()
    if task_id is not None:
        _tokens[task_id] = set_context(LogContext(request_id=request_id))


@task_postrun.connect(weak=False)
def clear_request_id(task_id: str | None = None, **_: Any) -> None:
    token = _tokens.pop(task_id, None) if task_id is not None else None
    if token is not None:
        reset_context(token)
