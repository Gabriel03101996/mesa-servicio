"""USR-04 (part 3): MFA TOTP enrollment and verification for Administrador and Coordinador."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any
from urllib.parse import quote

import pytest
import time_machine
from axes.models import AccessAttempt
from django.contrib.auth import SESSION_KEY
from django.test import Client
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.forms import INVALID_MFA_CODE_MESSAGE
from apps.accounts.lockout import LOCKOUT_MESSAGE
from apps.accounts.tests.factories import UserFactory
from apps.accounts.tests.mfa import code_for, make_totp_device
from apps.core.models import AuditAction, AuditEvent
from apps.core.permissions import Role

pytestmark = pytest.mark.django_db

PASSWORD = "clave-segura-12345"  # UserFactory's password
SETUP_URL = "/ingresar/mfa/configurar/"
CODES_URL = "/ingresar/mfa/codigos-respaldo/"
VERIFY_URL = "/ingresar/mfa/verificar/"
START = dt.datetime(2026, 12, 1, 15, 0, 10, tzinfo=dt.UTC)  # 10 s into a 30-second step


def log_in(client: Client, user: Any) -> Any:
    return client.post("/ingresar/", {"username": user.email, "password": PASSWORD})


def admin_logged_in(client: Client, **extra: Any) -> Any:
    user = UserFactory.create(role=Role.ADMINISTRADOR, is_staff=True, **extra)
    assert log_in(client, user).status_code == 302
    return user


def enrolled_admin(client: Client) -> tuple[Any, TOTPDevice]:
    user = admin_logged_in(client)
    return user, make_totp_device(user)


def is_logged_in(client: Client) -> bool:
    return SESSION_KEY in client.session


def is_verified(client: Client) -> bool:
    return DEVICE_ID_SESSION_KEY in client.session


def verify(client: Client, token: str, next_url: str = "") -> Any:
    data = {"token": token}
    if next_url:
        data["next"] = next_url
    return client.post(VERIFY_URL, data)


def field_errors(response: Any) -> list[str]:
    return list(response.context["form"].errors.get("token", []))


# --- Enrollment ------------------------------------------------------------------------------


def test_usr04_setup_shows_svg_qr_with_issuer_and_email_and_the_secret(client: Client) -> None:
    user = admin_logged_in(client, email="ana@opecolombia.test")

    response = client.get(SETUP_URL)

    body = response.content.decode()
    device = TOTPDevice.objects.get(user=user)
    assert response.status_code == 200
    assert not device.confirmed
    qr = str(response.context["qr_svg"])
    assert qr.startswith("<svg") and "<script" not in qr  # server-side SVG, no JavaScript
    assert qr in body
    assert device.config_url.startswith(
        "otpauth://totp/" + quote("Mesa de servicio:ana@opecolombia.test")
    )
    assert "issuer=Mesa%20de%20servicio" in device.config_url
    secret = response.context["secret"]
    assert re.fullmatch(r"[A-Z2-7]{4}( [A-Z2-7]{1,4})+", secret)
    assert secret in body


def test_usr04_reloading_setup_keeps_the_same_secret(client: Client) -> None:
    admin_logged_in(client)
    first = client.get(SETUP_URL).context["secret"]
    second = client.get(SETUP_URL).context["secret"]
    assert first == second
    assert TOTPDevice.objects.count() == 1


def test_usr04_setup_confirmation_shows_ten_backup_codes_once(client: Client) -> None:
    user = admin_logged_in(client)
    client.get(SETUP_URL)
    device = TOTPDevice.objects.get(user=user)

    data = {"token": code_for(device), "next": "/administracion/usuarios/"}
    response = client.post(SETUP_URL, data)

    assert response.status_code == 302
    assert response["Location"] == CODES_URL
    device.refresh_from_db()
    assert device.confirmed
    assert is_verified(client)

    page = client.get(CODES_URL)
    codes = page.context["codes"]
    assert len(codes) == 10 == len(set(codes))
    assert sorted(codes) == sorted(
        StaticToken.objects.filter(device__user=user).values_list("token", flat=True)
    )
    body = page.content.decode()
    assert all(code in body for code in codes)
    assert "única vez" in body
    assert page.context["next"] == "/administracion/usuarios/"

    again = client.get(CODES_URL)  # shown only once
    assert again.status_code == 302
    assert again["Location"] == "/"
    assert client.get("/administracion/usuarios/").status_code == 200


def test_usr04_setup_confirmation_is_audited(client: Client) -> None:
    user = admin_logged_in(client)
    client.get(SETUP_URL)
    client.post(SETUP_URL, {"token": code_for(TOTPDevice.objects.get(user=user))})

    event = AuditEvent.objects.get(action=AuditAction.MFA_ENABLED)
    assert event.actor == user
    assert event.object_id == str(user.pk)
    assert "token" not in event.detail


def test_usr04_setup_with_wrong_code_is_rejected(client: Client) -> None:
    user = admin_logged_in(client)
    client.get(SETUP_URL)
    device = TOTPDevice.objects.get(user=user)
    wrong = f"{(int(code_for(device)) + 1) % 1_000_000:06d}"

    response = client.post(SETUP_URL, {"token": wrong})

    assert response.status_code == 200
    assert field_errors(response) == [str(INVALID_MFA_CODE_MESSAGE)]
    device.refresh_from_db()
    assert not device.confirmed
    assert not is_verified(client)
    assert not StaticDevice.objects.filter(user=user).exists()


def test_usr04_setup_rejects_non_numeric_code(client: Client) -> None:
    admin_logged_in(client)
    client.get(SETUP_URL)
    response = client.post(SETUP_URL, {"token": "abc123"})
    assert field_errors(response) == ["Escriba los 6 dígitos que muestra la aplicación."]


def test_usr04_enrolled_user_cannot_enroll_again(client: Client) -> None:
    user, _device = enrolled_admin(client)
    response = client.get(SETUP_URL)
    assert response.status_code == 302
    assert response["Location"].startswith(VERIFY_URL)
    assert TOTPDevice.objects.filter(user=user).count() == 1


# --- Verification ----------------------------------------------------------------------------


def test_usr04_correct_code_verifies_and_follows_next(client: Client) -> None:
    _user, device = enrolled_admin(client)

    response = verify(client, code_for(device), next_url="/administracion/usuarios/")

    assert response.status_code == 302
    assert response["Location"] == "/administracion/usuarios/"
    assert is_verified(client)
    assert client.get("/administracion/usuarios/").status_code == 200


def test_usr04_next_to_another_site_is_ignored(client: Client) -> None:
    _user, device = enrolled_admin(client)
    response = verify(client, code_for(device), next_url="https://malo.example/")
    assert response["Location"] == "/"


def test_usr04_wrong_code_is_rejected(client: Client) -> None:
    _user, device = enrolled_admin(client)
    wrong = f"{(int(code_for(device)) + 1) % 1_000_000:06d}"

    response = verify(client, wrong)

    assert response.status_code == 200
    assert field_errors(response) == [str(INVALID_MFA_CODE_MESSAGE)]
    assert not is_verified(client)
    assert client.get("/")["Location"].startswith(VERIFY_URL)


@pytest.mark.parametrize("offset", [-1, 1])
def test_usr04_code_of_adjacent_window_is_accepted(client: Client, offset: int) -> None:
    """Tolerance of one 30-second step for clock drift of the phone."""
    with time_machine.travel(START, tick=False):
        _user, device = enrolled_admin(client)
        assert verify(client, code_for(device, offset_steps=offset)).status_code == 302
        # Inside the travel: the cache session expires 14 days after START on the fake clock.
        assert is_verified(client)


@pytest.mark.parametrize("offset", [-3, -2, 2, 3])
def test_usr04_code_of_another_time_window_is_rejected(client: Client, offset: int) -> None:
    with time_machine.travel(START, tick=False):
        _user, device = enrolled_admin(client)
        response = verify(client, code_for(device, offset_steps=offset))
        assert field_errors(response) == [str(INVALID_MFA_CODE_MESSAGE)]
        # Inside the travel, or the expired session would make this pass for the wrong reason.
        assert is_logged_in(client)
        assert not is_verified(client)


def test_usr04_code_expires_with_time(client: Client) -> None:
    """A code read at 15:00:10 no longer works two minutes later."""
    with time_machine.travel(START, tick=False) as traveller:
        _user, device = enrolled_admin(client)
        old_code = code_for(device)
        traveller.shift(dt.timedelta(minutes=2))
        response = verify(client, old_code)
    assert field_errors(response) == [str(INVALID_MFA_CODE_MESSAGE)]


def test_usr04_same_code_cannot_be_used_twice(client: Client) -> None:
    with time_machine.travel(START, tick=False):
        user, device = enrolled_admin(client)
        code = code_for(device)
        assert verify(client, code).status_code == 302

        other = Client()
        assert log_in(other, user).status_code == 302
        response = verify(other, code)
    assert field_errors(response) == [str(INVALID_MFA_CODE_MESSAGE)]


# --- Backup codes ----------------------------------------------------------------------------


def _with_backup_codes(user: Any, *codes: str) -> None:
    backup = StaticDevice.objects.create(user=user, name="Códigos de respaldo")
    for code in codes:
        StaticToken.objects.create(device=backup, token=code)


def test_usr04_backup_code_verifies_once(client: Client) -> None:
    user, _device = enrolled_admin(client)
    _with_backup_codes(user, "abcd2345", "efgh6723")

    assert verify(client, "ABCD-2345").status_code == 302  # typed with capitals and a hyphen
    assert is_verified(client)
    assert list(StaticToken.objects.values_list("token", flat=True)) == ["efgh6723"]

    other = Client()
    log_in(other, user)
    response = verify(other, "abcd2345")
    assert field_errors(response) == [str(INVALID_MFA_CODE_MESSAGE)]
    assert verify(other, "efgh6723").status_code == 302


# --- Lockout (T34) ---------------------------------------------------------------------------


def test_usr04_five_wrong_codes_lock_the_account_and_close_the_session(client: Client) -> None:
    user, device = enrolled_admin(client)
    wrong = f"{(int(code_for(device)) + 1) % 1_000_000:06d}"

    responses = [verify(client, wrong) for _ in range(5)]

    assert [r.status_code for r in responses] == [200, 200, 200, 200, 429]
    assert str(LOCKOUT_MESSAGE) in responses[-1].content.decode()
    assert SESSION_KEY not in client.session
    lockouts = AuditEvent.objects.filter(action=AuditAction.LOCKOUT, object_id=str(user.pk))
    assert lockouts.count() == 1
    # Locked like a password lockout: even the right password is refused for 15 minutes.
    assert log_in(client, user).status_code == 429


def test_usr04_wrong_setup_codes_also_count_for_the_lockout(client: Client) -> None:
    user = admin_logged_in(client)
    client.get(SETUP_URL)
    device = TOTPDevice.objects.get(user=user)
    wrong = f"{(int(code_for(device)) + 1) % 1_000_000:06d}"

    statuses = [client.post(SETUP_URL, {"token": wrong}).status_code for _ in range(5)]

    assert statuses == [200, 200, 200, 200, 429]
    assert SESSION_KEY not in client.session


def test_usr04_password_alone_does_not_reset_the_code_failures(client: Client) -> None:
    user, device = enrolled_admin(client)
    wrong = f"{(int(code_for(device)) + 1) % 1_000_000:06d}"
    for _ in range(4):
        verify(client, wrong)
    client.post("/salir/")

    assert log_in(client, user).status_code == 302  # 4 failures: not locked yet
    response = verify(client, wrong)

    assert response.status_code == 429


def test_usr04_verified_login_resets_the_counter(client: Client) -> None:
    user, device = enrolled_admin(client)
    wrong = f"{(int(code_for(device)) + 1) % 1_000_000:06d}"
    with time_machine.travel(START, tick=False):
        for _ in range(4):
            verify(client, wrong)
        assert verify(client, code_for(device)).status_code == 302
    assert not AccessAttempt.objects.filter(username=user.email).exists()


def test_usr04_failed_code_is_not_stored_by_axes(client: Client) -> None:
    user, _device = enrolled_admin(client)
    verify(client, "123457")
    attempt = AccessAttempt.objects.get(username=user.email)
    assert "123457" not in attempt.post_data


def test_usr04_password_login_of_other_roles_still_resets_the_counter(client: Client) -> None:
    agent = UserFactory.create()
    for _ in range(4):
        client.post("/ingresar/", {"username": agent.email, "password": "mala-clave-12345"})
    assert log_in(client, agent).status_code == 302
    assert not AccessAttempt.objects.filter(username=agent.email).exists()
