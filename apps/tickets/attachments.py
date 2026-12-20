"""Validation of uploaded attachments (TKT-05; spec 4.2, 12.2). Pure: writes nothing.

``validate_uploads`` checks every file of a message before anything is stored, so a
rejection leaves no row and no file behind. The type is the one of the content (libmagic),
never the one the browser sends, and it must match the extension.
"""

from __future__ import annotations

import hashlib
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

import magic
from django.core.files.uploadedfile import UploadedFile
from django.utils.translation import gettext as _

from apps.core.exceptions import BusinessRuleViolation
from apps.tickets.models import ATTACHMENT_MAX_SIZE

MAX_FILES = 10
MAX_FILE_SIZE = ATTACHMENT_MAX_SIZE
# T49: the whole message fits in Nginx's 30 MB per request (spec 14.1).
MAX_TOTAL_SIZE = ATTACHMENT_MAX_SIZE
MAX_NAME_LENGTH = 255
FALLBACK_NAME = "archivo"
SNIFF_BYTES = 2 * 1024 * 1024  # what libmagic reads of an in-memory upload

_ZIP = "application/zip"
# TKT-05 whitelist: extension -> MIME types libmagic may report for real files of that kind.
# Office Open XML and OpenDocument are ZIP containers; some generators write them in an order
# libmagic only recognizes as a plain ZIP, hence the fallback.
ALLOWED_TYPES: dict[str, frozenset[str]] = {
    "pdf": frozenset({"application/pdf"}),
    "docx": frozenset(
        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", _ZIP}
    ),
    "xlsx": frozenset({"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", _ZIP}),
    "pptx": frozenset(
        {"application/vnd.openxmlformats-officedocument.presentationml.presentation", _ZIP}
    ),
    "odt": frozenset({"application/vnd.oasis.opendocument.text", _ZIP}),
    "ods": frozenset({"application/vnd.oasis.opendocument.spreadsheet", _ZIP}),
    "png": frozenset({"image/png"}),
    "jpg": frozenset({"image/jpeg"}),
    "gif": frozenset({"image/gif"}),
    "txt": frozenset({"text/plain"}),
    "csv": frozenset({"text/csv", "text/plain", "application/csv"}),
    "zip": frozenset({_ZIP}),
    "eml": frozenset({"message/rfc822", "text/plain"}),
    "msg": frozenset({"application/vnd.ms-outlook"}),
}
ALLOWED_EXTENSIONS: tuple[str, ...] = tuple(ALLOWED_TYPES)
# For the file picker (<input accept>): a hint only, the service decides.
ACCEPT_ATTRIBUTE = ",".join(f".{ext}" for ext in ALLOWED_EXTENSIONS)

_FORBIDDEN_CHARS = frozenset('<>:"/\\|?*')


@dataclass(frozen=True)
class ValidatedUpload:
    """A file that passed every check, with what the service stores about it."""

    file: UploadedFile
    original_name: str
    size: int
    sha256: str
    detected_mime: str
    stored_name: uuid.UUID = field(default_factory=uuid.uuid4)


def sanitize_filename(name: str | None) -> str:
    """Name to keep and show: last path component (``/`` or ``\\``), NFC, without control
    characters nor ``<>:"/\\|?*``, without leading dots or spaces, at most 255 characters
    keeping the extension. ``archivo`` when nothing is left."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = unicodedata.normalize("NFC", base)
    cleaned = "".join(
        " " if unicodedata.category(ch).startswith("C") or ch in _FORBIDDEN_CHARS else ch
        for ch in base
    )
    cleaned = " ".join(cleaned.split()).strip(". ")
    if not cleaned:
        return FALLBACK_NAME
    if len(cleaned) > MAX_NAME_LENGTH:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            cleaned = f"{stem[: MAX_NAME_LENGTH - len(ext) - 1].rstrip()}.{ext}"
        else:
            cleaned = cleaned[:MAX_NAME_LENGTH]
    return cleaned


def extension_of(name: str) -> str:
    """Lower-case last suffix of ``name`` ("" without one): ``x.pdf.exe`` gives ``exe``."""
    stem, dot, ext = name.rpartition(".")
    return ext.lower() if dot and stem else ""


def detect_mime(upload: UploadedFile) -> str:
    """MIME type of the content according to libmagic."""
    temporary_path = getattr(upload, "temporary_file_path", None)
    if callable(temporary_path):
        mime = magic.from_file(temporary_path(), mime=True)
    else:
        upload.seek(0)
        mime = magic.from_buffer(upload.read(SNIFF_BYTES), mime=True)
        upload.seek(0)
    return str(mime)


def _sha256(upload: UploadedFile) -> str:
    digest = hashlib.sha256()
    upload.seek(0)
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    return digest.hexdigest()


def _reject(message: str, code: str) -> BusinessRuleViolation:
    return BusinessRuleViolation(message, code=code)


def validate_uploads(files: Sequence[UploadedFile]) -> list[ValidatedUpload]:
    """TKT-05: check every file of one message; raise ``BusinessRuleViolation`` at the first
    problem, naming the file. Cheap checks (count, sizes, extensions) go before reading the
    content."""
    if len(files) > MAX_FILES:
        raise _reject(
            _("Puede adjuntar hasta %(max)d archivos por mensaje.") % {"max": MAX_FILES},
            "attachment_too_many",
        )
    names = [sanitize_filename(upload.name) for upload in files]
    total = 0
    for upload, name in zip(files, names, strict=True):
        size = upload.size or 0
        if size <= 0:
            raise _reject(_("«%(name)s» está vacío.") % {"name": name}, "attachment_empty")
        if size > MAX_FILE_SIZE:
            raise _reject(
                _("«%(name)s» supera el tamaño máximo de 25 MB.") % {"name": name},
                "attachment_too_large",
            )
        total += size
        if extension_of(name) not in ALLOWED_TYPES:
            raise _reject(
                _("«%(name)s» tiene una extensión no permitida. Se aceptan: %(allowed)s.")
                % {"name": name, "allowed": ", ".join(ALLOWED_EXTENSIONS)},
                "attachment_extension",
            )
    if total > MAX_TOTAL_SIZE:
        raise _reject(
            _("Los anexos de un mensaje suman más de 25 MB."), "attachment_total_too_large"
        )
    validated: list[ValidatedUpload] = []
    for upload, name in zip(files, names, strict=True):
        extension = extension_of(name)
        mime = detect_mime(upload)
        if mime not in ALLOWED_TYPES[extension]:
            raise _reject(
                _("El contenido de «%(name)s» no corresponde a un archivo .%(ext)s.")
                % {"name": name, "ext": extension},
                "attachment_type_mismatch",
            )
        validated.append(
            ValidatedUpload(
                file=upload,
                original_name=name,
                size=upload.size or 0,
                sha256=_sha256(upload),
                detected_mime=mime,
            )
        )
    return validated
