"""Test helpers for MFA TOTP (USR-04)."""

from __future__ import annotations

from typing import Any

from django.test import Client
from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.core.permissions import requires_mfa


def make_totp_device(user: Any, *, confirmed: bool = True) -> TOTPDevice:
    """A TOTP device for ``user`` (default 30-second step, tolerance of one step)."""
    return TOTPDevice.objects.create(user=user, name="Prueba", confirmed=confirmed)


def code_for(device: TOTPDevice, *, offset_steps: int = 0) -> str:
    """The 6-digit code of ``device`` now, or the one ``offset_steps`` 30-second steps away
    (negative: the past). Uses the current time, so time-machine controls it."""
    value = totp(
        device.bin_key,
        step=device.step,
        t0=device.t0 - offset_steps * device.step,
        digits=device.digits,
    )
    return f"{value:0{device.digits}d}"


def login_verified(client: Client, user: Any) -> Client:
    """``force_login`` plus, for a user who needs MFA, a session already verified with a
    confirmed TOTP device (as after a correct code). Other users: plain ``force_login``."""
    client.force_login(user)
    if requires_mfa(user):
        device = TOTPDevice.objects.filter(user=user, confirmed=True).first()
        if device is None:
            device = make_totp_device(user)
        session = client.session
        session[DEVICE_ID_SESSION_KEY] = device.persistent_id
        session.save()
    return client
