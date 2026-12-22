"""In-memory double of the IMAP server for the mailbox tests (MAIL-01)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.policy import SMTP
from types import TracebackType
from typing import Self

from apps.mailintake.imap import (
    FetchedMessage,
    FolderStatus,
    ImapConfig,
    MailboxFolderMissing,
)

INTERNAL_DATE = dt.datetime(2027, 3, 3, 14, 0, tzinfo=dt.UTC)


def make_raw(
    message_id: str | None = "<m1@entidad.gov.co>",
    *,
    subject: str = "No funciona la impresora",
    sender: str = "Ana Pérez <ana@entidad.gov.co>",
    body: str = "Cuerpo del correo que nunca debe ir a los logs.",
    headers: dict[str, str] | None = None,
) -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "soporte@mesa.local"
    message["Subject"] = subject
    if message_id is not None:
        message["Message-ID"] = message_id
    for name, value in (headers or {}).items():
        message[name] = value
    message.set_content(body)
    return message.as_bytes(policy=SMTP)


@dataclass
class StoredMessage:
    uid: int
    raw: bytes
    flags: set[str] = field(default_factory=set)


class FakeImapServer:
    """Folders of messages, a log of operations and failures injected per operation.

    ``fail(op, exc, times)`` makes the next ``times`` calls of ``op`` raise ``exc``; ``op`` is
    one of login, status, folder_exists, create_folder, uids, fetch_raw, move.
    ``on_move(uids)`` runs just before a move, to look at the database at that moment.
    """

    def __init__(self, uidvalidity: int = 7) -> None:
        self.folders: dict[str, dict[int, StoredMessage]] = {"INBOX": {}}
        self.uidvalidity = uidvalidity
        self.next_uid = 1
        self.events: list[str] = []
        self.failures: dict[str, list[BaseException]] = {}
        self.on_move: Callable[[Sequence[int]], None] | None = None
        self.configs: list[ImapConfig] = []
        self.fetch_calls: list[list[int]] = []

    def deliver(self, raw: bytes, *, folder: str = "INBOX", flags: Sequence[str] = ()) -> int:
        uid = self.next_uid
        self.next_uid += 1
        self.folders.setdefault(folder, {})[uid] = StoredMessage(uid, raw, set(flags))
        return uid

    def fail(self, op: str, exc: BaseException, times: int = 1) -> None:
        self.failures.setdefault(op, []).extend([exc] * times)

    def maybe_fail(self, op: str) -> None:
        pending = self.failures.get(op)
        if pending:
            raise pending.pop(0)

    def factory(self, config: ImapConfig) -> FakeImapClient:
        self.configs.append(config)
        return FakeImapClient(self)

    def uids_in(self, folder: str) -> list[int]:
        return sorted(self.folders.get(folder, {}))


class FakeImapClient:
    def __init__(self, server: FakeImapServer) -> None:
        self.server = server

    def __enter__(self) -> Self:
        self.server.maybe_fail("login")
        self.server.events.append("login")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.server.events.append("logout")

    def status(self, folder: str) -> FolderStatus:
        self.server.maybe_fail("status")
        if folder not in self.server.folders:
            raise MailboxFolderMissing(folder)
        return FolderStatus(len(self.server.folders[folder]), self.server.uidvalidity)

    def folder_exists(self, folder: str) -> bool:
        self.server.maybe_fail("folder_exists")
        return folder in self.server.folders

    def create_folder(self, folder: str) -> None:
        self.server.maybe_fail("create_folder")
        self.server.events.append(f"create:{folder}")
        self.server.folders.setdefault(folder, {})

    def uids(self, folder: str) -> list[int]:
        self.server.maybe_fail("uids")
        if folder not in self.server.folders:
            raise MailboxFolderMissing(folder)
        return self.server.uids_in(folder)

    def fetch_raw(self, uids: Sequence[int]) -> list[FetchedMessage]:
        self.server.maybe_fail("fetch_raw")
        self.server.fetch_calls.append(list(uids))
        inbox = self.server.folders["INBOX"]
        # PEEK: the flags are never touched.
        return [FetchedMessage(uid, inbox[uid].raw, INTERNAL_DATE) for uid in uids if uid in inbox]

    def move(self, uids: Sequence[int], folder: str) -> None:
        if not uids:
            return
        if self.server.on_move is not None:
            self.server.on_move(uids)
        self.server.maybe_fail("move")
        self.server.events.append(f"move:{','.join(str(uid) for uid in uids)}")
        source = self.server.folders["INBOX"]
        target = self.server.folders.setdefault(folder, {})
        for uid in uids:
            target[uid] = source.pop(uid)
