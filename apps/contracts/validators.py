"""NIT and email domain validation for client entities (CON-01; spec 4.5, 8.2)."""

from __future__ import annotations

import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

NIT_MIN_DIGITS = 6
NIT_MAX_DIGITS = 10
NIT_RE = re.compile(rf"^[0-9]{{{NIT_MIN_DIGITS},{NIT_MAX_DIGITS}}}$")

# DIAN weights, applied from the rightmost digit of the NIT leftwards.
_DIAN_WEIGHTS = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN_RE = re.compile(rf"^(?:{_LABEL}\.)+[a-z]{{2,63}}$")
DOMAIN_MAX_LENGTH = 253


def validate_nit(value: str) -> None:
    """A NIT has only digits, between 6 and 10, without check digit."""
    if not isinstance(value, str) or not NIT_RE.match(value):
        raise ValidationError(
            _(
                "El NIT debe tener solo dígitos, entre %(min)s y %(max)s, "
                "sin dígito de verificación."
            ),
            code="invalid_nit",
            params={"min": NIT_MIN_DIGITS, "max": NIT_MAX_DIGITS},
        )


def compute_nit_check_digit(nit: str) -> int:
    """Check digit of a NIT with the DIAN algorithm (modulo 11)."""
    validate_nit(nit)
    total = sum(
        int(digit) * weight for digit, weight in zip(reversed(nit), _DIAN_WEIGHTS, strict=False)
    )
    remainder = total % 11
    return remainder if remainder in (0, 1) else 11 - remainder


def validate_nit_check_digit(nit: str, dv: int | None) -> None:
    """Raise if ``dv`` is not the DIAN check digit of ``nit``."""
    if dv is None or dv != compute_nit_check_digit(nit):
        raise ValidationError(
            _("El dígito de verificación no corresponde al NIT."),
            code="invalid_check_digit",
        )


def format_nit(nit: str, dv: int | None) -> str:
    """``800197268``, ``4`` -> ``800.197.268-4``."""
    if not nit:
        return ""
    grouped = f"{int(nit):,}".replace(",", ".")
    return grouped if dv is None else f"{grouped}-{dv}"


def normalize_nit_query(value: str) -> str:
    """Turn ``800.197.268-4`` into ``800197268`` for searches; other text is kept."""
    compact = re.sub(r"[.\s]", "", value)
    match = re.fullmatch(r"([0-9]+)(?:-[0-9])?", compact)
    return match.group(1) if match else value


def normalize_domain(value: str) -> str:
    """Trim, drop a leading ``@`` and lowercase."""
    return value.strip().lstrip("@").lower()


def validate_email_domain(value: str) -> None:
    """Valid DNS name and not a public mailbox provider (PUBLIC_EMAIL_DOMAINS)."""
    domain = normalize_domain(value)
    if len(domain) > DOMAIN_MAX_LENGTH or not DOMAIN_RE.match(domain):
        raise ValidationError(
            _("«%(value)s» no es un dominio de correo válido (ejemplo: alcaldia.gov.co)."),
            code="invalid_domain",
            params={"value": value},
        )
    if domain in settings.PUBLIC_EMAIL_DOMAINS:
        raise ValidationError(
            _("«%(value)s» es un dominio de correo público y no identifica a una entidad."),
            code="public_domain",
            params={"value": domain},
        )
