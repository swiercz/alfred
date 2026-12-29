"""Standalone Rossmann PL API client for purchase history and receipts."""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import time
import urllib.parse
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from .exceptions import (
    RossmannAPIError,
    RossmannAuthError,
    RossmannNotFoundError,
    RossmannRateLimitError,
)
from .models import (
    AuthSession,
    HistoryFilter,
    HistoryPage,
    NormalizedReceipt,
    NormalizedReceiptItem,
    OfflineOrderDetail,
    OnlineOrderDetail,
    OrderSummary,
    OrderType,
    UserProfile,
    parse_datetime,
    parse_decimal,
)
from .transport import HTTPResponse, HTTPTransport, UrllibTransport

DEFAULT_BASE_URL = "https://www.rossmann.pl"


def _extract_api_errors(payload: Any) -> tuple[str, str | int | None, list[dict[str, Any]]]:
    if not isinstance(payload, Mapping):
        return "", None, []
    errs_raw = payload.get("errors")
    api_errors: list[dict[str, Any]] = []
    if isinstance(errs_raw, list):
        for item in errs_raw:
            if isinstance(item, Mapping):
                api_errors.append(dict(item))
            elif item is not None:
                api_errors.append({"message": str(item)})
    if api_errors:
        first = api_errors[0]
        msg = str(first.get("message") or first.get("description") or first.get("code") or "").strip()
        err_id = first.get("id") or first.get("code")
        return msg, err_id, api_errors
    msg = str(payload.get("message") or payload.get("title") or payload.get("error_description") or payload.get("error") or "").strip()
    return msg, payload.get("code"), []


def _is_waf_block(resp: HTTPResponse) -> bool:
    if resp.status_code not in (403, 503):
        return False
    if resp.header("cf-mitigated"):
        return True
    ct = resp.header("content-type").lower()
    if "text/html" in ct:
        snippet = resp.text()[:2000].lower()
        if any(marker in snippet for marker in ("just a moment", "cf-browser-verification", "challenges.cloudflare.com", "attention required")):
            return True
    return False


class RossmannClient:
    """Client for Rossmann PL web/Klub Rossmann purchase history API.

    Zero external runtime dependencies (uses stdlib `UrllibTransport` by default).
    Supports both email/password login (`POST /auth/token`) and pre-existing JWT
    sessions (`from_token` / `from_session_file`) with automatic JWT refresh.
    """

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        session: AuthSession | None = None,
        transport: HTTPTransport | None = None,
        timeout: float = 20.0,
        auto_refresh: bool = True,
        refresh_leeway_seconds: int = 60,
        request_delay_seconds: float = 0.15,
        on_session_update: Callable[[AuthSession], None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.session: AuthSession | None = session
        self.transport: HTTPTransport = transport or UrllibTransport(timeout=timeout)
        self._owns_transport = transport is None
        self.timeout = float(timeout)
        self.auto_refresh = bool(auto_refresh)
        self.refresh_leeway_seconds = max(0, int(refresh_leeway_seconds))
        self.request_delay_seconds = max(0.0, float(request_delay_seconds))
        self.on_session_update = on_session_update

    def __enter__(self) -> "RossmannClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_transport:
            self.transport.close()

    @classmethod
    def from_token(
        cls,
        access_token: str,
        *,
        expires_at: dt.datetime | int | float | str | None = None,
        username: str = "",
        **kwargs: Any,
    ) -> "RossmannClient":
        """Create a client authenticated with an existing Rossmann Auth V5 JWT token."""
        sess = AuthSession(
            access_token=access_token,
            expires_at=parse_datetime(expires_at) if expires_at is not None else None,
            username=username,
        )
        return cls(session=sess, **kwargs)

    @classmethod
    def from_session_file(cls, path: str | os.PathLike[str], **kwargs: Any) -> "RossmannClient":
        """Create a client by loading a previously saved JSON session file."""
        session = cls.load_session(path)
        return cls(session=session, **kwargs)

    @staticmethod
    def load_session(path: str | os.PathLike[str]) -> AuthSession:
        p = Path(path).expanduser()
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, Mapping) or not (data.get("access_token") or data.get("token")):
            raise RossmannAuthError(f"Plik sesji {p} nie zawiera poprawnego tokena dostępu.")
        return AuthSession.from_dict(data)

    def save_session(self, path: str | os.PathLike[str]) -> Path:
        """Persist only the JWT session (never passwords) with 0600 file permissions."""
        if self.session is None or not self.session.access_token:
            raise RossmannAuthError("Brak aktywnej sesji do zapisania.")
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        payload = json.dumps(self.session.to_dict(), ensure_ascii=False, indent=2) + "\n"
        tmp.write_text(payload, encoding="utf-8")
        try:
            os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        os.replace(tmp, p)
        return p

    def _set_session(self, session: AuthSession) -> AuthSession:
        self.session = session
        if self.on_session_update is not None:
            self.on_session_update(session)
        return session

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def _base_headers(self, *, auth_token: str | None = None, accept: str = "application/json") -> dict[str, str]:
        hdrs = {
            "Accept": accept,
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/profil/zamowienia",
        }
        if auth_token:
            hdrs["Authorization"] = f"Bearer {auth_token}"
        return hdrs

    def _raise_for_response(self, resp: HTTPResponse, *, context: str = "") -> None:
        if 200 <= resp.status_code < 300:
            return
        body_text = resp.text()
        payload: Any = None
        try:
            payload = resp.json()
        except Exception:
            payload = None
        api_msg, err_id, api_errors = _extract_api_errors(payload)
        prefix = f"{context}: " if context else ""
        detail = api_msg or body_text[:300].strip() or f"HTTP {resp.status_code}"

        if resp.status_code == 429:
            ra_raw = resp.header("Retry-After")
            ra_val: float | None = None
            if ra_raw:
                try:
                    ra_val = float(ra_raw)
                except ValueError:
                    ra_val = None
            raise RossmannRateLimitError(
                f"{prefix}Zbyt wiele zapytań (HTTP 429): {detail}",
                retry_after_seconds=ra_val,
                status_code=429,
                url=resp.url,
                response_body=body_text[:1000],
                api_errors=api_errors,
            )

        if resp.status_code in (401, 403):
            waf = _is_waf_block(resp)
            if waf:
                msg = (
                    f"{prefix}Żądanie zablokowane przez ochronę anty-botową/WAF (HTTP {resp.status_code}). "
                    "Zaloguj się w przeglądarce i użyj `RossmannClient.from_token(...)`."
                )
            else:
                msg = f"{prefix}Błąd autoryzacji (HTTP {resp.status_code}): {detail}"
            raise RossmannAuthError(
                msg,
                status_code=resp.status_code,
                url=resp.url,
                response_body=body_text[:1000],
                error_id=err_id,
                api_errors=api_errors,
                is_waf_blocked=waf,
            )

        if resp.status_code == 404:
            raise RossmannNotFoundError(
                f"{prefix}Nie znaleziono zasobu (HTTP 404): {detail}",
                status_code=404,
                url=resp.url,
                response_body=body_text[:1000],
                error_id=err_id,
                api_errors=api_errors,
            )

        raise RossmannAPIError(
            f"{prefix}Błąd API Rossmann (HTTP {resp.status_code}): {detail}",
            status_code=resp.status_code,
            url=resp.url,
            response_body=body_text[:1000],
            error_id=err_id,
            api_errors=api_errors,
        )

    def _parse_token_response(self, resp: HTTPResponse, *, username: str = "", context: str) -> AuthSession:
        self._raise_for_response(resp, context=context)
        try:
            payload = resp.json()
        except Exception as exc:
            raise RossmannAuthError(
                f"{context}: Niepoprawna odpowiedź JSON z serwera auth.",
                status_code=resp.status_code,
                url=resp.url,
                response_body=resp.text()[:500],
            ) from exc

        data = payload.get("data") if isinstance(payload, Mapping) and isinstance(payload.get("data"), Mapping) else payload
        token = str((data or {}).get("token") or (data or {}).get("accessToken") or "").strip()
        if not token:
            api_msg, err_id, api_errors = _extract_api_errors(payload)
            raise RossmannAuthError(
                f"{context}: Brak tokena w odpowiedzi API ({api_msg or 'nieznany błąd'}).",
                status_code=resp.status_code,
                url=resp.url,
                response_body=resp.text()[:500],
                error_id=err_id,
                api_errors=api_errors,
            )
        expiry_raw = (data or {}).get("expiry")
        expires_at = parse_datetime(expiry_raw) if expiry_raw is not None else None
        return self._set_session(
            AuthSession(
                access_token=token,
                expires_at=expires_at,
                username=username or (self.session.username if self.session else ""),
            )
        )

    # ------------------------------------------------------------------
    # Authentication (Auth V5)
    # ------------------------------------------------------------------

    def login(self, username: str, password: str) -> AuthSession:
        """Authenticate against `POST /auth/token` using Rossmann email/login and password."""
        u = (username or "").strip()
        if not u or not password:
            raise RossmannAuthError("Wymagany jest login (e-mail) oraz hasło.")
        url = self._url("/auth/token")
        headers = self._base_headers()
        headers["Referer"] = f"{self.base_url}/logowanie"
        resp = self.transport.request(
            "POST",
            url,
            headers=headers,
            json_body={"userName": u, "password": password},
            timeout=self.timeout,
        )
        return self._parse_token_response(resp, username=u, context="Logowanie")

    def refresh_token(self, token: str | None = None) -> AuthSession:
        """Refresh a Rossmann Auth V5 JWT via `POST /auth/tokens/refreshment`."""
        tok = (token or (self.session.access_token if self.session else "")).strip()
        if not tok:
            raise RossmannAuthError("Brak tokena do odświeżenia — zaloguj się ponownie.")
        url = self._url("/auth/tokens/refreshment")
        resp = self.transport.request(
            "POST",
            url,
            headers=self._base_headers(),
            json_body={"token": tok},
            timeout=self.timeout,
        )
        return self._parse_token_response(resp, context="Odświeżanie tokena")

    def _ensure_token(self) -> str:
        if self.session is None or not self.session.access_token:
            raise RossmannAuthError("Klient nie jest uwierzytelniony. Wywołaj `login(...)` lub `from_token(...)`.")
        if self.auto_refresh and self.session.is_expired(leeway_seconds=self.refresh_leeway_seconds):
            self.refresh_token()
        return self.session.access_token

    def _authed_request(
        self,
        method: str,
        path: str,
        *,
        accept: str = "application/json",
        json_body: Any = None,
        context: str = "",
    ) -> HTTPResponse:
        token = self._ensure_token()
        url = self._url(path)
        resp = self.transport.request(
            method,
            url,
            headers=self._base_headers(auth_token=token, accept=accept),
            json_body=json_body,
            timeout=self.timeout,
        )
        if resp.status_code == 401 and self.auto_refresh:
            # Mirror Rossmann frontend's 401 refresh-and-retry interceptor once.
            new_sess = self.refresh_token(token)
            resp = self.transport.request(
                method,
                url,
                headers=self._base_headers(auth_token=new_sess.access_token, accept=accept),
                json_body=json_body,
                timeout=self.timeout,
            )
        self._raise_for_response(resp, context=context)
        return resp

    def _authed_get_json(self, path: str, *, context: str = "") -> Any:
        resp = self._authed_request("GET", path, context=context)
        try:
            return resp.json()
        except Exception as exc:
            raise RossmannAPIError(
                f"{context or path}: Niepoprawny JSON w odpowiedzi API.",
                status_code=resp.status_code,
                url=resp.url,
                response_body=resp.text()[:500],
            ) from exc

    # ------------------------------------------------------------------
    # User & Account Info
    # ------------------------------------------------------------------

    def get_user(self) -> UserProfile:
        """Fetch authenticated user profile (`GET /usr/api/user`)."""
        ts = int(time.time() * 1000)
        payload = self._authed_get_json(f"/usr/api/user?timestamp={ts}", context="Profil użytkownika")
        if not isinstance(payload, Mapping):
            raise RossmannAPIError("Nieoczekiwany format odpowiedzi profilu użytkownika.")
        return UserProfile.from_api(payload)

    def get_crm_info(self) -> dict[str, Any]:
        """Fetch Klub Rossmann / CRM user metadata (`GET /usr/api/users/crm`)."""
        payload = self._authed_get_json("/usr/api/users/crm", context="Dane CRM")
        if isinstance(payload, Mapping):
            inner = payload.get("data")
            if isinstance(inner, Mapping):
                return dict(inner)
            if isinstance(inner, bool):
                return {"is_crm_member": inner}
            return dict(payload)
        return {"raw": payload}

    # ------------------------------------------------------------------
    # Purchase History (In-store Offline + Online + Rossmann GO)
    # ------------------------------------------------------------------

    def get_history_filters(self) -> list[HistoryFilter]:
        """Fetch available history filter categories (`GET /orders/order/grouped-history/filters`)."""
        payload = self._authed_get_json("/orders/order/grouped-history/filters", context="Filtry historii")
        if not isinstance(payload, Mapping):
            return []
        raw_filters = payload.get("filters")
        if raw_filters is None and isinstance(payload.get("data"), Mapping):
            raw_filters = payload["data"].get("filters")
        if not isinstance(raw_filters, list):
            return []
        return [HistoryFilter.from_api(f) for f in raw_filters if isinstance(f, Mapping)]

    def get_history_page(
        self,
        *,
        rows_count: int = 10,
        start_index: int = 0,
        order_type: OrderType | int | str | None = None,
        last_date: str | dt.datetime | dt.date | None = None,
    ) -> HistoryPage:
        """Fetch a single page from `GET /orders/order/grouped-history`."""
        rc = max(1, min(int(rows_count), 100))
        si = max(0, int(start_index))
        params: list[tuple[str, str]] = [
            ("rowsCount", str(rc)),
            ("startIndex", str(si)),
        ]
        resolved_type = OrderType.from_raw(order_type) if order_type is not None else None
        if resolved_type is not None:
            params.append(("orderType", str(int(resolved_type))))
        elif isinstance(order_type, int):
            params.append(("orderType", str(order_type)))

        if last_date is not None:
            if isinstance(last_date, dt.datetime):
                ld_str = last_date.isoformat()
            elif isinstance(last_date, dt.date):
                ld_str = last_date.isoformat()
            else:
                ld_str = str(last_date).strip()
            if ld_str:
                params.append(("lastDate", ld_str))

        qs = urllib.parse.urlencode(params)
        payload = self._authed_get_json(f"/orders/order/grouped-history?{qs}", context="Historia zakupów")
        data = payload
        if isinstance(payload, Mapping) and "orders" not in payload and isinstance(payload.get("data"), Mapping):
            data = payload["data"]
        if not isinstance(data, Mapping):
            data = {}
        orders_raw = data.get("orders") or []
        orders = tuple(OrderSummary.from_api(o) for o in orders_raw if isinstance(o, Mapping))
        savings_raw = data.get("customerSavings")
        savings = parse_decimal(savings_raw) if savings_raw is not None else None
        return HistoryPage(
            orders=orders,
            customer_savings=savings,
            start_index=si,
            rows_count=rc,
            raw=dict(data),
        )

    def iter_history(
        self,
        *,
        order_type: OrderType | int | str | None = None,
        since: dt.date | dt.datetime | str | None = None,
        until: dt.date | dt.datetime | str | None = None,
        rows_count: int = 10,
        limit: int | None = None,
        max_pages: int = 200,
    ) -> Iterator[OrderSummary]:
        """Iterate through Rossmann purchase history pages newest-first with cursor pagination."""
        since_date = self._coerce_date(since)
        until_date = self._coerce_date(until)
        start_index = 0
        last_date: str | None = None
        seen_keys: set[tuple[Any, str]] = set()
        yielded = 0

        for page_idx in range(max(1, int(max_pages))):
            if page_idx > 0 and self.request_delay_seconds > 0:
                time.sleep(self.request_delay_seconds)
            page = self.get_history_page(
                rows_count=rows_count,
                start_index=start_index,
                order_type=order_type,
                last_date=last_date,
            )
            if not page.orders:
                break

            reached_before_since = False
            new_on_page = 0
            for order in page.orders:
                dedup_key = (order.order_type_raw, order.detail_id or f"{order.order_date_raw}:{order.price}")
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
                new_on_page += 1

                p_date = order.purchase_date
                if until_date is not None and p_date is not None and p_date > until_date:
                    continue
                if since_date is not None and p_date is not None and p_date < since_date:
                    reached_before_since = True
                    break

                yield order
                yielded += 1
                if limit is not None and yielded >= limit:
                    return

            if reached_before_since or not page.has_more or new_on_page == 0:
                break
            start_index = page.next_start_index
            last_date = page.next_last_date

    def get_offline_order(self, transaction_id: str | int) -> OfflineOrderDetail:
        """Fetch full in-store receipt details (`GET /orders/order/offline/{transactionId}`)."""
        tx = str(transaction_id).strip()
        if not tx:
            raise ValueError("transaction_id nie może być pusty.")
        enc = urllib.parse.quote(tx, safe="")
        payload = self._authed_get_json(f"/orders/order/offline/{enc}", context=f"Zakup stacjonarny #{tx}")
        if not isinstance(payload, Mapping):
            raise RossmannAPIError(f"Nieoczekiwana odpowiedź dla transakcji #{tx}.")
        return OfflineOrderDetail.from_api(payload)

    def get_online_order(self, order_id: str | int, *, order_token: str | None = None) -> OnlineOrderDetail:
        """Fetch full online / Rossmann GO order details (`GET /orders/order/online/{orderId}`)."""
        oid = str(order_id).strip()
        if not oid:
            raise ValueError("order_id nie może być pusty.")
        enc = urllib.parse.quote(oid, safe="")
        ts = int(time.time() * 1000)
        q_parts = []
        if order_token:
            q_parts.append(f"orderToken={urllib.parse.quote(order_token, safe='')}")
        q_parts.append(f"timestamp={ts}")
        payload = self._authed_get_json(
            f"/orders/order/online/{enc}?{'&'.join(q_parts)}",
            context=f"Zamówienie online #{oid}",
        )
        if not isinstance(payload, Mapping):
            raise RossmannAPIError(f"Nieoczekiwana odpowiedź dla zamówienia #{oid}.")
        return OnlineOrderDetail.from_api(payload)

    def get_order_detail(self, summary: OrderSummary) -> OfflineOrderDetail | OnlineOrderDetail:
        """Fetch the matching detail object (offline or online) for an `OrderSummary`."""
        did = summary.detail_id
        if not did:
            raise ValueError("Wpis historii nie zawiera identyfikatora orderId ani transactionId.")
        if summary.is_offline:
            return self.get_offline_order(did)
        return self.get_online_order(did)

    def download_einvoice_pdf(self, order_id: str | int) -> bytes:
        """Download e-invoice PDF bytes for an online order (`GET /scanandgo/api/Orders/einvoices/{orderId}`)."""
        oid = str(order_id).strip()
        if not oid:
            raise ValueError("order_id nie może być pusty.")
        enc = urllib.parse.quote(oid, safe="")
        resp = self._authed_request(
            "GET",
            f"/scanandgo/api/Orders/einvoices/{enc}",
            accept="application/pdf, application/octet-stream, */*",
            context=f"E-faktura #{oid}",
        )
        return resp.body

    # ------------------------------------------------------------------
    # Normalization & High-Level Iteration
    # ------------------------------------------------------------------

    @staticmethod
    def normalize_order(
        summary: OrderSummary | None = None,
        detail: OfflineOrderDetail | OnlineOrderDetail | None = None,
    ) -> NormalizedReceipt:
        """Convert Rossmann summary and/or detail objects into a clean `NormalizedReceipt`."""
        if summary is None and detail is None:
            raise ValueError("Podaj przynajmniej `summary` lub `detail`.")

        if isinstance(detail, OfflineOrderDetail):
            ext_id = detail.transaction_id or (summary.detail_id if summary else "")
            dt_obj = detail.date_add or (summary.order_date if summary else None)
            dt_raw = detail.date_add_raw or (summary.order_date_raw if summary else "")
            addr_s = detail.store_address.formatted if detail.store_address else ""
            shop_part = f" #{detail.shop_number}" if detail.shop_number else ""
            merchant = f"Rossmann{shop_part} — {addr_s}" if addr_s else f"Rossmann{shop_part}"
            ps = detail.payment_summary
            total = ps.total_price if ps.total_price > 0 else (summary.price if summary else Decimal("0.00"))
            items = tuple(
                NormalizedReceiptItem(
                    product_id=p.product_id,
                    brand=p.brand,
                    name=p.name,
                    caption=p.caption,
                    full_name=p.full_name,
                    quantity=p.effective_quantity,
                    unit=p.unit or "szt.",
                    unit_price=p.unit_price,
                    total_price=p.effective_total_price,
                    url=p.navigate_url,
                    picture_url=p.picture,
                    is_food=p.is_food,
                    category_slug=p.category_slug,
                )
                for p in detail.products
                if p.effective_quantity > 0
            )
            return NormalizedReceipt(
                provider="rossmann",
                kind="offline",
                external_id=ext_id,
                external_key=f"rossmann:offline:{ext_id}",
                merchant=merchant.strip(),
                purchase_date=dt_obj.date() if dt_obj else None,
                purchase_datetime=dt_obj.isoformat() if dt_obj else dt_raw,
                total_amount=total,
                products_cost=ps.products_cost,
                delivery_cost=ps.delivery_cost,
                discount_total=ps.sum_of_discount,
                status=summary.status if summary else "Zrealizowane",
                shop_number=detail.shop_number,
                ticket_number=detail.ticket_number,
                cash_register_number=detail.cash_register_machine_number or detail.cash_register_number,
                can_download_invoice=False,
                items=items,
                discounts=ps.discounts,
                payments=ps.payments,
                raw=detail.raw,
            )

        if isinstance(detail, OnlineOrderDetail):
            ext_id = detail.order_id or (summary.detail_id if summary else "")
            otype = detail.order_type or (summary.order_type if summary else OrderType.SHOPPING_ONLINE)
            kind = {
                OrderType.ROSSMANN_GO: "rossmann_go",
                OrderType.GIFT_CARDS: "gift_card",
            }.get(otype, "online")
            dt_obj = detail.date_add or (summary.order_date if summary else None)
            dt_raw = detail.date_add_raw or (summary.order_date_raw if summary else "")
            addr_s = detail.store_address.formatted if detail.store_address else ""
            if kind == "rossmann_go":
                merchant = f"Rossmann GO — {addr_s}" if addr_s else "Rossmann GO"
            else:
                merchant = f"Rossmann.pl — {addr_s}" if addr_s else "Rossmann.pl"
            ps = detail.payment_summary
            total = ps.total_price if ps.total_price > 0 else (summary.price if summary else Decimal("0.00"))
            items = tuple(
                NormalizedReceiptItem(
                    product_id=p.product_id,
                    brand=p.brand,
                    name=p.name,
                    caption=p.caption,
                    full_name=p.full_name,
                    quantity=p.effective_quantity,
                    unit=p.unit or "szt.",
                    unit_price=p.unit_price,
                    total_price=p.effective_total_price,
                    url=p.navigate_url,
                    picture_url=p.picture,
                    is_food=p.is_food,
                    category_slug=p.category_slug,
                )
                for p in detail.products
                if p.effective_quantity > 0
            )
            return NormalizedReceipt(
                provider="rossmann",
                kind=kind,
                external_id=ext_id,
                external_key=f"rossmann:{kind}:{ext_id}",
                merchant=merchant.strip(),
                purchase_date=dt_obj.date() if dt_obj else None,
                purchase_datetime=dt_obj.isoformat() if dt_obj else dt_raw,
                total_amount=total,
                products_cost=ps.products_cost,
                delivery_cost=ps.delivery_cost,
                discount_total=ps.sum_of_discount,
                status=detail.status or (summary.status if summary else ""),
                can_download_invoice=detail.can_get_invoice,
                items=items,
                discounts=ps.discounts,
                payments=ps.payments,
                raw=detail.raw,
            )

        assert summary is not None
        kind = {
            OrderType.SHOPPING_OFFLINE: "offline",
            OrderType.ROSSMANN_GO: "rossmann_go",
            OrderType.GIFT_CARDS: "gift_card",
        }.get(summary.order_type, "online")
        ext_id = summary.detail_id or f"{summary.order_date_raw}:{summary.price}"
        merchant = "Rossmann" if kind == "offline" else ("Rossmann GO" if kind == "rossmann_go" else "Rossmann.pl")
        return NormalizedReceipt(
            provider="rossmann",
            kind=kind,
            external_id=ext_id,
            external_key=f"rossmann:{kind}:{ext_id}",
            merchant=merchant,
            purchase_date=summary.purchase_date,
            purchase_datetime=summary.order_date.isoformat() if summary.order_date else summary.order_date_raw,
            total_amount=summary.price,
            status=summary.status,
            raw=summary.raw,
        )

    def iter_receipts(
        self,
        *,
        order_type: OrderType | int | str | None = None,
        since: dt.date | dt.datetime | str | None = None,
        until: dt.date | dt.datetime | str | None = None,
        limit: int | None = None,
        rows_count: int = 10,
        include_details: bool = True,
        skip_detail_errors: bool = False,
    ) -> Iterator[NormalizedReceipt]:
        """High-level iterator returning normalized Rossmann receipts (optionally enriched with full line items)."""
        for idx, summary in enumerate(
            self.iter_history(
                order_type=order_type,
                since=since,
                until=until,
                rows_count=rows_count,
                limit=limit,
            )
        ):
            if not include_details or not summary.detail_id:
                yield self.normalize_order(summary=summary)
                continue
            if idx > 0 and self.request_delay_seconds > 0:
                time.sleep(self.request_delay_seconds)
            try:
                detail = self.get_order_detail(summary)
                yield self.normalize_order(summary=summary, detail=detail)
            except RossmannNotFoundError:
                if not skip_detail_errors:
                    raise
                yield self.normalize_order(summary=summary)
            except RossmannAPIError:
                if not skip_detail_errors:
                    raise
                yield self.normalize_order(summary=summary)

    @staticmethod
    def _coerce_date(value: dt.date | dt.datetime | str | None) -> dt.date | None:
        if value is None or value == "":
            return None
        if isinstance(value, dt.datetime):
            return value.date()
        if isinstance(value, dt.date):
            return value
        parsed = parse_datetime(value)
        return parsed.date() if parsed else None
