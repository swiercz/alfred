"""Zero-dependency HTTP transport protocol and stdlib urllib implementation."""

from __future__ import annotations

import gzip
import json
import ssl
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, runtime_checkable

from .exceptions import RossmannNetworkError

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class HTTPResponse:
    """Minimal transport-agnostic HTTP response container."""

    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    url: str = ""

    def header(self, name: str, default: str = "") -> str:
        target = name.lower()
        for k, v in self.headers.items():
            if k.lower() == target:
                return v
        return default

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")

    def json(self) -> Any:
        if not self.body:
            return None
        return json.loads(self.body.decode("utf-8"))


@runtime_checkable
class HTTPTransport(Protocol):
    """Protocol for pluggable HTTP transports (urllib, httpx, requests, or test mocks)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        timeout: float | None = None,
    ) -> HTTPResponse: ...

    def close(self) -> None: ...


class UrllibTransport:
    """Pure Python stdlib transport using `urllib.request` with gzip & transient retry support."""

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        max_retries: int = 2,
        backoff_factor: float = 0.5,
        user_agent: str = DEFAULT_USER_AGENT,
        ssl_context: ssl.SSLContext | None = None,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self.backoff_factor = max(0.0, float(backoff_factor))
        self.user_agent = user_agent
        self.ssl_context = ssl_context or ssl.create_default_context()
        self.default_headers: dict[str, str] = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate",
        }
        if default_headers:
            self.default_headers.update(default_headers)
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self.ssl_context)
        )

    @staticmethod
    def _decode_body(raw: bytes, encoding: str) -> bytes:
        enc = (encoding or "").strip().lower()
        if not raw or not enc:
            return raw
        if "gzip" in enc:
            try:
                return gzip.decompress(raw)
            except OSError:
                return raw
        if "deflate" in enc:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                try:
                    return zlib.decompress(raw, -zlib.MAX_WBITS)
                except zlib.error:
                    return raw
        return raw

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        timeout: float | None = None,
    ) -> HTTPResponse:
        merged_headers = dict(self.default_headers)
        if headers:
            merged_headers.update({k: v for k, v in headers.items() if v is not None})

        payload_bytes: bytes | None = None
        if json_body is not None:
            payload_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            merged_headers.setdefault("Content-Type", "application/json")

        eff_timeout = self.timeout if timeout is None else float(timeout)
        last_exc: Exception | None = None

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=payload_bytes,
                headers=merged_headers,
                method=method.upper(),
            )
            try:
                with self._opener.open(req, timeout=eff_timeout) as resp:
                    hdrs = {k: v for k, v in resp.headers.items()}
                    raw = resp.read()
                    body = self._decode_body(raw, hdrs.get("Content-Encoding", ""))
                    return HTTPResponse(
                        status_code=int(resp.status),
                        headers=hdrs,
                        body=body,
                        url=resp.geturl(),
                    )
            except urllib.error.HTTPError as exc:
                hdrs = {k: v for k, v in (exc.headers.items() if exc.headers else [])}
                try:
                    raw = exc.read()
                except Exception:
                    raw = b""
                body = self._decode_body(raw, hdrs.get("Content-Encoding", ""))
                status = int(exc.code)
                if status in (502, 503, 504) and attempt < self.max_retries:
                    time.sleep(self.backoff_factor * (2**attempt))
                    continue
                return HTTPResponse(status_code=status, headers=hdrs, body=body, url=url)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(self.backoff_factor * (2**attempt))
                    continue
                raise RossmannNetworkError(f"Błąd sieci podczas {method.upper()} {url}: {exc}") from exc

        raise RossmannNetworkError(f"Błąd sieci podczas {method.upper()} {url}: {last_exc}")

    def close(self) -> None:
        return None
