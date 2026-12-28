"""Household Resident PIN Authentication & 7-Day Signed Cookie Sessions for Alfred Admin UI.

Design invariants:
- Only adult household residents (`HouseholdConfig.adults`) with a configured PIN can sign in.
- PINs and session lifetime live in `.env` (`ALFRED_ADMIN_PINS`, `ALFRED_ADMIN_SESSION_DAYS`,
  `ALFRED_ADMIN_SESSION_SECRET`, `ALFRED_ADMIN_AUTH_ENABLED`) so changing them never requires code edits.
- Signed stateless HMAC-SHA256 cookies (`alfred_admin_session`) survive container restarts automatically
  and self-invalidate immediately if a resident's PIN changes (via a short PIN fingerprint embedded in token).
- Constant-time PIN verification (`hmac.compare_digest`) + per-(IP, resident) brute-force throttle.
- Backward-compatible with automated unit tests: when `ALFRED_ADMIN_PINS` is empty and
  `ALFRED_ADMIN_AUTH_ENABLED` is not explicitly `"1"`, authentication stays bypassed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Mapping

from .household import HouseholdConfig, _read_env_value, get_household_config

SESSION_COOKIE_NAME = "alfred_admin_session"
DEFAULT_SESSION_DAYS = 7
MAX_SESSION_DAYS = 90
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60

_PBKDF2_PREFIX = "pbkdf2_sha256$"


def hash_pin(pin: str, *, salt: str | None = None, iterations: int = 120_000) -> str:
    """Create a salted PBKDF2-SHA256 PIN hash suitable for `.env` storage."""
    clean = (pin or "").strip()
    if not clean:
        raise ValueError("PIN nie może być pusty")
    s = salt or secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), s.encode("utf-8"), int(iterations))
    return f"{_PBKDF2_PREFIX}{int(iterations)}${s}${dk.hex()}"


def verify_pin_value(candidate: str, stored: str) -> bool:
    """Verify a submitted PIN against either a plaintext PIN or a PBKDF2-SHA256 hash in `.env`."""
    cand = (candidate or "").strip()
    ref = (stored or "").strip()
    if not cand or not ref:
        return False
    if ref.startswith(_PBKDF2_PREFIX):
        parts = ref[len(_PBKDF2_PREFIX) :].split("$")
        if len(parts) != 3:
            return False
        try:
            iters = int(parts[0])
            salt_s, expected_hex = parts[1], parts[2]
        except ValueError:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", cand.encode("utf-8"), salt_s.encode("utf-8"), iters).hex()
        return hmac.compare_digest(dk, expected_hex)
    return hmac.compare_digest(cand, ref)


def parse_pins_spec(raw: str | None) -> dict[str, str]:
    """Parse `ALFRED_ADMIN_PINS` like `przemek:1234,marta:5678` into `{resident_id: pin_or_hash}`."""
    out: dict[str, str] = {}
    for entry in re.split(r"[,;\n]+", (raw or "").strip()):
        e = entry.strip()
        if not e or ":" not in e:
            continue
        rid, _, pin_val = e.partition(":")
        rid_clean = re.sub(r"[^a-z0-9_]+", "", rid.strip().lower())
        pin_clean = pin_val.strip()
        if rid_clean and pin_clean:
            out[rid_clean] = pin_clean
    return out


class AdminAuthManager:
    """Manages resident PIN login, 7-day signed cookie sessions, and rate-limited validation."""

    def __init__(self, *, env_file: Path | None = None) -> None:
        self.env_file = env_file
        self._lock = threading.Lock()
        self._failures: dict[tuple[str, str], list[float]] = {}
        self._ephemeral_secret = secrets.token_hex(32)

    def _env(self, key: str) -> str:
        return _read_env_value(key, env_file=self.env_file)

    def session_days(self) -> int:
        raw = self._env("ALFRED_ADMIN_SESSION_DAYS")
        if not raw:
            return DEFAULT_SESSION_DAYS
        try:
            return max(1, min(int(raw), MAX_SESSION_DAYS))
        except ValueError:
            return DEFAULT_SESSION_DAYS

    def session_max_age_seconds(self) -> int:
        return self.session_days() * 86400

    def pins_map(self) -> dict[str, str]:
        return parse_pins_spec(self._env("ALFRED_ADMIN_PINS"))

    def is_enabled(self) -> bool:
        raw_flag = self._env("ALFRED_ADMIN_AUTH_ENABLED").strip().lower()
        if raw_flag in ("0", "false", "no", "off"):
            return False
        pins = self.pins_map()
        if raw_flag in ("1", "true", "yes", "on"):
            return True
        return bool(pins)

    def _signing_secret(self) -> bytes:
        explicit = self._env("ALFRED_ADMIN_SESSION_SECRET")
        if explicit:
            return explicit.encode("utf-8")
        # Derive a stable restart-safe signing key from ALFRED_ADMIN_PINS + DB/host salt when explicit secret omitted
        pins_raw = self._env("ALFRED_ADMIN_PINS")
        if pins_raw:
            seed = f"alfred-admin-session-v1:{pins_raw}:{os.environ.get('POSTGRES_PASSWORD', 'local')}".encode("utf-8")
            return hashlib.sha256(seed).digest()
        return self._ephemeral_secret.encode("utf-8")

    @staticmethod
    def _pin_fingerprint(stored_pin: str) -> str:
        return hashlib.sha256(f"pin-fp:{stored_pin}".encode("utf-8")).hexdigest()[:12]

    def _allowed_residents(self, household: HouseholdConfig | None = None) -> list[dict[str, Any]]:
        hh = household or get_household_config(env_file=self.env_file)
        pins = self.pins_map()
        out: list[dict[str, Any]] = []
        for m in hh.adults:
            out.append(
                {
                    "id": m.member_id,
                    "display_name": m.display_name,
                    "initials": m.initials,
                    "color": m.color,
                    "vault_scope": m.vault_scope,
                    "solo_mode": m.solo_mode,
                    "has_pin": m.member_id in pins,
                }
            )
        return out

    def _check_rate_limit(self, client_ip: str, resident_id: str) -> int:
        """Return remaining lockout seconds (0 if allowed)."""
        now = time.time()
        key = (client_ip or "local", resident_id)
        with self._lock:
            stamps = [t for t in self._failures.get(key, []) if (now - t) < LOCKOUT_SECONDS]
            self._failures[key] = stamps
            if len(stamps) >= MAX_FAILED_ATTEMPTS:
                oldest = stamps[0]
                return max(1, int(LOCKOUT_SECONDS - (now - oldest)))
        return 0

    def _record_failure(self, client_ip: str, resident_id: str) -> None:
        now = time.time()
        key = (client_ip or "local", resident_id)
        with self._lock:
            stamps = [t for t in self._failures.get(key, []) if (now - t) < LOCKOUT_SECONDS]
            stamps.append(now)
            self._failures[key] = stamps

    def _clear_failures(self, client_ip: str, resident_id: str) -> None:
        with self._lock:
            self._failures.pop((client_ip or "local", resident_id), None)

    def create_session_token(
        self,
        resident_id: str,
        *,
        remember: bool = True,
        now_ts: float | None = None,
    ) -> tuple[str, int]:
        """Mint a signed session token for `resident_id` and return `(token, max_age_seconds)`."""
        rid = (resident_id or "").strip().lower()
        pins = self.pins_map()
        stored = pins.get(rid, "")
        now = int(now_ts if now_ts is not None else time.time())
        max_age = self.session_max_age_seconds() if remember else 12 * 3600
        payload = {
            "sub": rid,
            "iat": now,
            "exp": now + max_age,
            "fp": self._pin_fingerprint(stored),
            "rem": bool(remember),
        }
        raw_b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
        sig = hmac.new(self._signing_secret(), raw_b64.encode("ascii"), hashlib.sha256).hexdigest()[:40]
        return f"{raw_b64}.{sig}", max_age

    def verify_session_token(
        self,
        token: str | None,
        *,
        household: HouseholdConfig | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """Validate signed cookie token and return resident profile dict, or `None` if invalid/expired."""
        tok = (token or "").strip()
        if not tok or "." not in tok:
            return None
        raw_b64, _, sig = tok.partition(".")
        if not raw_b64 or not sig:
            return None
        expected = hmac.new(self._signing_secret(), raw_b64.encode("ascii"), hashlib.sha256).hexdigest()[:40]
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            pad = "=" * (-len(raw_b64) % 4)
            data = json.loads(base64.urlsafe_b64decode(raw_b64 + pad).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        now = int(now_ts if now_ts is not None else time.time())
        if int(data.get("exp") or 0) <= now:
            return None
        rid = str(data.get("sub") or "").strip().lower()
        hh = household or get_household_config(env_file=self.env_file)
        member = hh.get_member(rid)
        if member is None or not member.is_adult:
            return None
        pins = self.pins_map()
        if rid in pins:
            if not hmac.compare_digest(str(data.get("fp") or ""), self._pin_fingerprint(pins[rid])):
                return None
        elif self.is_enabled():
            return None
        return {
            **member.to_dict(),
            "iat": int(data.get("iat") or 0),
            "exp": int(data.get("exp") or 0),
            "remember": bool(data.get("rem", True)),
        }

    def authenticate(
        self,
        resident_id: str,
        pin: str,
        *,
        client_ip: str = "local",
        remember: bool = True,
        household: HouseholdConfig | None = None,
    ) -> tuple[dict[str, Any], str, int]:
        """Verify resident + PIN and return `(user_dict, cookie_token, max_age_seconds)`."""
        rid = (resident_id or "").strip().lower()
        hh = household or get_household_config(env_file=self.env_file)
        member = hh.get_member(rid)
        if member is None or not member.is_adult:
            raise PermissionError("Tylko uprawnieni domownicy mogą się zalogować do panelu Alfreda.")

        lock_s = self._check_rate_limit(client_ip, rid)
        if lock_s > 0:
            raise PermissionError(f"Zbyt wiele błędnych prób PIN — spróbuj ponownie za {lock_s} s.")

        pins = self.pins_map()
        stored = pins.get(rid)
        if not stored:
            raise PermissionError(
                f"Domownik {member.display_name} nie ma skonfigurowanego PIN-u w ALFRED_ADMIN_PINS (.env)."
            )
        if not verify_pin_value(pin, stored):
            self._record_failure(client_ip, rid)
            raise PermissionError("Nieprawidłowy PIN.")

        self._clear_failures(client_ip, rid)
        token, max_age = self.create_session_token(rid, remember=remember)
        user = {
            **member.to_dict(),
            "remember": bool(remember),
            "session_days": self.session_days(),
        }
        return user, token, max_age

    @staticmethod
    def extract_cookie_token(cookie_header: str | None) -> str | None:
        if not cookie_header:
            return None
        c = SimpleCookie()
        try:
            c.load(cookie_header)
        except Exception:
            return None
        morsel = c.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel is not None else None

    @staticmethod
    def build_set_cookie_header(token: str, *, max_age: int, secure: bool = False) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}={token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max(0, int(max_age))}",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    @staticmethod
    def build_clear_cookie_header(*, secure: bool = False) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}=",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            "Max-Age=0",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    def status_payload(
        self,
        *,
        cookie_header: str | None = None,
        household: HouseholdConfig | None = None,
    ) -> dict[str, Any]:
        hh = household or get_household_config(env_file=self.env_file)
        enabled = self.is_enabled()
        user = self.verify_session_token(self.extract_cookie_token(cookie_header), household=hh) if enabled else None
        if not enabled:
            # When auth is disabled (e.g. unit tests), expose primary adult as active context without gating
            prim = hh.get_member(hh.primary_adult_id)
            user = prim.to_dict() if prim else None
        return {
            "auth_enabled": enabled,
            "authenticated": (not enabled) or (user is not None),
            "session_days": self.session_days(),
            "user": user,
            "residents": self._allowed_residents(hh),
            "household": hh.to_api_dict(),
        }
