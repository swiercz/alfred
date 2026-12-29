"""Typed exceptions for the standalone Rossmann PL API client."""

from __future__ import annotations

from typing import Any


class RossmannError(Exception):
    """Base exception for all Rossmann client errors."""


class RossmannNetworkError(RossmannError):
    """Raised on connection, DNS, TLS, or timeout failures."""


class RossmannAPIError(RossmannError):
    """Raised when the Rossmann API returns an unexpected HTTP error response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str = "",
        response_body: str = "",
        error_id: str | int | None = None,
        api_errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.url = url
        self.response_body = response_body
        self.error_id = error_id
        self.api_errors = list(api_errors or [])


class RossmannAuthError(RossmannAPIError):
    """Raised when authentication fails, token refresh fails, or access is rejected (401/403)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str = "",
        response_body: str = "",
        error_id: str | int | None = None,
        api_errors: list[dict[str, Any]] | None = None,
        is_waf_blocked: bool = False,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            url=url,
            response_body=response_body,
            error_id=error_id,
            api_errors=api_errors,
        )
        self.is_waf_blocked = bool(is_waf_blocked)


class RossmannRateLimitError(RossmannAPIError):
    """Raised when Rossmann API returns HTTP 429 Too Many Requests."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        status_code: int = 429,
        url: str = "",
        response_body: str = "",
        api_errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            url=url,
            response_body=response_body,
            api_errors=api_errors,
        )
        self.retry_after_seconds = retry_after_seconds


class RossmannNotFoundError(RossmannAPIError):
    """Raised when an order, transaction, or e-invoice does not exist (HTTP 404)."""
