"""IMAP access to the support mailbox (MAIL-01; spec 9.1, 12.2, 12.4).

Library: imap-tools (spec 7.1), over imaplib. ``MailBox`` connects with implicit TLS
(IMAPS, port 993) using ``ssl.create_default_context()``: certificate and host name are always
verified. A connection without TLS (``MailBoxUnencrypted``) is allowed only with
``DEBUG=True`` (the GreenMail development mailbox); otherwise it is refused before
connecting. ``MAILBOX_IMAP_TIMEOUT`` applies to the connection and to every later operation.

The ``.eml`` is kept byte for byte (MAIL-09): imap-tools parses the messages it fetches and
does not keep the original bytes, so they are requested with ``UID FETCH`` and
``BODY.PEEK[]`` on ``MailBox.client`` (the imaplib client of imap-tools). ``PEEK`` never
marks a message as read (spec 9.1).

The rest of the application sees only the ``ImapClient`` protocol, which lets tests use a
double. Error texts shown or stored come from ``safe_error_message``, never from the raw
exception, and never carry the password.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import imaplib
import re
import ssl
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Protocol, Self

from django.conf import settings
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from imap_tools import MailBox, MailBoxUnencrypted
from imap_tools.errors import (
    ImapToolsError,
    MailboxFolderCreateError,
    MailboxFolderSelectError,
    MailboxFolderStatusError,
    MailboxLoginError,
    MailboxMoveError,
)

from apps.core.exceptions import DomainError

LAST_ERROR_MAX_LENGTH = 500
_UID_RE = re.compile(rb"\bUID (\d+)")
_INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')


class InsecureMailboxError(DomainError):
    """IMAP without TLS outside development (spec 9.1, RNF-05)."""

    code = "mailbox_insecure"
    default_message = gettext_lazy("La conexión sin TLS solo se permite en desarrollo.")


class MailboxFolderMissing(ImapToolsError):
    """The configured inbox folder does not exist on the server."""

    def __init__(self, folder: str) -> None:
        super().__init__(folder)
        self.folder = folder


class MailboxFetchFailed(ImapToolsError):
    """``UID FETCH`` answered with an error or with data that cannot be read."""


class EmlStorageError(Exception):
    """The ``.eml`` could not be written to the private storage (spec 12.2)."""


@dataclass(frozen=True)
class ImapConfig:
    """What it takes to reach the mailbox. ``password`` is never part of ``repr``."""

    host: str
    port: int
    username: str
    password: str = field(repr=False)
    use_tls: bool
    folder: str
    processed_folder: str


@dataclass(frozen=True)
class FetchedMessage:
    uid: int
    raw: bytes = field(repr=False)
    internal_date: dt.datetime | None


@dataclass(frozen=True)
class FolderStatus:
    messages: int
    uidvalidity: int


class ImapClient(Protocol):
    """The operations ``poll_mailbox`` and "Probar conexión" use; a context manager that
    logs in on enter and logs out on exit."""

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    def status(self, folder: str) -> FolderStatus: ...

    def folder_exists(self, folder: str) -> bool: ...

    def create_folder(self, folder: str) -> None: ...

    def uids(self, folder: str) -> list[int]: ...

    def fetch_raw(self, uids: Sequence[int]) -> list[FetchedMessage]: ...

    def move(self, uids: Sequence[int], folder: str) -> None: ...


def ssl_context() -> ssl.SSLContext:
    """TLS context with certificate and host name verification (``CERT_REQUIRED``)."""
    return ssl.create_default_context()


def ensure_tls_allowed(use_tls: bool) -> None:
    """Raise ``InsecureMailboxError`` for a connection without TLS unless ``DEBUG``."""
    if not use_tls and not settings.DEBUG:
        raise InsecureMailboxError()


class ImapToolsClient:
    """``ImapClient`` over imap-tools. Selects ``config.folder`` on login."""

    def __init__(self, config: ImapConfig) -> None:
        ensure_tls_allowed(config.use_tls)
        self._config = config
        self._mailbox: MailBox | MailBoxUnencrypted | None = None

    def __enter__(self) -> Self:
        config = self._config
        timeout = settings.MAILBOX_IMAP_TIMEOUT
        mailbox: MailBox | MailBoxUnencrypted
        if config.use_tls:
            mailbox = MailBox(config.host, config.port, timeout=timeout, ssl_context=ssl_context())
        else:
            mailbox = MailBoxUnencrypted(config.host, config.port, timeout=timeout)
        try:
            mailbox.login(config.username, config.password, initial_folder=None)
        except BaseException:
            _close_quietly(mailbox)
            raise
        self._mailbox = mailbox
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._mailbox is not None:
            _close_quietly(self._mailbox)
            self._mailbox = None

    @property
    def _box(self) -> MailBox | MailBoxUnencrypted:
        if self._mailbox is None:
            raise RuntimeError("ImapToolsClient used outside its context manager")
        return self._mailbox

    def status(self, folder: str) -> FolderStatus:
        values = self._box.folder.status(folder, ["MESSAGES", "UIDVALIDITY"])
        return FolderStatus(messages=values["MESSAGES"], uidvalidity=values["UIDVALIDITY"])

    def folder_exists(self, folder: str) -> bool:
        return self._box.folder.exists(folder)

    def create_folder(self, folder: str) -> None:
        self._box.folder.create(folder)

    def uids(self, folder: str) -> list[int]:
        try:
            self._box.folder.set(folder)
        except MailboxFolderSelectError as exc:
            raise MailboxFolderMissing(folder) from exc
        # Every message of the folder, read or not (spec 9.1); charset None: some servers
        # reject an explicit CHARSET.
        return sorted(int(uid) for uid in self._box.uids("ALL", charset=None))

    def fetch_raw(self, uids: Sequence[int]) -> list[FetchedMessage]:
        if not uids:
            return []
        typ, data = self._box.client.uid(
            "FETCH", ",".join(str(uid) for uid in uids), "(UID INTERNALDATE BODY.PEEK[])"
        )
        if typ != "OK":
            raise MailboxFetchFailed("fetch")
        return parse_fetch_response(data)

    def move(self, uids: Sequence[int], folder: str) -> None:
        if not uids:
            return
        # Without MOVE, imap-tools copies, flags as deleted and expunges: UID EXPUNGE (UIDPLUS)
        # removes only these messages, never others flagged as deleted by someone else.
        uid_expunge = "UIDPLUS" in self._box.client.capabilities
        self._box.move([str(uid) for uid in uids], folder, uid_expunge=uid_expunge)


def _close_quietly(mailbox: MailBox | MailBoxUnencrypted) -> None:
    try:
        mailbox.logout()
    except (ImapToolsError, imaplib.IMAP4.error, OSError):
        with contextlib.suppress(OSError):
            mailbox.client.shutdown()


def parse_fetch_response(data: Iterable[Any]) -> list[FetchedMessage]:
    """Messages of an imaplib ``UID FETCH (UID INTERNALDATE BODY.PEEK[])`` answer.

    Each message comes as a tuple ``(metadata, literal)``; some servers put UID or
    INTERNALDATE after the literal, in the next ``bytes`` item.
    """
    messages: list[FetchedMessage] = []
    pending: tuple[bytes, bytes] | None = None

    def flush(trailer: bytes = b"") -> None:
        nonlocal pending
        if pending is None:
            return
        meta = pending[0] + b" " + trailer
        uid_match = _UID_RE.search(meta)
        if uid_match is None:
            raise MailboxFetchFailed("uid")
        messages.append(
            FetchedMessage(
                uid=int(uid_match.group(1)), raw=pending[1], internal_date=_internal_date(meta)
            )
        )
        pending = None

    for item in data:
        if isinstance(item, tuple) and len(item) == 2:
            flush()
            pending = (bytes(item[0]), bytes(item[1]))
        elif isinstance(item, bytes):
            flush(item)
    flush()
    return messages


def _internal_date(meta: bytes) -> dt.datetime | None:
    match = _INTERNALDATE_RE.search(meta)
    if match is None:
        return None
    try:
        return dt.datetime.strptime(match.group(1).decode("ascii").strip(), "%d-%b-%Y %H:%M:%S %z")
    except (UnicodeDecodeError, ValueError):
        return None


def open_client(config: ImapConfig) -> ImapClient:
    """The real client; ``InsecureMailboxError`` without TLS unless ``DEBUG``."""
    return ImapToolsClient(config)


# --- Safe error texts (spec 12.4: never credentials in logs, screens or last_error) -------


def error_code(exc: BaseException) -> str:
    """Short internal code of an error, for the logs."""
    if isinstance(exc, InsecureMailboxError):
        return exc.code
    if isinstance(exc, EmlStorageError):
        return "storage_failed"
    if isinstance(exc, MailboxLoginError):
        return "login_rejected"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "tls_certificate"
    if isinstance(exc, ssl.SSLError):
        return "tls_error"
    if isinstance(exc, TimeoutError):  # socket.timeout is an alias
        return "timeout"
    if isinstance(exc, MailboxFolderMissing):
        return "folder_missing"
    if isinstance(exc, MailboxFolderCreateError):
        return "folder_create"
    if isinstance(exc, MailboxMoveError):
        return "move_failed"
    if isinstance(exc, MailboxFolderStatusError):
        return "status_failed"
    if isinstance(exc, ImapToolsError | imaplib.IMAP4.error):
        return "imap_error"
    if isinstance(exc, OSError):
        return "connection_failed"
    return "unexpected"


def safe_error_message(exc: BaseException, secrets: Iterable[str] = ()) -> str:
    """A fixed text in Spanish for ``exc``, without the server's answer, and with any
    occurrence of ``secrets`` removed; at most ``LAST_ERROR_MAX_LENGTH`` characters."""
    code = error_code(exc)
    messages = {
        "mailbox_insecure": _("La conexión sin TLS solo se permite en desarrollo."),
        "login_rejected": _("El servidor rechazó el usuario o la contraseña."),
        "tls_certificate": _("El certificado TLS del servidor no es válido."),
        "tls_error": _("Falló la negociación TLS con el servidor."),
        "timeout": _("Se agotó el tiempo de espera del servidor IMAP."),
        "folder_create": _("No se pudo crear la carpeta de procesados en el servidor."),
        "move_failed": _("No se pudieron mover los correos a la carpeta de procesados."),
        "status_failed": _("No se pudo consultar la carpeta en el servidor."),
        "imap_error": _("El servidor IMAP respondió con un error."),
        "connection_failed": _("No se pudo conectar con el servidor IMAP."),
        "storage_failed": _("No se pudo guardar el correo en el almacenamiento."),
    }
    if isinstance(exc, MailboxFolderMissing):
        text = _("La carpeta «%(folder)s» no existe en el servidor.") % {"folder": exc.folder}
    elif code in messages:
        text = messages[code]
    else:
        text = _("Error inesperado (%(kind)s).") % {"kind": type(exc).__name__}
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text[:LAST_ERROR_MAX_LENGTH]
