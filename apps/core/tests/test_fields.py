"""Encrypted field and blind index (PER-01, spec 8.1).

Database-level checks (the stored value, the unique blind index) live in
apps/staff/tests/test_models.py, next to the model that uses the field.
"""

from __future__ import annotations

import base64

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from apps.core.fields import (
    DecryptionError,
    EncryptedTextField,
    blind_index,
    decrypt_str,
    encrypt_str,
    normalize_for_index,
)

KEY_A = base64.urlsafe_b64encode(b"a" * 32).decode()
KEY_B = base64.urlsafe_b64encode(b"b" * 32).decode()
KEY_C = base64.urlsafe_b64encode(b"c" * 32).decode()


def test_per01_encryption_roundtrip() -> None:
    """PER-01: what is encrypted decrypts back to the same text, accents included."""
    token = encrypt_str("1.098.765.432 Ñandú")
    assert "1.098.765.432" not in token
    assert decrypt_str(token) == "1.098.765.432 Ñandú"


def test_per01_encryption_is_randomized() -> None:
    """PER-01: equal values give different tokens, hence the blind index for uniqueness."""
    assert encrypt_str("12345678") != encrypt_str("12345678")


def test_per01_decrypts_with_previous_key_after_rotation() -> None:
    """PER-01: after putting a new key first, values encrypted with the old one still read."""
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_A]):
        old_token = encrypt_str("12345678")
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_B, KEY_A]):
        assert decrypt_str(old_token) == "12345678"
        new_token = encrypt_str("12345678")
    # The first key encrypts: the new token needs only KEY_B.
    assert Fernet(KEY_B).decrypt(new_token.encode()).decode() == "12345678"
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_B]):
        assert decrypt_str(new_token) == "12345678"


def test_per01_value_without_its_key_is_not_readable() -> None:
    """PER-01: once the old key is removed, its values fail with a clear error, no data."""
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_A]):
        token = encrypt_str("12345678")
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_C]), pytest.raises(DecryptionError) as exc:
        decrypt_str(token)
    assert "12345678" not in str(exc.value)


@pytest.mark.parametrize(
    "keys", [[], [""], ["no-es-una-clave"], [KEY_A, "no-es-una-clave"]], ids=str
)
def test_per01_missing_or_invalid_encryption_key_raises(keys: list[str]) -> None:
    """PER-01: a missing or invalid key is a configuration error, never a silent fallback."""
    with override_settings(FIELD_ENCRYPTION_KEYS=keys), pytest.raises(ImproperlyConfigured) as exc:
        encrypt_str("12345678")
    assert "FIELD_ENCRYPTION_KEY" in str(exc.value)


@pytest.mark.parametrize("key", ["", "corta", base64.urlsafe_b64encode(b"x" * 16).decode()])
def test_per01_missing_or_short_blind_index_key_raises(key: str) -> None:
    """PER-01: the blind index refuses to work without a proper HMAC key."""
    with override_settings(BLIND_INDEX_KEY=key), pytest.raises(ImproperlyConfigured) as exc:
        blind_index("12345678")
    assert "BLIND_INDEX_KEY" in str(exc.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.234.567", "1234567"),
        ("1 234 567", "1234567"),
        (" 1-234-567 ", "1234567"),
        ("pa 12.ab-3", "PA12AB3"),
        ("ñ1", "1"),
    ],
)
def test_per01_normalization_keeps_only_letters_and_digits(raw: str, expected: str) -> None:
    """PER-01: the index ignores dots, spaces, dashes and case."""
    assert normalize_for_index(raw) == expected


def test_per01_blind_index_is_stable_and_format_blind() -> None:
    """PER-01: the same document in any format gives one 64-hex HMAC, not the plain value."""
    digest = blind_index("1.234.567")
    assert digest == blind_index("1 234 567") == blind_index("1234567")
    assert len(digest) == 64
    assert int(digest, 16) >= 0
    assert "1234567" not in digest
    assert blind_index("1234568") != digest


def test_per01_blind_index_does_not_change_when_encryption_key_rotates() -> None:
    """PER-01: the blind index uses its own key, so rotating Fernet keys keeps it."""
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_A]):
        before = blind_index("1234567")
    with override_settings(FIELD_ENCRYPTION_KEYS=[KEY_B, KEY_A]):
        assert blind_index("1234567") == before
    with override_settings(BLIND_INDEX_KEY=KEY_C):
        assert blind_index("1234567") != before


def test_per01_blind_index_rejects_values_without_letters_or_digits() -> None:
    with pytest.raises(ValueError):
        blind_index(" .- ")


def test_per01_encrypted_field_allows_only_isnull_lookups() -> None:
    """PER-01: filtering on the token would never match, so it is refused."""
    field = EncryptedTextField()
    assert field.get_lookup("isnull") is not None
    assert field.get_lookup("exact") is None
    assert field.get_lookup("icontains") is None
    assert field.get_transform("lower") is None


def test_per01_encrypted_field_keeps_empty_values_unencrypted() -> None:
    field = EncryptedTextField(blank=True)
    assert field.get_prep_value("") == ""
    assert field.get_prep_value(None) is None
    assert field.from_db_value("", None, None) == ""  # type: ignore[arg-type]
    assert field.from_db_value(None, None, None) is None  # type: ignore[arg-type]
