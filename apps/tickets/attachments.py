"""Validation of attachments (TKT-05, MAIL-02; spec 4.2, 9.2, 12.2). Pure: writes nothing.

Both entry points apply the same checks before anything is stored:

- ``validate_uploads`` (web): the first problem rejects the whole message.
- ``screen_uploads`` (mail intake): each bad file is set apart with its reason and the good
  ones go on, because an email cannot be sent back to be corrected (MAIL-08).

The type is the one of the content (libmagic), never the one the browser or the email
declares, and it must match the extension.
"""

from __future__ import annotations

import hashlib
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

import magic
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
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
    is_inline: bool = False
    stored_name: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass(frozen=True)
class IncomingFile:
    """A file of an email (MAIL-02). ``name`` is the declared one, "" if there is none."""

    name: str
    content: bytes
    is_inline: bool = False


@dataclass(frozen=True)
class RejectedUpload:
    """A file that is not stored, with the reason to show (MAIL-08)."""

    name: str
    reason: str
    code: str


@dataclass(frozen=True)
class ScreenedUploads:
    accepted: list[ValidatedUpload]
    rejected: list[RejectedUpload]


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


def _check_size(name: str, size: int) -> None:
    if size <= 0:
        raise _reject(_("«%(name)s» está vacío.") % {"name": name}, "attachment_empty")
    if size > MAX_FILE_SIZE:
        raise _reject(
            _("«%(name)s» supera el tamaño máximo de 25 MB.") % {"name": name},
            "attachment_too_large",
        )


def _check_extension(name: str) -> None:
    if extension_of(name) not in ALLOWED_TYPES:
        raise _reject(
            _("«%(name)s» tiene una extensión no permitida. Se aceptan: %(allowed)s.")
            % {"name": name, "allowed": ", ".join(ALLOWED_EXTENSIONS)},
            "attachment_extension",
        )


def _check_content(upload: UploadedFile, name: str, *, is_inline: bool = False) -> ValidatedUpload:
    """Real type against the extension; the size and the extension are already checked."""
    extension = extension_of(name)
    mime = detect_mime(upload)
    if mime not in ALLOWED_TYPES[extension]:
        raise _reject(
            _("El contenido de «%(name)s» no corresponde a un archivo .%(ext)s.")
            % {"name": name, "ext": extension},
            "attachment_type_mismatch",
        )
    return ValidatedUpload(
        file=upload,
        original_name=name,
        size=upload.size or 0,
        sha256=_sha256(upload),
        detected_mime=mime,
        is_inline=is_inline,
    )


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
        _check_size(name, size)
        total += size
        _check_extension(name)
    if total > MAX_TOTAL_SIZE:
        raise _reject(
            _("Los anexos de un mensaje suman más de 25 MB."), "attachment_total_too_large"
        )
    return [_check_content(upload, name) for upload, name in zip(files, names, strict=True)]


# --- Files of an email (MAIL-02, MAIL-08) -------------------------------------------------------


def _name_of(file: IncomingFile, position: int) -> str:
    """The declared name, sanitized. Without a usable one, ``anexo-N`` or ``imagen-N`` with the
    extension of the REAL type; none if that type is not allowed, so the file is rejected."""
    name = sanitize_filename(file.name)
    if name != FALLBACK_NAME:
        return name
    stem = (_("imagen-%(n)d") if file.is_inline else _("anexo-%(n)d")) % {"n": position}
    try:
        mime = magic.from_buffer(file.content[:SNIFF_BYTES], mime=True) if file.content else ""
    except magic.MagicException:
        mime = ""
    # A plain ZIP is "zip", although docx and others may also be reported so.
    extension = (
        "zip" if mime == _ZIP else next((e for e, m in ALLOWED_TYPES.items() if mime in m), "")
    )
    return f"{stem}.{extension}" if extension else stem


def _check_quota(name: str, size: int, accepted: Sequence[ValidatedUpload]) -> None:
    """The limits per message, counting only the files already accepted."""
    if len(accepted) >= MAX_FILES:
        raise _reject(
            _("«%(name)s» supera el límite de %(max)d archivos por mensaje.")
            % {"name": name, "max": MAX_FILES},
            "attachment_too_many",
        )
    if sum(upload.size for upload in accepted) + size > MAX_TOTAL_SIZE:
        raise _reject(
            _("«%(name)s» no cabe: los anexos de un mensaje suman más de 25 MB.") % {"name": name},
            "attachment_total_too_large",
        )


def screen_uploads(files: Sequence[IncomingFile]) -> ScreenedUploads:
    """MAIL-02, MAIL-08: the checks of ``validate_uploads`` file by file; never raises for a bad
    file. Embedded images go last, so the logos of a signature never take the place of a
    document."""
    accepted: list[ValidatedUpload] = []
    rejected: list[RejectedUpload] = []
    numbered = sorted(enumerate(files, start=1), key=lambda item: item[1].is_inline)
    for position, file in numbered:
        name = _name_of(file, position)
        size = len(file.content)
        try:
            _check_size(name, size)
            _check_extension(name)
            _check_quota(name, size, accepted)
            upload = SimpleUploadedFile(name, file.content)
            accepted.append(_check_content(upload, name, is_inline=file.is_inline))
        except BusinessRuleViolation as exc:
            rejected.append(RejectedUpload(name, exc.user_message, exc.code))
        except magic.MagicException:
            reason = _("No se pudo comprobar el tipo de «%(name)s».") % {"name": name}
            rejected.append(RejectedUpload(name, reason, "attachment_type_unknown"))
    return ScreenedUploads(accepted, rejected)
