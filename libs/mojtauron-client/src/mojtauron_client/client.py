"""Standalone HTTP client for Mój TAURON (moj.tauron.pl + logowanie.tauron.pl Keycloak CAS SSO).

Zero third-party dependencies (Python stdlib only).
Never bypasses CAPTCHA/anti-bot gates; fails closed with `MojTauronCaptchaError`.
"""

from __future__ import annotations

import base64
import datetime as dt
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from html.parser import HTMLParser
from typing import Any, Callable, Iterator, Mapping

from .exceptions import (
    MojTauronAuthError,
    MojTauronCaptchaError,
    MojTauronError,
    MojTauronMfaRequired,
    MojTauronPortalError,
)
from .models import (
    MojTauronInvoice,
    MojTauronSession,
    TauronAccount,
    TauronEnergyReading,
    TauronHistoryAccount,
    parse_tauron_date,
    parse_tauron_decimal,
)

DEFAULT_PORTAL_URL = "https://moj.tauron.pl"
DEFAULT_LOGIN_URL = "https://logowanie.tauron.pl"
ALLOWED_HOSTS = frozenset({"moj.tauron.pl", "logowanie.tauron.pl"})
ARCHIVE_PATH = "/Home/Pages/archiwum-dokumentow"
DOCUMENTS_API_PATH = "/api/sitecore/EbokArchiveDocuments/GetDocuments"
ENERGY_BY_POINT_PATH = "/api/sitecore/EnergyConsumption/ByPoint"
DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _safe_tauron_url(value: str, base: str = DEFAULT_PORTAL_URL) -> str:
    joined = urllib.parse.urljoin(base, value)
    parsed = urllib.parse.urlsplit(joined)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() not in ALLOWED_HOSTS
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise MojTauronPortalError(f"Nieoczekiwany adres przekierowania portalu TAURON: {parsed.hostname!r}")
    return joined


@dataclass
class _ParsedLoginForm:
    action: str
    hidden: dict[str, str] = field(default_factory=dict)
    is_mfa: bool = False
    mfa_field_name: str = "otp"
    has_captcha: bool = False
    error_text: str = ""


class _KeycloakLoginParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.form: _ParsedLoginForm | None = None
        self._in_form = False
        self._in_err = False
        self._err_parts: list[str] = []
        self.has_captcha = False
        self.mfa_form: _ParsedLoginForm | None = None
        self._cur_form_action = ""
        self._cur_form_id = ""
        self._cur_hidden: dict[str, str] = {}
        self._cur_inputs: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {k.lower(): (v or "") for k, v in attrs}
        marker = " ".join(data.get(k, "") for k in ("id", "class", "name", "src", "data-sitekey")).lower()
        if any(tok in marker for tok in ("g-recaptcha", "h-captcha", "hcaptcha", "cf-turnstile", "recaptcha/api")):
            self.has_captcha = True
        if tag in ("span", "div", "p") and any(
            tok in data.get("class", "").lower() for tok in ("alert-error", "kc-feedback-text", "field__error", "error-message")
        ):
            self._in_err = True
        if tag == "form":
            self._in_form = True
            self._cur_form_id = data.get("id", "")
            self._cur_form_action = data.get("action", "")
            self._cur_hidden = {}
            self._cur_inputs = set()
        elif tag == "input" and self._in_form:
            itype = data.get("type", "text").lower()
            iname = data.get("name", "")
            if iname:
                self._cur_inputs.add(iname)
            if itype == "hidden" and iname:
                self._cur_hidden[iname] = data.get("value", "")

    def handle_data(self, data: str) -> None:
        if self._in_err:
            t = data.strip()
            if t:
                self._err_parts.append(t)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("span", "div", "p") and self._in_err:
            self._in_err = False
        if tag == "form" and self._in_form:
            self._in_form = False
            if self._cur_form_action:
                is_mfa = (
                    self._cur_form_id in ("kc-totp-login-form", "kc-otp-login-form")
                    or any(k in self._cur_inputs for k in ("otp", "totp", "smsCode", "emailCode"))
                ) and "password" not in self._cur_inputs
                if is_mfa:
                    mfa_name = next((k for k in ("otp", "totp", "smsCode", "emailCode") if k in self._cur_inputs), "otp")
                    self.mfa_form = _ParsedLoginForm(
                        action=self._cur_form_action,
                        hidden=dict(self._cur_hidden),
                        is_mfa=True,
                        mfa_field_name=mfa_name,
                        has_captcha=self.has_captcha,
                    )
                elif self._cur_form_id == "kc-form-login" or ("username" in self._cur_inputs and "password" in self._cur_inputs):
                    self.form = _ParsedLoginForm(
                        action=self._cur_form_action,
                        hidden=dict(self._cur_hidden),
                        is_mfa=False,
                        has_captcha=self.has_captcha,
                    )

    @property
    def error_text(self) -> str:
        return " ".join(self._err_parts).strip()[:240]


def parse_keycloak_login_page(html: str, current_url: str) -> _ParsedLoginForm | None:
    parser = _KeycloakLoginParser()
    parser.feed(html or "")
    if parser.has_captcha:
        raise MojTauronCaptchaError(
            "Portal logowanie.tauron.pl wymaga rozwiązania CAPTCHA — użyj logowania ręcznego w przeglądarce i wklej ciasteczka sesji lub zaimportuj faktury JSON/PDF."
        )
    chosen = parser.mfa_form or parser.form
    if chosen is None:
        return None
    chosen.action = _safe_tauron_url(chosen.action, current_url)
    chosen.error_text = parser.error_text
    return chosen


def has_portal_session_marker(html: str) -> bool:
    low = (html or "").lower()
    return (
        "/api/sitecore/home/logout" in low
        or "/home/pages/archiwum-dokumentow" in low
        or "/home/pages/faktury" in low
        or "wyloguj" in low
    )


def _account_from_mapping(values: Mapping[str, Any], *, default_api: str = DOCUMENTS_API_PATH, default_per_page: int = 5, download_key: str = "") -> TauronAccount | None:
    norm = {
        str(k).lower().replace("data-", "").replace("-", "").replace("_", ""): v
        for k, v in values.items()
    }
    customer = norm.get("clientnumber") or norm.get("customernumber")
    checksum = norm.get("clientnumberchecksum") or norm.get("clientchecksum")
    system = norm.get("system")
    api_url = str(norm.get("apiurl") or default_api or DOCUMENTS_API_PATH).strip()
    pp_raw = norm.get("perpage")
    try:
        per_page = max(1, min(100, int(pp_raw))) if pp_raw not in (None, "") else default_per_page
    except (TypeError, ValueError):
        per_page = default_per_page
    if all(isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip() for v in (customer, checksum, system)):
        return TauronAccount(
            system=str(system).strip(),
            customer=str(customer).strip(),
            checksum=str(checksum).strip(),
            api_url=api_url or DOCUMENTS_API_PATH,
            per_page=per_page,
            download_key=download_key,
        )
    return None


class _ArchiveAccountsParser(HTMLParser):
    """Discovers active archive accounts AND template-row PDF `data-href` key from `/Home/Pages/archiwum-dokumentow`."""

    def __init__(self) -> None:
        super().__init__()
        self.accounts: dict[tuple[str, str], TauronAccount] = {}
        self.download_keys: list[str] = []
        self._in_json_script = False
        self._script_buf: list[str] = []

    def _add(self, acc: TauronAccount | None) -> None:
        if acc is None:
            return
        k = (acc.system, acc.customer)
        if k not in self.accounts or (not self.accounts[k].download_key and acc.download_key):
            self.accounts[k] = acc

    def _walk_json(self, obj: Any) -> None:
        if isinstance(obj, dict):
            self._add(_account_from_mapping(obj))
            for v in obj.values():
                self._walk_json(v)
        elif isinstance(obj, list):
            for it in obj:
                self._walk_json(it)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {k: (v or "") for k, v in attrs}
        if tag == "a" and data.get("data-href"):
            dh = data["data-href"].strip()
            if dh and dh not in self.download_keys:
                self.download_keys.append(dh)
        self._add(_account_from_mapping(data))
        if tag == "script" and data.get("type") == "application/json":
            self._in_json_script = True
            self._script_buf = []
        for key, value in data.items():
            if not value:
                continue
            if key in ("href", "data-url", "data-api-url"):
                try:
                    parsed = urllib.parse.urlsplit(urllib.parse.urljoin(DEFAULT_PORTAL_URL, value))
                except ValueError:
                    continue
                if (parsed.hostname or "").lower() == "moj.tauron.pl" and parsed.query:
                    q = urllib.parse.parse_qs(parsed.query)
                    self._add(_account_from_mapping({qk: qv[0] for qk, qv in q.items() if len(qv) == 1}))
            elif value.lstrip().startswith(("{", "[")):
                try:
                    self._walk_json(json.loads(value))
                except (ValueError, RecursionError):
                    pass

    def handle_data(self, data: str) -> None:
        if self._in_json_script:
            self._script_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_json_script:
            self._in_json_script = False
            try:
                self._walk_json(json.loads("".join(self._script_buf)))
            except (ValueError, RecursionError):
                pass


def discover_archive_accounts(html: str) -> list[TauronAccount]:
    parser = _ArchiveAccountsParser()
    parser.feed(html or "")
    dl_key = parser.download_keys[0] if parser.download_keys else ""
    out: list[TauronAccount] = []
    for acc in parser.accounts.values():
        if dl_key and not acc.download_key:
            out.append(
                TauronAccount(
                    system=acc.system,
                    customer=acc.customer,
                    checksum=acc.checksum,
                    api_url=acc.api_url,
                    per_page=acc.per_page,
                    download_key=dl_key,
                )
            )
        else:
            out.append(acc)
    return out


class _HistoryAccountsParser(HTMLParser):
    """Discovers active billing contexts (`sid`, `pp`) from portal navigation links and PPE numbers."""

    def __init__(self) -> None:
        super().__init__()
        self.accounts: dict[tuple[str, str], TauronHistoryAccount] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        data = dict(attrs)
        href = (data.get("href") or "").strip()
        if not href:
            return
        if href.startswith("http://moj.tauron.pl/"):
            href = "https://" + href[len("http://") :]
        try:
            full = urllib.parse.urljoin(f"{DEFAULT_PORTAL_URL}/Home/Pages/", href)
            parsed = urllib.parse.urlsplit(full)
        except ValueError:
            return
        if (parsed.hostname or "").lower() != "moj.tauron.pl":
            return
        if parsed.path.casefold() not in ("/home/pages/faktury", "/home/pages/umowa"):
            return
        q = urllib.parse.parse_qs(parsed.query)
        if len(q.get("sid", [])) == 1 and len(q.get("pp", [])) == 1:
            sid = q["sid"][0].strip()
            pp = q["pp"][0].strip()
            if sid and pp:
                self.accounts[(sid, pp)] = TauronHistoryAccount(system=sid, billing=pp)


_PPE_HTML_RE = re.compile(r"\b(590\d{15}|PL[A-Z0-9]{14,28})\b")


def discover_history_accounts_and_ppes(html: str) -> tuple[list[TauronHistoryAccount], list[str]]:
    parser = _HistoryAccountsParser()
    parser.feed(html or "")
    ppes = sorted(set(_PPE_HTML_RE.findall(html or "")))
    accounts = [
        TauronHistoryAccount(system=a.system, billing=a.billing, ppe_numbers=tuple(ppes))
        for a in parser.accounts.values()
    ]
    return accounts, ppes


def parse_energy_consumption_payload(
    payload: Any,
    *,
    pod: str = "",
) -> list[TauronEnergyReading]:
    """Parse `/api/sitecore/EnergyConsumption/ByPoint` JSON without double-counting `AggregatedZone`."""
    if not isinstance(payload, list):
        return []
    out: list[TauronEnergyReading] = []
    seen: set[tuple[str, dt.date, int]] = set()
    for point in payload:
        if not isinstance(point, Mapping):
            continue
        p_num = str(point.get("Number") or "").strip()
        if pod and p_num and p_num != pod:
            continue
        rows = point.get("Readings")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            r_date = parse_tauron_date(row.get("LastReadingDate") or row.get("Date"))
            if r_date is None:
                continue
            r_type = int(row.get("Type") or 0) if not isinstance(row.get("Type"), bool) else 0
            details = row.get("Details")
            if not isinstance(details, list) or not details:
                continue
            zones_dec: dict[str, Decimal | None] = {}
            for det in details:
                if not isinstance(det, Mapping):
                    continue
                z_name = str(det.get("Zone") or "").strip()
                if not z_name:
                    continue
                zones_dec[z_name] = parse_tauron_decimal(det.get("Consumption"))
            if not zones_dec:
                continue
            vals = [zones_dec["AggregatedZone"]] if "AggregatedZone" in zones_dec else list(zones_dec.values())
            kwh = None if any(v is None for v in vals) else sum((v for v in vals if v is not None), Decimal("0"))
            dedup_k = (p_num, r_date, r_type)
            if dedup_k in seen:
                continue
            seen.add(dedup_k)
            out.append(
                TauronEnergyReading(
                    reading_date=r_date,
                    reading_type=r_type,
                    kwh=kwh,
                    ppe_number=p_num,
                    zones={k: (round(float(v), 3) if v is not None else None) for k, v in zones_dec.items()},
                )
            )
    out.sort(key=lambda r: (r.reading_date, r.reading_type))
    return out


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


@dataclass
class _HttpResponse:
    status: int
    url: str
    body: bytes
    content_type: str = ""
    location: str = ""

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class MojTauronClient:
    """Synchronous, stdlib-only client for Mój TAURON invoices, PDFs, and energy readings."""

    def __init__(
        self,
        *,
        portal_base_url: str = DEFAULT_PORTAL_URL,
        login_base_url: str = DEFAULT_LOGIN_URL,
        session: MojTauronSession | None = None,
        timeout: float = 25.0,
        on_session_update: Callable[[MojTauronSession], None] | None = None,
    ) -> None:
        self.portal_base_url = (portal_base_url or DEFAULT_PORTAL_URL).strip().rstrip("/")
        self.login_base_url = (login_base_url or DEFAULT_LOGIN_URL).strip().rstrip("/")
        self.timeout = float(timeout)
        self._on_session_update = on_session_update
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar),
            _NoRedirectHandler(),
        )
        self.session = session or MojTauronSession(
            portal_base_url=self.portal_base_url,
            login_base_url=self.login_base_url,
        )
        if self.session.cookies:
            self._load_cookies(self.session.cookies)

    def __enter__(self) -> "MojTauronClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        pass

    @classmethod
    def from_session_dict(
        cls,
        data: Mapping[str, Any],
        *,
        on_session_update: Callable[[MojTauronSession], None] | None = None,
        timeout: float = 25.0,
    ) -> "MojTauronClient":
        sess = MojTauronSession.from_dict(data)
        return cls(
            portal_base_url=sess.portal_base_url,
            login_base_url=sess.login_base_url,
            session=sess,
            timeout=timeout,
            on_session_update=on_session_update,
        )

    def _load_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self._jar.clear()
        for c in cookies:
            name = str(c.get("name") or "").strip()
            if not name:
                continue
            domain = str(c.get("domain") or "moj.tauron.pl").strip()
            ck = http.cookiejar.Cookie(
                version=0,
                name=name,
                value=str(c.get("value") or ""),
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=True,
                domain_initial_dot=domain.startswith("."),
                path=str(c.get("path") or "/"),
                path_specified=True,
                secure=bool(c.get("secure", True)),
                expires=int(c["expires"]) if c.get("expires") else None,
                discard=not bool(c.get("expires")),
                comment=None,
                comment_url=None,
                rest={},
            )
            self._jar.set_cookie(ck)

    def _dump_cookies(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for ck in self._jar:
            out.append(
                {
                    "name": ck.name,
                    "value": ck.value,
                    "domain": ck.domain,
                    "path": ck.path,
                    "secure": bool(ck.secure),
                    "expires": int(ck.expires) if ck.expires else None,
                }
            )
        return out

    def _save_session(self) -> None:
        self.session.cookies = self._dump_cookies()
        self.session.updated_at = time.time()
        if self._on_session_update is not None:
            try:
                self._on_session_update(self.session)
            except Exception:
                pass

    def _raw_request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        form_data: Mapping[str, Any] | None = None,
        accept: str = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        referer: str = "",
    ) -> _HttpResponse:
        cur_method = method.upper()
        cur_url = _safe_tauron_url(url, self.portal_base_url)
        if params:
            qs = urllib.parse.urlencode([(k, str(v)) for k, v in params.items() if v is not None])
            sep = "&" if "?" in cur_url else "?"
            cur_url = f"{cur_url}{sep}{qs}"
        cur_body: bytes | None = (
            urllib.parse.urlencode([(k, str(v)) for k, v in form_data.items()]).encode("utf-8")
            if form_data is not None
            else None
        )
        cur_host = (urllib.parse.urlsplit(cur_url).hostname or "").lower()
        if cur_method == "POST" and cur_host != "logowanie.tauron.pl":
            raise MojTauronPortalError("Żądanie POST dozwolone wyłącznie dla logowanie.tauron.pl")

        for _ in range(12):
            headers = {
                "User-Agent": DEFAULT_UA,
                "Accept": accept,
                "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8",
            }
            if referer:
                headers["Referer"] = referer
            if cur_body is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            req = urllib.request.Request(cur_url, data=cur_body, headers=headers, method=cur_method)
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    status = int(getattr(resp, "status", 200))
                    ct = str(resp.headers.get("Content-Type") or "")
                    loc = str(resp.headers.get("Location") or "")
                    body = resp.read(6 * 1024 * 1024)
            except urllib.error.HTTPError as he:
                status = int(he.code)
                ct = str(he.headers.get("Content-Type") or "") if he.headers else ""
                loc = str(he.headers.get("Location") or "") if he.headers else ""
                body = he.read(2 * 1024 * 1024) if he.fp else b""
            except urllib.error.URLError as ue:
                raise MojTauronError(f"Nie można połączyć się z Mój TAURON: {ue.reason}") from None

            if status in (301, 302, 303, 307, 308) and loc:
                next_url = _safe_tauron_url(loc, cur_url)
                next_host = (urllib.parse.urlsplit(next_url).hostname or "").lower()
                if status == 303 or (cur_method == "POST" and status in (301, 302)):
                    cur_method = "GET"
                    cur_body = None
                elif cur_body is not None and next_host != cur_host:
                    raise MojTauronPortalError("Odrzucono przekierowanie danych logowania na inny host")
                referer = cur_url
                cur_url = next_url
                cur_host = next_host
                continue
            return _HttpResponse(status=status, url=cur_url, body=body, content_type=ct, location=loc)

        raise MojTauronPortalError("Zbyt wiele przekierowań w portalu Mój TAURON")

    def _is_authenticated_response(self, resp: _HttpResponse) -> bool:
        if resp.status != 200:
            return False
        host = (urllib.parse.urlsplit(resp.url).hostname or "").lower()
        if host != (urllib.parse.urlsplit(self.portal_base_url).hostname or "moj.tauron.pl").lower():
            return False
        if "json" in resp.content_type.lower():
            return True
        if parse_keycloak_login_page(resp.text, resp.url) is not None:
            return False
        return True

    def login(self, username: str, password: str) -> MojTauronSession:
        """Authenticate via Keycloak CAS SSO (`logowanie.tauron.pl`) and return persistent session cookies."""
        user = (username or "").strip()
        if not user or not password:
            raise MojTauronAuthError("Podaj adres e-mail (login) i hasło do konta Mój TAURON.")
        self._jar.clear()
        login_entry = f"{self.login_base_url}/login"
        resp = self._raw_request("GET", login_entry, params={"service": self.portal_base_url})
        if resp.status != 200:
            raise MojTauronPortalError(f"Strona logowania Mój TAURON niedostępna (HTTP {resp.status}).", status_code=resp.status)
        form = parse_keycloak_login_page(resp.text, resp.url)
        if form is None:
            raise MojTauronPortalError("Nie rozpoznano formularza logowania Keycloak Mój TAURON.")
        payload = {**form.hidden, "username": user, "password": password}
        if "rememberme" in resp.text.lower() and 'name="rememberme"' in resp.text.lower():
            payload["rememberMe"] = "on"
        post_resp = self._raw_request("POST", form.action, form_data=payload, referer=resp.url)
        return self._finish_login_response(post_resp, username=user)

    def complete_mfa(self, code: str, *, mfa_state: Mapping[str, Any]) -> MojTauronSession:
        """Submit OTP/2FA verification code when Keycloak requested interactive 2FA."""
        clean_code = re.sub(r"\s+", "", str(code or ""))
        if not clean_code:
            raise MojTauronAuthError("Wpisz kod weryfikacyjny OTP/2FA z Mój TAURON.")
        action = str(mfa_state.get("action") or "").strip()
        if not action:
            raise MojTauronAuthError("Niekompletny stan sesji 2FA — rozpocznij logowanie ponownie.")
        cookies = mfa_state.get("cookies")
        if isinstance(cookies, list):
            self._load_cookies([dict(c) for c in cookies if isinstance(c, Mapping)])
        hidden = mfa_state.get("hidden") if isinstance(mfa_state.get("hidden"), Mapping) else {}
        field_name = str(mfa_state.get("mfa_field_name") or "otp").strip() or "otp"
        payload = {**dict(hidden), field_name: clean_code}
        post_resp = self._raw_request("POST", action, form_data=payload)
        return self._finish_login_response(post_resp, username=str(mfa_state.get("username") or ""))

    def _finish_login_response(self, resp: _HttpResponse, *, username: str) -> MojTauronSession:
        if resp.status in (401, 403):
            raise MojTauronAuthError("Błędny login lub hasło do konta Mój TAURON.", status_code=resp.status)
        if resp.status != 200:
            raise MojTauronPortalError(f"Logowanie Mój TAURON zwróciło HTTP {resp.status}.", status_code=resp.status)
        next_form = parse_keycloak_login_page(resp.text, resp.url)
        if next_form is not None:
            if next_form.is_mfa:
                raise MojTauronMfaRequired(
                    "Mój TAURON wymaga podania kodu jednorazowego (OTP / 2FA).",
                    mfa_state={
                        "action": next_form.action,
                        "hidden": dict(next_form.hidden),
                        "mfa_field_name": next_form.mfa_field_name,
                        "cookies": self._dump_cookies(),
                        "username": username,
                        "portal_base_url": self.portal_base_url,
                        "login_base_url": self.login_base_url,
                    },
                )
            err_msg = next_form.error_text or "Nieprawidłowy login lub hasło w Mój TAURON."
            raise MojTauronAuthError(err_msg)

        home_resp = resp
        if (urllib.parse.urlsplit(resp.url).hostname or "").lower() != (urllib.parse.urlsplit(self.portal_base_url).hostname or "moj.tauron.pl").lower():
            home_resp = self._raw_request("GET", self.portal_base_url)
        if not self._is_authenticated_response(home_resp) or not has_portal_session_marker(home_resp.text):
            raise MojTauronAuthError("Nie udało się potwierdzić zalogowanej sesji w portalu Mój TAURON.")

        self.session.username = username or self.session.username
        hist_accs, ppes = discover_history_accounts_and_ppes(home_resp.text)
        if hist_accs:
            self.session.history_accounts = [a.to_dict() for a in hist_accs]
        if ppes:
            self.session.ppe_numbers = ppes
        try:
            arch_accs = self.discover_accounts()
            if arch_accs:
                self.session.accounts = [a.to_dict() for a in arch_accs]
        except Exception:
            pass
        self._save_session()
        return self.session

    def ensure_session(self) -> None:
        """Ensure `moj.tauron.pl` cookies are active; silently renew via Keycloak SSO cookies if needed."""
        resp = self._raw_request("GET", self.portal_base_url)
        if self._is_authenticated_response(resp) and has_portal_session_marker(resp.text):
            self._save_session()
            return
        # Silent CAS SSO renewal using persisted KEYCLOAK_IDENTITY cookies (no password needed)
        sso_resp = self._raw_request("GET", f"{self.login_base_url}/login", params={"service": self.portal_base_url})
        if self._is_authenticated_response(sso_resp) and has_portal_session_marker(sso_resp.text):
            self._save_session()
            return
        raise MojTauronAuthError("Sesja Mój TAURON wygasła — zaloguj się ponownie w Połączonych kontach.")

    def keepalive_session(self, *, touch_sso: bool = True) -> MojTauronSession:
        """Lightweight keep-alive ping that refreshes both `moj.tauron.pl` (ASP.NET) and Keycloak SSO cookies.

        Does NOT download invoices or PDFs and never uses passwords. If `moj.tauron.pl` is still active
        while Keycloak SSO already hit its max age, non-destructively preserves the active portal cookies.
        """
        resp = self._raw_request("GET", self.portal_base_url)
        portal_ok = self._is_authenticated_response(resp) and has_portal_session_marker(resp.text)
        if not portal_ok:
            sso_resp = self._raw_request("GET", f"{self.login_base_url}/login", params={"service": self.portal_base_url})
            if self._is_authenticated_response(sso_resp) and has_portal_session_marker(sso_resp.text):
                self._save_session()
                return self.session
            raise MojTauronAuthError("Sesja Mój TAURON wygasła — zaloguj się ponownie w Połączonych kontach.")

        if touch_sso:
            saved_cookies = self._dump_cookies()
            try:
                sso_resp = self._raw_request("GET", f"{self.login_base_url}/login", params={"service": self.portal_base_url})
                if not (self._is_authenticated_response(sso_resp) and has_portal_session_marker(sso_resp.text)):
                    # Keycloak SSO already expired — restore valid ASP.NET portal cookies
                    self._load_cookies(saved_cookies)
            except MojTauronError:
                self._load_cookies(saved_cookies)

        self._save_session()
        return self.session

    def _get_portal(
        self,
        path_or_url: str,
        *,
        params: Mapping[str, Any] | None = None,
        accept: str = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    ) -> _HttpResponse:
        url = _safe_tauron_url(path_or_url, self.portal_base_url)
        for attempt in range(2):
            resp = self._raw_request("GET", url, params=params, accept=accept)
            if self._is_authenticated_response(resp):
                return resp
            if attempt == 0:
                self.ensure_session()
                continue
            raise MojTauronAuthError("Sesja Mój TAURON wygasła — zaloguj się ponownie w Połączonych kontach.")
        raise MojTauronAuthError("Sesja Mój TAURON wygasła.")

    def discover_accounts(self) -> list[TauronAccount]:
        resp = self._get_portal(ARCHIVE_PATH)
        accs = discover_archive_accounts(resp.text)
        if accs:
            self.session.accounts = [a.to_dict() for a in accs]
            self._save_session()
        return accs

    def discover_history_accounts(self) -> tuple[list[TauronHistoryAccount], list[str]]:
        resp = self._get_portal(self.portal_base_url)
        accs, ppes = discover_history_accounts_and_ppes(resp.text)
        if accs:
            self.session.history_accounts = [a.to_dict() for a in accs]
        if ppes:
            self.session.ppe_numbers = sorted(set([*self.session.ppe_numbers, *ppes]))
        if accs or ppes:
            self._save_session()
        return accs, ppes

    def iter_invoices(
        self,
        *,
        date_from: dt.date | None = None,
        date_to: dt.date | None = None,
        client_number: str = "",
        include_forecasts: bool = True,
        include_credit_notes: bool = True,
        max_pages: int = 80,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> Iterator[MojTauronInvoice]:
        """Paginate invoices from `/api/sitecore/EbokArchiveDocuments/GetDocuments` across all discovered accounts."""
        end_d = date_to or dt.date.today()
        # Mój TAURON Datepicker allows up to 72 months (6 years) lookback
        start_d = date_from or (end_d - dt.timedelta(days=365 * 6 - 5))
        if start_d > end_d:
            start_d = end_d

        accounts = self.discover_accounts()
        if not accounts and self.session.accounts:
            accounts = [TauronAccount.from_dict(a) for a in self.session.accounts]
        if client_number:
            c_clean = client_number.strip()
            filtered = [a for a in accounts if a.customer == c_clean]
            if filtered:
                accounts = filtered
        if not accounts:
            raise MojTauronPortalError("Nie znaleziono aktywnego konta rozliczeniowego w archiwum dokumentów Mój TAURON.")

        seen_keys: set[str] = set()
        pages_done = 0
        for acc in accounts:
            page_size = max(5, min(50, int(acc.per_page or 5)))
            for page_idx in range(max(1, int(max_pages))):
                first = page_idx * page_size + 1
                last = first + page_size - 1
                params = {
                    "rangeFrom": first,
                    "rangeTo": last,
                    "clientNumber": acc.customer,
                    "clientNumberCheckSum": acc.checksum,
                    "system": acc.system,
                    "from": start_d.strftime("%d.%m.%Y"),
                    "to": end_d.strftime("%d.%m.%Y"),
                    "docKind": "All",
                    "docNumber": "",
                }
                resp = self._get_portal(acc.api_url or DOCUMENTS_API_PATH, params=params, accept="application/json")
                try:
                    payload = json.loads(resp.text)
                except ValueError as exc:
                    raise MojTauronPortalError("Nieprawidłowa odpowiedź JSON z archiwum dokumentów Mój TAURON.") from exc
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except ValueError:
                        payload = {}
                if not isinstance(payload, Mapping) or str(payload.get("Status") or "").upper() != "OK":
                    raise MojTauronPortalError(
                        f"Błąd pobierania dokumentów Mój TAURON: {payload.get('Status') if isinstance(payload, Mapping) else 'nieznany'}"
                    )
                rows = payload.get("Documents")
                if not isinstance(rows, list):
                    break
                total = int(payload.get("TotalNumber") or len(rows))
                pages_done += 1
                if progress_cb:
                    est_pages = max(1, (total + page_size - 1) // page_size)
                    progress_cb(
                        {
                            "stage": "Pobieranie faktur Mój TAURON",
                            "done": min(pages_done, est_pages),
                            "total": est_pages,
                            "unit": "stron",
                            "detail": f"Konto {acc.customer}: strona {page_idx + 1}/{est_pages} ({total} dokumentów)",
                        }
                    )
                for raw_row in rows:
                    if not isinstance(raw_row, Mapping):
                        continue
                    inv = MojTauronInvoice.from_api(raw_row, account=acc, download_key=acc.download_key)
                    if inv.effective_amount == Decimal("0.00"):
                        continue
                    if inv.effective_amount < Decimal("0.00") and not include_credit_notes:
                        continue
                    if inv.is_forecast and not include_forecasts:
                        continue
                    dedup_key = f"{inv.customer_number}:{inv.doc_id}:{inv.sod_id}"
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)
                    yield inv
                if not rows or (first + len(rows) - 1) >= total:
                    break
        self._save_session()

    def download_invoice_pdf(self, invoice: MojTauronInvoice) -> bytes | None:
        """Download invoice PDF via `invoice.download_url` (handles TAURON base64 JSON wrapper AND raw PDF)."""
        if not invoice.download_url:
            return None
        try:
            resp = self._get_portal(invoice.download_url, accept="application/json,application/pdf,*/*")
        except Exception:
            return None
        if resp.body.lstrip().startswith(b"%PDF"):
            return resp.body
        try:
            obj = json.loads(resp.text)
            if isinstance(obj, str):
                obj = json.loads(obj)
            if isinstance(obj, Mapping):
                st = str(obj.get("Status") or obj.get("status") or "").upper()
                doc_b64 = obj.get("Document") or obj.get("document") or ""
                if (st in ("OK", "") and isinstance(doc_b64, str) and doc_b64.strip()):
                    raw_pdf = base64.b64decode(doc_b64.strip())
                    if raw_pdf:
                        return raw_pdf
        except Exception:
            return None
        return None

    def get_energy_consumption(
        self,
        *,
        billing_number: str,
        pod: str,
        date_from: dt.date,
        date_to: dt.date | None = None,
    ) -> list[TauronEnergyReading]:
        """Fetch billing/monthly kWh consumption from `/api/sitecore/EnergyConsumption/ByPoint`."""
        if not billing_number or not pod:
            return []
        end_d = date_to or dt.date.today()
        resp = self._get_portal(
            ENERGY_BY_POINT_PATH,
            params={
                "billingNumber": billing_number.strip(),
                "from": date_from.isoformat(),
                "to": end_d.isoformat(),
                "Pods": pod.strip(),
            },
            accept="application/json",
        )
        try:
            payload = json.loads(resp.text)
        except ValueError:
            return []
        return parse_energy_consumption_payload(payload, pod=pod.strip())
