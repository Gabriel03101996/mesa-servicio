"""Celery tasks of the accounts app (queue ``mail``, spec 10.1)."""

from __future__ import annotations

import logging
from smtplib import SMTPException

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts.models import User
from apps.accounts.selectors import is_reset_eligible
from apps.accounts.tokens import (
    ACTIVATION_TIMEOUT,
    activation_token_generator,
    password_reset_token_generator,
)

logger = logging.getLogger(__name__)

MAX_RETRIES = 5  # spec 12.2: five retries with exponential backoff


def activation_url(user: User) -> str:
    """Absolute activation link built from SITE_URL (the token is generated now)."""
    path = reverse(
        "activate",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": activation_token_generator.make_token(user),
        },
    )
    return f"{settings.SITE_URL}{path}"


def _send_templated(user: User, template: str, context: dict[str, object]) -> None:
    """Send ``<template>_subject.txt``, ``.txt`` and ``.html`` to ``user`` (HTML and plain text)."""
    # One line: a newline in a subject is a header injection (Django rejects it).
    subject = " ".join(render_to_string(f"{template}_subject.txt", context).split())
    message = EmailMultiAlternatives(
        subject=subject,
        body=render_to_string(f"{template}.txt", context),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
        headers={"Auto-Submitted": "auto-generated"},  # spec 9.3: avoid auto-reply loops
    )
    message.attach_alternative(render_to_string(f"{template}.html", context), "text/html")
    message.send()


@shared_task(
    name="apps.accounts.tasks.send_activation_email",
    autoretry_for=(SMTPException, OSError),
    retry_backoff=True,
    max_retries=MAX_RETRIES,
)
def send_activation_email(user_id: int) -> bool:
    """USR-01: email the activation link (HTML and plain text) to a pending user.

    Re-reads the user: if it no longer exists, was deactivated or already chose a password,
    nothing is sent (idempotent). Returns whether an email was sent. Neither the link nor the
    address is logged.
    """
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None or user.has_usable_password():
        logger.info("activation_email_skipped user_id=%s", user_id)
        return False
    context = {
        "user": user,
        "activation_url": activation_url(user),
        "valid_hours": int(ACTIVATION_TIMEOUT.total_seconds() // 3600),
    }
    _send_templated(user, "accounts/email/activation", context)
    logger.info("activation_email_sent user_id=%s", user_id)
    return True


def password_reset_url(user: User) -> str:
    """Absolute password reset link built from SITE_URL (the token is generated now)."""
    path = reverse(
        "password_reset_confirm",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": password_reset_token_generator.make_token(user),
        },
    )
    return f"{settings.SITE_URL}{path}"


@shared_task(
    name="apps.accounts.tasks.send_password_reset_email",
    autoretry_for=(SMTPException, OSError),
    retry_backoff=True,
    max_retries=MAX_RETRIES,
)
def send_password_reset_email(user_id: int) -> bool:
    """USR-05: email a password reset link (HTML and plain text, valid 1 hour).

    Re-reads the user: if it no longer exists or is no longer eligible (deactivated, or a
    superuser without a usable password), nothing is sent. Returns whether an email was sent.
    Neither the link nor the address is logged.
    """
    user = User.objects.filter(pk=user_id).first()
    if user is None or not is_reset_eligible(user):
        logger.info("password_reset_email_skipped user_id=%s", user_id)
        return False
    context = {
        "user": user,
        "reset_url": password_reset_url(user),
        "valid_minutes": settings.PASSWORD_RESET_TIMEOUT // 60,
    }
    _send_templated(user, "accounts/email/password_reset", context)
    logger.info("password_reset_email_sent user_id=%s", user_id)
    return True
