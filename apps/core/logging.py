"""Structured logging (spec 12.4, RNF-12).

* Request context (request_id, user_id, path) lives in a ``ContextVar`` so every log line
  written while a request or a Celery task runs carries the same ``request_id``.
* ``MaskingFilter`` hides emails, identity documents and credentials in messages; support
  tickets (``SD-AAAA-NNNNNN``) are deliberately left alone.
* ``ContextJsonFormatter`` emits the fixed field set of spec 12.4 as JSON.
"""

from __future__ import annotations

import logging
import re
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pythonjsonlogger.json import JsonFormatter

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")


# --- Request context -----------------------------------------------------------------------
@dataclass
class LogContext:
    request_id: str
    user_id: int | str | None = None
    path: str | None = None


_context: ContextVar[LogContext | None] = ContextVar("log_context", default=None)


def new_request_id() -> str:
    return uuid.uuid4().hex


def clean_request_id(value: str | None) -> str | None:
    """Return ``value`` if it is a valid request id (letters, digits, hyphens, max 64)."""
    if value is not None and _REQUEST_ID_RE.fullmatch(value):
        return value
    return None


def get_context() -> LogContext | None:
    return _context.get()


def get_request_id() -> str | None:
    ctx = _context.get()
    return ctx.request_id if ctx else None


def set_context(ctx: LogContext) -> Token[LogContext | None]:
    return _context.set(ctx)


def reset_context(token: Token[LogContext | None]) -> None:
    _context.reset(token)


# --- Filters -------------------------------------------------------------------------------
class RequestContextFilter(logging.Filter):
    """Copy the context onto the record unless the caller passed the value via ``extra``."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _context.get()
        if not hasattr(record, "request_id"):
            record.request_id = ctx.request_id if ctx else None
        if not hasattr(record, "user_id"):
            record.user_id = ctx.user_id if ctx else None
        if not hasattr(record, "path"):
            record.path = ctx.path if ctx else None
        if not hasattr(record, "duration_ms"):
            record.duration_ms = None
        return True


_MASK = "***"

# Credentials: key (password, access_token, client_secret, Authorization...) followed by = or :.
_SECRET_RE = re.compile(
    r"""(?ix)
    (?P<key>[\w-]*(?:password|passwd|token|secret|authorization)[\w-]*["']?\s*[=:]\s*)
    (?:"[^"]*"|'[^']*'|(?:bearer|basic|token)\s+\S+|[^\s,;&]+)
    """
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[\w.~+/=-]+")
_EMAIL_RE = re.compile(
    r"(?P<first>[A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"
)
# Identity document: 6-10 digits (dots allowed) only after a keyword, so ids, ports, durations
# and ticket numbers (SD-2026-000123) are never mistaken for one.
_DOCUMENT_RE = re.compile(
    r"""(?ix)
    (?P<key>\b(?:documento|c[eé]dula|cc|nit|doc)\b
        (?:\s*(?:de\s+identidad|n[uú]mero|no\.?|n[°º]))*\s*[:=\#]?\s*)
    (?:\d{1,3}(?:\.\d{3}){1,3}|\d{6,10})(?:-\d)?\b
    """
)
# NIT written as such: 900.123.456-7 or 900123456-7.
_NIT_RE = re.compile(r"\b(?:\d{3}\.\d{3}\.\d{3}|\d{9,10})-\d\b")


def mask(text: str) -> str:
    """Mask sensitive values in ``text`` (spec 12.4)."""
    text = _SECRET_RE.sub(lambda m: m["key"] + _MASK, text)
    text = _BEARER_RE.sub(f"Bearer {_MASK}", text)
    text = _DOCUMENT_RE.sub(lambda m: m["key"] + _MASK, text)
    text = _NIT_RE.sub(_MASK, text)
    return _EMAIL_RE.sub(lambda m: f"{m['first']}***@{m['domain']}", text)


class MaskingFilter(logging.Filter):
    """Mask the final message, exception text and stack of every record."""

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = self._formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = mask(record.exc_text)
        if record.stack_info:
            record.stack_info = mask(record.stack_info)
        return True


# --- Formatter -----------------------------------------------------------------------------
class ContextJsonFormatter(JsonFormatter):
    """JSON with the fixed fields of spec 12.4; missing values are emitted as ``null``."""

    def formatException(self, ei: Any) -> str | list[str]:  # type: ignore[override]
        formatted = super().formatException(ei)
        if isinstance(formatted, str):
            return mask(formatted)
        return [mask(line) for line in formatted]

    def add_fields(
        self,
        log_data: dict[str, Any],
        record: logging.LogRecord,
        message_dict: dict[str, Any],
    ) -> None:
        super().add_fields(log_data, record, message_dict)
        ordered = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", None),
            "user_id": getattr(record, "user_id", None),
            "path": getattr(record, "path", None),
            "duration_ms": getattr(record, "duration_ms", None),
            "message": record.getMessage(),
        }
        rest = {k: v for k, v in log_data.items() if k not in ordered and k != "message"}
        log_data.clear()
        log_data.update(ordered)
        log_data.update(rest)
