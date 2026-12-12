"""Encrypted model field and blind index for sensitive data at rest (spec 8.1, PER-01).

``FIELD_ENCRYPTION_KEYS`` holds one or more Fernet keys (``FIELD_ENCRYPTION_KEY`` split by
commas): the first encrypts, all of them decrypt, so a key is rotated by putting the new one
first. Encryption is randomized, so equal plaintexts give different tokens; uniqueness and
lookups use a blind index instead: HMAC-SHA256 of the normalized value under
``BLIND_INDEX_KEY``, a separate key that does not rotate with the Fernet keys.

Neither plaintexts nor keys ever appear in exception messages.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from base64 import urlsafe_b64decode
from binascii import Error as Base64Error
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models import Expression, Lookup, Transform

MIN_BLIND_INDEX_KEY_BYTES = 32
_NOT_ALPHANUMERIC = re.compile(r"[^0-9A-Za-z]")


class DecryptionError(ImproperlyConfigured):
    """No configured key decrypts a stored value (a retired key, or a corrupted token)."""


@lru_cache(maxsize=4)
def _build_fernet(keys: tuple[str, ...]) -> MultiFernet:
    if not keys or any(not key for key in keys):
        raise ImproperlyConfigured(
            "FIELD_ENCRYPTION_KEY falta o tiene un elemento vacío: defina una o más claves "
            "Fernet separadas por comas (spec 8.1, 14.2)."
        )
    fernets: list[Fernet] = []
    for position, key in enumerate(keys, start=1):
        try:
            fernets.append(Fernet(key))
        except (ValueError, TypeError, Base64Error) as exc:
            raise ImproperlyConfigured(
                f"FIELD_ENCRYPTION_KEY no es una clave Fernet válida en la posición {position}."
            ) from exc
    return MultiFernet(fernets)


def get_fernet() -> MultiFernet:
    """The configured ``MultiFernet``; cached per key list, so ``override_settings`` works."""
    keys = getattr(settings, "FIELD_ENCRYPTION_KEYS", None) or []
    return _build_fernet(tuple(keys))


def encrypt_str(value: str) -> str:
    return get_fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_str(token: str) -> str:
    try:
        return get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError) as exc:
        raise DecryptionError(
            "Ninguna clave de FIELD_ENCRYPTION_KEY descifra un valor guardado: revise que la "
            "clave anterior siga en la lista tras rotar."
        ) from exc


@lru_cache(maxsize=4)
def _decode_blind_index_key(raw: str) -> bytes:
    try:
        key = urlsafe_b64decode(raw.encode("ascii")) if raw else b""
    except (Base64Error, ValueError, UnicodeEncodeError):
        key = b""
    if len(key) < MIN_BLIND_INDEX_KEY_BYTES:
        raise ImproperlyConfigured(
            "BLIND_INDEX_KEY falta o no es base64 URL-safe de al menos "
            f"{MIN_BLIND_INDEX_KEY_BYTES} bytes (spec 14.2)."
        )
    return key


def normalize_for_index(value: str) -> str:
    """Keep only ASCII digits and letters, upper-cased: ``1.234.567`` → ``1234567``."""
    return _NOT_ALPHANUMERIC.sub("", value).upper()


def blind_index(value: str) -> str:
    """HMAC-SHA256 (hex, 64 chars) of the normalized value.

    Raises ``ValueError`` if nothing is left after normalizing: an empty index would make
    every such value collide.
    """
    normalized = normalize_for_index(value)
    if not normalized:
        raise ValueError("blind_index: the value has no letters or digits.")
    key = _decode_blind_index_key(getattr(settings, "BLIND_INDEX_KEY", "") or "")
    return hmac.new(key, normalized.encode("ascii"), hashlib.sha256).hexdigest()


class EncryptedTextField(models.TextField):
    """Text stored as a Fernet token; Python code only ever sees the plaintext.

    The empty string is stored as is, so ``blank=True`` fields need no token. Lookups other
    than ``isnull`` are refused: comparing against a randomized token can never match, so
    searching must go through a blind index.
    """

    def from_db_value(
        self, value: str | None, expression: Expression, connection: BaseDatabaseWrapper
    ) -> str | None:
        if not value:
            return value
        return decrypt_str(value)

    def get_prep_value(self, value: Any) -> str | None:
        value = super().get_prep_value(value)
        if not value:
            return value  # type: ignore[no-any-return]
        return encrypt_str(str(value))

    def get_lookup(self, lookup_name: str) -> type[Lookup[Any]] | None:
        if lookup_name != "isnull":
            return None
        return super().get_lookup(lookup_name)

    def get_transform(self, lookup_name: str) -> type[Transform] | None:
        return None
