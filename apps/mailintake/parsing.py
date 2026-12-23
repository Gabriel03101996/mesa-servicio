"""Reading a stored ``.eml`` (MAIL-02; spec 9.2 steps 2, 6 and 7). No database access.

The files leave this module as they came, still to be validated (``screen_uploads``). Of the
body only plain text leaves it. ``text/plain`` is preferred; a message with only HTML is
sanitized with nh3 (an HTML5 parser that copes with broken markup and drops scripts, styles
and attributes) and its text is then extracted with ``html.parser``, keeping line breaks and
http(s) links as ``text (url)``. The HTML itself is never stored nor shown.

Broken input degrades instead of failing: an unknown or wrong charset is decoded with
replacements. Only a message without a usable sender is ``MalformedEmail``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.utils import parseaddr
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote

import nh3
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.core.exceptions import DomainError
from apps.tickets.attachments import IncomingFile

BODY_MAX_LENGTH = 20_000  # spec 9.2 step 6; same as a message of the thread
SUBJECT_MAX_LENGTH = 255
HTML_MAX_LENGTH = 2_000_000  # characters of HTML converted at most

_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "hr", "li", "ul", "ol", "tr", "table", "blockquote", "pre"}
    | {f"h{level}" for level in range(1, 7)}
)
_CELL_TAGS = frozenset({"td", "th"})
_ALLOWED_TAGS = set(_BLOCK_TAGS | _CELL_TAGS | {"a"})
_DROPPED_WITH_CONTENT = {"script", "style", "title", "template", "noscript"}
# Control characters except tab and line feed; PostgreSQL rejects NUL. Surrogates come from
# undecodable bytes and cannot be stored as UTF-8.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")


class MalformedEmail(DomainError):
    """The message can never become a ticket: trying again would not help."""

    code = "malformed_email"
    default_message = gettext_lazy("El correo está dañado y no se puede leer.")


@dataclass(frozen=True)
class ParsedEmail:
    from_address: str
    from_name: str
    subject: str
    body: str
    files: tuple[IncomingFile, ...] = ()


class _TextExtractor(HTMLParser):
    """Text of HTML already sanitized by nh3."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._href = ""
        self._link_start = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._link_start = len(self.parts)

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in _CELL_TAGS:
            self.parts.append(" ")
        elif tag == "a" and self._href:
            text = "".join(self.parts[self._link_start :]).strip()
            if self._href != text:
                self.parts.append(f" ({self._href})" if text else self._href)
            self._href = ""

    def handle_data(self, data: str) -> None:
        self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    """Safe plain text of ``html``: no tags, scripts nor styles."""
    safe = nh3.clean(
        html[:HTML_MAX_LENGTH],
        tags=_ALLOWED_TAGS,
        clean_content_tags=_DROPPED_WITH_CONTENT,
        attributes={"a": {"href"}},
        url_schemes={"http", "https"},
        link_rel=None,
    )
    extractor = _TextExtractor()
    extractor.feed(safe)
    extractor.close()
    return "".join(extractor.parts)


def clean_text(text: str) -> str:
    """Unix line ends, no control characters, at most one blank line in a row."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = _CONTROL_RE.sub("", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _one_line(text: str) -> str:
    return " ".join(_CONTROL_RE.sub(" ", text).split())


def truncate_body(text: str) -> str:
    if len(text) <= BODY_MAX_LENGTH:
        return text
    notice = "\n\n" + _("[Texto recortado: el correo superaba el límite de caracteres.]")
    return text[: BODY_MAX_LENGTH - len(notice)].rstrip() + notice


def _decode(part: Message) -> str:
    """The text of a part in its declared charset or, if it is unknown or wrong, in UTF-8 or
    else Windows-1252."""
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return ""
    for charset in (part.get_content_charset(), "utf-8"):
        try:
            return payload.decode(charset or "utf-8")
        except (LookupError, UnicodeError):
            continue
    return payload.decode("cp1252", errors="replace")


def _body(message: EmailMessage) -> str:
    plain = message.get_body(preferencelist=("plain",))
    if plain is not None:
        text = clean_text(_decode(plain))
        if text:
            return text
    html = message.get_body(preferencelist=("html",))
    return clean_text(html_to_text(_decode(html))) if html is not None else ""


# --- Files (spec 9.2 step 7) --------------------------------------------------------------------

# What the email module raises on headers or parts it cannot make sense of.
_BROKEN_PART = (TypeError, ValueError, IndexError, LookupError, AttributeError)


def _leaves(part: Message) -> Iterator[Message]:
    """The parts with content. An attached email (``message/rfc822``) is one file: its own
    parts are not files of this message."""
    payload = part.get_payload()
    if part.get_content_maintype() == "multipart" and isinstance(payload, list):
        for child in payload:
            if isinstance(child, Message):
                yield from _leaves(child)
    else:
        yield part


def _filename(part: Message) -> str:
    """The declared name, decoded (RFC 2231, RFC 2047); "" if missing or unreadable."""
    try:
        return part.get_filename() or ""
    except _BROKEN_PART:
        return ""


def _disposition(part: Message) -> str:
    try:
        return part.get_content_disposition() or ""
    except _BROKEN_PART:
        return ""


def _attached_email(part: Message) -> Message | None:
    payload = part.get_payload()
    inner = payload[0] if isinstance(payload, list) and payload else None
    return inner if isinstance(inner, Message) else None


def _content(part: Message) -> bytes:
    """The decoded bytes; empty (and so rejected later) if they cannot be read."""
    try:
        if part.get_content_type() == "message/rfc822":
            inner = _attached_email(part)
            return inner.as_bytes() if inner is not None else b""
        payload = part.get_payload(decode=True)
    except _BROKEN_PART:
        return b""
    return payload if isinstance(payload, bytes) else b""


def _files(message: EmailMessage) -> tuple[IncomingFile, ...]:
    """Every part with a file name, a Content-ID or marked as attachment, except the texts of
    the body, plus the attached emails.

    An image is embedded when it has a Content-ID and is not marked as attachment (Gmail gives
    a Content-ID to normal attachments too), or when the HTML shows it with ``cid:``."""
    html = message.get_body(preferencelist=("html",))
    markup = unquote(_decode(html)) if html is not None else ""
    files: list[IncomingFile] = []
    for part in _leaves(message):
        name, disposition = _filename(part), _disposition(part)
        content_id = _header(part, "Content-ID").strip().strip("<>")
        kind = part.get_content_maintype()
        is_email = part.get_content_type() == "message/rfc822"
        is_file = bool(name) or disposition == "attachment" or is_email
        if not is_file and (not content_id or kind == "text"):
            continue  # the body, or a part that is not a file
        if not name and is_email:
            subject = _header(_attached_email(part) or {}, "Subject")
            name = f"{_one_line(subject)[:SUBJECT_MAX_LENGTH] or _('mensaje')}.eml"
        is_inline = (
            kind == "image"
            and bool(content_id)
            and (disposition != "attachment" or f"cid:{content_id}" in markup)
        )
        files.append(IncomingFile(name=name, content=_content(part), is_inline=is_inline))
    return tuple(files)


def _header(message: Any, name: str) -> str:
    """The decoded header (RFC 2047), or "" if missing or unreadable."""
    try:
        return str(message.get(name) or "")
    except (TypeError, ValueError, IndexError, LookupError, AttributeError):
        return ""


def _sender(message: EmailMessage) -> tuple[str, str]:
    name, address = parseaddr(_header(message, "From"))
    address = address.strip().lower()
    try:
        validate_email(address)
    except ValidationError as exc:
        raise MalformedEmail(
            _("El correo no tiene un remitente válido."), code="invalid_sender"
        ) from exc
    return _one_line(name), address


def parse_email(raw: bytes) -> ParsedEmail:
    """Sender, subject, plain-text body and files of ``raw``."""
    if not raw.strip():
        raise MalformedEmail()
    message = BytesParser(policy=policy.default).parsebytes(raw)
    name, address = _sender(message)
    subject = _one_line(_header(message, "Subject"))[:SUBJECT_MAX_LENGTH].rstrip()
    return ParsedEmail(
        from_address=address,
        from_name=name,
        subject=subject or _("(Sin asunto)"),
        body=truncate_body(_body(message)) or _("(El correo no trae texto.)"),
        files=_files(message),
    )
