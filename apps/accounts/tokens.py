"""Activation (USR-01, 48 hours) and password reset (USR-05, 1 hour) link tokens, single use.

Built on Django's ``PasswordResetTokenGenerator`` with its own salt, so a password reset token
(USR-05) is never accepted as an activation token and the other way round. The hash covers the
password and the email: choosing a password (the link was used), resending the link (the
unusable password is regenerated) or changing the email invalidates every earlier token.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.utils.crypto import constant_time_compare
from django.utils.http import base36_to_int

from apps.accounts.selectors import is_reset_eligible

ACTIVATION_TIMEOUT = timedelta(hours=48)  # USR-01


class ActivationTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "apps.accounts.tokens.ActivationTokenGenerator"

    def check_token(self, user: Any, token: str | None) -> bool:
        """True only for a signed, unexpired token of an active user still pending activation.

        Same checks as Django's generator, but with ``ACTIVATION_TIMEOUT`` instead of
        ``settings.PASSWORD_RESET_TIMEOUT``, which belongs to the password reset (USR-05).
        """
        if not (user and token) or not user.is_active or user.has_usable_password():
            return False
        try:
            ts_b36, _hash = token.split("-")
            timestamp = base36_to_int(ts_b36)
        except ValueError:
            return False
        if not any(
            constant_time_compare(self._make_token_with_timestamp(user, timestamp, secret), token)
            for secret in [self.secret, *self.secret_fallbacks]
        ):
            return False
        age = self._num_seconds(self._now()) - timestamp
        return 0 <= age <= ACTIVATION_TIMEOUT.total_seconds()


activation_token_generator = ActivationTokenGenerator()


class PasswordResetLinkTokenGenerator(PasswordResetTokenGenerator):
    """USR-05: password reset links, valid ``settings.PASSWORD_RESET_TIMEOUT`` (1 hour).

    Single use: the hash covers the password and ``last_login``, so choosing a new password
    invalidates the link. Its own salt keeps it apart from the activation token. The user must
    still be eligible (``selectors.is_reset_eligible``): deactivating an active user does not
    change the password, so the hash alone would let a deactivated user reset it.
    """

    key_salt = "apps.accounts.tokens.PasswordResetLinkTokenGenerator"

    def check_token(self, user: Any, token: str | None) -> bool:
        if not user or not is_reset_eligible(user):
            return False
        return super().check_token(user, token)


password_reset_token_generator = PasswordResetLinkTokenGenerator()
