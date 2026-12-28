"""Google Calendar API v3 (OAuth2 + Service Account R/W) and Multi-Calendar Resolver.

Zero third-party Python dependencies:
- OAuth2 (multi-account: Przemek personal, Przemek work, Marta, etc.) via stdlib `urllib.request`
- Service Account JWT RS256 (zero 7-day OAuth expiry for shared/personal Google Calendars) via `/usr/bin/openssl`
- Strict scope & privacy enforcement: prevents writing to read-only/ICS calendars or another resident's private vault.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .connectors import CalendarEvent
from .egress import sanitize_untrusted

log = logging.getLogger("alfred.calendar_service")

GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
GOOGLE_SCOPE_RW = "https://www.googleapis.com/auth/calendar"
GOOGLE_SCOPE_RO = "https://www.googleapis.com/auth/calendar.readonly"
DEFAULT_OAUTH_REDIRECT_URI = "http://localhost:8090/api/calendars/google/oauth/callback"

CALENDAR_CATEGORY_LABELS: dict[str, str] = {
    "shared": "Wspólny (Przemek & Marta)",
    "private": "Prywatny (sejf osobisty)",
    "work": "Służbowy / Praca",
    "family": "Rodzinny / Przedszkole",
}


def _fold(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomp = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch))


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def extract_oauth_code_from_input(raw: str) -> str:
    """Extract OAuth2 `code` whether the user pasted the raw code OR the entire redirected callback URL."""
    s = (raw or "").strip()
    if not s:
        return ""
    if "://" in s or "code=" in s:
        parsed = urllib.parse.urlparse(s if "://" in s else f"http://localhost/?{s.lstrip('?')}")
        qs = urllib.parse.parse_qs(parsed.query)
        code_vals = qs.get("code") or []
        if code_vals and code_vals[0].strip():
            return code_vals[0].strip()
    return s


def parse_google_oauth_client_json(raw_json: str) -> dict[str, str]:
    """Parse Google Cloud Console OAuth client credentials JSON (`installed`, `web`, or flat dict)."""
    try:
        data = json.loads(raw_json or "{}")
    except ValueError as exc:
        raise ValueError(f"Niepoprawny JSON danych klienta Google OAuth2: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON klienta Google OAuth2 musi być obiektem")
    node = data.get("installed") or data.get("web") or data
    if not isinstance(node, dict):
        raise ValueError("Brak sekcji 'installed' lub 'web' w JSON klienta Google")
    cid = str(node.get("client_id") or "").strip()
    csec = str(node.get("client_secret") or "").strip()
    if not cid or not csec:
        raise ValueError("Wymagane są pola 'client_id' oraz 'client_secret'")
    uris = node.get("redirect_uris")
    redir = ""
    if isinstance(uris, list) and uris:
        redir = str(uris[0] or "").strip()
    elif isinstance(node.get("redirect_uri"), str):
        redir = str(node.get("redirect_uri") or "").strip()
    return {
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redir or DEFAULT_OAUTH_REDIRECT_URI,
    }


def parse_google_service_account_json(raw_json: str) -> dict[str, str]:
    """Parse and validate Google Cloud Service Account JSON key."""
    try:
        data = json.loads(raw_json or "{}")
    except ValueError as exc:
        raise ValueError(f"Niepoprawny JSON klucza Service Account: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Klucz Service Account musi być obiektem JSON")
    email = str(data.get("client_email") or "").strip()
    pkey = str(data.get("private_key") or "").strip()
    token_uri = str(data.get("token_uri") or GOOGLE_OAUTH_TOKEN_URL).strip()
    project_id = str(data.get("project_id") or "").strip()
    if not email or "@" not in email:
        raise ValueError("Brak poprawnego pola 'client_email' w kluczu Service Account")
    if "BEGIN PRIVATE KEY" not in pkey and "BEGIN RSA PRIVATE KEY" not in pkey:
        raise ValueError("Brak poprawnego klucza prywatnego PEM ('private_key') w JSON Service Account")
    return {
        "client_email": email,
        "private_key": pkey,
        "token_uri": token_uri,
        "project_id": project_id,
    }


def build_google_oauth_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    read_write: bool = True,
) -> str:
    """Build the Google OAuth2 consent URL requesting offline refresh token for Google Calendar API."""
    params = {
        "client_id": client_id.strip(),
        "redirect_uri": (redirect_uri or DEFAULT_OAUTH_REDIRECT_URI).strip(),
        "response_type": "code",
        "scope": GOOGLE_SCOPE_RW if read_write else GOOGLE_SCOPE_RO,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_OAUTH_AUTH_URL}?{urllib.parse.urlencode(params)}"


def sign_google_service_account_jwt(
    *,
    client_email: str,
    private_key_pem: str,
    scope: str = GOOGLE_SCOPE_RW,
    token_uri: str = GOOGLE_OAUTH_TOKEN_URL,
    lifetime_s: int = 3600,
) -> str:
    """Sign a Google OAuth2 RS256 JWT assertion using local `/usr/bin/openssl` (zero extra Python deps)."""
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": client_email.strip(),
        "scope": scope,
        "aud": token_uri or GOOGLE_OAUTH_TOKEN_URL,
        "iat": now,
        "exp": now + max(300, min(3600, int(lifetime_s))),
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode('utf-8'))}"
    ).encode("ascii")

    key_fd, key_path = tempfile.mkstemp(prefix="alfred_gsa_", suffix=".pem")
    try:
        os.chmod(key_path, 0o600)
        with os.fdopen(key_fd, "w", encoding="utf-8") as fh:
            fh.write(private_key_pem)
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Podpis JWT Service Account (openssl) nie powiódł się: {err[:240]}")
        sig_b64 = _b64url(proc.stdout)
        return f"{signing_input.decode('ascii')}.{sig_b64}"
    finally:
        try:
            os.unlink(key_path)
        except OSError:
            pass


def parse_event_datetime(
    raw: str | dt.datetime,
    *,
    timezone_name: str = "Europe/Warsaw",
) -> tuple[dt.datetime, bool]:
    """Parse ISO-8601 date/datetime string into `(tz-aware datetime, is_all_day)`."""
    tz = ZoneInfo(timezone_name or "Europe/Warsaw")
    if isinstance(raw, dt.datetime):
        if raw.tzinfo is None:
            return raw.replace(tzinfo=tz), False
        return raw.astimezone(tz), False
    s = (raw or "").strip()
    if not s:
        raise ValueError("Wymagana jest data rozpoczęcia wydarzenia (np. 2026-12-28T15:00)")
    # Date-only -> all-day
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        d = dt.date.fromisoformat(s)
        return dt.datetime(d.year, d.month, d.day, 0, 0, tzinfo=tz), True
    norm = s.replace(" ", "T")
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(norm)
    except ValueError as exc:
        raise ValueError(f"Niepoprawny format daty/godziny '{s}' (oczekiwano ISO: YYYY-MM-DDTHH:MM)") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    else:
        parsed = parsed.astimezone(tz)
    return parsed, False


def _parse_google_event_dt(node: Mapping[str, Any] | None, *, fallback_tz: str = "Europe/Warsaw") -> tuple[dt.datetime | None, bool]:
    if not isinstance(node, Mapping):
        return None, False
    dt_str = str(node.get("dateTime") or "").strip()
    if dt_str:
        norm = dt_str[:-1] + "+00:00" if dt_str.endswith("Z") else dt_str
        try:
            parsed = dt.datetime.fromisoformat(norm)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(ZoneInfo(fallback_tz)).replace(tzinfo=None)
            return parsed, False
        except ValueError:
            return None, False
    d_str = str(node.get("date") or "").strip()
    if d_str:
        try:
            d = dt.date.fromisoformat(d_str)
            return dt.datetime(d.year, d.month, d.day, 0, 0), True
        except ValueError:
            return None, True
    return None, False


def resolve_target_write_calendar(
    sources: Sequence[Mapping[str, Any]],
    *,
    calendar_id: int | None = None,
    target_hint: str = "",
    requester_id: str = "przemek",
    allowed_scopes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Select an authorized R/W Google Calendar from configured `calendar_sources`.

    Enforces strict privacy boundaries:
    - Never returns an ICS or `read_only` calendar.
    - Never writes to another resident's `PRIVATE:*` vault calendar outside `allowed_scopes`.
    """
    req_low = (requester_id or "przemek").strip().lower()
    if allowed_scopes is not None:
        scope_set = {str(s) for s in allowed_scopes if s}
    else:
        scope_set = {"HOUSEHOLD"}
        if req_low in ("przemek", "marta"):
            scope_set.add(f"PRIVATE:{req_low}")

    all_enabled = [dict(s) for s in sources if s.get("enabled", True)]

    if calendar_id is not None:
        found = next((s for s in all_enabled if int(s.get("calendar_id") or 0) == int(calendar_id)), None)
        if found is None:
            raise ValueError(f"Nie znaleziono aktywnego kalendarza #{calendar_id}")
        if str(found.get("source_type") or "") != "google" or str(found.get("access_mode") or "") != "read_write":
            raise ValueError(f"Kalendarz „{found.get('name')}” jest tylko do odczytu (wymagany Google Calendar R/W)")
        if str(found.get("scope") or "HOUSEHOLD") not in scope_set:
            raise PermissionError(f"Brak uprawnień zapisu do prywatnego kalendarza „{found.get('name')}” ({found.get('scope')})")
        return found

    rw_allowed = [
        s
        for s in all_enabled
        if str(s.get("source_type") or "") == "google"
        and str(s.get("access_mode") or "") == "read_write"
        and str(s.get("scope") or "HOUSEHOLD") in scope_set
    ]
    if not rw_allowed:
        raise ValueError(
            "Brak podpiętego kalendarza Google w trybie odczyt/zapis (R/W) dostępnego w tym kontekście. "
            "Dodaj konto Google i kalendarz R/W w zakładce Źródła i Integracje → Kalendarze."
        )

    hint = _fold(target_hint)
    if hint:
        # 1. Exact or substring match against calendar name
        for s in rw_allowed:
            nm = _fold(str(s.get("name") or ""))
            if nm and (hint == nm or hint in nm or nm in hint):
                return s
        # 2. Semantic Polish category aliases
        if any(k in hint for k in ("sluzbow", "praca", "pracow", "work", "firmow", "biurow")):
            work_cals = [s for s in rw_allowed if str(s.get("category") or "") == "work"]
            if work_cals:
                return work_cals[0]
            raise PermissionError(
                "Brak dostępu do zapisu w kalendarzu służbowym w bieżącym trybie (wymagany prywatny kanał lub skonfigurowany kalendarz R/W)."
            )
        if any(k in hint for k in ("wspoln", "marta", "rodzin", "domow", "przedszkol", "household", "shared", "razem", "nasz")):
            sh_cals = [
                s
                for s in rw_allowed
                if str(s.get("scope") or "") == "HOUSEHOLD" or str(s.get("category") or "") in ("shared", "family")
            ]
            if sh_cals:
                return sorted(sh_cals, key=lambda x: (not bool(x.get("is_default_write")), int(x.get("calendar_id") or 0)))[0]
        if any(k in hint for k in ("prywatn", "osobist", "moj", "moim", "mojego", "private", "przemk", "sejf")):
            priv_scope = f"PRIVATE:{req_low}"
            priv_cals = [
                s
                for s in rw_allowed
                if str(s.get("scope") or "") == priv_scope or str(s.get("category") or "") == "private"
            ]
            if priv_cals:
                return sorted(priv_cals, key=lambda x: (not bool(x.get("is_default_write")), int(x.get("calendar_id") or 0)))[0]
            raise PermissionError(
                "Nie mogę zapisać prywatnego wydarzenia w trybie publicznym lub bez uprawnionego prywatnego kalendarza R/W — wyślij prośbę przez prywatny Signal 1:1."
            )

    # Default priority:
    # 1. Explicit default_write on HOUSEHOLD (shared with Marta)
    # 2. Explicit default_write on requester's PRIVATE:<req>
    # 3. Any HOUSEHOLD shared R/W calendar
    # 4. First available allowed R/W calendar
    for s in rw_allowed:
        if s.get("is_default_write") and str(s.get("scope") or "") == "HOUSEHOLD":
            return s
    for s in rw_allowed:
        if s.get("is_default_write"):
            return s
    for s in rw_allowed:
        if str(s.get("scope") or "") == "HOUSEHOLD":
            return s
    return rw_allowed[0]


class GoogleCalendarClient:
    """Pure-stdlib Google Calendar API v3 client supporting OAuth2 refresh & Service Account JWT."""

    def __init__(
        self,
        *,
        timeout: int = 15,
        http_request: Callable[[urllib.request.Request, int], tuple[int, bytes]] | None = None,
    ) -> None:
        self.timeout = max(5, int(timeout))
        self._http_request = http_request or self._default_http_request

    @staticmethod
    def _default_http_request(req: urllib.request.Request, timeout: int) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(resp.status), resp.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            err_body = exc.read(4096).decode("utf-8", errors="replace")
            msg = err_body
            try:
                parsed = json.loads(err_body)
                if isinstance(parsed, dict):
                    err_obj = parsed.get("error")
                    if isinstance(err_obj, dict) and err_obj.get("message"):
                        msg = str(err_obj["message"])
                    elif parsed.get("error_description"):
                        msg = str(parsed["error_description"])
                    elif isinstance(err_obj, str):
                        msg = err_obj
            except Exception:
                pass
            raise RuntimeError(f"Google API HTTP {exc.code}: {msg[:260]}") from exc

    def _json_request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        form_body: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        hdrs = dict(headers or {})
        data: bytes | None = None
        if json_body is not None:
            hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        elif form_body is not None:
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
            data = urllib.parse.urlencode(form_body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        status, raw = self._http_request(req, self.timeout)
        if status == 204 or not raw:
            return {"ok": True, "status": status}
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except ValueError:
            return {"raw": raw.decode("utf-8", errors="replace")}

    def exchange_oauth_code(
        self,
        *,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        clean_code = extract_oauth_code_from_input(code)
        if not clean_code:
            raise ValueError("Wklej kod autoryzacji lub pełny adres URL przekierowania z Google")
        tok = self._json_request(
            GOOGLE_OAUTH_TOKEN_URL,
            method="POST",
            form_body={
                "code": clean_code,
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "redirect_uri": (redirect_uri or DEFAULT_OAUTH_REDIRECT_URI).strip(),
                "grant_type": "authorization_code",
            },
        )
        access_token = str(tok.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Google nie zwrócił access_token — sprawdź kod autoryzacji i Redirect URI")
        expires_in = int(tok.get("expires_in") or 3600)
        out: dict[str, Any] = {
            "access_token": access_token,
            "token_expiry": int(time.time()) + max(60, expires_in),
            "token_scope": str(tok.get("scope") or ""),
        }
        if tok.get("refresh_token"):
            out["refresh_token"] = str(tok["refresh_token"]).strip()
        return out

    def refresh_oauth_token(
        self,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str,
    ) -> dict[str, Any]:
        if not refresh_token:
            raise RuntimeError("Brak refresh_token — ponów autoryzację konta Google")
        tok = self._json_request(
            GOOGLE_OAUTH_TOKEN_URL,
            method="POST",
            form_body={
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "refresh_token": refresh_token.strip(),
                "grant_type": "refresh_token",
            },
        )
        access_token = str(tok.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Nie udało się odświeżyć tokenu Google OAuth2")
        expires_in = int(tok.get("expires_in") or 3600)
        return {
            "access_token": access_token,
            "token_expiry": int(time.time()) + max(60, expires_in),
        }

    def fetch_service_account_token(
        self,
        *,
        client_email: str,
        private_key: str,
        token_uri: str = GOOGLE_OAUTH_TOKEN_URL,
        read_write: bool = True,
    ) -> dict[str, Any]:
        assertion = sign_google_service_account_jwt(
            client_email=client_email,
            private_key_pem=private_key,
            scope=GOOGLE_SCOPE_RW if read_write else GOOGLE_SCOPE_RO,
            token_uri=token_uri or GOOGLE_OAUTH_TOKEN_URL,
        )
        tok = self._json_request(
            token_uri or GOOGLE_OAUTH_TOKEN_URL,
            method="POST",
            form_body={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        access_token = str(tok.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Google nie zwrócił tokenu dostępu dla konta Service Account")
        expires_in = int(tok.get("expires_in") or 3600)
        return {
            "access_token": access_token,
            "token_expiry": int(time.time()) + max(60, expires_in),
        }

    def ensure_access_token(self, pg: Any, account_id: int, *, force_refresh: bool = False) -> str:
        acc = pg.get_calendar_account(int(account_id), include_secrets=True)
        if acc is None:
            raise ValueError(f"Nie znaleziono konta Google #{account_id}")
        creds = dict(acc.get("credentials") or {})
        now_ts = int(time.time())
        cached_tok = str(creds.get("access_token") or "").strip()
        expiry = int(creds.get("token_expiry") or 0)
        if not force_refresh and cached_tok and expiry > now_ts + 90:
            return cached_tok

        auth_type = str(acc.get("auth_type") or "oauth2")
        try:
            if auth_type == "service_account":
                fresh = self.fetch_service_account_token(
                    client_email=str(creds.get("client_email") or ""),
                    private_key=str(creds.get("private_key") or ""),
                    token_uri=str(creds.get("token_uri") or GOOGLE_OAUTH_TOKEN_URL),
                    read_write=bool(creds.get("read_write", True)),
                )
            else:
                fresh = self.refresh_oauth_token(
                    client_id=str(creds.get("client_id") or ""),
                    client_secret=str(creds.get("client_secret") or ""),
                    refresh_token=str(creds.get("refresh_token") or ""),
                )
            pg.update_calendar_account_tokens(int(account_id), credentials=fresh, status="connected", last_error="")
            return str(fresh["access_token"])
        except Exception as exc:
            try:
                pg.update_calendar_account_tokens(int(account_id), credentials={}, status="error", last_error=str(exc))
            except Exception:
                pass
            raise

    def list_remote_calendars(self, pg: Any, account_id: int) -> list[dict[str, Any]]:
        token = self.ensure_access_token(pg, int(account_id))
        data = self._json_request(
            f"{GOOGLE_CALENDAR_API_BASE}/users/me/calendarList?minAccessRole=freeBusyReader&showHidden=false",
            method="GET",
            headers={"Authorization": f"Bearer {token}"},
        )
        items = data.get("items") if isinstance(data.get("items"), list) else []
        out: list[dict[str, Any]] = []
        primary_email = ""
        for item in items:
            if not isinstance(item, dict):
                continue
            gid = str(item.get("id") or "").strip()
            if not gid:
                continue
            role = str(item.get("accessRole") or "reader").strip()
            is_primary = bool(item.get("primary", False))
            if is_primary and "@" in gid:
                primary_email = gid
            out.append(
                {
                    "google_calendar_id": gid,
                    "summary": sanitize_untrusted(str(item.get("summaryOverride") or item.get("summary") or gid)).strip(),
                    "description": sanitize_untrusted(str(item.get("description") or "")).strip()[:200],
                    "primary": is_primary,
                    "access_role": role,
                    "can_write": role in ("owner", "writer"),
                    "background_color": str(item.get("backgroundColor") or "#3b82f6"),
                    "timezone": str(item.get("timeZone") or "Europe/Warsaw"),
                }
            )
        if primary_email:
            try:
                pg.update_calendar_account_tokens(int(account_id), credentials={}, email=primary_email, status="connected", last_error="")
            except Exception:
                pass
        return out

    def list_events(
        self,
        pg: Any,
        calendar_source: Mapping[str, Any],
        *,
        time_min: dt.datetime,
        time_max: dt.datetime,
        max_results: int = 120,
    ) -> list[CalendarEvent]:
        account_id = calendar_source.get("account_id")
        if account_id is None:
            return []
        gcal_id = str(calendar_source.get("google_calendar_id") or "primary").strip()
        tz_name = str(calendar_source.get("timezone") or "Europe/Warsaw").strip() or "Europe/Warsaw"
        tz = ZoneInfo(tz_name)
        tmin = time_min.replace(tzinfo=tz) if time_min.tzinfo is None else time_min.astimezone(tz)
        tmax = time_max.replace(tzinfo=tz) if time_max.tzinfo is None else time_max.astimezone(tz)

        token = self.ensure_access_token(pg, int(account_id))
        qs = urllib.parse.urlencode(
            {
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": tmin.isoformat(),
                "timeMax": tmax.isoformat(),
                "maxResults": str(max(1, min(250, int(max_results)))),
            }
        )
        cal_enc = urllib.parse.quote(gcal_id, safe="")
        data = self._json_request(
            f"{GOOGLE_CALENDAR_API_BASE}/calendars/{cal_enc}/events?{qs}",
            method="GET",
            headers={"Authorization": f"Bearer {token}"},
        )
        items = data.get("items") if isinstance(data.get("items"), list) else []
        is_wb = bool(calendar_source.get("is_work_busy", False))
        owner = str(calendar_source.get("owner_id") or "household")
        scope = str(calendar_source.get("scope") or "HOUSEHOLD")
        cid = int(calendar_source["calendar_id"]) if calendar_source.get("calendar_id") is not None else None
        cname = str(calendar_source.get("name") or gcal_id)
        cat = str(calendar_source.get("category") or "shared")
        col = str(calendar_source.get("color") or "#3b82f6")

        events: list[CalendarEvent] = []
        for it in items:
            if not isinstance(it, dict) or str(it.get("status") or "") == "cancelled":
                continue
            start_dt, all_day = _parse_google_event_dt(it.get("start"), fallback_tz=tz_name)
            end_dt, _ = _parse_google_event_dt(it.get("end"), fallback_tz=tz_name)
            if start_dt is None:
                continue
            raw_sum = sanitize_untrusted(str(it.get("summary") or "(bez tytułu)")).strip()
            summary = "Spotkanie służbowe (zajęty termin)" if is_wb else raw_sum
            gid = str(it.get("id") or "").strip()
            raw_atts = it.get("attendees") if isinstance(it.get("attendees"), list) else []
            att_tuple = (
                ()
                if is_wb
                else tuple(
                    sanitize_untrusted(
                        f"{a.get('displayName') or ''} {a.get('email') or ''}".strip()
                    )[:140]
                    for a in raw_atts[:12]
                    if isinstance(a, dict) and (a.get("displayName") or a.get("email"))
                )
            )
            org_obj = it.get("organizer") if isinstance(it.get("organizer"), dict) else {}
            org_str = (
                ""
                if is_wb
                else sanitize_untrusted(f"{org_obj.get('displayName') or ''} {org_obj.get('email') or ''}".strip())[:160]
            )
            events.append(
                CalendarEvent(
                    start=start_dt,
                    end=end_dt,
                    summary=summary,
                    location="" if is_wb else sanitize_untrusted(str(it.get("location") or "")).strip(),
                    uid=f"gcal:{cid or gcal_id}:{gid or start_dt.isoformat()}",
                    description="" if is_wb else sanitize_untrusted(str(it.get("description") or "")).strip()[:400],
                    owner=owner,
                    scope=scope,
                    is_work_busy=is_wb,
                    calendar_id=cid,
                    calendar_name=cname,
                    category=cat,
                    source_type="google",
                    google_event_id=gid,
                    html_link=str(it.get("htmlLink") or ""),
                    all_day=all_day,
                    color=col,
                    attendees=att_tuple,
                    organizer=org_str,
                )
            )
        events.sort(key=lambda e: e.start)
        return events

    def create_event(
        self,
        pg: Any,
        calendar_source: Mapping[str, Any],
        *,
        title: str,
        start: str | dt.datetime,
        end: str | dt.datetime | None = None,
        duration_minutes: int = 60,
        location: str = "",
        description: str = "",
        all_day: bool = False,
        attendees: Sequence[str] = (),
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Tytuł wydarzenia nie może być pusty")
        account_id = calendar_source.get("account_id")
        if account_id is None:
            raise ValueError("Brak powiązanego konta Google dla tego kalendarza")
        if str(calendar_source.get("access_mode") or "read_only") != "read_write":
            raise ValueError(f"Kalendarz „{calendar_source.get('name')}” jest ustawiony jako tylko do odczytu")

        tz_name = str(calendar_source.get("timezone") or "Europe/Warsaw").strip() or "Europe/Warsaw"
        start_dt, inferred_all_day = parse_event_datetime(start, timezone_name=tz_name)
        is_all_day = bool(all_day or inferred_all_day)

        if end is not None and str(end).strip() != "":
            end_dt, _ = parse_event_datetime(end, timezone_name=tz_name)
            if is_all_day and end_dt.date() <= start_dt.date():
                end_dt = start_dt + dt.timedelta(days=1)
            elif not is_all_day and end_dt <= start_dt:
                end_dt = start_dt + dt.timedelta(minutes=max(15, int(duration_minutes or 60)))
        else:
            if is_all_day:
                end_dt = start_dt + dt.timedelta(days=1)
            else:
                end_dt = start_dt + dt.timedelta(minutes=max(15, min(1440, int(duration_minutes or 60))))

        payload: dict[str, Any] = {"summary": clean_title[:200]}
        if is_all_day:
            payload["start"] = {"date": start_dt.date().isoformat()}
            payload["end"] = {"date": end_dt.date().isoformat()}
        else:
            payload["start"] = {"dateTime": start_dt.isoformat(), "timeZone": tz_name}
            payload["end"] = {"dateTime": end_dt.isoformat(), "timeZone": tz_name}
        if (location or "").strip():
            payload["location"] = location.strip()[:300]
        if (description or "").strip():
            payload["description"] = description.strip()[:2000]
        clean_att = [{"email": str(a).strip()} for a in (attendees or ()) if str(a).strip() and "@" in str(a)]
        if clean_att:
            payload["attendees"] = clean_att

        gcal_id = str(calendar_source.get("google_calendar_id") or "primary").strip()
        cal_enc = urllib.parse.quote(gcal_id, safe="")
        token = self.ensure_access_token(pg, int(account_id))
        created = self._json_request(
            f"{GOOGLE_CALENDAR_API_BASE}/calendars/{cal_enc}/events",
            method="POST",
            headers={"Authorization": f"Bearer {token}"},
            json_body=payload,
        )
        return {
            "ok": True,
            "google_event_id": str(created.get("id") or ""),
            "html_link": str(created.get("htmlLink") or ""),
            "title": str(created.get("summary") or clean_title),
            "start": start_dt.date().isoformat() if is_all_day else start_dt.isoformat(),
            "end": end_dt.date().isoformat() if is_all_day else end_dt.isoformat(),
            "all_day": is_all_day,
            "location": str(created.get("location") or location or ""),
            "calendar_id": int(calendar_source["calendar_id"]) if calendar_source.get("calendar_id") is not None else None,
            "calendar_name": str(calendar_source.get("name") or gcal_id),
            "category": str(calendar_source.get("category") or "shared"),
            "scope": str(calendar_source.get("scope") or "HOUSEHOLD"),
        }

    def delete_event(
        self,
        pg: Any,
        calendar_source: Mapping[str, Any],
        google_event_id: str,
    ) -> dict[str, Any]:
        ev_id = (google_event_id or "").strip()
        if not ev_id:
            raise ValueError("Wymagane ID wydarzenia Google (google_event_id)")
        account_id = calendar_source.get("account_id")
        if account_id is None:
            raise ValueError("Brak powiązanego konta Google")
        if str(calendar_source.get("access_mode") or "read_only") != "read_write":
            raise ValueError(f"Kalendarz „{calendar_source.get('name')}” jest tylko do odczytu")
        gcal_id = str(calendar_source.get("google_calendar_id") or "primary").strip()
        cal_enc = urllib.parse.quote(gcal_id, safe="")
        ev_enc = urllib.parse.quote(ev_id, safe="")
        token = self.ensure_access_token(pg, int(account_id))
        self._json_request(
            f"{GOOGLE_CALENDAR_API_BASE}/calendars/{cal_enc}/events/{ev_enc}",
            method="DELETE",
            headers={"Authorization": f"Bearer {token}"},
        )
        return {"ok": True, "deleted_event_id": ev_id, "calendar_id": calendar_source.get("calendar_id")}
