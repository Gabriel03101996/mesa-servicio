"""Private file storage (TKT-05; spec 7.1, 14.1).

Ticket attachments are never reachable by a direct URL: the only way out is the download
view, which checks the permission and the antivirus status first.
"""

from __future__ import annotations

from django.core.files.storage import FileSystemStorage


class PrivateFileSystemStorage(FileSystemStorage):
    """A ``FileSystemStorage`` without URLs: ``url()`` always fails."""

    def url(self, name: str | None) -> str:
        raise NotImplementedError("Private storage: files are served only by the download view.")
