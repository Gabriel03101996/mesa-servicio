"""TKT-05: the ClamAV INSTREAM client against a fake clamd over TCP (spec 12.2: fail closed)."""

from __future__ import annotations

import io
import socket
import struct
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest
from django.test import override_settings

from apps.core.antivirus import (
    CHUNK_SIZE,
    AntivirusUnavailable,
    ClamdScanner,
    ScanResult,
    get_scanner,
    parse_reply,
)


@dataclass
class FakeClamd:
    """One-connection clamd: records the raw request and answers ``reply`` (or nothing)."""

    reply: bytes | None
    received: bytearray = field(default_factory=bytearray)

    def __post_init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        conn, _addr = self.server.accept()
        with conn:
            while not self.received.endswith(b"\0\0\0\0") or len(self.received) < 14:
                data = conn.recv(65536)
                if not data:
                    break
                self.received += data
            if self.reply is not None:
                conn.sendall(self.reply)
                return
            conn.recv(1)  # never answers: the client times out and closes

    def close(self) -> None:
        self.server.close()
        self.thread.join(timeout=2)

    def chunks(self) -> list[bytes]:
        """The data chunks of the INSTREAM session, without the zero-length terminator."""
        assert self.received.startswith(b"zINSTREAM\0")
        rest = bytes(self.received[len(b"zINSTREAM\0") :])
        chunks: list[bytes] = []
        while rest:
            (size,) = struct.unpack("!I", rest[:4])
            if size == 0:
                assert rest == b"\0\0\0\0"
                break
            chunks.append(rest[4 : 4 + size])
            rest = rest[4 + size :]
        return chunks


@pytest.fixture
def clamd_factory() -> Iterator[list[FakeClamd]]:
    servers: list[FakeClamd] = []
    yield servers
    for server in servers:
        server.close()


def _scan(
    servers: list[FakeClamd], reply: bytes | None, data: bytes, timeout: float = 2
) -> tuple[ScanResult, FakeClamd]:
    server = FakeClamd(reply)
    servers.append(server)
    result = ClamdScanner("127.0.0.1", server.port, timeout).scan(io.BytesIO(data))
    return result, server


def test_tkt05_clean_reply_and_chunk_framing(clamd_factory: list[FakeClamd]) -> None:
    data = b"a" * (2 * CHUNK_SIZE + 100)
    result, server = _scan(clamd_factory, b"stream: OK\0", data)
    assert result == ScanResult(infected=False)
    chunks = server.chunks()
    assert [len(c) for c in chunks] == [CHUNK_SIZE, CHUNK_SIZE, 100]
    assert b"".join(chunks) == data


def test_tkt05_found_reply_gives_the_signature(clamd_factory: list[FakeClamd]) -> None:
    result, _server = _scan(clamd_factory, b"stream: Win.Test.EICAR_HDB-1 FOUND\0", b"x")
    assert result == ScanResult(infected=True, signature="Win.Test.EICAR_HDB-1")


@pytest.mark.parametrize(
    "reply", [b"INSTREAM size limit exceeded. ERROR\0", b"stream: Something ERROR\0", b""]
)
def test_tkt05_error_or_empty_reply_is_unavailable(
    clamd_factory: list[FakeClamd], reply: bytes
) -> None:
    with pytest.raises(AntivirusUnavailable):
        _scan(clamd_factory, reply, b"x")


def test_tkt05_silent_clamd_times_out(clamd_factory: list[FakeClamd]) -> None:
    with pytest.raises(AntivirusUnavailable) as exc:
        _scan(clamd_factory, None, b"x", timeout=0.3)
    assert exc.value.code == "antivirus_unreachable"


def test_tkt05_refused_connection_is_unavailable() -> None:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    with pytest.raises(AntivirusUnavailable) as exc:
        ClamdScanner("127.0.0.1", port, 1).scan(io.BytesIO(b"x"))
    assert exc.value.code == "antivirus_unreachable"
    assert exc.value.http_status == 503  # an ExternalServiceError (spec 12.1)


def test_tkt05_parse_reply_variants() -> None:
    assert parse_reply(b"stream: OK\n") == ScanResult(infected=False)
    assert parse_reply(b"1: stream: Eicar FOUND\0").infected
    with pytest.raises(AntivirusUnavailable):
        parse_reply(b"garbage")


@override_settings(CLAMD_HOST="clamav", CLAMD_PORT=3310, CLAMD_TIMEOUT=7)
def test_tkt05_get_scanner_uses_the_settings() -> None:
    scanner = get_scanner()
    assert isinstance(scanner, ClamdScanner)
    assert (scanner.host, scanner.port, scanner.timeout) == ("clamav", 3310, 7)
