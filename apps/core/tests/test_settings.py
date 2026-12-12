"""Settings and project-skeleton tests (T01, T02).

There is no requirement ID for startup configuration, so each docstring cites the spec
section it verifies: 7.2 (structure), 7.3 (rules), 14.2 (environment variables) and RNF-05.
Settings read the environment at import time, so the startup checks run in a subprocess with
a controlled environment instead of reloading modules inside the test process.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.conf import settings

from config.settings.env import (
    MIN_SECRET_KEY_LENGTH,
    REQUIRED_ENV_VARS,
    S3_REQUIRED_ENV_VARS,
    collect_env_problems,
    development_email_warning,
    production_errors,
    validate_env,
)

BASE_DIR = Path(__file__).resolve().parents[3]

APP_LABELS = {
    "core",
    "accounts",
    "catalog",
    "tickets",
    "mailintake",
    "staff",
    "contracts",
    "agenda",
    "tasks",
    "reports",
    "dashboard",
}

FERNET_KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
OLD_FERNET_KEY = base64.urlsafe_b64encode(b"o" * 32).decode()
BLIND_KEY = base64.urlsafe_b64encode(b"h" * 32).decode()


def valid_env(**overrides: str) -> dict[str, str]:
    """A complete, production-grade environment (every 14.2 variable set and valid)."""
    env = {
        # Varied on purpose: Django's check --deploy (W009) rejects keys with < 5 unique chars.
        "SECRET_KEY": "k3Jx9Qw2Zp7Lm4Nv8Rt5Yb1Hc6Gd0Fs" * 2,
        "ALLOWED_HOSTS": "mesa.empresa.com.co",
        "CSRF_TRUSTED_ORIGINS": "https://mesa.empresa.com.co",
        "DATABASE_URL": "postgres://usuario:clave@db:5432/servicedesk",
        "REDIS_URL": "redis://redis:6379/0",
        "FIELD_ENCRYPTION_KEY": FERNET_KEY,
        "BLIND_INDEX_KEY": BLIND_KEY,
        "EMAIL_URL": "smtp+tls://usuario:clave@smtp.empresa.com.co:587",
        "DEFAULT_FROM_EMAIL": "soporte@empresa.com.co",
        "STORAGE_BACKEND": "filesystem",
        "CLAMD_HOST": "clamav",
        "CLAMD_PORT": "3310",
        "SITE_URL": "https://mesa.empresa.com.co",
    }
    env.update(overrides)
    return env


def run_python(
    code: str, env: dict[str, str], settings_module: str = "config.settings.prod"
) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in a fresh interpreter that sees only ``env`` (and no .env file)."""
    process_env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(BASE_DIR),
        "DJANGO_ENV_FILE": str(BASE_DIR / "does-not-exist.env"),
        "DJANGO_SETTINGS_MODULE": settings_module,
        **env,
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=BASE_DIR,
        env=process_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def import_settings(env: dict[str, str], module: str) -> subprocess.CompletedProcess[str]:
    return run_python(f"import {module}", env, settings_module=module)


# --- T01: skeleton (spec 7.2) -----------------------------------------------------------


def test_spec7_2_eleven_apps_are_registered() -> None:
    """Spec 7.2: the eleven apps exist and are installed."""
    local_labels = {c.label for c in django_apps.get_app_configs() if c.name.startswith("apps.")}
    assert local_labels == APP_LABELS


@pytest.mark.parametrize("label", sorted(APP_LABELS))
def test_spec7_2_every_app_has_the_standard_modules(label: str) -> None:
    """Spec 7.2: each app follows the same internal structure."""
    app_dir = BASE_DIR / "apps" / label
    for module in (
        "models",
        "services",
        "selectors",
        "forms",
        "views",
        "urls",
        "tasks",
        "admin",
    ):
        assert (app_dir / f"{module}.py").is_file(), f"apps/{label}/{module}.py is missing"
    assert (app_dir / "tests" / "__init__.py").is_file()


def test_spec7_3_rule6_timezone_settings() -> None:
    """Spec 7.3 rule 6: USE_TZ=True, stored in UTC, displayed in America/Bogota."""
    assert settings.USE_TZ is True
    assert settings.TIME_ZONE == "America/Bogota"


# --- T02: required variables fail at startup (spec 14.2) --------------------------------


@pytest.mark.parametrize("variable", REQUIRED_ENV_VARS)
def test_spec14_2_missing_required_variable_fails_at_startup(variable: str) -> None:
    """Spec 14.2: the app refuses to start, naming the missing variable."""
    env = valid_env()
    del env[variable]
    result = import_settings(env, "config.settings.prod")
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert f"  - {variable}" in result.stderr
    assert "§14.2" in result.stderr


@pytest.mark.parametrize("module", ["config.settings.dev", "config.settings.prod"])
def test_spec14_2_every_missing_variable_is_reported_at_once(module: str) -> None:
    """Spec 14.2: one error lists all missing variables, not just the first."""
    result = import_settings({}, module)
    assert result.returncode != 0
    for variable in REQUIRED_ENV_VARS:
        assert f"  - {variable}" in result.stderr


def test_spec14_2_empty_value_counts_as_missing() -> None:
    """Spec 14.2: an empty variable (as shipped in .env.example) is treated as missing."""
    result = import_settings(valid_env(SECRET_KEY="  "), "config.settings.dev")
    assert result.returncode != 0
    assert "  - SECRET_KEY" in result.stderr


def test_spec14_2_env_file_is_read_but_process_environment_wins(tmp_path: Path) -> None:
    """Spec 14.2: a local .env fills gaps; injected variables take priority over it."""
    lines = [f"{name}={value}" for name, value in valid_env().items()]
    lines.append("SITE_URL=https://from-file.example")
    env_file = tmp_path / "test.env"
    env_file.write_text("\n".join(lines) + "\n")
    code = "import config.settings.prod as s; print(s.SITE_URL)"
    process_env = {"DJANGO_ENV_FILE": str(env_file), "SITE_URL": "https://from-process.example"}
    result = run_python(code, process_env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "https://from-process.example"
    # Without the process variable, the file value is used.
    result = run_python(code, {"DJANGO_ENV_FILE": str(env_file)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "https://from-file.example"


def test_spec14_2_valid_environment_has_no_problems() -> None:
    """Spec 14.2: the reference environment used by these tests is itself valid."""
    assert collect_env_problems(valid_env()) == ([], [])
    validate_env(valid_env())


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"STORAGE_BACKEND": "ftp"}, "STORAGE_BACKEND"),
        ({"FIELD_ENCRYPTION_KEY": "not-a-fernet-key"}, "FIELD_ENCRYPTION_KEY"),
        ({"FIELD_ENCRYPTION_KEY": "a" * 44}, "FIELD_ENCRYPTION_KEY"),
        ({"FIELD_ENCRYPTION_KEY": f"{FERNET_KEY},not-a-fernet-key"}, "FIELD_ENCRYPTION_KEY"),
        ({"FIELD_ENCRYPTION_KEY": f"{FERNET_KEY},,{OLD_FERNET_KEY}"}, "FIELD_ENCRYPTION_KEY"),
        ({"FIELD_ENCRYPTION_KEY": f"{FERNET_KEY},{FERNET_KEY}"}, "FIELD_ENCRYPTION_KEY"),
        ({"BLIND_INDEX_KEY": "corta"}, "BLIND_INDEX_KEY"),
        ({"BLIND_INDEX_KEY": base64.urlsafe_b64encode(b"x" * 16).decode()}, "BLIND_INDEX_KEY"),
        ({"BLIND_INDEX_KEY": "no es base64!" * 4}, "BLIND_INDEX_KEY"),
        ({"BLIND_INDEX_KEY": FERNET_KEY}, "BLIND_INDEX_KEY"),
        ({"CLAMD_PORT": "clamd"}, "CLAMD_PORT"),
        ({"CLAMD_PORT": "70000"}, "CLAMD_PORT"),
        ({"DATABASE_URL": "sqlite:///db.sqlite3"}, "DATABASE_URL"),
        ({"REDIS_URL": "memcached://localhost"}, "REDIS_URL"),
        ({"SITE_URL": "mesa.empresa.com.co"}, "SITE_URL"),
        ({"LOG_FORMAT": "xml"}, "LOG_FORMAT"),
    ],
)
def test_spec14_2_invalid_values_are_rejected(overrides: dict[str, str], expected: str) -> None:
    """Spec 14.2: malformed values fail at startup, not on first use."""
    missing, invalid = collect_env_problems(valid_env(**overrides))
    assert missing == []
    assert len(invalid) == 1
    assert invalid[0].startswith(expected)


def test_per01_several_encryption_keys_are_accepted() -> None:
    """PER-01: FIELD_ENCRYPTION_KEY takes a comma list; the settings keep it in order."""
    env = valid_env(FIELD_ENCRYPTION_KEY=f"{FERNET_KEY}, {OLD_FERNET_KEY}")
    assert collect_env_problems(env) == ([], [])
    code = "import config.settings.prod as s; print(s.FIELD_ENCRYPTION_KEYS == %r)" % [
        FERNET_KEY,
        OLD_FERNET_KEY,
    ]
    result = run_python(code, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


@pytest.mark.parametrize("variable", ["FIELD_ENCRYPTION_KEY", "BLIND_INDEX_KEY"])
def test_per01_missing_key_fails_at_startup_with_a_clear_error(variable: str) -> None:
    """PER-01: without the encryption or blind-index key the app does not start."""
    env = valid_env()
    del env[variable]
    result = import_settings(env, "config.settings.prod")
    assert result.returncode != 0
    assert f"  - {variable}" in result.stderr


def test_spec14_2_error_messages_never_echo_secret_values() -> None:
    """RNF-05 / CLAUDE.md: configuration errors must not leak values into logs."""
    secret = "super-secret-value-123"
    env = valid_env(FIELD_ENCRYPTION_KEY=secret, DATABASE_URL=f"sqlite://user:{secret}@host/db")
    result = import_settings(env, "config.settings.prod")
    assert result.returncode != 0
    assert secret not in result.stderr


def test_spec14_2_s3_backend_requires_the_aws_variables() -> None:
    """Spec 14.2: STORAGE_BACKEND=s3 needs the AWS_* block; filesystem does not."""
    missing, _ = collect_env_problems(valid_env(STORAGE_BACKEND="s3"))
    assert missing == list(S3_REQUIRED_ENV_VARS)
    assert collect_env_problems(valid_env(STORAGE_BACKEND="filesystem")) == ([], [])


def test_spec14_2_storage_backend_selects_the_default_storage() -> None:
    """Spec 14.2 / 7.1: filesystem or S3-compatible storage for attachments."""
    code = "import config.settings.prod as s; print(s.STORAGES['default']['BACKEND'])"
    result = run_python(code, valid_env())
    assert result.stdout.strip() == "django.core.files.storage.FileSystemStorage"
    aws = {
        "STORAGE_BACKEND": "s3",
        "AWS_ACCESS_KEY_ID": "id",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "AWS_STORAGE_BUCKET_NAME": "bucket",
    }
    result = run_python(code, valid_env(**aws))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "storages.backends.s3.S3Storage"


# --- T02: production-only rules (spec 14.2, 7.1, RNF-05) --------------------------------


def prod_kwargs(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "secret_key": "x" * MIN_SECRET_KEY_LENGTH,
        "allowed_hosts": ["mesa.empresa.com.co"],
        "csrf_trusted_origins": ["https://mesa.empresa.com.co"],
        "site_url": "https://mesa.empresa.com.co",
        "email_backend": "django.core.mail.backends.smtp.EmailBackend",
        "email_host": "smtp.empresa.com.co",
        "email_use_tls": True,
        "email_use_ssl": False,
    }
    kwargs.update(overrides)
    return kwargs


def test_rnf05_production_accepts_a_secure_configuration() -> None:
    """RNF-05: the reference production configuration has no errors."""
    assert production_errors(**prod_kwargs()) == []  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"secret_key": "x" * (MIN_SECRET_KEY_LENGTH - 1)}, "SECRET_KEY"),
        ({"allowed_hosts": ["*"]}, "ALLOWED_HOSTS"),
        ({"csrf_trusted_origins": ["http://mesa.empresa.com.co"]}, "CSRF_TRUSTED_ORIGINS"),
        ({"site_url": "http://mesa.empresa.com.co"}, "SITE_URL"),
        ({"email_backend": "django.core.mail.backends.console.EmailBackend"}, "EMAIL_URL"),
        ({"email_use_tls": False, "email_use_ssl": False}, "EMAIL_URL"),
        ({"email_host": ""}, "EMAIL_URL debe indicar el servidor SMTP"),
        ({"email_backend": "django.core.mail.backends.locmem.EmailBackend"}, "EMAIL_URL"),
    ],
)
def test_rnf05_production_rejects_insecure_values(
    overrides: dict[str, object], expected: str
) -> None:
    """RNF-05 / spec 14.2 / 7.1 (SMTP con TLS): insecure production values are refused."""
    errors = production_errors(**prod_kwargs(**overrides))  # type: ignore[arg-type]
    assert len(errors) == 1
    assert errors[0].startswith(expected)


def test_rnf05_production_refuses_to_start_with_insecure_values() -> None:
    """RNF-05: the rules are enforced at import time, not just available as a function."""
    result = import_settings(valid_env(SECRET_KEY="short"), "config.settings.prod")
    assert result.returncode != 0
    assert "SECRET_KEY debe tener al menos" in result.stderr


def test_rnf05_production_rejects_console_email_with_a_clear_reason() -> None:
    """T30: the console backend would write activation links to the logs."""
    kwargs = prod_kwargs(email_backend="django.core.mail.backends.console.EmailBackend")
    errors = production_errors(**kwargs)  # type: ignore[arg-type]
    assert errors == [
        "EMAIL_URL apunta a la consola (consolemail://): los correos completos, con sus "
        "enlaces de activación, quedarían en los logs. Use smtp+tls:// o smtp+ssl:// en "
        "producción."
    ]


@pytest.mark.parametrize(
    ("email_url", "expected"),
    [
        ("consolemail://", "EMAIL_URL apunta a la consola"),
        ("smtp+tls://", "EMAIL_URL debe indicar el servidor SMTP"),
        ("smtp+tls://usuario:clave@:587", "EMAIL_URL debe indicar el servidor SMTP"),
        ("smtp://smtp.empresa.com.co:25", "EMAIL_URL debe usar TLS"),
    ],
)
def test_rnf05_production_refuses_to_start_without_a_configured_smtp(
    email_url: str, expected: str
) -> None:
    """T30 / spec 7.1, 14.2: production starts only with a real SMTP server over TLS."""
    result = import_settings(valid_env(EMAIL_URL=email_url), "config.settings.prod")
    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert expected in result.stderr


def test_rnf05_production_starts_with_smtp_over_ssl() -> None:
    env = valid_env(EMAIL_URL="smtp+ssl://usuario:clave@smtp.empresa.com.co:465")
    result = import_settings(env, "config.settings.prod")
    assert result.returncode == 0, result.stderr


def test_spec14_2_dev_warns_at_startup_when_email_goes_to_the_console() -> None:
    """T30: dev starts, but says clearly that emails (and their links) go to the console."""
    result = import_settings(valid_env(EMAIL_URL="consolemail://"), "config.settings.dev")
    assert result.returncode == 0, result.stderr
    assert "AVISO (correo saliente)" in result.stderr
    assert "consolemail://" in result.stderr
    assert "EMAIL_URL=smtp://mailpit:1025" in result.stderr


def test_spec14_2_dev_with_smtp_starts_without_email_warning() -> None:
    result = import_settings(valid_env(EMAIL_URL="smtp://mailpit:1025"), "config.settings.dev")
    assert result.returncode == 0, result.stderr
    assert "AVISO (correo saliente)" not in result.stderr


def test_spec14_2_dev_still_refuses_to_start_without_email_url() -> None:
    """Spec 14.2: EMAIL_URL stays mandatory in dev too; there is no silent console fallback."""
    env = valid_env()
    del env["EMAIL_URL"]
    result = import_settings(env, "config.settings.dev")
    assert result.returncode != 0
    assert "EMAIL_URL" in result.stderr


@pytest.mark.parametrize(
    ("backend", "expected"),
    [
        ("django.core.mail.backends.smtp.EmailBackend", None),
        ("django.core.mail.backends.console.EmailBackend", "se escriben completos en la consola"),
        ("django.core.mail.backends.locmem.EmailBackend", "no usa SMTP"),
    ],
)
def test_spec14_2_development_email_warning(backend: str, expected: str | None) -> None:
    warning = development_email_warning(backend)
    if expected is None:
        assert warning is None
    else:
        assert warning is not None
        assert expected in warning


def test_rnf05_prod_settings_pass_check_deploy() -> None:
    """RNF-05: ``manage.py check --deploy`` reports no issues with production settings."""
    result = subprocess.run(
        [sys.executable, "manage.py", "check", "--deploy"],
        cwd=BASE_DIR,
        env={
            "PATH": os.environ.get("PATH", ""),
            "DJANGO_ENV_FILE": str(BASE_DIR / "does-not-exist.env"),
            "DJANGO_SETTINGS_MODULE": "config.settings.prod",
            **valid_env(),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no issues" in result.stdout + result.stderr


def test_spec7_1_prod_uses_redis_for_cache_and_sessions() -> None:
    """Spec 7.1: Redis is the cache and the session store."""
    code = (
        "import json, config.settings.prod as s;"
        "print(json.dumps([s.CACHES['default']['BACKEND'], s.SESSION_ENGINE, s.DEBUG]))"
    )
    result = run_python(code, valid_env())
    assert result.returncode == 0, result.stderr
    backend, session_engine, debug = json.loads(result.stdout)
    assert backend == "django.core.cache.backends.redis.RedisCache"
    assert session_engine == "django.contrib.sessions.backends.cache"
    assert debug is False


SENTRY_PROBE = (
    "import json, sentry_sdk, config.settings.prod;"
    "o = sentry_sdk.get_client().options if sentry_sdk.is_initialized() else {};"
    "print(json.dumps({'init': sentry_sdk.is_initialized(), 'dc': o.get('data_collection')}))"
)


def test_rnf07_sentry_is_not_initialized_without_dsn() -> None:
    """Spec 14.2: SENTRY_DSN is only recommended, so production starts without it."""
    result = run_python(SENTRY_PROBE, valid_env())
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["init"] is False


def test_rnf07_sentry_collects_no_personal_data_when_enabled() -> None:
    """RNF-07 / CLAUDE.md: Sentry must not ship identities, cookies, bodies or locals."""
    env = valid_env(SENTRY_DSN="https://publickey@o0.ingest.sentry.io/1")
    result = run_python(SENTRY_PROBE, env)
    assert result.returncode == 0, result.stderr
    probe = json.loads(result.stdout)
    assert probe["init"] is True
    collected = probe["dc"]
    assert collected["user_info"] is False
    assert collected["cookies"]["mode"] == "off"
    assert collected["http_headers"]["request"]["mode"] == "off"
    assert collected["http_bodies"] == []
    assert collected["url_query_params"]["mode"] == "off"
    assert collected["database_query_data"] is False
    assert collected["stack_frame_variables"] is False


def test_spec14_2_dev_settings_load_with_debug_on() -> None:
    """Spec 14: dev shares the production environment contract but runs with DEBUG."""
    code = "import config.settings.dev as s; print(s.DEBUG)"
    result = run_python(code, valid_env(), settings_module="config.settings.dev")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


def test_fnd06_pytest_uses_test_settings() -> None:
    """pytest forces config.settings.test (--ds in addopts), even when the environment of
    the web container sets DJANGO_SETTINGS_MODULE=config.settings.dev."""
    assert settings.SETTINGS_MODULE == "config.settings.test"
    assert settings.PASSWORD_HASHERS == ["django.contrib.auth.hashers.MD5PasswordHasher"]
