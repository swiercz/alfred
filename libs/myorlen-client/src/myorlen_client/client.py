"""Zero-dependency Python stdlib client for eBOK myORLEN (ebok.myorlen.pl)."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import http.cookiejar
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html import unescape
from typing import Any, Callable, Iterator, Mapping

from .exceptions import (
    MyOrlenAPIError,
    MyOrlenAuthError,
    MyOrlenMfaRequired,
    MyOrlenNetworkError,
)
from .models import (
    MyOrlenAgreement,
    MyOrlenInvoice,
    MyOrlenPayment,
    MyOrlenSession,
    parse_datetime,
)

DEFAULT_BASE_URL = "https://ebok.myorlen.pl"
API_VERSION = "3.0"
DEVICE_COOKIE_NAME = "pgnig-ebok-device-token"
DEFAULT_DEVICE_NAME = "Alfred Home Assistant"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_FORM_RE = re.compile(r'<form\b[^>]*action="([^"]+)"[^>]*>(.*?)</form>', re.I | re.S)
_INPUT_RE = re.compile(r'<input[^>]+name="([^"]+)"[^>]*>', re.I)
_VALUE_RE = re.compile(r'value="([^"]*)"', re.I)
_MFA_FIELDS = ("code", "otp", "totp", "smsCode", "mfa_code", "verificationCode")
_MFA_HINTS = ("otp", "totp", "sms", "kod", "weryfik", "uwierzyteln", "mfa", "jednoraz")
_LOGIN_FIELDS = {"username", "password", "credentialId"}

_AUTH_ERROR_MESSAGES: dict[int, str] = {
    1011: "Nieautoryzowane urządzenie — spróbuj zalogować się ponownie.",
    1015: "Nie znaleziono konta eBOK myORLEN dla podanego loginu.",
    1018: "Konto eBOK myORLEN nie zostało jeszcze aktywowane.",
    1025: "Konto tymczasowo zablokowane na 5 minut po zbyt wielu nieudanych próbach logowania.",
}


def stable_device_id(username: str) -> str:
    """Deterministic device id per account so eBOK recognizes the same client across syncs."""
    return hashlib.sha256(f"pgnig-ebok:{(username or '').strip().lower()}".encode("utf-8")).hexdigest()[:32]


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


def _parse_forms(html_text: str, base_url: str) -> list[tuple[str, dict[str, str]]]:
    forms: list[tuple[str, dict[str, str]]] = []
    for m in _FORM_RE.finditer(html_text or ""):
        action = urllib.parse.urljoin(base_url, unescape(m.group(1)))
        fields: dict[str, str] = {}
        for inp in _INPUT_RE.finditer(m.group(2)):
            tag, name = inp.group(0), inp.group(1)
            vm = _VALUE_RE.search(tag)
            fields[name] = unescape(vm.group(1)) if vm else ""
        forms.append((action, fields))
    return forms


def _find_mfa_form(html_text: str, base_url: str) -> tuple[str, dict[str, str], str] | None:
    low = (html_text or "").lower()
    if not any(h in low for h in _MFA_HINTS):
        return None
    for action, fields in _parse_forms(html_text, base_url):
        for fname in _MFA_FIELDS:
            if fname in fields:
                hidden = {k: v for k, v in fields.items() if k not in _LOGIN_FIELDS and k != fname}
                return action, hidden, fname
    return None


def _is_keycloak_url(url: str) -> bool:
    low = (url or "").lower()
    return any(p in low for p in ("login-actions", "openid-connect", "orlenid", "keycloak", "/realms/"))


class MyOrlenClient:
    """Zero-dependency HTTP client for eBOK myORLEN (`https://ebok.myorlen.pl`)."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        session: MyOrlenSession | None = None,
        timeout: float = 25.0,
        device_name: str = DEFAULT_DEVICE_NAME,
        request_delay_seconds: float = 0.15,
        on_session_update: Callable[[MyOrlenSession], None] | None = None,
    ) -> None:
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.session: MyOrlenSession = session or MyOrlenSession()
        self.timeout = float(timeout)
        self.device_name = device_name
        self.request_delay_seconds = max(0.0, float(request_delay_seconds))
        self.on_session_update = on_session_update
        self._cookie_jar = http.cookiejar.CookieJar()
        self._ssl_ctx = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self._ssl_ctx),
            urllib.request.HTTPCookieProcessor(self._cookie_jar),
        )
        if self.session.cookies:
            self._restore_cookies(self.session.cookies)
        if self.session.device_id:
            self._set_device_cookie(self.session.device_id)

    def __enter__(self) -> "MyOrlenClient":
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    @classmethod
    def from_session_dict(
        cls,
        data: Mapping[str, Any],
        *,
        base_url: str = DEFAULT_BASE_URL,
        on_session_update: Callable[[MyOrlenSession], None] | None = None,
    ) -> "MyOrlenClient":
        return cls(
            base_url=base_url,
            session=MyOrlenSession.from_dict(data),
            on_session_update=on_session_update,
        )

    def _set_device_cookie(self, dev_id: str) -> None:
        host = urllib.parse.urlparse(self.base_url).hostname or "ebok.myorlen.pl"
        c = http.cookiejar.Cookie(
            version=0,
            name=DEVICE_COOKIE_NAME,
            value=dev_id,
            port=None,
            port_specified=False,
            domain=host,
            domain_specified=True,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=True,
            expires=int(time.time()) + 365 * 86400,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
        self._cookie_jar.set_cookie(c)

    def _export_cookies(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for c in self._cookie_jar:
            if c.name == DEVICE_COOKIE_NAME or not c.domain:
                continue
            out.append({"name": c.name, "value": c.value or "", "domain": c.domain, "path": c.path or "/"})
        return out

    def _restore_cookies(self, cookies: list[dict[str, str]]) -> None:
        for item in cookies:
            name = str(item.get("name") or "").strip()
            domain = str(item.get("domain") or "").strip()
            if not name or not domain:
                continue
            c = http.cookiejar.Cookie(
                version=0,
                name=name,
                value=str(item.get("value") or ""),
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=True,
                domain_initial_dot=domain.startswith("."),
                path=str(item.get("path") or "/"),
                path_specified=True,
                secure=True,
                expires=None,
                discard=False,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
            self._cookie_jar.set_cookie(c)

    def _notify_session(self) -> None:
        self.session.cookies = self._export_cookies()
        if self.on_session_update is not None:
            self.on_session_update(self.session)

    def _raw_request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        form_data: Mapping[str, str] | None = None,
    ) -> tuple[int, str, dict[str, str], bytes]:
        hdrs: dict[str, str] = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate",
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/",
        }
        if headers:
            hdrs.update({k: v for k, v in headers.items() if v is not None})

        body_bytes: bytes | None = None
        if json_body is not None:
            body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif form_data is not None:
            body_bytes = urllib.parse.urlencode(form_data).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"

        req = urllib.request.Request(url, data=body_bytes, headers=hdrs, method=method.upper())
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                r_hdrs = {k: v for k, v in resp.headers.items()}
                raw = _decode_body(resp.read(), r_hdrs.get("Content-Encoding", ""))
                return int(resp.status), resp.geturl(), r_hdrs, raw
        except urllib.error.HTTPError as exc:
            r_hdrs = {k: v for k, v in (exc.headers.items() if exc.headers else [])}
            try:
                raw = _decode_body(exc.read(), r_hdrs.get("Content-Encoding", ""))
            except Exception:
                raw = b""
            return int(exc.code), str(getattr(exc, "url", url) or url), r_hdrs, raw
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MyOrlenNetworkError(f"Błąd połączenia z eBOK myORLEN ({url}): {exc}") from exc

    def _api_url(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        q = {k: str(v) for k, v in (params or {}).items() if v is not None and str(v) != ""}
        q["api-version"] = API_VERSION
        return f"{self.base_url}/{path.lstrip('/')}?{urllib.parse.urlencode(q)}"

    def _parse_json_envelope(self, raw: bytes, status: int, url: str) -> dict[str, Any]:
        txt = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(txt) if txt.strip() else {}
        except json.JSONDecodeError as exc:
            raise MyOrlenAPIError(
                f"Nieoczekiwana odpowiedź non-JSON z eBOK myORLEN (HTTP {status})",
                status_code=status,
                url=url,
                response_body=txt[:400],
            ) from exc
        if not isinstance(data, dict):
            raise MyOrlenAPIError(f"Nieoczekiwany format odpowiedzi eBOK (HTTP {status})", status_code=status, url=url)
        # Update sliding token expiry whenever eBOK returns TokenExpireDateUtc
        exp_utc = parse_datetime(data.get("TokenExpireDateUtc") or data.get("DateExpirationUtc"))
        if exp_utc is not None and self.session.auth_token:
            self.session.expires_at = exp_utc
        return data

    # ------------------------------------------------------------------
    # Authentication: Classic eBOK, AutomaticLoginToken, OrlenID + MFA
    # ------------------------------------------------------------------

    def login_classic(self, username: str, password: str) -> MyOrlenSession:
        """Classic eBOK login (`/auth/login-v3` with fallback to `/auth/login`)."""
        u = (username or "").strip()
        if not u or not password:
            raise MyOrlenAuthError("Podaj login (e-mail / nr klienta) oraz hasło do eBOK myORLEN.")
        dev_id = self.session.device_id or stable_device_id(u)
        self._set_device_cookie(dev_id)
        # Seed anti-forgery / session cookies from landing page
        self._raw_request("GET", self.base_url, headers={"Accept": "text/html,*/*"})

        endpoints = [
            (
                "/auth/login-v3",
                {
                    "identificator": u,
                    "accessPin": password,
                    "rememberLogin": True,
                    "DeviceId": dev_id,
                    "DeviceName": self.device_name,
                    "DeviceType": "Web",
                },
            ),
            (
                "/auth/login",
                {
                    "Identificator": u,
                    "AccessPin": password,
                    "DeviceType": "Web",
                    "DeviceId": dev_id,
                    "DeviceName": self.device_name,
                },
            ),
        ]
        last_err: Exception | None = None
        for ep, payload in endpoints:
            url = self._api_url(ep)
            status, final_url, _, raw = self._raw_request("POST", url, json_body=payload)
            if status in (404, 405):
                continue
            if status in (401, 403):
                raise MyOrlenAuthError(
                    "Nieprawidłowy login lub hasło w klasycznym eBOK myORLEN (jeśli konto zostało zmigrowane do OrlenID, użyj trybu OrlenID).",
                    status_code=status,
                    url=final_url,
                )
            if status != 200:
                last_err = MyOrlenAPIError(f"Logowanie eBOK nie powiodło się (HTTP {status})", status_code=status, url=final_url)
                continue
            data = self._parse_json_envelope(raw, status, final_url)
            code = int(data.get("Code") or 0)
            tok = str(data.get("Token") or "").strip()
            if not tok or code not in (0, 1):
                msg = (
                    _AUTH_ERROR_MESSAGES.get(code)
                    or str(data.get("EndUserMessage") or data.get("Message") or "").strip()
                    or f"Błąd logowania eBOK (kod {code})"
                )
                raise MyOrlenAuthError(msg, status_code=status, code=code, url=final_url)
            self.session = MyOrlenSession(
                auth_token=tok,
                expires_at=parse_datetime(data.get("DateExpirationUtc") or data.get("TokenExpireDateUtc")),
                automatic_login_token=str(data.get("AutomaticLoginToken") or "").strip(),
                device_id=dev_id,
                username=u,
                auth_method="classic",
                cookies=self._export_cookies(),
            )
            self._notify_session()
            return self.session

        if last_err is not None:
            raise last_err
        raise MyOrlenAuthError("Nie udało się zalogować do eBOK myORLEN.")

    def _fetch_orlenid_api_token(self, dev_id: str) -> str | None:
        url = self._api_url("/auth/get-auth-token-v2", {"deviceId": dev_id})
        status, final_url, _, raw = self._raw_request("GET", url, headers={"Referer": f"{self.base_url}/home"})
        if status != 200:
            return None
        try:
            data = self._parse_json_envelope(raw, status, final_url)
        except MyOrlenAPIError:
            return None
        tok = str(data.get("Token") or "").strip()
        if tok:
            self.session.auth_token = tok
            exp = parse_datetime(data.get("DateExpirationUtc") or data.get("TokenExpireDateUtc"))
            if exp is not None:
                self.session.expires_at = exp
            self._notify_session()
            return tok
        return None

    def _start_orlenid_sso(self, dev_id: str) -> tuple[int, str, str]:
        url = self._api_url("/auth/oid/init-login")
        status, final_url, _, raw = self._raw_request(
            "POST",
            url,
            json_body={
                "DeviceId": dev_id,
                "DeviceType": "Web",
                "DeviceName": self.device_name,
                "LightweightRedirectUrl": f"{self.base_url}/?show=modal",
                "FinalizeRegistrationRedirectUrl": f"{self.base_url}/aktywuj-oid/",
            },
        )
        if status != 200:
            raise MyOrlenAPIError(f"Inicjacja logowania OrlenID nie powiodła się (HTTP {status})", status_code=status, url=final_url)
        data = self._parse_json_envelope(raw, status, final_url)
        redirect = str(data.get("RedirectUrl") or "").strip()
        if not redirect:
            raise MyOrlenAPIError("Brak RedirectUrl w odpowiedzi /auth/oid/init-login", status_code=status, url=final_url)
        st2, url2, _, raw2 = self._raw_request("GET", redirect, headers={"Accept": "text/html,*/*"})
        return st2, url2, raw2.decode("utf-8", errors="replace")

    def _finish_orlenid(self, current_url: str, username: str, dev_id: str) -> MyOrlenSession:
        if not current_url.startswith(f"{self.base_url}/home"):
            _, current_url, _, _ = self._raw_request(
                "GET",
                f"{self.base_url}/home",
                headers={"Accept": "text/html,*/*", "Referer": current_url},
            )
        if _is_keycloak_url(current_url):
            raise MyOrlenAuthError("Logowanie OrlenID nie zostało ukończone — sprawdź login i hasło.")
        tok = self._fetch_orlenid_api_token(dev_id)
        if not tok:
            raise MyOrlenAuthError("eBOK myORLEN nie zwrócił tokena po zalogowaniu przez OrlenID.")
        self.session = MyOrlenSession(
            auth_token=tok,
            expires_at=self.session.expires_at,
            device_id=dev_id,
            username=username,
            auth_method="orlenid",
            cookies=self._export_cookies(),
        )
        self._notify_session()
        return self.session

    def login_orlenid(self, username: str, password: str) -> MyOrlenSession:
        """OrlenID (Keycloak) SSO login; raises `MyOrlenMfaRequired` with serialized state if SMS/OTP is needed."""
        u = (username or "").strip()
        if not u or not password:
            raise MyOrlenAuthError("Podaj login (e-mail) oraz hasło OrlenID.")
        dev_id = self.session.device_id or stable_device_id(u)
        self._set_device_cookie(dev_id)
        _, sso_url, sso_html = self._start_orlenid_sso(dev_id)
        if sso_url.startswith(f"{self.base_url}/home"):
            return self._finish_orlenid(sso_url, u, dev_id)

        forms = _parse_forms(sso_html, sso_url)
        login_form = next(((a, f) for a, f in forms if "password" in f), None)
        if login_form is None:
            raise MyOrlenAuthError("Nie znaleziono formularza logowania OrlenID.")
        action, login_fields = login_form
        login_payload = {"username": u, "password": password, "credentialId": ""}
        for fk in login_fields:
            if fk.lower() == "rememberme":
                login_payload[fk] = "on"
        _, cur_url, _, raw = self._raw_request(
            "POST",
            action,
            form_data=login_payload,
            headers={"Accept": "text/html,*/*", "Referer": sso_url},
        )
        cur_html = raw.decode("utf-8", errors="replace")
        if "CANCEL_2FA" in cur_html:
            skip_forms = _parse_forms(cur_html, cur_url)
            if skip_forms:
                _, cur_url, _, raw = self._raw_request(
                    "POST",
                    skip_forms[0][0],
                    form_data={"CANCEL_2FA": "Pomiń"},
                    headers={"Accept": "text/html,*/*", "Referer": cur_url},
                )
                cur_html = raw.decode("utf-8", errors="replace")

        mfa = _find_mfa_form(cur_html, cur_url)
        if mfa is not None:
            mfa_action, hidden_fields, field_name = mfa
            raise MyOrlenMfaRequired(
                "OrlenID wysłał kod weryfikacyjny SMS/OTP — wpisz otrzymany kod, aby dokończyć połączenie konta.",
                mfa_state={
                    "action": mfa_action,
                    "hidden_fields": hidden_fields,
                    "field_name": field_name,
                    "referer": cur_url,
                    "username": u,
                    "device_id": dev_id,
                    "cookies": self._export_cookies(),
                },
            )
        if _is_keycloak_url(cur_url):
            raise MyOrlenAuthError("OrlenID odrzucił login lub hasło.")
        return self._finish_orlenid(cur_url, u, dev_id)

    def complete_orlenid_mfa(self, code: str, *, mfa_state: Mapping[str, Any]) -> MyOrlenSession:
        """Complete an OrlenID SMS/OTP step started by `login_orlenid`."""
        digits = re.sub(r"\D", "", str(code or ""))
        if not digits:
            raise MyOrlenAuthError("Wpisz kod weryfikacyjny SMS/OTP.")
        dev_id = str(mfa_state.get("device_id") or "")
        u = str(mfa_state.get("username") or "")
        if dev_id:
            self._set_device_cookie(dev_id)
        if isinstance(mfa_state.get("cookies"), list):
            self._restore_cookies(mfa_state["cookies"])
        action = str(mfa_state.get("action") or "")
        field_name = str(mfa_state.get("field_name") or "code")
        referer = str(mfa_state.get("referer") or self.base_url)
        payload = {**dict(mfa_state.get("hidden_fields") or {}), field_name: digits}
        if field_name in ("otp", "totp") and "login" not in payload:
            payload["login"] = "Log In"
        _, cur_url, _, raw = self._raw_request(
            "POST",
            action,
            form_data=payload,
            headers={"Accept": "text/html,*/*", "Referer": referer},
        )
        cur_html = raw.decode("utf-8", errors="replace")
        if _find_mfa_form(cur_html, cur_url) is not None:
            raise MyOrlenAuthError("Nieprawidłowy kod weryfikacyjny SMS/OTP — spróbuj ponownie.")
        return self._finish_orlenid(cur_url, u, dev_id)

    def login(self, username: str, password: str, *, mode: str = "auto") -> MyOrlenSession:
        """Authenticate using `classic`, `orlenid`, or `auto` (classic first, fallback to OrlenID)."""
        m = (mode or "auto").strip().lower()
        if m == "orlenid":
            return self.login_orlenid(username, password)
        if m == "classic":
            return self.login_classic(username, password)
        try:
            return self.login_classic(username, password)
        except MyOrlenAuthError as exc:
            # Accounts migrated to OrlenID fail classic login with 403/1015; fall back automatically.
            if exc.code == 1025:
                raise
            return self.login_orlenid(username, password)

    def refresh_session(self) -> MyOrlenSession:
        """Refresh `AuthToken` silently via `AutomaticLoginToken` or OrlenID cookies (no password needed)."""
        dev_id = self.session.device_id or stable_device_id(self.session.username)
        if dev_id:
            self._set_device_cookie(dev_id)

        if self.session.automatic_login_token:
            url = self._api_url("/auth/login-automatic-token")
            status, final_url, _, raw = self._raw_request(
                "POST",
                url,
                json_body={
                    "AutomaticLoginToken": self.session.automatic_login_token,
                    "DeviceId": dev_id,
                    "DeviceType": "Web",
                    "DeviceName": self.device_name,
                },
            )
            if status == 200:
                data = self._parse_json_envelope(raw, status, final_url)
                tok = str(data.get("Token") or "").strip()
                if tok and int(data.get("Code") or 0) in (0, 1):
                    self.session.auth_token = tok
                    self.session.expires_at = parse_datetime(data.get("DateExpirationUtc") or data.get("TokenExpireDateUtc"))
                    new_auto = str(data.get("AutomaticLoginToken") or "").strip()
                    if new_auto:
                        self.session.automatic_login_token = new_auto
                    self.session.cookies = self._export_cookies()
                    self._notify_session()
                    return self.session

        if self.session.auth_method == "orlenid" or self.session.cookies:
            tok = self._fetch_orlenid_api_token(dev_id)
            if tok:
                self.session.cookies = self._export_cookies()
                self._notify_session()
                return self.session
            try:
                _, sso_url, _ = self._start_orlenid_sso(dev_id)
                if sso_url.startswith(f"{self.base_url}/home"):
                    tok2 = self._fetch_orlenid_api_token(dev_id)
                    if tok2:
                        self.session.cookies = self._export_cookies()
                        self._notify_session()
                        return self.session
            except MyOrlenError:
                pass

        raise MyOrlenAuthError("Sesja eBOK myORLEN wygasła — zaloguj się ponownie w panelu Alfreda.")

    def keepalive_session(self, *, touch_sso: bool = True) -> MyOrlenSession:
        """Lightweight keep-alive ping that slides eBOK `AuthToken` and OrlenID Keycloak SSO idle windows.

        Does NOT fetch invoices or PDFs and never uses passwords. Preserves an active `AuthToken`
        even if the upstream Keycloak SSO session has already hit its server-side max age.
        """
        dev_id = self.session.device_id or stable_device_id(self.session.username)
        if dev_id:
            self._set_device_cookie(dev_id)

        # Layer 1: Slide eBOK API AuthToken (GET /crm/get-user-data updates TokenExpireDateUtc)
        if self.session.auth_token and not self.session.is_expired(leeway_seconds=120):
            status, final_url, _, raw = self._raw_request(
                "GET",
                self._api_url("/crm/get-user-data"),
                headers={"AuthToken": self.session.auth_token},
            )
            if status == 200:
                self._parse_json_envelope(raw, status, final_url)
            elif status == 401:
                self.refresh_session()
            else:
                raise MyOrlenAPIError(
                    f"Keep-alive eBOK myORLEN zwrócił HTTP {status}",
                    status_code=status,
                    url=final_url,
                )
        else:
            self.refresh_session()

        # Layer 2: Non-destructively touch OrlenID Keycloak SSO so KEYCLOAK_IDENTITY idle timeout also slides
        has_kc = any("keycloak" in str(c.get("name") or "").lower() for c in (self.session.cookies or []))
        if touch_sso and (self.session.auth_method == "orlenid" or has_kc):
            saved_cookies = self._export_cookies()
            saved_tok = self.session.auth_token
            saved_exp = self.session.expires_at
            try:
                _, sso_url, _ = self._start_orlenid_sso(dev_id)
                if sso_url.startswith(f"{self.base_url}/home"):
                    tok_new = self._fetch_orlenid_api_token(dev_id)
                    if not tok_new:
                        self.session.auth_token = saved_tok
                        self.session.expires_at = saved_exp
                else:
                    # Keycloak SSO already expired — restore valid eBOK cookies so AuthToken keeps working
                    self._restore_cookies(saved_cookies)
                    self.session.auth_token = saved_tok
                    self.session.expires_at = saved_exp
            except MyOrlenError:
                self._restore_cookies(saved_cookies)
                self.session.auth_token = saved_tok
                self.session.expires_at = saved_exp

        self.session.cookies = self._export_cookies()
        self._notify_session()
        return self.session

    def _ensure_token(self) -> str:
        if self.session.is_expired():
            self.refresh_session()
        if not self.session.auth_token:
            raise MyOrlenAuthError("Brak aktywnego tokena AuthToken eBOK myORLEN.")
        return self.session.auth_token

    def _authed_get(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        accept: str = "application/json, text/plain, */*",
    ) -> tuple[int, str, dict[str, str], bytes]:
        token = self._ensure_token()
        url = self._api_url(path, params)
        status, final_url, hdrs, raw = self._raw_request(
            "GET",
            url,
            headers={"AuthToken": token, "Accept": accept},
        )
        if status == 401:
            self.refresh_session()
            status, final_url, hdrs, raw = self._raw_request(
                "GET",
                url,
                headers={"AuthToken": self.session.auth_token, "Accept": accept},
            )
        if status == 401:
            raise MyOrlenAuthError("Token eBOK myORLEN został odrzucony (HTTP 401) — odnów logowanie.", status_code=401, url=final_url)
        if status != 200:
            raise MyOrlenAPIError(f"Błąd eBOK myORLEN {path} (HTTP {status})", status_code=status, url=final_url)
        return status, final_url, hdrs, raw

    # ------------------------------------------------------------------
    # Data Reads (User, Agreements, Invoices, PDF)
    # ------------------------------------------------------------------

    def get_user_data(self) -> dict[str, Any]:
        status, final_url, _, raw = self._authed_get("/crm/get-user-data")
        return self._parse_json_envelope(raw, status, final_url)

    def get_agreements(self, *, include_inactive: bool = True) -> list[MyOrlenAgreement]:
        ep = "/crm/get-all-agreements" if include_inactive else "/crm/get-agreements"
        status, final_url, _, raw = self._authed_get(ep)
        data = self._parse_json_envelope(raw, status, final_url)
        rows = data.get("Agreements") if isinstance(data.get("Agreements"), list) else []
        return [MyOrlenAgreement.from_api(r) for r in rows if isinstance(r, Mapping)]

    def get_invoices_page(
        self,
        *,
        page_number: int = 1,
        page_size: int = 50,
        date_from: dt.date | None = None,
        date_to: dt.date | None = None,
        agreement_number: str = "",
        load_after_30_days: bool = False,
    ) -> tuple[list[MyOrlenInvoice], bool]:
        params: dict[str, Any] = {
            "pageNumber": max(1, int(page_number)),
            "pageSize": max(1, min(200, int(page_size))),
        }
        if date_from is not None:
            params["dateFrom"] = f"{date_from.isoformat()}T00:00:00.000Z"
        if date_to is not None:
            params["dateTo"] = f"{date_to.isoformat()}T23:59:59.999Z"
        if agreement_number:
            params["agreementNumber"] = agreement_number.strip()
        if load_after_30_days:
            params["loadAfter30Days"] = "true"
        status, final_url, _, raw = self._authed_get("/crm/get-invoices-v2", params=params)
        data = self._parse_json_envelope(raw, status, final_url)
        raw_list = data.get("InvoicesList") if isinstance(data.get("InvoicesList"), list) else []
        invoices = [MyOrlenInvoice.from_api(r) for r in raw_list if isinstance(r, Mapping)]
        has_more = bool(data.get("HasMoreRecords", False)) and len(invoices) > 0
        return invoices, has_more

    def iter_invoices(
        self,
        *,
        date_from: dt.date | None = None,
        date_to: dt.date | None = None,
        agreement_number: str = "",
        page_size: int = 50,
        max_pages: int = 40,
        include_forecasts: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> Iterator[MyOrlenInvoice]:
        seen: set[str] = set()
        for page in range(1, max(1, int(max_pages)) + 1):
            if page > 1 and self.request_delay_seconds > 0:
                time.sleep(self.request_delay_seconds)
            invs, has_more = self.get_invoices_page(
                page_number=page,
                page_size=page_size,
                date_from=date_from,
                date_to=date_to,
                agreement_number=agreement_number,
                load_after_30_days=False,
            )
            if progress_cb:
                progress_cb({"stage": "Pobieranie faktur myORLEN", "done": page, "total": max(page, page + (1 if has_more else 0)), "unit": "stron", "detail": f"Strona {page}: pobrano {len(invs)} dokumentów…"})
            if not invs:
                break
            reached_before = False
            new_here = 0
            for inv in invs:
                key = inv.number or f"{inv.effective_date.isoformat()}:{inv.effective_amount}"
                if key in seen:
                    continue
                seen.add(key)
                new_here += 1
                if not include_forecasts and inv.is_forecast:
                    continue
                ref_d = inv.issue_date or inv.effective_date
                if date_from is not None and ref_d < date_from and inv.effective_date < date_from:
                    reached_before = True
                    continue
                if date_to is not None and inv.issue_date is not None and inv.issue_date > date_to and inv.effective_date > date_to:
                    continue
                yield inv
            if reached_before or not has_more or new_here == 0:
                break

        # Optional 1-page check for distant future forecasts (>30 days out) without hiding standard invoices
        if include_forecasts:
            try:
                fc_invs, _ = self.get_invoices_page(
                    page_number=1,
                    page_size=min(page_size, 50),
                    agreement_number=agreement_number,
                    load_after_30_days=True,
                )
                for inv in fc_invs:
                    key = inv.number or f"{inv.effective_date.isoformat()}:{inv.effective_amount}"
                    if key in seen:
                        continue
                    seen.add(key)
                    if date_to is not None and inv.effective_date > date_to:
                        continue
                    yield inv
            except MyOrlenError:
                pass

    def get_client_payments(self) -> list[MyOrlenPayment]:
        """Fetch customer bank payment history from `/crm/get-client-payments` for exact payment dates."""
        try:
            status, final_url, _, raw = self._authed_get("/crm/get-client-payments")
            data = self._parse_json_envelope(raw, status, final_url)
        except MyOrlenError:
            return []
        rows = data.get("Payments") if isinstance(data.get("Payments"), list) else []
        out = [MyOrlenPayment.from_api(r) for r in rows if isinstance(r, Mapping)]
        out.sort(key=lambda p: p.document_date or dt.date.min, reverse=True)
        return out

    def download_invoice_pdf(self, invoice_number: str) -> bytes | None:
        num = (invoice_number or "").strip()
        if not num:
            return None
        try:
            _, _, hdrs, raw = self._authed_get(
                "/crm/get-invoice-pdf",
                params={"invoiceNumber": num, "mode": "partial"},
                accept="application/pdf, application/octet-stream, */*",
            )
        except MyOrlenError:
            return None
        ct = str(hdrs.get("Content-Type") or hdrs.get("content-type") or "").lower()
        if raw.startswith(b"%PDF") or "application/pdf" in ct:
            return raw
        return None


def match_payments_to_invoices(
    invoices: list[MyOrlenInvoice],
    payments: list[MyOrlenPayment],
) -> dict[str, tuple[dt.date, str]]:
    """Best-effort match of `/crm/get-client-payments` dates onto paid invoices.

    Returns `{invoice_number: (paid_date, source)}` where `source` is `'client_payments'`
    or `'automatic_payment'`.
    """
    from decimal import Decimal

    out: dict[str, tuple[dt.date, str]] = {}
    valid_pays = [
        (idx, p)
        for idx, p in enumerate(payments or [])
        if p.document_date is not None and p.value > Decimal("0.00")
    ]
    used_pay_idx: set[int] = set()

    # Group same-day interest notes with main invoices issued on the same date (commonly paid in 1 transfer)
    notes_by_issue: dict[dt.date, list[MyOrlenInvoice]] = {}
    main_invs: list[MyOrlenInvoice] = []
    for inv in invoices or []:
        if not inv.number:
            continue
        if inv.paid_date is not None:
            out[inv.number] = (inv.paid_date, "invoice_field")
            continue
        if inv.is_interest_note and inv.issue_date is not None:
            notes_by_issue.setdefault(inv.issue_date, []).append(inv)
        else:
            main_invs.append(inv)

    # Sort paid main invoices chronologically (newest first)
    paid_main = [i for i in main_invs if i.is_paid]
    paid_main.sort(key=lambda i: i.issue_date or i.effective_date, reverse=True)

    # Pass 1: exact / combined (+same-day interest note) amount match within [issue - 2d, due + 45d]
    for inv in paid_main:
        if inv.number in out:
            continue
        iss = inv.issue_date or inv.effective_date
        due = inv.due_date or (iss + dt.timedelta(days=14))
        lo_d = iss - dt.timedelta(days=5)
        hi_d = due + dt.timedelta(days=45)
        same_day_notes = notes_by_issue.get(iss, []) if inv.issue_date else []
        combined_amt = inv.effective_amount + sum((n.effective_amount for n in same_day_notes), Decimal("0.00"))
        targets = [inv.effective_amount]
        if same_day_notes:
            targets.append(combined_amt)

        best_match: tuple[int, dt.date, Decimal] | None = None
        for pidx, pay in valid_pays:
            if pidx in used_pay_idx or pay.document_date is None:
                continue
            if not (lo_d <= pay.document_date <= hi_d):
                continue
            diff = min(abs(pay.value - t) for t in targets)
            if diff <= Decimal("0.10"):
                if best_match is None or (diff, abs((pay.document_date - iss).days)) < (best_match[2], abs((best_match[1] - iss).days)):
                    best_match = (pidx, pay.document_date, diff)
        if best_match is not None:
            pidx, pdate, _ = best_match
            used_pay_idx.add(pidx)
            out[inv.number] = (pdate, "client_payments")
            for n in same_day_notes:
                if n.is_paid and n.number not in out:
                    out[n.number] = (pdate, "client_payments")

    # Pass 2: running-balance / slight overpayment match (e.g. 674.07 vs 678.11 or rounded 400.00 vs 394.69)
    for inv in paid_main:
        if inv.number in out:
            continue
        iss = inv.issue_date or inv.effective_date
        due = inv.due_date or (iss + dt.timedelta(days=14))
        lo_d = iss - dt.timedelta(days=1)
        hi_d = due + dt.timedelta(days=40)
        same_day_notes = notes_by_issue.get(iss, []) if inv.issue_date else []
        amt = inv.effective_amount
        tol = max(Decimal("15.00"), (amt * Decimal("0.15")).quantize(Decimal("0.01")))
        best_match2: tuple[int, dt.date, Decimal] | None = None
        for pidx, pay in valid_pays:
            if pidx in used_pay_idx or pay.document_date is None:
                continue
            if not (lo_d <= pay.document_date <= hi_d):
                continue
            diff = abs(pay.value - amt)
            if diff <= tol:
                if best_match2 is None or diff < best_match2[2]:
                    best_match2 = (pidx, pay.document_date, diff)
        if best_match2 is not None:
            pidx, pdate, _ = best_match2
            used_pay_idx.add(pidx)
            out[inv.number] = (pdate, "client_payments")
            for n in same_day_notes:
                if n.is_paid and n.number not in out:
                    out[n.number] = (pdate, "client_payments")

    # Pass 3: fallback to AutomaticPaymentDate if present on invoice
    for inv in invoices or []:
        if inv.is_paid and inv.number and inv.number not in out and inv.automatic_payment_date is not None:
            out[inv.number] = (inv.automatic_payment_date, "automatic_payment")

    return out
