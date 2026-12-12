"""Environment validation that runs before any setting is built (spec 14.2).

The goal is a single, clear startup error that lists *everything* that is wrong, instead of
one ``ImproperlyConfigured`` per variable. Error messages name variables and rules but never
echo their values, because several of them are secrets.

Messages are operator-facing and are raised before Django (and gettext) is configured, so
they are plain Spanish strings rather than translatable ones.
"""

from __future__ import annotations

import re
from base64 import urlsafe_b64decode
from binascii import Error as Base64Error
from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

# Spec 14.2: variables marked "Sí". DJANGO_SETTINGS_MODULE is not listed because Django needs
# it to find the settings in the first place (manage.py defaults to dev, wsgi.py to prod).
REQUIRED_ENV_VARS: tuple[str, ...] = (
    "SECRET_KEY",
    "ALLOWED_HOSTS",
    "CSRF_TRUSTED_ORIGINS",
    "DATABASE_URL",
    "REDIS_URL",
    "FIELD_ENCRYPTION_KEY",
    "BLIND_INDEX_KEY",
    "EMAIL_URL",
    "DEFAULT_FROM_EMAIL",
    "STORAGE_BACKEND",
    "CLAMD_HOST",
    "CLAMD_PORT",
    "SITE_URL",
)

# Spec 14.2: "STORAGE_BACKEND, AWS_*" -- the AWS block only applies to the s3 backend.
STORAGE_BACKENDS: tuple[str, ...] = ("filesystem", "s3")
S3_REQUIRED_ENV_VARS: tuple[str, ...] = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_STORAGE_BUCKET_NAME",
)

LOG_FORMATS: tuple[str, ...] = ("json", "text")  # optional variable, spec 12.4

SMTP_EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
CONSOLE_EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

POSTGRES_SCHEMES: tuple[str, ...] = ("postgres", "postgresql", "psql", "pgsql")
REDIS_SCHEMES: tuple[str, ...] = ("redis", "rediss")
MIN_SECRET_KEY_LENGTH = 50  # spec 14.2: "aleatoria, 50+ caracteres"

_FERNET_KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}=")
_URLSAFE_B64_RE = re.compile(r"[A-Za-z0-9_-]+={0,2}")
MIN_BLIND_INDEX_KEY_BYTES = 32  # HMAC-SHA256 key: at least the size of the digest


def _value(environ: Mapping[str, str], name: str) -> str:
    return environ.get(name, "").strip()


def _is_fernet_key(value: str) -> bool:
    if not _FERNET_KEY_RE.fullmatch(value):
        return False
    try:
        return len(urlsafe_b64decode(value)) == 32
    except (Base64Error, ValueError):
        return False


def split_key_list(value: str) -> list[str]:
    """FIELD_ENCRYPTION_KEY as a list: comma-separated, first one encrypts (PER-01)."""
    return [part.strip() for part in value.split(",")]


def _decoded_length(value: str) -> int:
    """Byte length of a URL-safe base64 value, or 0 if it is not one."""
    if not _URLSAFE_B64_RE.fullmatch(value):
        return 0
    try:
        return len(urlsafe_b64decode(value))
    except (Base64Error, ValueError):
        return 0


def _encryption_key_problems(raw: str) -> list[str]:
    keys = split_key_list(raw)
    problems: list[str] = []
    if any(not key for key in keys):
        problems.append("FIELD_ENCRYPTION_KEY tiene un elemento vacío (revise las comas).")
    invalid_positions = [
        str(position)
        for position, key in enumerate(keys, start=1)
        if key and not _is_fernet_key(key)
    ]
    if invalid_positions:
        problems.append(
            "FIELD_ENCRYPTION_KEY no es una clave Fernet válida (base64 URL-safe de 32 bytes) "
            f"en la posición {', '.join(invalid_positions)}."
        )
    filled = [key for key in keys if key]
    if len(set(filled)) != len(filled):
        problems.append("FIELD_ENCRYPTION_KEY repite una clave.")
    return problems


def collect_env_problems(environ: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Return ``(missing, invalid)``: variable names that are absent/empty, and rule violations."""
    missing = [name for name in REQUIRED_ENV_VARS if not _value(environ, name)]
    invalid: list[str] = []

    storage = _value(environ, "STORAGE_BACKEND")
    if storage and storage not in STORAGE_BACKENDS:
        invalid.append("STORAGE_BACKEND debe ser 'filesystem' o 's3'.")
    if storage == "s3":
        missing += [name for name in S3_REQUIRED_ENV_VARS if not _value(environ, name)]

    log_format = _value(environ, "LOG_FORMAT")
    if log_format and log_format not in LOG_FORMATS:
        invalid.append("LOG_FORMAT debe ser 'json' o 'text'.")

    key = _value(environ, "FIELD_ENCRYPTION_KEY")
    if key:
        invalid += _encryption_key_problems(key)

    blind_key = _value(environ, "BLIND_INDEX_KEY")
    if blind_key:
        if _decoded_length(blind_key) < MIN_BLIND_INDEX_KEY_BYTES:
            invalid.append(
                "BLIND_INDEX_KEY debe ser base64 URL-safe de al menos "
                f"{MIN_BLIND_INDEX_KEY_BYTES} bytes."
            )
        elif key and blind_key in split_key_list(key):
            invalid.append(
                "BLIND_INDEX_KEY debe ser distinta de las claves de FIELD_ENCRYPTION_KEY."
            )

    port = _value(environ, "CLAMD_PORT")
    if port and not (port.isdigit() and 1 <= int(port) <= 65535):
        invalid.append("CLAMD_PORT debe ser un número de puerto entre 1 y 65535.")

    db_url = _value(environ, "DATABASE_URL")
    if db_url and urlsplit(db_url).scheme not in POSTGRES_SCHEMES:
        invalid.append("DATABASE_URL debe ser una URL de PostgreSQL (postgres://...).")

    redis_url = _value(environ, "REDIS_URL")
    if redis_url and urlsplit(redis_url).scheme not in REDIS_SCHEMES:
        invalid.append("REDIS_URL debe empezar por redis:// o rediss://.")

    site_url = _value(environ, "SITE_URL")
    if site_url:
        parts = urlsplit(site_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            invalid.append("SITE_URL debe ser una URL absoluta http(s)://dominio.")

    return missing, invalid


def format_env_problems(missing: Sequence[str], invalid: Sequence[str]) -> str:
    lines = ["Configuración incompleta o inválida (docs/especificacion.md §14.2)."]
    if missing:
        lines.append("Faltan variables de entorno obligatorias (o están vacías):")
        lines += [f"  - {name}" for name in missing]
    if invalid:
        lines.append("Variables con valores inválidos:")
        lines += [f"  - {problem}" for problem in invalid]
    lines.append(
        "Copia .env.example a .env y complétalo, o inyecta las variables en el entorno del proceso."
    )
    return "\n".join(lines)


def validate_env(environ: Mapping[str, str]) -> None:
    """Raise ``ImproperlyConfigured`` listing every missing or invalid variable."""
    missing, invalid = collect_env_problems(environ)
    if missing or invalid:
        raise ImproperlyConfigured(format_env_problems(missing, invalid))


def production_errors(
    *,
    secret_key: str,
    allowed_hosts: Sequence[str],
    csrf_trusted_origins: Sequence[str],
    site_url: str,
    email_backend: str,
    email_host: str,
    email_use_tls: bool,
    email_use_ssl: bool,
) -> list[str]:
    """Extra rules that only apply to production (spec 14.2, RNF-05, SMTP con TLS in 7.1).

    ``email_host`` is the server as written in EMAIL_URL, without Django's ``localhost``
    fallback: a production SMTP backend must name its server.
    """
    errors: list[str] = []
    if len(secret_key) < MIN_SECRET_KEY_LENGTH:
        errors.append(f"SECRET_KEY debe tener al menos {MIN_SECRET_KEY_LENGTH} caracteres.")
    if "*" in allowed_hosts:
        errors.append("ALLOWED_HOSTS no puede contener '*' en producción.")
    if any(not origin.startswith("https://") for origin in csrf_trusted_origins):
        errors.append("CSRF_TRUSTED_ORIGINS debe usar solo orígenes https:// en producción.")
    if not site_url.startswith("https://"):
        errors.append("SITE_URL debe usar https:// en producción.")
    if email_backend == CONSOLE_EMAIL_BACKEND:
        errors.append(
            "EMAIL_URL apunta a la consola (consolemail://): los correos completos, con sus "
            "enlaces de activación, quedarían en los logs. Use smtp+tls:// o smtp+ssl:// en "
            "producción."
        )
    elif email_backend != SMTP_EMAIL_BACKEND:
        errors.append("EMAIL_URL debe ser un SMTP real (smtp+tls:// o smtp+ssl://) en producción.")
    else:
        if not email_host.strip():
            errors.append(
                "EMAIL_URL debe indicar el servidor SMTP "
                "(smtp+tls://usuario:clave@servidor:587) en producción."
            )
        if not (email_use_tls or email_use_ssl):
            errors.append("EMAIL_URL debe usar TLS (smtp+tls:// o smtp+ssl://) en producción.")
    return errors


def development_email_warning(email_backend: str) -> str | None:
    """Startup notice for dev when outgoing mail does not go through SMTP (e.g. Mailpit).

    With the console backend Django writes every email, activation links included, to the
    output of the web and worker processes.
    """
    if email_backend == SMTP_EMAIL_BACKEND:
        return None
    if email_backend == CONSOLE_EMAIL_BACKEND:
        detail = (
            "EMAIL_URL=consolemail://: los correos NO se envían; se escriben completos en la "
            "consola del proceso (web y worker), con sus enlaces de activación."
        )
    else:
        detail = f"EMAIL_URL no usa SMTP ({email_backend}): los correos NO se envían."
    return (
        f"AVISO (correo saliente): {detail} Para recibirlos en Mailpit "
        "(http://localhost:8025), defina EMAIL_URL=smtp://mailpit:1025 en .env."
    )


def format_production_errors(errors: Sequence[str]) -> str:
    return "Configuración de producción insegura (docs/especificacion.md §14.2, RNF-05):\n" + (
        "\n".join(f"  - {error}" for error in errors)
    )
