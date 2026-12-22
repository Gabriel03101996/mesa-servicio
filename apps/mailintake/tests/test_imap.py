"""MAIL-01: the imap-tools client, TLS and safe error texts (spec 9.1, 12.4)."""

from __future__ import annotations

import datetime as dt
import socket
import ssl
from unittest.mock import MagicMock, patch

import pytest
from imap_tools.errors import MailboxLoginError, MailboxMoveError
from pytest_django.fixtures import Settings

from apps.mailintake.imap import (
    EmlStorageError,
    ImapConfig,
    ImapToolsClient,
    InsecureMailboxError,
    MailboxFolderMissing,
    open_client,
    parse_fetch_response,
    safe_error_message,
    ssl_context,
)

PASSWORD = "Clave-De-Aplicacion-9f3K!"


def _config(*, use_tls: bool = True, port: int = 993) -> ImapConfig:
    return ImapConfig(
        host="imap.mesa.local",
        port=port,
        username="soporte",
        password=PASSWORD,
        use_tls=use_tls,
        folder="INBOX",
        processed_folder="Procesados",
    )


def test_mail01_ssl_context_verifies_certificate_and_host() -> None:
    context = ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_mail01_plaintext_rejected_when_debug_false(settings: Settings) -> None:
    settings.DEBUG = False
    with (
        patch("apps.mailintake.imap.MailBoxUnencrypted") as unencrypted,
        pytest.raises(InsecureMailboxError),
    ):
        open_client(_config(use_tls=False, port=143))
    unencrypted.assert_not_called()  # refused before connecting


def test_mail01_plaintext_allowed_only_with_debug(settings: Settings) -> None:
    settings.DEBUG = True
    with (
        patch("apps.mailintake.imap.MailBoxUnencrypted") as unencrypted,
        open_client(_config(use_tls=False, port=3143)),
    ):
        pass
    unencrypted.assert_called_once_with("imap.mesa.local", 3143, timeout=30)
    unencrypted.return_value.login.assert_called_once_with("soporte", PASSWORD, initial_folder=None)


def test_mail01_tls_client_uses_verified_context_and_timeout(settings: Settings) -> None:
    settings.DEBUG = False
    with patch("apps.mailintake.imap.MailBox") as mailbox_class, open_client(_config()):
        pass
    args, kwargs = mailbox_class.call_args
    assert args == ("imap.mesa.local", 993)
    assert kwargs["timeout"] == settings.MAILBOX_IMAP_TIMEOUT
    assert kwargs["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    assert kwargs["ssl_context"].check_hostname is True
    mailbox_class.return_value.logout.assert_called_once()


def test_mail01_failed_login_closes_the_connection() -> None:
    with patch("apps.mailintake.imap.MailBox") as mailbox_class:
        mailbox_class.return_value.login.side_effect = MailboxLoginError(("NO", [b"x"]), "OK")
        with pytest.raises(MailboxLoginError), open_client(_config()):
            pass
    mailbox_class.return_value.logout.assert_called_once()


def _entered_client(
    capabilities: tuple[str, ...] = ("IMAP4REV1",),
) -> tuple[ImapToolsClient, MagicMock]:
    with patch("apps.mailintake.imap.MailBox") as mailbox_class:
        box = mailbox_class.return_value
        box.client.capabilities = capabilities
        client = ImapToolsClient(_config())
        client.__enter__()
    return client, box


def test_mail01_fetch_uses_peek_and_keeps_raw_bytes() -> None:
    client, box = _entered_client()
    raw = b"Message-ID: <a@b>\r\nSubject: =?utf-8?q?Caf=C3=A9?=\r\n\r\nHola\r\n"
    box.client.uid.return_value = (
        "OK",
        [
            (b'1 (UID 42 INTERNALDATE "03-Mar-2027 09:00:00 -0500" BODY[] {%d}' % len(raw), raw),
            b")",
        ],
    )

    (message,) = client.fetch_raw([42])

    box.client.uid.assert_called_once_with("FETCH", "42", "(UID INTERNALDATE BODY.PEEK[])")
    assert message.uid == 42 and message.raw == raw
    assert message.internal_date == dt.datetime(2027, 3, 3, 14, 0, tzinfo=dt.UTC)


def test_mail01_uids_lists_every_message_of_the_folder() -> None:
    client, box = _entered_client()
    box.uids.return_value = ["10", "2", "33"]
    assert client.uids("INBOX") == [2, 10, 33]
    box.folder.set.assert_called_once_with("INBOX")
    box.uids.assert_called_once_with("ALL", charset=None)


def test_mail01_move_uses_uid_expunge_only_with_uidplus() -> None:
    client, box = _entered_client(("IMAP4REV1", "UIDPLUS"))
    client.move([3, 4], "Procesados")
    box.move.assert_called_once_with(["3", "4"], "Procesados", uid_expunge=True)

    client, box = _entered_client()
    client.move([3], "Procesados")
    box.move.assert_called_once_with(["3"], "Procesados", uid_expunge=False)

    client.move([], "Procesados")
    assert box.move.call_count == 1


def test_mail01_status_and_folders() -> None:
    client, box = _entered_client()
    box.folder.status.return_value = {"MESSAGES": 5, "UIDVALIDITY": 99}
    box.folder.exists.return_value = False
    assert client.status("INBOX").messages == 5
    assert client.status("INBOX").uidvalidity == 99
    assert client.folder_exists("Procesados") is False
    client.create_folder("Procesados")
    box.folder.create.assert_called_once_with("Procesados")


def test_mail01_parse_fetch_with_uid_after_the_literal() -> None:
    data = [
        (b"1 (BODY[] {3}", b"abc"),
        b' UID 7 INTERNALDATE "bad")',
        (b"2 (UID 8 BODY[] {3}", b"def"),
        b")",
    ]
    first, second = parse_fetch_response(data)
    assert (first.uid, first.raw, first.internal_date) == (7, b"abc", None)
    assert (second.uid, second.raw) == (8, b"def")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (MailboxLoginError(("NO", [PASSWORD.encode()]), "OK"), "rechazó el usuario"),
        (ssl.SSLCertVerificationError("x"), "certificado TLS"),
        (ssl.SSLError("x"), "negociación TLS"),
        (TimeoutError("x"), "tiempo de espera"),
        (ConnectionRefusedError("x"), "No se pudo conectar"),
        (socket.gaierror("x"), "No se pudo conectar"),
        (MailboxFolderMissing("Entrada"), "«Entrada» no existe"),
        (MailboxMoveError(("NO", [b"x"]), "OK"), "No se pudieron mover"),
        (EmlStorageError(), "almacenamiento"),
        (InsecureMailboxError(), "sin TLS"),
        (KeyError(PASSWORD), "Error inesperado (KeyError)"),
    ],
)
def test_mail01_safe_error_message(exc: BaseException, expected: str) -> None:
    text = safe_error_message(exc, (PASSWORD,))
    assert expected in text
    assert PASSWORD not in text


def test_mail01_safe_error_message_scrubs_secrets_in_folder_names() -> None:
    text = safe_error_message(MailboxFolderMissing(f"x{PASSWORD}"), (PASSWORD,))
    assert PASSWORD not in text and "***" in text
