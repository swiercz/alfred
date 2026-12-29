"""Typed exceptions for eBOK myORLEN API client."""

from __future__ import annotations

from typing import Any


class MyOrlenError(Exception):
    """Base exception for all eBOK myORLEN errors."""


class MyOrlenNetworkError(MyOrlenError):
    """Network, TLS, DNS, or timeout error while talking to ebok.myorlen.pl."""


class MyOrlenAPIError(MyOrlenError):
    """Unexpected HTTP or envelope error returned by eBOK myORLEN."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: int | None = None,
        url: str = "",
        response_body: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.url = url
        self.response_body = response_body


class MyOrlenAuthError(MyOrlenAPIError):
    """Authentication failed, session expired, or account temporarily blocked."""


class MyOrlenMfaRequired(MyOrlenAuthError):
    """Raised during OrlenID login when an SMS/OTP verification code is required."""

    def __init__(self, message: str, *, mfa_state: dict[str, Any]) -> None:
        super().__init__(message)
        self.mfa_state = mfa_state
