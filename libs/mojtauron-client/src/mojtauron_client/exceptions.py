"""Exceptions for mojtauron-client."""

from __future__ import annotations

from typing import Any


class MojTauronError(Exception):
    """Base error for Mój TAURON portal/API failures."""

    def __init__(self, message: str, *, status_code: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class MojTauronAuthError(MojTauronError):
    """Authentication failed or session expired and requires re-login."""


class MojTauronMfaRequired(MojTauronAuthError):
    """Keycloak SSO requested an interactive OTP/2FA verification code."""

    def __init__(self, message: str, *, mfa_state: dict[str, Any]) -> None:
        super().__init__(message)
        self.mfa_state = dict(mfa_state)


class MojTauronCaptchaError(MojTauronAuthError):
    """Portal presented a CAPTCHA / anti-bot gate (never bypassed automatically)."""


class MojTauronPortalError(MojTauronError):
    """Portal HTML or JSON contract was unexpected or unavailable."""
