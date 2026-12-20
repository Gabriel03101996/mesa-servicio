"""ClamAV client over TCP with the INSTREAM command (TKT-05; spec 7.1, 12.2).

Own client instead of a library: ``clamd`` and ``pyclamd`` have not been maintained for
years (RNF-06), and the protocol is small. The session is::

    -> b"zINSTREAM\\0"
    -> <4-byte big-endian length><chunk>  ... repeated
    -> b"\\0\\0\\0\\0"                    (zero-length chunk: end of stream)
    <- b"stream: OK\\0" | b"stream: <signature> FOUND\\0" | b"... ERROR\\0"

Fail closed (spec 12.2): anything other than a clear ``OK`` or ``FOUND`` (connection refused,
timeout, ``ERROR`` such as "INSTREAM size limit exceeded", an unreadable answer) raises
``AntivirusUnavailable`` and the caller quarantines the file. Nothing of the content is logged.
"""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass
from typing import BinaryIO, Protocol

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apps.core.exceptions import ExternalServiceError

CHUNK_SIZE = 64 * 1024
MAX_REPLY = 4096


class AntivirusUnavailable(ExternalServiceError):
    """ClamAV did not give a verdict (spec 12.1: antivirus unavailable)."""

    code = "antivirus_unavailable"
    default_message = _("El antivirus no está disponible; el archivo queda en cuarentena.")


@dataclass(frozen=True)
class ScanResult:
    infected: bool
    signature: str = ""


class Scanner(Protocol):
    def scan(self, stream: BinaryIO) -> ScanResult: ...


def parse_reply(reply: bytes) -> ScanResult:
    """Verdict of a clamd INSTREAM reply; ``AntivirusUnavailable`` if there is none."""
    text = reply.rstrip(b"\0\n").decode("utf-8", errors="replace").strip()
    _prefix, sep, verdict = text.partition(": ")
    if not sep:
        raise AntivirusUnavailable(code="antivirus_bad_reply")
    if verdict == "OK":
        return ScanResult(infected=False)
    if verdict.endswith(" FOUND"):
        return ScanResult(infected=True, signature=verdict.removesuffix(" FOUND").strip())
    raise AntivirusUnavailable(code="antivirus_error_reply")


class ClamdScanner:
    """Streams a file to clamd (``CLAMD_HOST``:``CLAMD_PORT``, spec 14.2)."""

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout

    def scan(self, stream: BinaryIO) -> ScanResult:
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
                sock.sendall(b"zINSTREAM\0")
                while chunk := stream.read(CHUNK_SIZE):
                    sock.sendall(struct.pack("!I", len(chunk)) + chunk)
                sock.sendall(struct.pack("!I", 0))
                reply = self._read_reply(sock)
        except OSError as exc:  # refused, reset, timeout (socket.timeout is an OSError)
            raise AntivirusUnavailable(code="antivirus_unreachable") from exc
        return parse_reply(reply)

    @staticmethod
    def _read_reply(sock: socket.socket) -> bytes:
        reply = b""
        while b"\0" not in reply and len(reply) < MAX_REPLY:
            data = sock.recv(MAX_REPLY)
            if not data:
                break
            reply += data
        return reply


def get_scanner() -> Scanner:
    """The configured scanner. Tests replace this function with a double."""
    return ClamdScanner(settings.CLAMD_HOST, settings.CLAMD_PORT, settings.CLAMD_TIMEOUT)
