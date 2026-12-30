"""Automatic E-Receipt (E-Paragony) integrations for Lidl Plus, Moja Biedronka & Rossmann PL (Poland).

Design & security guarantees:
- 100% Python standard library (zero extra container packages required).
- Supports multiple household accounts (e.g. separate Przemek & Marta Lidl Plus / Biedronka / Rossmann accounts).
- Strictly sanctioned user authentication (ZERO CAPTCHA/Cloudflare/anti-bot bypass):
  1. Lidl Plus: Official OAuth2 PKCE login link opened in the user's own browser + automatic
     refresh_token rotation (`accounts.lidl.com/connect/token`) + `tickets.lidlplus.com` v2/v3/v1 API.
  2. Moja Biedronka: Official Keycloak OAuth2 PKCE link (`konto.biedronka.pl/realms/loyalty`),
     direct refresh/bearer token paste + customizable API endpoint path, OR zero-breakage
     automatic IMAP e-mail e-paragon ingestion (works for Biedronka, Lidl & Rossmann!).
  3. Rossmann PL: Powered by the standalone `libs/rossmann-client` library (`POST /auth/token`
     Auth V5 login storing ONLY the rotating JWT session, never plaintext password +
     `GET /orders/order/grouped-history`, `/orders/order/offline/{id}`, `/orders/order/online/{id}`).
  4. Instant multi-file import for official `.json` / `.html` e-paragon exports (Moja Biedronka,
     Lidl Plus, Rossmann PL, Polish MF e-Paragony HUB format).
- Preserves exact line-item quantities, weights (`kg`/`g`/`l`/`szt`), unit prices, and discounts.
- Strict idempotency: deduplicates by unique `external_receipt_key` AND soft-deduplicates against
  already-logged OCR/manual receipts (same date + store chain + identical total ±0.01 PLN).
- Archives raw e-receipt payloads permanently in local `AssetStore` (`/data/assets/receipts/`).
- Optional automatic check-off of matching open items on Alfred's Shopping List.
"""

from __future__ import annotations

import base64
import datetime as dt
import email
import email.header
import hashlib
import html
import imaplib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import ssl
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Sequence

from .egress import sanitize_untrusted
from .household_ledger import (
    ExpenseManager,
    ShoppingListManager,
    guess_expense_category,
    normalize_beneficiary,
    normalize_payer,
    normalize_scope,
    parse_date_safe,
)

log = logging.getLogger("alfred.ereceipts")

VALID_ERECEIPT_PROVIDERS: tuple[str, ...] = ("lidl", "biedronka", "rossmann", "myorlen", "tauron")
KEEPALIVE_ERECEIPT_PROVIDERS: tuple[str, ...] = ("myorlen", "tauron")
DEFAULT_KEEPALIVE_INTERVAL_MINUTES: int = 10
VALID_ERECEIPT_AUTH_MODES: tuple[str, ...] = ("oauth_token", "session_token", "imap_email", "credentials")

ERECEIPTS_SYNC_LOCK_KEY = "alfred:ereceipts:sync_lock"
ERECEIPTS_LAST_SYNC_KEY = "alfred:ereceipts:last_sync"
_LOCAL_ERECEIPT_LOCK = threading.Lock()
_LOCAL_ERECEIPT_OWNER: str | None = None

# Lidl Plus official identity & tickets endpoints
LIDL_AUTH_URL = "https://accounts.lidl.com/connect/authorize"
LIDL_TOKEN_URL = "https://accounts.lidl.com/connect/token"
LIDL_CLIENT_ID = "LidlPlusNativeClient"
LIDL_BASIC_AUTH = "Basic TGlkbFBsdXNOYXRpdmVDbGllbnQ6c2VjcmV0"
LIDL_REDIRECT_URI = "com.lidlplus.app://callback"
LIDL_TICKETS_BASE = "https://tickets.lidlplus.com"
LIDL_DEFAULT_APP_VERSION = "17.20.1"

# Moja Biedronka Keycloak OIDC & v8 REST API defaults (modeled on home-assistant-mojabiedronka)
BIEDRONKA_AUTH_URL = "https://konto.biedronka.pl/realms/loyalty/protocol/openid-connect/auth"
BIEDRONKA_TOKEN_URL = "https://konto.biedronka.pl/realms/loyalty/protocol/openid-connect/token"
BIEDRONKA_CLIENT_ID = "cma20"
BIEDRONKA_REDIRECT_URI = "app://cma20.biedronka.pl"
BIEDRONKA_API_BASE = "https://api.prod.biedronka.cloud/api/v8"
BIEDRONKA_DEFAULT_APP_VERSION = "2.27.0"
BIEDRONKA_MIN_VERSION_HEADER = "min-supported-version-android"

PROVIDER_DISPLAY: dict[str, dict[str, str]] = {
    "lidl": {
        "name": "Lidl Plus",
        "merchant_prefix": "Lidl",
        "source_key": "eparagon_lidl",
        "icon": "🟡",
    },
    "biedronka": {
        "name": "Moja Biedronka",
        "merchant_prefix": "Biedronka",
        "source_key": "eparagon_biedronka",
        "icon": "🐞",
    },
    "rossmann": {
        "name": "Rossmann PL",
        "merchant_prefix": "Rossmann",
        "source_key": "eparagon_rossmann",
        "icon": "💄",
    },
    "myorlen": {
        "name": "eBOK myORLEN (Gaz)",
        "merchant_prefix": "myORLEN (Gaz)",
        "source_key": "eparagon_myorlen",
        "icon": "🔥",
    },
    "tauron": {
        "name": "Mój TAURON (Prąd)",
        "merchant_prefix": "TAURON (Prąd)",
        "source_key": "eparagon_tauron",
        "icon": "⚡",
    },
}

ROSSMANN_DEFAULT_BASE_URL = "https://www.rossmann.pl"
MYORLEN_DEFAULT_BASE_URL = "https://ebok.myorlen.pl"
TAURON_DEFAULT_PORTAL_URL = "https://moj.tauron.pl"
TAURON_DEFAULT_LOGIN_URL = "https://logowanie.tauron.pl"


def _import_myorlen_client() -> Any:
    """Import the standalone `myorlen_client` library (`libs/myorlen-client/src`)."""
    try:
        import myorlen_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return myorlen_client
    except ImportError:
        lib_src = Path(__file__).resolve().parent.parent / "libs" / "myorlen-client" / "src"
        if lib_src.is_dir() and str(lib_src) not in sys.path:
            sys.path.insert(0, str(lib_src))
        import myorlen_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return myorlen_client


def login_myorlen_account(
    username: str,
    password: str,
    *,
    login_mode: str = "auto",
    base_url: str = MYORLEN_DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Authenticate against eBOK myORLEN (classic or OrlenID SSO) and return session tokens (never stores password).

    If OrlenID requests an SMS/OTP verification code, returns `{"mfa_required": True, "mfa_state": {...}, "message": ...}`.
    """
    mc = _import_myorlen_client()
    eff_base = (base_url or MYORLEN_DEFAULT_BASE_URL).strip().rstrip("/") or MYORLEN_DEFAULT_BASE_URL
    try:
        with mc.MyOrlenClient(base_url=eff_base) as client:
            sess = client.login(username, password, mode=login_mode)
            creds = {**sess.to_dict(), "api_base_url": eff_base}
            try:
                ud = client.get_user_data()
                if ud.get("Email"):
                    creds["username"] = str(ud["Email"]).strip()
            except Exception:
                pass
            return {"mfa_required": False, "credentials": creds}
    except mc.MyOrlenMfaRequired as mfa_exc:
        return {
            "mfa_required": True,
            "message": str(mfa_exc),
            "mfa_state": {**dict(mfa_exc.mfa_state), "api_base_url": eff_base},
        }
    except mc.MyOrlenAuthError as exc:
        raise EReceiptAuthError(str(exc)) from exc
    except mc.MyOrlenError as exc:
        raise EReceiptError(str(exc)) from exc


def complete_myorlen_mfa(
    code: str,
    *,
    mfa_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Complete an OrlenID SMS/OTP login step and return persistent session credentials."""
    mc = _import_myorlen_client()
    eff_base = str(mfa_state.get("api_base_url") or MYORLEN_DEFAULT_BASE_URL).strip().rstrip("/") or MYORLEN_DEFAULT_BASE_URL
    try:
        with mc.MyOrlenClient(base_url=eff_base) as client:
            sess = client.complete_orlenid_mfa(code, mfa_state=mfa_state)
            creds = {**sess.to_dict(), "api_base_url": eff_base}
            try:
                ud = client.get_user_data()
                if ud.get("Email"):
                    creds["username"] = str(ud["Email"]).strip()
            except Exception:
                pass
            return creds
    except mc.MyOrlenAuthError as exc:
        raise EReceiptAuthError(str(exc)) from exc
    except mc.MyOrlenError as exc:
        raise EReceiptError(str(exc)) from exc


def _detect_prepaid_forecast(
    *,
    is_forecast: bool,
    is_paid: bool,
    due_date: dt.date | None,
    period_start: dt.date | None,
    period_end: dt.date | None,
    paid_date: dt.date | None,
    today: dt.date | None = None,
    existing_meta: Mapping[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Detect whether a paid utility forecast was paid in advance (ahead of due date or consumption period).

    Preserves historical `prepaid_in_advance=True` and `paid_detected_date` from `existing_meta`
    even after calendar `today` eventually advances past the forecast's `due_date`.
    """
    ref_today = today or dt.date.today()
    ex = existing_meta if isinstance(existing_meta, Mapping) else {}
    ex_detected = str(ex.get("paid_detected_date") or "").strip()[:10] or None
    if not is_forecast or not is_paid:
        return False, None
    was_prepaid = bool(ex.get("prepaid_in_advance", False))
    paid_ahead_now = bool(
        (isinstance(period_start, dt.date) and period_start > ref_today)
        or (isinstance(due_date, dt.date) and (due_date.year, due_date.month) > (ref_today.year, ref_today.month))
        or (isinstance(due_date, dt.date) and (due_date - ref_today).days >= 14)
        or (isinstance(paid_date, dt.date) and isinstance(period_start, dt.date) and paid_date < period_start)
        or (isinstance(paid_date, dt.date) and isinstance(due_date, dt.date) and (due_date - paid_date).days >= 14)
    )
    prepaid = was_prepaid or paid_ahead_now
    if isinstance(paid_date, dt.date):
        det_iso: str | None = paid_date.isoformat()
    elif ex_detected:
        det_iso = ex_detected
    elif prepaid:
        det_iso = ref_today.isoformat()
    else:
        det_iso = None
    return prepaid, det_iso


def _build_pending_forecast_entry(rec: "NormalizedEReceipt", *, account_id: int) -> dict[str, Any]:
    """Serialize an unpaid utility forecast for storage on the connected account's upcoming schedule."""
    um = rec.utility_meta if isinstance(rec.utility_meta, Mapping) else {}
    return {
        "account_id": int(account_id),
        "provider": rec.provider,
        "utility_type": str(um.get("utility_type") or ("electricity" if rec.provider == "tauron" else "gas")),
        "external_key": rec.external_key,
        "document_number": rec.document_number or rec.external_id,
        "bundle_number": str(um.get("bundle_number") or ""),
        "installment_index": um.get("installment_index"),
        "installments_total": um.get("installments_total"),
        "title": rec.title_override or rec.merchant,
        "merchant": rec.merchant,
        "kind_label": str(um.get("kind_label") or "Prognoza"),
        "amount": float(rec.total_amount),
        "currency": rec.currency or "PLN",
        "expense_date": rec.purchase_date.isoformat() if isinstance(rec.purchase_date, dt.date) else None,
        "attributed_month": str(um.get("attributed_month") or (rec.purchase_date.strftime("%Y-%m") if isinstance(rec.purchase_date, dt.date) else "")),
        "due_date": rec.due_date.isoformat() if isinstance(rec.due_date, dt.date) else (um.get("due_date") or None),
        "issue_date": um.get("issue_date"),
        "period_start": um.get("period_start"),
        "period_end": um.get("period_end"),
        "wear_kwh": um.get("wear_kwh"),
        "wear_m3": um.get("wear_m3"),
        "agreement_number": str(um.get("agreement_number") or ""),
        "ppe_number": str(um.get("ppe_number") or um.get("meter_id") or ""),
        "ppe_address": str(um.get("ppe_address") or ""),
        "billing_cycle": um.get("billing_cycle"),
        "billing_cycle_months": um.get("billing_cycle_months"),
        "linked_recurring_id": rec.recurring_id,
        "notes": rec.notes,
        "utility_meta": dict(um),
    }


def convert_myorlen_invoice(
    inv: Any,
    *,
    linked_recurring: Mapping[str, Any] | None = None,
    pdf_bytes: bytes | None = None,
    paid_date: dt.date | None = None,
    paid_date_source: str = "",
    today: dt.date | None = None,
    existing_meta: Mapping[str, Any] | None = None,
) -> NormalizedEReceipt | None:
    """Convert a `myorlen_client.MyOrlenInvoice` into Alfred's `NormalizedEReceipt` (section='bills').

    Attributes `purchase_date` to the invoice's billing period (NOT its issue date), while preserving
    `issue_date`, `due_date`, `paid_date`, `period_start`, `period_end`, and consumption (`wear_m3`,
    `wear_kwh`) inside structured `utility_meta`.
    """
    if inv is None:
        return None
    amt = _to_decimal(getattr(inv, "effective_amount", None), Decimal("0.00"))
    if amt <= Decimal("0.00"):
        return None
    num = str(getattr(inv, "number", "") or "").strip()
    attr_date = getattr(inv, "attributed_period_date", None) or getattr(inv, "effective_date", None)
    if not isinstance(attr_date, dt.date):
        attr_date = dt.date.today()
    issue_d = getattr(inv, "issue_date", None)
    sell_d = getattr(inv, "sell_date", None)
    due_d = getattr(inv, "due_date", None)
    p_start = getattr(inv, "period_start", None)
    p_end = getattr(inv, "period_end", None)
    eff_paid_d = paid_date if isinstance(paid_date, dt.date) else getattr(inv, "paid_date", None)
    eff_paid_src = paid_date_source or ("invoice_field" if getattr(inv, "paid_date", None) else "")
    wear_m3 = getattr(inv, "wear_m3", None)
    wear_kwh = getattr(inv, "wear_kwh", None)
    is_paid = bool(getattr(inv, "is_paid", False))
    is_forecast = bool(getattr(inv, "is_forecast", False))
    is_interest = bool(getattr(inv, "is_interest_note", False))
    is_credit = bool(getattr(inv, "is_credit_note", False))
    kind_lbl = str(getattr(inv, "kind_label", "Faktura") or "Faktura")
    agr = str(getattr(inv, "agreement_number", "") or "").strip()
    meter_id = str(getattr(inv, "meter_id", "") or "").strip()
    inv_type = str(getattr(inv, "invoice_type", "") or "").strip()
    temp_type = str(getattr(inv, "temp_type", "") or "").strip()

    prepaid_ahead, paid_det_iso = _detect_prepaid_forecast(
        is_forecast=is_forecast,
        is_paid=is_paid,
        due_date=due_d if isinstance(due_d, dt.date) else None,
        period_start=p_start if isinstance(p_start, dt.date) else None,
        period_end=p_end if isinstance(p_end, dt.date) else None,
        paid_date=eff_paid_d if isinstance(eff_paid_d, dt.date) else None,
        today=today,
        existing_meta=existing_meta,
    )

    if not num:
        num = hashlib.sha256(f"myorlen|{attr_date.isoformat()}|{amt:.2f}|{agr}".encode("utf-8")).hexdigest()[:20]

    rec_title = str(linked_recurring.get("title") or "").strip() if isinstance(linked_recurring, Mapping) else ""
    base_title = rec_title or "Rachunek za gaz (myORLEN)"
    title = f"{base_title} (prognoza) — {num}" if (is_forecast and num) else (f"{base_title} — {num}" if num else base_title)

    wear_m3_f = round(float(wear_m3), 3) if (wear_m3 is not None and float(wear_m3) > 0) else None
    wear_kwh_f = round(float(wear_kwh), 2) if (wear_kwh is not None and float(wear_kwh) > 0) else None
    unit_pln_m3 = round(float(amt) / wear_m3_f, 4) if (wear_m3_f and wear_m3_f > 0) else None
    unit_pln_kwh = round(float(amt) / wear_kwh_f, 4) if (wear_kwh_f and wear_kwh_f > 0) else None

    utility_meta: dict[str, Any] = {
        "utility_type": "gas",
        "provider": "myorlen",
        "billing_role": "interest_note" if is_interest else ("forecast" if is_forecast else "settlement"),
        "attributed_month": attr_date.strftime("%Y-%m"),
        "period_start": p_start.isoformat() if isinstance(p_start, dt.date) else None,
        "period_end": p_end.isoformat() if isinstance(p_end, dt.date) else None,
        "issue_date": issue_d.isoformat() if isinstance(issue_d, dt.date) else None,
        "sell_date": sell_d.isoformat() if isinstance(sell_d, dt.date) else None,
        "due_date": due_d.isoformat() if isinstance(due_d, dt.date) else None,
        "paid_date": eff_paid_d.isoformat() if isinstance(eff_paid_d, dt.date) else None,
        "paid_date_source": eff_paid_src or None,
        "paid_detected_date": paid_det_iso,
        "is_paid": is_paid,
        "is_forecast": is_forecast,
        "prepaid_in_advance": prepaid_ahead,
        "auto_booked": bool(is_forecast and is_paid),
        "auto_booked_reason": ("prepaid_forecast" if prepaid_ahead else ("paid_forecast" if (is_forecast and is_paid) else None)),
        "is_interest_note": is_interest,
        "is_credit_note": is_credit,
        "kind_label": kind_lbl,
        "invoice_type": inv_type,
        "temp_type": temp_type,
        "wear_m3": wear_m3_f,
        "wear_kwh": wear_kwh_f,
        "unit_price_pln_m3": unit_pln_m3,
        "unit_price_pln_kwh": unit_pln_kwh,
        "agreement_number": agr,
        "meter_id": meter_id,
    }

    note_parts: list[str] = [f"eBOK myORLEN ({kind_lbl})"]
    if p_start and p_end:
        note_parts.append(f"okres {p_start.isoformat()} – {p_end.isoformat()}")
    elif p_end:
        note_parts.append(f"do {p_end.isoformat()}")
    usage_bits: list[str] = []
    if wear_m3_f is not None:
        usage_bits.append(f"{wear_m3_f:.1f} m³".replace(".", ","))
    if wear_kwh_f is not None:
        usage_bits.append(f"{wear_kwh_f:.0f} kWh")
    if usage_bits:
        note_parts.append("zużycie: " + " / ".join(usage_bits))
    if isinstance(issue_d, dt.date):
        note_parts.append(f"wystawiona: {issue_d.isoformat()}")
    if is_paid:
        if prepaid_ahead:
            if isinstance(eff_paid_d, dt.date):
                note_parts.append(f"opłacona do przodu: {eff_paid_d.isoformat()} (auto)")
            else:
                note_parts.append("opłacona do przodu (auto)")
        elif isinstance(eff_paid_d, dt.date):
            note_parts.append(f"opłacona: {eff_paid_d.isoformat()}")
        else:
            note_parts.append("opłacona")
    elif due_d:
        note_parts.append(f"termin płatności: {due_d.isoformat()}")
    else:
        note_parts.append("do zapłaty")
    if agr:
        note_parts.append(f"umowa {agr}")

    raw_obj = getattr(inv, "raw", None)
    if pdf_bytes:
        raw_payload = pdf_bytes
        raw_mime = "application/pdf"
    else:
        raw_payload = json.dumps(raw_obj if isinstance(raw_obj, Mapping) else {"Number": num, "GrossAmount": float(amt)}, ensure_ascii=False).encode("utf-8")
        raw_mime = "application/json"

    linked_rid = int(linked_recurring["recurring_id"]) if isinstance(linked_recurring, Mapping) and linked_recurring.get("recurring_id") else None

    return NormalizedEReceipt(
        provider="myorlen",
        external_id=num,
        external_key=f"myorlen:PL:{num}",
        merchant="myORLEN (PGNiG Gaz)",
        purchase_date=attr_date,
        purchase_datetime=attr_date.isoformat(),
        total_amount=amt.quantize(Decimal("0.01")),
        currency="PLN",
        items=[],
        discount_total=Decimal("0.00"),
        raw_payload=raw_payload,
        raw_mime=raw_mime,
        notes=" • ".join(note_parts),
        expense_section="bills",
        document_type="invoice",
        document_number=num[:80],
        recurring_id=linked_rid,
        title_override=title[:140],
        due_date=due_d if isinstance(due_d, dt.date) else None,
        is_paid=is_paid,
        utility_meta=utility_meta,
    )


def parse_myorlen_invoice_json(
    raw_obj: Mapping[str, Any],
    *,
    linked_recurring: Mapping[str, Any] | None = None,
) -> NormalizedEReceipt | None:
    """Parse a raw myORLEN eBOK invoice object (from `/crm/get-invoices-v2`) into `NormalizedEReceipt`."""
    if not isinstance(raw_obj, Mapping):
        return None
    if not any(k in raw_obj for k in ("GrossAmount", "AmountToPay", "PayingDeadlineDate", "WearM3", "WearKWH")):
        return None
    mc = _import_myorlen_client()
    inv = mc.MyOrlenInvoice.from_api(raw_obj)
    return convert_myorlen_invoice(inv, linked_recurring=linked_recurring)


def _import_mojtauron_client() -> Any:
    """Import the standalone `mojtauron_client` library (`libs/mojtauron-client/src`)."""
    try:
        import mojtauron_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return mojtauron_client
    except ImportError:
        lib_src = Path(__file__).resolve().parent.parent / "libs" / "mojtauron-client" / "src"
        if lib_src.is_dir() and str(lib_src) not in sys.path:
            sys.path.insert(0, str(lib_src))
        import mojtauron_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return mojtauron_client


def login_tauron_account(
    username: str,
    password: str,
    *,
    portal_base_url: str = TAURON_DEFAULT_PORTAL_URL,
    login_base_url: str = TAURON_DEFAULT_LOGIN_URL,
) -> dict[str, Any]:
    """Authenticate against Mój TAURON (Keycloak CAS SSO) and return session cookies (never stores password).

    If Keycloak requests OTP/2FA, returns `{"mfa_required": True, "mfa_state": {...}, "message": ...}`.
    """
    tc = _import_mojtauron_client()
    eff_portal = (portal_base_url or TAURON_DEFAULT_PORTAL_URL).strip().rstrip("/") or TAURON_DEFAULT_PORTAL_URL
    eff_login = (login_base_url or TAURON_DEFAULT_LOGIN_URL).strip().rstrip("/") or TAURON_DEFAULT_LOGIN_URL
    try:
        with tc.MojTauronClient(portal_base_url=eff_portal, login_base_url=eff_login) as client:
            sess = client.login(username, password)
            creds = {**sess.to_dict(), "api_base_url": eff_portal}
            return {"mfa_required": False, "credentials": creds}
    except tc.MojTauronMfaRequired as mfa_exc:
        return {
            "mfa_required": True,
            "message": str(mfa_exc),
            "mfa_state": {**dict(mfa_exc.mfa_state), "api_base_url": eff_portal},
        }
    except tc.MojTauronAuthError as exc:
        raise EReceiptAuthError(str(exc)) from exc
    except tc.MojTauronError as exc:
        raise EReceiptError(str(exc)) from exc


def complete_tauron_mfa(
    code: str,
    *,
    mfa_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Complete a Mój TAURON Keycloak OTP/2FA step and return persistent session cookies."""
    tc = _import_mojtauron_client()
    eff_portal = str(mfa_state.get("portal_base_url") or mfa_state.get("api_base_url") or TAURON_DEFAULT_PORTAL_URL).strip().rstrip("/")
    eff_login = str(mfa_state.get("login_base_url") or TAURON_DEFAULT_LOGIN_URL).strip().rstrip("/")
    try:
        with tc.MojTauronClient(portal_base_url=eff_portal, login_base_url=eff_login) as client:
            sess = client.complete_mfa(code, mfa_state=mfa_state)
            return {**sess.to_dict(), "api_base_url": eff_portal}
    except tc.MojTauronAuthError as exc:
        raise EReceiptAuthError(str(exc)) from exc
    except tc.MojTauronError as exc:
        raise EReceiptError(str(exc)) from exc


def convert_tauron_invoice(
    inv: Any,
    *,
    linked_recurring: Mapping[str, Any] | None = None,
    pdf_bytes: bytes | None = None,
    today: dt.date | None = None,
    existing_meta: Mapping[str, Any] | None = None,
) -> NormalizedEReceipt | None:
    """Convert a `mojtauron_client.MojTauronInvoice` into Alfred's `NormalizedEReceipt` (section='bills').

    Handles TAURON's semi-annual billing model (Jan & Jul settlements + 6-month forecast installments `/1..5`):
    - Cash-flow `purchase_date` (`expense_date`) follows the payment schedule (`due_date`) so Opłaty & Budżet
      reflect real monthly cash outflows and settlement adjustments (including negative overpayments!).
    - Full billing-period attribution (`period_start`, `period_end`, `attributed_month`) and 6-month metered
      reconciliation fields (`settlement_actual_kwh`, `settlement_actual_cost_pln`, `settlement_prior_forecast_*`,
      `settlement_balance_*`, `next_forecast_*`) are stored in `utility_meta` for zero-double-counting analytics.
    - Detects and preserves `prepaid_in_advance=True` when a forecast installment is paid ahead of its
      scheduled due date or consumption period.
    """
    if inv is None or bool(getattr(inv, "is_zero_net_adjustment", False)):
        return None
    amt_raw = getattr(inv, "signed_amount", None)
    if amt_raw is None:
        amt_raw = getattr(inv, "effective_amount", None)
    amt = _to_decimal(amt_raw, Decimal("0.00")).quantize(Decimal("0.01"))
    if amt == Decimal("0.00"):
        return None
    num = str(getattr(inv, "number", "") or getattr(inv, "doc_id", "") or "").strip()
    attr_date = getattr(inv, "attributed_period_date", None) or getattr(inv, "effective_date", None)
    if not isinstance(attr_date, dt.date):
        attr_date = dt.date.today()
    cash_date = getattr(inv, "cashflow_date", None)
    if not isinstance(cash_date, dt.date):
        cash_date = attr_date
    issue_d = getattr(inv, "issue_date", None)
    sell_d = getattr(inv, "sell_date", None)
    due_d = getattr(inv, "due_date", None)
    paid_d = getattr(inv, "paid_date", None)
    p_start = getattr(inv, "period_start", None)
    p_end = getattr(inv, "period_end", None)
    wear_kwh = getattr(inv, "wear_kwh", None)
    is_paid = bool(getattr(inv, "is_paid", False))
    is_forecast = bool(getattr(inv, "is_forecast", False))
    is_interest = bool(getattr(inv, "is_interest_note", False))
    is_credit = bool(getattr(inv, "is_credit_note", False)) or (amt < Decimal("0.00"))
    billing_role = str(getattr(inv, "billing_role", "") or ("forecast" if is_forecast else ("interest_note" if is_interest else "settlement"))).strip().lower()
    cycle_months = getattr(inv, "billing_cycle_months", None)
    bundle_no = str(getattr(inv, "bundle_number", "") or "").strip()
    inst_idx = getattr(inv, "installment_index", None)
    inst_tot = getattr(inv, "installments_total", None)
    billing_cycle = "semi_annual" if (cycle_months == 6 or (inst_tot and int(inst_tot) >= 4)) else (f"every_{cycle_months}m" if cycle_months else "")
    kind_lbl = str(getattr(inv, "kind_label", "Faktura") or "Faktura")
    cust_no = str(getattr(inv, "customer_number", "") or "").strip()
    ppe = str(getattr(inv, "ppe_number", "") or "").strip()
    ppe_addr = str(getattr(inv, "ppe_address", "") or "").strip()
    doc_type = str(getattr(inv, "doc_type", "") or "").strip()
    status_s = str(getattr(inv, "status", "") or "").strip()

    prepaid_ahead, paid_det_iso = _detect_prepaid_forecast(
        is_forecast=(is_forecast or billing_role == "forecast"),
        is_paid=is_paid,
        due_date=due_d if isinstance(due_d, dt.date) else None,
        period_start=p_start if isinstance(p_start, dt.date) else None,
        period_end=p_end if isinstance(p_end, dt.date) else None,
        paid_date=paid_d if isinstance(paid_d, dt.date) else None,
        today=today,
        existing_meta=existing_meta,
    )

    s_act_kwh = getattr(inv, "settlement_actual_kwh", None)
    s_act_pln = getattr(inv, "settlement_actual_cost_pln", None)
    s_eng_pln = getattr(inv, "settlement_energy_cost_pln", None)
    s_dist_pln = getattr(inv, "settlement_distribution_cost_pln", None)
    s_prior_pln = getattr(inv, "settlement_prior_forecast_pln", None)
    s_prior_kwh = getattr(inv, "settlement_prior_forecast_kwh", None)
    s_bal_pln = getattr(inv, "settlement_balance_pln", None)
    s_bal_type = getattr(inv, "settlement_balance_type", None)
    nf_start = getattr(inv, "next_forecast_period_start", None)
    nf_end = getattr(inv, "next_forecast_period_end", None)
    nf_tot_pln = getattr(inv, "next_forecast_total_pln", None)
    nf_tot_kwh = getattr(inv, "next_forecast_total_kwh", None)

    if not num:
        num = hashlib.sha256(f"tauron|{cash_date.isoformat()}|{amt:.2f}|{cust_no}".encode("utf-8")).hexdigest()[:20]

    rec_title = str(linked_recurring.get("title") or "").strip() if isinstance(linked_recurring, Mapping) else ""
    base_title = rec_title or "Prąd (TAURON)"
    if billing_role == "forecast":
        tag_t = f"prognoza {inst_idx}/{inst_tot}" if (inst_idx and inst_tot) else (f"prognoza #{inst_idx}" if inst_idx else "prognoza")
        title = f"{base_title} ({tag_t}) — {num}"
    elif billing_role == "settlement" and (billing_cycle == "semi_annual" or s_act_pln is not None):
        b_tag = "nadpłata" if s_bal_type == "overpayment" else ("niedopłata" if s_bal_type == "underpayment" else "wyrównanie")
        title = f"{base_title} (rozliczenie półroczne — {b_tag}) — {num}"
    else:
        title = f"{base_title} — {num}" if num else base_title

    wear_kwh_f = round(float(wear_kwh), 2) if (wear_kwh is not None and float(wear_kwh) >= 0) else None
    if wear_kwh_f == 0.0 and billing_role not in ("forecast", "settlement"):
        wear_kwh_f = None
    s_act_kwh_f = round(float(s_act_kwh), 2) if (s_act_kwh is not None and float(s_act_kwh) >= 0) else None
    s_act_pln_f = round(float(s_act_pln), 2) if (s_act_pln is not None and float(s_act_pln) >= 0) else None
    if billing_role == "settlement" and s_act_kwh_f and s_act_kwh_f > 0 and s_act_pln_f and s_act_pln_f > 0:
        unit_pln_kwh = round(s_act_pln_f / s_act_kwh_f, 4)
    elif wear_kwh_f and wear_kwh_f > 0 and float(amt) > 0:
        unit_pln_kwh = round(float(amt) / wear_kwh_f, 4)
    else:
        unit_pln_kwh = None

    utility_meta: dict[str, Any] = {
        "utility_type": "electricity",
        "provider": "tauron",
        "billing_role": billing_role,
        "billing_cycle": billing_cycle or None,
        "billing_cycle_months": int(cycle_months) if cycle_months else None,
        "bundle_number": bundle_no or None,
        "installment_index": int(inst_idx) if inst_idx else None,
        "installments_total": int(inst_tot) if inst_tot else None,
        "attributed_month": attr_date.strftime("%Y-%m"),
        "period_start": p_start.isoformat() if isinstance(p_start, dt.date) else None,
        "period_end": p_end.isoformat() if isinstance(p_end, dt.date) else None,
        "issue_date": issue_d.isoformat() if isinstance(issue_d, dt.date) else None,
        "sell_date": sell_d.isoformat() if isinstance(sell_d, dt.date) else None,
        "due_date": due_d.isoformat() if isinstance(due_d, dt.date) else None,
        "paid_date": paid_d.isoformat() if isinstance(paid_d, dt.date) else None,
        "paid_date_source": "invoice_field" if isinstance(paid_d, dt.date) else None,
        "paid_detected_date": paid_det_iso,
        "is_paid": is_paid,
        "is_forecast": is_forecast,
        "prepaid_in_advance": prepaid_ahead,
        "auto_booked": bool((is_forecast or billing_role == "forecast") and is_paid),
        "auto_booked_reason": (
            "prepaid_forecast"
            if prepaid_ahead
            else ("paid_forecast" if ((is_forecast or billing_role == "forecast") and is_paid) else None)
        ),
        "is_interest_note": is_interest,
        "is_credit_note": is_credit,
        "is_zero_net_adjustment": False,
        "kind_label": kind_lbl,
        "invoice_type": doc_type,
        "portal_status": status_s,
        "wear_m3": None,
        "wear_kwh": wear_kwh_f,
        "unit_price_pln_m3": None,
        "unit_price_pln_kwh": unit_pln_kwh,
        "settlement_actual_kwh": s_act_kwh_f,
        "settlement_actual_cost_pln": s_act_pln_f,
        "settlement_energy_cost_pln": round(float(s_eng_pln), 2) if s_eng_pln is not None else None,
        "settlement_distribution_cost_pln": round(float(s_dist_pln), 2) if s_dist_pln is not None else None,
        "settlement_prior_forecast_pln": round(float(s_prior_pln), 2) if s_prior_pln is not None else None,
        "settlement_prior_forecast_kwh": round(float(s_prior_kwh), 2) if s_prior_kwh is not None else None,
        "settlement_balance_pln": round(float(s_bal_pln), 2) if s_bal_pln is not None else (float(amt) if billing_role == "settlement" else None),
        "settlement_balance_type": s_bal_type,
        "next_forecast_period_start": nf_start.isoformat() if isinstance(nf_start, dt.date) else None,
        "next_forecast_period_end": nf_end.isoformat() if isinstance(nf_end, dt.date) else None,
        "next_forecast_total_pln": round(float(nf_tot_pln), 2) if nf_tot_pln is not None else None,
        "next_forecast_total_kwh": round(float(nf_tot_kwh), 2) if nf_tot_kwh is not None else None,
        "agreement_number": cust_no,
        "meter_id": ppe,
        "ppe_number": ppe,
        "ppe_address": ppe_addr,
    }

    note_parts: list[str] = [f"Mój TAURON ({kind_lbl})"]
    if p_start and p_end:
        note_parts.append(f"okres {p_start.isoformat()} – {p_end.isoformat()}")
    elif p_end:
        note_parts.append(f"do {p_end.isoformat()}")
    if billing_role == "settlement" and s_act_pln_f is not None:
        kwh_part = f"{s_act_kwh_f:.0f} kWh / " if s_act_kwh_f is not None else ""
        prior_part = f" vs prognozy {s_prior_pln:.2f} zł" if s_prior_pln is not None else ""
        note_parts.append(f"rzeczywiste: {kwh_part}{s_act_pln_f:.2f} zł{prior_part}")
    elif wear_kwh_f is not None and wear_kwh_f > 0:
        note_parts.append(f"zużycie: {wear_kwh_f:.0f} kWh")
    if isinstance(issue_d, dt.date):
        note_parts.append(f"wystawiona: {issue_d.isoformat()}")
    if is_paid:
        if prepaid_ahead:
            if isinstance(paid_d, dt.date):
                note_parts.append(f"opłacona do przodu: {paid_d.isoformat()} (auto)")
            else:
                note_parts.append("opłacona do przodu (auto)")
        elif isinstance(paid_d, dt.date):
            note_parts.append(f"opłacona: {paid_d.isoformat()}")
        else:
            note_parts.append("opłacona")
    elif due_d:
        note_parts.append(f"termin płatności: {due_d.isoformat()}")
    else:
        note_parts.append("do zapłaty")
    if ppe:
        note_parts.append(f"PPE {ppe}")
    elif cust_no:
        note_parts.append(f"klient {cust_no}")

    raw_obj = getattr(inv, "raw", None)
    if pdf_bytes:
        raw_payload = pdf_bytes
        raw_mime = "application/pdf"
    else:
        raw_payload = json.dumps(raw_obj if isinstance(raw_obj, Mapping) else {"DocSignature": num, "AmountGross": float(amt)}, ensure_ascii=False).encode("utf-8")
        raw_mime = "application/json"

    linked_rid = int(linked_recurring["recurring_id"]) if isinstance(linked_recurring, Mapping) and linked_recurring.get("recurring_id") else None

    return NormalizedEReceipt(
        provider="tauron",
        external_id=num,
        external_key=f"tauron:PL:{num}",
        merchant="Mój TAURON (Prąd)",
        purchase_date=cash_date,
        purchase_datetime=cash_date.isoformat(),
        total_amount=amt,
        currency="PLN",
        items=[],
        discount_total=Decimal("0.00"),
        raw_payload=raw_payload,
        raw_mime=raw_mime,
        notes=" • ".join(note_parts),
        expense_section="bills",
        document_type="invoice",
        document_number=num[:80],
        recurring_id=linked_rid,
        title_override=title[:140],
        due_date=due_d if isinstance(due_d, dt.date) else None,
        is_paid=is_paid,
        utility_meta=utility_meta,
    )


def parse_tauron_invoice_json(
    raw_obj: Mapping[str, Any],
    *,
    linked_recurring: Mapping[str, Any] | None = None,
) -> NormalizedEReceipt | None:
    """Parse a raw Mój TAURON archive document JSON row into `NormalizedEReceipt`."""
    if not isinstance(raw_obj, Mapping):
        return None
    if not any(k in raw_obj for k in ("DocNumber", "DocSignature", "AmountGross", "SodId")):
        return None
    tc = _import_mojtauron_client()
    inv = tc.MojTauronInvoice.from_api(raw_obj)
    return convert_tauron_invoice(inv, linked_recurring=linked_recurring)


def _import_rossmann_client() -> Any:
    """Import the standalone `rossmann_client` library (installed package or bundled `libs/rossmann-client/src`)."""
    try:
        import rossmann_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return rossmann_client
    except ImportError:
        lib_src = Path(__file__).resolve().parent.parent / "libs" / "rossmann-client" / "src"
        if lib_src.is_dir() and str(lib_src) not in sys.path:
            sys.path.insert(0, str(lib_src))
        import rossmann_client  # type: ignore[import-not-found]  # noqa: PLC0415

        return rossmann_client


def login_rossmann_account(
    username: str,
    password: str,
    *,
    base_url: str = ROSSMANN_DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Authenticate against Rossmann PL Auth V5 and return a JWT-only credential dict (never stores password)."""
    rc = _import_rossmann_client()
    eff_base = (base_url or ROSSMANN_DEFAULT_BASE_URL).strip().rstrip("/") or ROSSMANN_DEFAULT_BASE_URL
    try:
        with rc.RossmannClient(base_url=eff_base) as client:
            sess = client.login(username, password)
            email_val = sess.username or (username or "").strip()
            user_id = ""
            try:
                prof = client.get_user()
                email_val = prof.email or email_val
                user_id = prof.user_id or ""
            except Exception as exc:
                log.debug("Rossmann profile fetch after login skipped: %s", exc)
    except rc.RossmannAuthError as exc:
        raise EReceiptAuthError(str(exc)) from exc
    except rc.RossmannError as exc:
        raise EReceiptError(str(exc)) from exc

    exp_ts = int(sess.expires_at.timestamp()) if sess.expires_at else 0
    out: dict[str, Any] = {
        "access_token": sess.access_token,
        "expires_at": exp_ts,
        "username": email_val,
        "api_base_url": eff_base,
    }
    if user_id:
        out["user_id"] = user_id
    return out


def convert_rossmann_receipt(
    norm_rec: Any,
    *,
    raw_bytes: bytes | None = None,
) -> NormalizedEReceipt | None:
    """Convert a `rossmann_client.NormalizedReceipt` into Alfred's `NormalizedEReceipt`."""
    if norm_rec is None:
        return None
    total_dec = _to_decimal(getattr(norm_rec, "total_amount", None), Decimal("0.00"))
    items_out: list[dict[str, Any]] = []
    for it in getattr(norm_rec, "items", ()) or ():
        nm = str(getattr(it, "full_name", "") or getattr(it, "name", "") or "").strip()
        if not nm:
            continue
        qty_v = getattr(it, "quantity", 1)
        up_v = getattr(it, "unit_price", None)
        tot_v = getattr(it, "total_price", None)
        # Package size (e.g. "400 ml", "100 szt.") is already part of `full_name`;
        # Rossmann `quantity` is always the purchased piece/pack count.
        norm_it = _normalize_line_item(
            name=nm,
            quantity=qty_v,
            unit="szt.",
            unit_price=up_v,
            price=tot_v,
        )
        if norm_it:
            items_out.append(norm_it)

    if total_dec <= 0 and items_out:
        total_dec = sum((_to_decimal(it.get("price"), Decimal("0.00")) for it in items_out), Decimal("0.00"))
    if total_dec <= 0:
        return None

    p_date = getattr(norm_rec, "purchase_date", None)
    p_iso = str(getattr(norm_rec, "purchase_datetime", "") or "")
    if not isinstance(p_date, dt.date):
        p_date, p_iso = _parse_receipt_date(p_iso)

    ext_id = str(getattr(norm_rec, "external_id", "") or "").strip()
    ext_key = str(getattr(norm_rec, "external_key", "") or "").strip()
    kind = str(getattr(norm_rec, "kind", "offline") or "offline")
    if not ext_id:
        ext_id = hashlib.sha256(f"rossmann|{p_iso or p_date.isoformat()}|{total_dec:.2f}|{len(items_out)}".encode("utf-8")).hexdigest()[:24]
    if not ext_key:
        ext_key = f"rossmann:{kind}:{ext_id}"

    merchant = str(getattr(norm_rec, "merchant", "") or "Rossmann").strip()
    disc = _to_decimal(getattr(norm_rec, "discount_total", None), Decimal("0.00")).quantize(Decimal("0.01"))
    kind_lbl = {"offline": "stacjonarne", "online": "online", "rossmann_go": "Rossmann GO", "gift_card": "karta podarunkowa"}.get(kind, kind)
    note_parts = [f"Rossmann PL ({kind_lbl}) #{ext_id[:18]}"]
    ticket_no = str(getattr(norm_rec, "ticket_number", "") or "").strip()
    if ticket_no:
        note_parts.append(f"paragon #{ticket_no}")
    if disc > 0:
        note_parts.append(f"rabat: -{disc:.2f} PLN")

    raw_obj = getattr(norm_rec, "raw", None)
    if raw_bytes is None:
        try:
            dump_src = raw_obj if isinstance(raw_obj, Mapping) and raw_obj else norm_rec.to_dict()
            raw_bytes = json.dumps(dump_src, ensure_ascii=False).encode("utf-8")
        except Exception:
            raw_bytes = b"{}"

    return NormalizedEReceipt(
        provider="rossmann",
        external_id=ext_id,
        external_key=ext_key,
        merchant=merchant[:120],
        purchase_date=p_date,
        purchase_datetime=p_iso,
        total_amount=total_dec.quantize(Decimal("0.01")),
        currency=str(getattr(norm_rec, "currency", "") or "PLN"),
        items=items_out,
        discount_total=disc,
        raw_payload=raw_bytes,
        raw_mime="application/json",
        notes=" • ".join(note_parts),
    )


def parse_rossmann_receipt_json(
    raw_obj: Mapping[str, Any],
    *,
    raw_bytes: bytes | None = None,
) -> NormalizedEReceipt | None:
    """Parse raw Rossmann offline/online JSON OR `rossmann-client export` normalized JSON into `NormalizedEReceipt`."""
    if not isinstance(raw_obj, Mapping):
        return None
    rc = _import_rossmann_client()

    # 1. Raw offline transaction detail (from GET /orders/order/offline/{id})
    if "transactionId" in raw_obj and ("productsSummary" in raw_obj or "paymentSummary" in raw_obj):
        det = rc.OfflineOrderDetail.from_api(raw_obj)
        norm = rc.RossmannClient.normalize_order(detail=det)
        return convert_rossmann_receipt(norm, raw_bytes=raw_bytes)

    # 2. Raw online / Rossmann GO order detail (from GET /orders/order/online/{id})
    if "orderDetails" in raw_obj and ("productsSummary" in raw_obj or "paymentSummary" in raw_obj):
        det = rc.OnlineOrderDetail.from_api(raw_obj)
        norm = rc.RossmannClient.normalize_order(detail=det)
        return convert_rossmann_receipt(norm, raw_bytes=raw_bytes)

    # 3. `rossmann-client export` normalized receipt dict
    if str(raw_obj.get("provider") or "").strip().lower() == "rossmann" or str(raw_obj.get("external_key") or "").startswith("rossmann:"):
        p_date, p_iso = _parse_receipt_date(raw_obj.get("purchase_datetime") or raw_obj.get("purchase_date"))
        total_dec = _to_decimal(raw_obj.get("total_amount"), Decimal("0.00"))
        items_out: list[dict[str, Any]] = []
        for it in raw_obj.get("items") or []:
            if not isinstance(it, Mapping):
                continue
            nm = str(it.get("full_name") or it.get("name") or "").strip()
            norm_it = _normalize_line_item(
                name=nm,
                quantity=it.get("quantity", 1),
                unit="szt.",
                unit_price=it.get("unit_price"),
                price=it.get("total_price") if it.get("total_price") is not None else it.get("price"),
            )
            if norm_it:
                items_out.append(norm_it)
        if total_dec <= 0 and items_out:
            total_dec = sum((_to_decimal(x.get("price"), Decimal("0.00")) for x in items_out), Decimal("0.00"))
        if total_dec <= 0:
            return None
        kind = str(raw_obj.get("kind") or "offline")
        ext_id = str(raw_obj.get("external_id") or "").strip() or hashlib.sha256(
            f"rossmann|{p_iso or p_date.isoformat()}|{total_dec:.2f}|{len(items_out)}".encode("utf-8")
        ).hexdigest()[:24]
        ext_key = str(raw_obj.get("external_key") or f"rossmann:{kind}:{ext_id}")
        disc = _to_decimal(raw_obj.get("discount_total"), Decimal("0.00")).quantize(Decimal("0.01"))
        return NormalizedEReceipt(
            provider="rossmann",
            external_id=ext_id,
            external_key=ext_key,
            merchant=str(raw_obj.get("merchant") or "Rossmann")[:120],
            purchase_date=p_date,
            purchase_datetime=p_iso,
            total_amount=total_dec.quantize(Decimal("0.01")),
            currency=str(raw_obj.get("currency") or "PLN"),
            items=items_out,
            discount_total=disc,
            raw_payload=raw_bytes or json.dumps(raw_obj, ensure_ascii=False).encode("utf-8"),
            raw_mime="application/json",
            notes=f"Rossmann PL ({kind}) #{ext_id[:18]}" + (f" • rabat: -{disc:.2f} PLN" if disc > 0 else ""),
        )

    return None


class EReceiptError(RuntimeError):
    """Base error for e-receipt provider operations."""


class EReceiptAuthError(EReceiptError):
    """Raised when an account token/session is expired, rejected (401/403), or requires re-authentication."""


@dataclass
class NormalizedEReceipt:
    provider: str  # 'lidl' | 'biedronka' | 'rossmann' | 'myorlen'
    external_id: str
    external_key: str
    merchant: str
    purchase_date: dt.date
    total_amount: Decimal
    currency: str = "PLN"
    purchase_datetime: str = ""
    items: list[dict[str, Any]] = field(default_factory=list)
    discount_total: Decimal = Decimal("0.00")
    raw_payload: bytes | None = None
    raw_mime: str = "application/json"
    notes: str = ""
    expense_section: str = ""
    document_type: str = ""
    document_number: str = ""
    recurring_id: int | None = None
    title_override: str = ""
    due_date: dt.date | None = None
    is_paid: bool = True
    utility_meta: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Cross-container single-flight sync lock
# ---------------------------------------------------------------------------


def try_acquire_ereceipts_lock(redis_client: Any, owner: str, *, ttl_s: int = 600) -> bool:
    global _LOCAL_ERECEIPT_OWNER
    owner_s = str(owner or f"ereceipts-{time.time_ns()}").strip()
    if not _LOCAL_ERECEIPT_LOCK.acquire(blocking=False):
        return False
    if redis_client is not None:
        try:
            ok = bool(redis_client.set(ERECEIPTS_SYNC_LOCK_KEY, owner_s, nx=True, ex=max(60, int(ttl_s))))
            if not ok:
                _LOCAL_ERECEIPT_LOCK.release()
                return False
        except Exception:
            pass
    _LOCAL_ERECEIPT_OWNER = owner_s
    return True


def release_ereceipts_lock(redis_client: Any, owner: str) -> None:
    global _LOCAL_ERECEIPT_OWNER
    owner_s = str(owner or "").strip()
    if redis_client is not None and owner_s:
        try:
            cur = redis_client.get(ERECEIPTS_SYNC_LOCK_KEY)
            cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else (str(cur) if cur is not None else "")
            if cur_s == owner_s:
                redis_client.delete(ERECEIPTS_SYNC_LOCK_KEY)
        except Exception:
            pass
    if _LOCAL_ERECEIPT_OWNER == owner_s:
        _LOCAL_ERECEIPT_OWNER = None
        try:
            _LOCAL_ERECEIPT_LOCK.release()
        except RuntimeError:
            pass


def clear_stale_ereceipts_lock(redis_client: Any, source_prefix: str) -> bool:
    if redis_client is None or not source_prefix:
        return False
    pfx = f"{str(source_prefix).strip()}:"
    try:
        cur = redis_client.get(ERECEIPTS_SYNC_LOCK_KEY)
        if not cur:
            return False
        cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else str(cur)
        if cur_s.startswith(pfx):
            redis_client.delete(ERECEIPTS_SYNC_LOCK_KEY)
            return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Helpers: PKCE, decimal/date parsing, item normalization
# ---------------------------------------------------------------------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def extract_oauth_code(code_or_url: str) -> str:
    """Extract OAuth2 `code` from a callback URL, Safari `Location:` header, Chrome console line, or raw code."""
    s = (code_or_url or "").strip()
    if not s:
        raise ValueError("Wklej kod autoryzacji lub pełny link przekierowania po zalogowaniu")
    if "code=" in s:
        # Handle full Chrome/Edge console error (`Failed to launch 'com.lidlplus.app://callback?code=...' because ...`)
        # and copied Safari Network headers (`Location: com.lidlplus.app://callback?code=...`) cleanly!
        m = re.search(r"[?&#]code=([^&\s#\"'<>]+)", s)
        if m:
            return urllib.parse.unquote(m.group(1)).strip()
        parsed = urllib.parse.urlparse(s)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("code"):
            return str(qs["code"][0]).strip().strip("'\"")
        frag = urllib.parse.parse_qs(parsed.fragment)
        if frag.get("code"):
            return str(frag["code"][0]).strip().strip("'\"")
    return s.strip().strip("'\"")


def _to_decimal(val: Any, default: Decimal = Decimal("0.00")) -> Decimal:
    if val is None or val == "":
        return default
    if isinstance(val, Decimal):
        return val
    s = str(val).strip().replace("\xa0", "").replace(" ", "")
    s = re.sub(r"(?i)(pln|zł|zl|eur|€|\$)$", "", s).strip()
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return default


def _to_float_opt(val: Any) -> float | None:
    if val is None or val == "":
        return None
    d = _to_decimal(val, default=Decimal("NaN"))
    if d.is_nan():
        return None
    return float(d)


def _parse_receipt_date(raw: Any) -> tuple[dt.date, str]:
    if isinstance(raw, dt.datetime):
        return raw.date(), raw.isoformat()
    if isinstance(raw, dt.date):
        return raw, raw.isoformat()
    s = str(raw or "").strip()
    if not s:
        today = dt.date.today()
        return today, ""
    norm = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        parsed = dt.datetime.fromisoformat(norm.replace(" ", "T") if len(norm) > 10 and "T" not in norm else norm)
        return parsed.date(), parsed.isoformat()
    except ValueError:
        pass
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            parsed = dt.datetime.strptime(s[:19], fmt)
            return parsed.date(), parsed.isoformat()
        except ValueError:
            continue
    return parse_date_safe(s), s


def _normalize_line_item(
    *,
    name: str,
    quantity: Any = None,
    unit: str = "",
    unit_price: Any = None,
    price: Any = None,
    discount: Any = None,
    vat_rate: Any = None,
) -> dict[str, Any] | None:
    clean_name = re.sub(r"\s+", " ", sanitize_untrusted(str(name or ""))).strip()[:120]
    if not clean_name:
        return None
    raw_obj: dict[str, Any] = {"name": clean_name}
    qf = _to_float_opt(quantity)
    if qf is not None and qf > 0:
        raw_obj["quantity"] = round(qf, 3)
    if unit:
        raw_obj["unit"] = str(unit).strip().lower()[:16]
    upf = _to_float_opt(unit_price)
    if upf is not None and upf >= 0:
        raw_obj["unit_price"] = round(upf, 2)
    pf = _to_float_opt(price)
    if pf is not None:
        raw_obj["price"] = round(pf, 2)
    df = _to_float_opt(discount)
    if df is not None and df > 0:
        raw_obj["discount"] = round(abs(df), 2)
    if vat_rate is not None and str(vat_rate).strip():
        raw_obj["vat_rate"] = str(vat_rate).strip()[:12]
    try:
        from .connectors import SignalConnector  # noqa: PLC0415

        return SignalConnector.normalize_receipt_item(raw_obj)
    except Exception:
        return raw_obj


def _http_request_json(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 18,
) -> tuple[int, Any, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(6 * 1024 * 1024)
            txt = raw.decode("utf-8", errors="replace")
            try:
                parsed = json.loads(txt) if txt.strip() else {}
            except json.JSONDecodeError:
                parsed = {"_raw_text": txt}
            return int(resp.status), parsed, raw
    except urllib.error.HTTPError as exc:
        err_raw = b""
        try:
            err_raw = exc.read(65536)
        except Exception:
            pass
        err_txt = err_raw.decode("utf-8", errors="replace").strip()
        err_low = err_txt.lower()
        if exc.code in (401, 403):
            cf_hint = " (ochrona Cloudflare / WAF — odśwież token sesji lub użyj synchronizacji IMAP / importu JSON)" if ("cloudflare" in err_low or "just a moment" in err_low or exc.code == 403) else ""
            raise EReceiptAuthError(f"HTTP {exc.code}: brak autoryzacji lub sesja wygasła{cf_hint}") from exc
        if exc.code == 400 and any(
            tok in err_low
            for tok in ("invalid_grant", "session not active", "token is not active", "invalid_token", "expired_token")
        ):
            raise EReceiptAuthError(f"Sesja OAuth wygasła (HTTP 400: {err_txt[:180]}) — odnów połączenie w Połączonych kontach") from exc
        raise EReceiptError(f"HTTP {exc.code} dla {url}: {err_txt[:220]}") from exc
    except Exception as exc:
        raise EReceiptError(f"Błąd połączenia z {url}: {exc}") from exc


# ---------------------------------------------------------------------------
# 1. Lidl Plus OAuth2 PKCE + Tickets API Client & Parser
# ---------------------------------------------------------------------------


def build_lidl_pkce_auth(*, country: str = "PL", language: str = "pl") -> dict[str, str]:
    """Build official Lidl Plus OAuth2 PKCE authorization URL (user completes login in their browser)."""
    cc = (country or "PL").strip().upper()[:2] or "PL"
    lang = (language or "pl").strip().lower()[:2] or "pl"
    verifier, challenge = _generate_pkce_pair()
    state = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(16)
    qs = urllib.parse.urlencode(
        {
            "client_id": LIDL_CLIENT_ID,
            "redirect_uri": LIDL_REDIRECT_URI,
            "response_type": "code",
            "scope": "openid profile offline_access lpprofile lpapis",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "nonce": nonce,
            "Country": cc,
            "country_code": cc,
            "language": f"{lang}-{cc}",
        }
    )
    return {
        "provider": "lidl",
        "auth_url": f"{LIDL_AUTH_URL}?{qs}",
        "state": state,
        "code_verifier": verifier,
        "redirect_uri": LIDL_REDIRECT_URI,
        "country": cc,
        "language": lang,
    }


def exchange_lidl_code(code_or_url: str, *, code_verifier: str) -> dict[str, Any]:
    """Exchange Lidl Plus authorization code + PKCE verifier for access & refresh tokens."""
    code = extract_oauth_code(code_or_url)
    form = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": LIDL_REDIRECT_URI,
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")
    _, data, _ = _http_request_json(
        LIDL_TOKEN_URL,
        method="POST",
        headers={
            "Authorization": LIDL_BASIC_AUTH,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        body=form,
    )
    if not isinstance(data, dict) or not data.get("access_token"):
        raise EReceiptAuthError(f"Lidl Plus nie zwrócił tokenu dostępu: {str(data)[:180]}")
    expires_in = int(data.get("expires_in") or 3600)
    return {
        "access_token": str(data["access_token"]),
        "refresh_token": str(data.get("refresh_token") or ""),
        "expires_at": int(time.time()) + max(60, expires_in - 60),
    }


def refresh_lidl_token(refresh_token: str) -> dict[str, Any]:
    """Refresh Lidl Plus access token via official `/connect/token` refresh_token grant."""
    rt = (refresh_token or "").strip()
    if not rt:
        raise EReceiptAuthError("Brak refresh_token dla konta Lidl Plus — połącz konto ponownie")
    form = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": rt,
        }
    ).encode("utf-8")
    _, data, _ = _http_request_json(
        LIDL_TOKEN_URL,
        method="POST",
        headers={
            "Authorization": LIDL_BASIC_AUTH,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        body=form,
    )
    if not isinstance(data, dict) or not data.get("access_token"):
        raise EReceiptAuthError("Odświeżenie tokenu Lidl Plus nie powiodło się — zaloguj się ponownie")
    expires_in = int(data.get("expires_in") or 3600)
    return {
        "access_token": str(data["access_token"]),
        "refresh_token": str(data.get("refresh_token") or rt),
        "expires_at": int(time.time()) + max(60, expires_in - 60),
    }


class LidlPlusClient:
    """Pure-stdlib client for Lidl Plus digital receipts (`tickets.lidlplus.com`)."""

    def __init__(
        self,
        *,
        country: str = "PL",
        language: str = "pl",
        app_version: str = LIDL_DEFAULT_APP_VERSION,
        tickets_base: str = LIDL_TICKETS_BASE,
        timeout: int = 18,
    ) -> None:
        self.country = (country or "PL").strip().upper()[:2] or "PL"
        self.language = (language or "pl").strip().lower()[:2] or "pl"
        self.app_version = (app_version or LIDL_DEFAULT_APP_VERSION).strip()
        self.tickets_base = (tickets_base or LIDL_TICKETS_BASE).rstrip("/")
        self.timeout = int(timeout)

    def _headers(self, access_token: str, *, locale_full: bool = False) -> dict[str, str]:
        # Lidl Plus /api/v3/{CC}/tickets/{id} enforces 2-letter ISO LanguageCode (e.g. "pl"),
        # rejecting "pl-PL" with HTTP 400 ("The length of 'LanguageCode' must be 2 characters or fewer").
        lang_hdr = f"{self.language}-{self.country}" if locale_full else self.language
        return {
            "Authorization": f"Bearer {access_token}",
            "App-Version": self.app_version,
            "Operating-System": "Android",
            "App": "com.lidl.eci.lidl.plus",
            "Accept-Language": lang_hdr,
            "Accept": "application/json",
            "User-Agent": f"LidlPlus/{self.app_version} (Android)",
        }

    def list_tickets(
        self,
        access_token: str,
        *,
        max_pages: int = 3,
        cutoff_date: dt.date | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[dict[str, Any]]:
        """List ticket summaries across pages (tries v2 then v1 fallback), stopping early past `cutoff_date`."""
        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        hdrs = self._headers(access_token)
        out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        pages = max(1, min(200, int(max_pages or 3)))

        for page in range(1, pages + 1):
            check_current_job_cancelled()
            if page > 3:
                time.sleep(0.15)
            candidates = (
                f"{self.tickets_base}/api/v2/{self.country}/tickets?pageNumber={page}&onlyFavorite=false",
                f"{self.tickets_base}/api/v1/{self.country}/list/{page}",
            )
            page_data: Any = None
            last_err: Exception | None = None
            for url in candidates:
                try:
                    _, data, _ = _http_request_json(url, headers=hdrs, timeout=self.timeout)
                    page_data = data
                    break
                except EReceiptAuthError:
                    raise
                except Exception as exc:
                    last_err = exc
                    continue
            if page_data is None:
                if page == 1 and last_err is not None:
                    raise last_err
                break
            rows = (
                page_data.get("tickets")
                or page_data.get("records")
                or page_data.get("items")
                or (page_data if isinstance(page_data, list) else [])
            )
            if not isinstance(rows, list) or not rows:
                break
            added_here = 0
            page_dates: list[dt.date] = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                if r.get("date") or r.get("purchaseDate"):
                    pd_row, _ = _parse_receipt_date(r.get("date") or r.get("purchaseDate"))
                    page_dates.append(pd_row)
                tid = str(r.get("id") or r.get("ticketId") or "").strip()
                if tid and tid not in seen_ids:
                    seen_ids.add(tid)
                    out.append(r)
                    added_here += 1
            if progress_cb:
                progress_cb(
                    {
                        "stage": "Skanowanie stron Lidl Plus",
                        "done": page,
                        "total": pages if pages <= 15 else 0,
                        "unit": "stron",
                        "detail": f"Lidl Plus: strona {page} • znaleziono {len(out)} paragonów…",
                    }
                )
            if added_here == 0:
                break
            if cutoff_date is not None and page_dates and max(page_dates) < cutoff_date:
                break
        return out

    def get_ticket_detail(self, access_token: str, ticket_id: str) -> tuple[dict[str, Any], bytes]:
        hdrs_short = self._headers(access_token, locale_full=False)
        hdrs_full = self._headers(access_token, locale_full=True)
        tid_enc = urllib.parse.quote(str(ticket_id).strip(), safe="")
        candidates = (
            (f"{self.tickets_base}/api/v3/{self.country}/tickets/{tid_enc}", hdrs_short),
            (f"{self.tickets_base}/api/v1/{self.country}/tickets/{tid_enc}", hdrs_short),
            (f"{self.tickets_base}/api/v2/{self.country}/tickets/{tid_enc}", hdrs_short),
            (f"{self.tickets_base}/api/v3/{self.country}/tickets/{tid_enc}", hdrs_full),
        )
        first_err: Exception | None = None
        last_err: Exception | None = None
        for url, hdrs in candidates:
            try:
                _, data, raw = _http_request_json(url, headers=hdrs, timeout=self.timeout)
                if isinstance(data, dict) and data:
                    return data, raw
            except EReceiptAuthError:
                raise
            except Exception as exc:
                if first_err is None:
                    first_err = exc
                last_err = exc
                continue
        raise first_err or last_err or EReceiptError(f"Nie udało się pobrać szczegółów paragonu Lidl #{ticket_id}")


_SPAN_ATTR_RE = re.compile(r'([\w-]+)\s*=\s*"([^"]*)"')
_LIDL_QTY_LINE_RE = re.compile(
    r"^(?P<qty>\d+(?:[.,]\d{1,3})?)\s*(?P<unit>kg|g|l|ml|szt\.?)?\s*[*xX×]\s*(?P<up>\d+[.,]\d{1,3})\s+(?P<amt>\d+[.,]\d{2})\s*[A-G]?$",
    re.IGNORECASE,
)


def _parse_lidl_html_lines(html_text: str) -> tuple[list[dict[str, Any]], Decimal | None, Decimal]:
    """Parser for Lidl Plus `htmlPrintedReceipt` (structured `data-art-*` spans + 1/2-line text fallback).

    Returns `(items, total_amount_or_None, discount_sum)`.
    """
    if not html_text:
        return [], None, Decimal("0.00")

    total: Decimal | None = None
    discount_sum = Decimal("0.00")
    items: list[dict[str, Any]] = []

    # 1. Preferred structured parser: real Lidl Plus PL/EU HTML receipts embed exact attributes on <span class="article">
    #    and <span class="discount"> elements (often 2 consecutive spans per article: title line + qty*price line).
    if "data-art-description=" in html_text:
        raw_entries: list[dict[str, Any]] = []
        span_re = re.compile(r"<span\b([^>]*)>([^<]*)</span>", re.IGNORECASE | re.S)
        for m in span_re.finditer(html_text):
            attrs = dict(_SPAN_ATTR_RE.findall(m.group(1)))
            cls = attrs.get("class", "")
            inner = re.sub(r"\s+", " ", html.unescape(m.group(2))).strip()
            if "article" in cls.split():
                art_id = attrs.get("data-art-id", "").strip()
                desc = html.unescape(attrs.get("data-art-description", "")).strip() or inner
                qty_attr = attrs.get("data-art-quantity", "").strip()
                up_attr = attrs.get("data-unit-price", "").strip()
                m_qty = _LIDL_QTY_LINE_RE.match(inner)
                # Merge consecutive spans of the same article when line 2 holds `qty * unit_price  total VAT`
                if raw_entries and raw_entries[-1]["kind"] == "article":
                    prev = raw_entries[-1]
                    same_art = (art_id and prev["art_id"] == art_id) or (desc and prev["desc"] == desc)
                    if same_art and not prev["has_qty_line"]:
                        if m_qty:
                            prev["qty_line"] = m_qty
                            prev["has_qty_line"] = True
                            if not prev["qty_attr"] and m_qty.group("qty"):
                                prev["qty_attr"] = m_qty.group("qty")
                            if not prev["up_attr"] and m_qty.group("up"):
                                prev["up_attr"] = m_qty.group("up")
                            continue
                        if inner == prev["desc"]:
                            continue
                raw_entries.append(
                    {
                        "kind": "article",
                        "art_id": art_id,
                        "desc": desc,
                        "qty_attr": qty_attr,
                        "up_attr": up_attr,
                        "qty_line": m_qty,
                        "has_qty_line": bool(m_qty),
                        "discount": Decimal("0.00"),
                    }
                )
            elif "discount" in cls.split():
                m_d = re.search(r"(-?\d+[.,]\d{2})\s*$", inner)
                if m_d:
                    d_amt = abs(_to_decimal(m_d.group(1), Decimal("0.00")))
                    if d_amt > 0:
                        discount_sum += d_amt
                        if raw_entries and raw_entries[-1]["kind"] == "article":
                            raw_entries[-1]["discount"] += d_amt

        for ent in raw_entries:
            desc = ent["desc"]
            if not desc:
                continue
            m_q = ent["qty_line"]
            qty_s = (m_q.group("qty") if m_q else None) or ent["qty_attr"] or "1"
            qty_f = _to_float_opt(qty_s)
            raw_unit = (m_q.group("unit") if m_q and m_q.group("unit") else "").rstrip(".").lower()
            if not raw_unit:
                # Fractional quantities without explicit unit on Lidl PL receipts are weight in kg (e.g. 0.664)
                raw_unit = "kg" if (qty_f is not None and abs(qty_f - round(qty_f)) > 1e-4) else "szt"
            up_s = (m_q.group("up") if m_q else None) or ent["up_attr"]
            if m_q:
                gross_amt = _to_decimal(m_q.group("amt"), Decimal("0.00"))
            else:
                gross_amt = (_to_decimal(qty_s, Decimal("1")) * _to_decimal(up_s, Decimal("0.00"))).quantize(Decimal("0.01"))
            net_amt = max(Decimal("0.00"), gross_amt - ent["discount"]) if gross_amt > 0 else gross_amt
            it = _normalize_line_item(
                name=desc,
                quantity=qty_s,
                unit=raw_unit,
                unit_price=up_s,
                price=net_amt,
            )
            if it:
                items.append(it)

    # 2. Extract summary total & savings from stripped text (and fallback item parsing if structured spans absent)
    txt = html.unescape(re.sub(r"<br\s*/?>", "\n", html_text, flags=re.IGNORECASE))
    txt = re.sub(r"</(?:div|tr|p|li|span)>", "\n", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", " ", txt)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.splitlines() if ln.strip()]

    for idx, ln in enumerate(lines):
        m_tot = re.search(r"(?i)(?:SUMA\s*PLN|RAZEM|DO\s+ZAP[ŁL]ATY)\s*[:\-]?\s*(\d+[.,]\d{2})", ln)
        if m_tot:
            total = _to_decimal(m_tot.group(1))
            continue
        if re.fullmatch(r"(?i)SUMA(?:\s*PLN)?", ln) and idx + 1 < len(lines):
            m_next = re.fullmatch(r"(\d+[.,]\d{2})", lines[idx + 1])
            if m_next:
                total = _to_decimal(m_next.group(1))
                continue
        m_save = re.search(r"(?i)zaoszcz[ęe]dzono.*?(\d+[.,]\d{2})", ln)
        if m_save:
            discount_sum = max(discount_sum, _to_decimal(m_save.group(1), Decimal("0.00")))

    if items:
        return items, total, discount_sum

    # Fallback plain-text parser (1-line and 2-line Lidl receipt formats)
    in_footer = False
    pending_name: str | None = None
    for idx, ln in enumerate(lines):
        if re.match(r"(?i)^(?:PTU\s+[A-G]|Kwota\s+[A-G]|SUMA\b|RAZEM\b|Opakowania\s+zwrotne|P[łl]atno[śs][ćc])", ln):
            in_footer = True
            pending_name = None
            continue
        if in_footer:
            continue
        # Coupon / discount line for preceding item
        m_disc = re.search(r"(?i)(?:lidl\s+plus|kupon|rabat|upust).*?(-\d+[.,]\d{2})", ln)
        if m_disc and items:
            d_amt = abs(_to_decimal(m_disc.group(1), Decimal("0.00")))
            discount_sum += d_amt
            prev_p = _to_decimal(items[-1].get("price"), Decimal("0.00"))
            items[-1]["price"] = float(max(Decimal("0.00"), prev_p - d_amt))
            pending_name = None
            continue
        # 2-line format: line i-1 was product name, line i is `12 * 3.99 47.88 C` or `0,664kg x 4.49 2.98 C`
        m_q2 = _LIDL_QTY_LINE_RE.match(ln)
        if m_q2 and pending_name:
            qty_s = m_q2.group("qty")
            qty_f = _to_float_opt(qty_s)
            raw_unit = (m_q2.group("unit") or "").rstrip(".").lower() or (
                "kg" if (qty_f is not None and abs(qty_f - round(qty_f)) > 1e-4) else "szt"
            )
            it = _normalize_line_item(
                name=pending_name,
                quantity=qty_s,
                unit=raw_unit,
                unit_price=m_q2.group("up"),
                price=m_q2.group("amt"),
            )
            if it:
                items.append(it)
            pending_name = None
            continue
        # 1-line format: "Mleko 3,2% 1L  2 x 3,49  6,98 A" or "Banany luz  0,842 kg x 6,99  5,89 A"
        m_full = re.match(
            r"^(.{2,65}?)\s+(\d+(?:[.,]\d{1,3})?)\s*(kg|g|l|ml|szt\.?)?\s*[xX\*×]\s*(\d+[.,]\d{2})\s+(\d+[.,]\d{2})\s*[A-G]?$",
            ln,
        )
        if m_full:
            it = _normalize_line_item(
                name=m_full.group(1),
                quantity=m_full.group(2),
                unit=(m_full.group(3) or "szt").rstrip("."),
                unit_price=m_full.group(4),
                price=m_full.group(5),
            )
            if it:
                items.append(it)
            pending_name = None
            continue
        m_simple = re.match(r"^([A-Za-zĄĆĘŁŃÓŚŹŻąćęłńóśźż0-9][^\t]{2,60}?)\s+(\d+[.,]\d{2})\s*[A-G]$", ln)
        if m_simple and not re.search(r"(?i)(suma|razem|vat|ptu|rabat|karta|got[oó]wka|reszta|sprzeda[żz])", m_simple.group(1)):
            it = _normalize_line_item(name=m_simple.group(1), quantity=1, unit="szt", price=m_simple.group(2))
            if it:
                items.append(it)
            pending_name = None
            continue
        # Otherwise candidate product name line if next line matches qty*price
        if idx + 1 < len(lines) and _LIDL_QTY_LINE_RE.match(lines[idx + 1]):
            pending_name = ln
        else:
            pending_name = None
    return items, total, discount_sum


def parse_lidl_ticket(
    raw_ticket: Mapping[str, Any],
    *,
    country: str = "PL",
    raw_bytes: bytes | None = None,
) -> NormalizedEReceipt | None:
    """Parse one Lidl Plus JSON ticket (v1/v2/v3 or summary+detail) into `NormalizedEReceipt`."""
    if not isinstance(raw_ticket, Mapping):
        return None
    ticket_obj = raw_ticket.get("ticket") if isinstance(raw_ticket.get("ticket"), Mapping) else raw_ticket
    tid = str(ticket_obj.get("id") or ticket_obj.get("ticketId") or ticket_obj.get("barCode") or "").strip()
    raw_date = ticket_obj.get("date") or ticket_obj.get("purchaseDate") or ticket_obj.get("createdAt")
    p_date, p_iso = _parse_receipt_date(raw_date)

    cur_node = ticket_obj.get("currency")
    currency = (
        str(cur_node.get("code") or cur_node.get("symbol") or "PLN").strip().upper()
        if isinstance(cur_node, Mapping)
        else str(cur_node or "PLN").strip().upper()
    )
    if currency in ("ZŁ", "ZL"):
        currency = "PLN"

    store_node = ticket_obj.get("store") if isinstance(ticket_obj.get("store"), Mapping) else {}
    store_addr = str(
        store_node.get("address")
        or store_node.get("locality")
        or store_node.get("name")
        or ticket_obj.get("storeName")
        or ""
    ).strip()
    store_city = str(store_node.get("locality") or "").strip()
    if store_addr and store_city and store_city.lower() not in store_addr.lower():
        store_addr = f"{store_addr}, {store_city}"
    merchant = f"Lidl — {store_addr[:80]}" if store_addr else "Lidl"

    items: list[dict[str, Any]] = []
    discount_sum = Decimal("0.00")
    raw_lines = ticket_obj.get("itemsLine") or ticket_obj.get("items") or ticket_obj.get("lines") or []
    if isinstance(raw_lines, list):
        for ln in raw_lines:
            if not isinstance(ln, Mapping):
                continue
            nm = str(ln.get("description") or ln.get("name") or ln.get("productName") or "").strip()
            if not nm:
                continue
            qty_raw = ln.get("quantity")
            is_weight = bool(ln.get("isWeight", False))
            unit = "kg" if is_weight else str(ln.get("unit") or "szt").strip().lower()
            unit_p = ln.get("currentUnitPrice") if ln.get("currentUnitPrice") is not None else ln.get("unitPrice")
            orig_amt = _to_decimal(ln.get("originalAmount") if ln.get("originalAmount") is not None else ln.get("amount"), Decimal("0.00"))
            # Subtract per-line Lidl Plus discounts so line total reflects real net spend
            line_disc = Decimal("0.00")
            if isinstance(ln.get("discounts"), list):
                for disc in ln["discounts"]:
                    if isinstance(disc, Mapping):
                        line_disc += abs(_to_decimal(disc.get("amount"), Decimal("0.00")))
            elif ln.get("discount") is not None:
                line_disc = abs(_to_decimal(ln.get("discount"), Decimal("0.00")))
            discount_sum += line_disc
            net_amt = max(Decimal("0.00"), orig_amt - line_disc) if orig_amt > 0 else orig_amt
            norm_it = _normalize_line_item(
                name=nm,
                quantity=qty_raw if qty_raw is not None else 1,
                unit=unit,
                unit_price=unit_p,
                price=net_amt,
            )
            if norm_it:
                items.append(norm_it)

    html_body = str(ticket_obj.get("htmlPrintedReceipt") or ticket_obj.get("html") or "")
    html_total: Decimal | None = None
    if not items and html_body:
        items, html_total, html_disc = _parse_lidl_html_lines(html_body)
        discount_sum = max(discount_sum, html_disc)

    # Top-level totalAmount (after all Lidl Plus coupons/discounts)
    total_raw = (
        ticket_obj.get("totalAmount")
        if ticket_obj.get("totalAmount") is not None
        else (ticket_obj.get("total") if ticket_obj.get("total") is not None else html_total)
    )
    total_dec = _to_decimal(total_raw, Decimal("0.00"))
    if total_dec <= 0 and items:
        total_dec = sum((_to_decimal(it.get("price"), Decimal("0.00")) for it in items), Decimal("0.00"))
    if total_dec <= 0:
        return None

    if not tid:
        sig = f"lidl|{p_iso or p_date.isoformat()}|{total_dec:.2f}|{len(items)}|{merchant}"
        tid = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:24]

    total_disc_field = _to_decimal(ticket_obj.get("totalDiscount"), Decimal("0.00"))
    eff_disc = max(discount_sum, abs(total_disc_field))
    note_parts = [f"Lidl Plus #{tid[:18]}"]
    if eff_disc > 0:
        note_parts.append(f"rabat Lidl Plus: -{eff_disc:.2f} {currency}")

    payload_bytes = raw_bytes if raw_bytes is not None else json.dumps(raw_ticket, ensure_ascii=False).encode("utf-8")
    return NormalizedEReceipt(
        provider="lidl",
        external_id=tid,
        external_key=f"lidl:{country.upper()}:{tid}",
        merchant=merchant,
        purchase_date=p_date,
        purchase_datetime=p_iso,
        total_amount=total_dec.quantize(Decimal("0.01")),
        currency=currency[:8] or "PLN",
        items=items,
        discount_total=eff_disc.quantize(Decimal("0.01")),
        raw_payload=payload_bytes,
        raw_mime="application/json",
        notes=" • ".join(note_parts),
    )


# ---------------------------------------------------------------------------
# 2. Moja Biedronka OAuth2/Keycloak + API Client & Official JSON/MF E-Paragon Parser
# ---------------------------------------------------------------------------


def build_biedronka_pkce_auth(*, client_id: str = BIEDRONKA_CLIENT_ID) -> dict[str, str]:
    """Build Moja Biedronka Keycloak OIDC PKCE authorization URL (user completes captcha & SMS in their browser)."""
    cid = (client_id or BIEDRONKA_CLIENT_ID).strip()
    verifier, challenge = _generate_pkce_pair()
    state = secrets.token_urlsafe(16)
    qs = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": BIEDRONKA_REDIRECT_URI,
            "scope": "openid offline_access",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return {
        "provider": "biedronka",
        "auth_url": f"{BIEDRONKA_AUTH_URL}?{qs}",
        "state": state,
        "code_verifier": verifier,
        "redirect_uri": BIEDRONKA_REDIRECT_URI,
        "client_id": cid,
    }


def _biedronka_jwt_exp(token: str) -> int | None:
    """Read `exp` claim from a JWT access token without verifying signature."""
    parts = (token or "").split(".")
    if len(parts) < 2:
        return None
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        exp = payload.get("exp")
        return int(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


def exchange_biedronka_code(
    code_or_url: str,
    *,
    code_verifier: str,
    client_id: str = BIEDRONKA_CLIENT_ID,
    app_version: str = BIEDRONKA_DEFAULT_APP_VERSION,
) -> dict[str, Any]:
    code = extract_oauth_code(code_or_url)
    form = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "client_id": (client_id or BIEDRONKA_CLIENT_ID).strip(),
            "code": code,
            "redirect_uri": BIEDRONKA_REDIRECT_URI,
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")
    ver = (app_version or BIEDRONKA_DEFAULT_APP_VERSION).strip()
    _, data, _ = _http_request_json(
        BIEDRONKA_TOKEN_URL,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "Accept-Language": "pl-PL",
            "User-Agent": f"Android/{ver}",
        },
        body=form,
    )
    if not isinstance(data, dict) or not data.get("access_token"):
        raise EReceiptAuthError(f"Moja Biedronka nie zwróciła tokenu dostępu: {str(data)[:180]}")
    access = str(data["access_token"])
    jwt_exp = _biedronka_jwt_exp(access)
    expires_in = int(data.get("expires_in") or 900)
    expires_at = (jwt_exp - 60) if jwt_exp else (int(time.time()) + max(60, expires_in - 60))
    return {
        "access_token": access,
        "refresh_token": str(data.get("refresh_token") or ""),
        "expires_at": expires_at,
        "app_version": ver,
    }


def refresh_biedronka_token(
    refresh_token: str,
    *,
    client_id: str = BIEDRONKA_CLIENT_ID,
    app_version: str = BIEDRONKA_DEFAULT_APP_VERSION,
) -> dict[str, Any]:
    rt = (refresh_token or "").strip()
    if not rt:
        raise EReceiptAuthError("Brak refresh_token dla konta Moja Biedronka — odnów sesję w panelu")
    form = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": (client_id or BIEDRONKA_CLIENT_ID).strip(),
            "redirect_uri": BIEDRONKA_REDIRECT_URI,
            "refresh_token": rt,
        }
    ).encode("utf-8")
    ver = (app_version or BIEDRONKA_DEFAULT_APP_VERSION).strip()
    _, data, _ = _http_request_json(
        BIEDRONKA_TOKEN_URL,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "Accept-Language": "pl-PL",
            "User-Agent": f"Android/{ver}",
        },
        body=form,
    )
    if not isinstance(data, dict) or not data.get("access_token"):
        raise EReceiptAuthError("Odświeżenie tokenu Moja Biedronka nie powiodło się — zaloguj się ponownie")
    access = str(data["access_token"])
    jwt_exp = _biedronka_jwt_exp(access)
    expires_in = int(data.get("expires_in") or 900)
    expires_at = (jwt_exp - 60) if jwt_exp else (int(time.time()) + max(60, expires_in - 60))
    return {
        "access_token": access,
        "refresh_token": str(data.get("refresh_token") or rt),
        "expires_at": expires_at,
        "app_version": ver,
    }


def _version_tuple(version: str | None) -> tuple[int, ...] | None:
    s = str(version or "").strip()
    if not s or not re.fullmatch(r"\d+(?:\.\d+)*", s):
        return None
    return tuple(int(p) for p in s.split("."))


def _extract_required_android_version(headers: Mapping[str, str] | None, body: str) -> str | None:
    if headers is not None:
        for k, v in headers.items():
            if str(k).lower() == BIEDRONKA_MIN_VERSION_HEADER and _version_tuple(v):
                return str(v).strip()
    m = re.search(r"(\d+(?:\.\d+)+)", body or "")
    if m and _version_tuple(m.group(1)):
        return m.group(1)
    return None


class BiedronkaClient:
    """Pure-stdlib client for Moja Biedronka v8 REST API (`api.prod.biedronka.cloud/api/v8`).

    Modeled on `Przemko92/home-assistant-mojabiedronka`:
    - `GET /transactions/?page=N` for paginated transaction history
    - `GET /transactions/{id}/e-receipt/` with header `output-format: json` for fiscal e-receipts
    - Fallback `GET /transactions/{id}/` for transaction details
    - Automatic HTTP 426 Upgrade Required app-version bump via `min-supported-version-android` header
    """

    DEFAULT_LIST_PATHS: tuple[str, ...] = ("transactions/",)

    def __init__(
        self,
        *,
        api_base: str = BIEDRONKA_API_BASE,
        receipts_path: str = "",
        cookie: str = "",
        app_version: str = BIEDRONKA_DEFAULT_APP_VERSION,
        on_app_version_upgraded: Callable[[str], None] | None = None,
        timeout: int = 18,
    ) -> None:
        raw_base = (api_base or BIEDRONKA_API_BASE).rstrip("/")
        if raw_base == "https://api.prod.biedronka.cloud":
            raw_base = BIEDRONKA_API_BASE
        self.api_base = raw_base
        self.receipts_path = (receipts_path or "").strip()
        self.cookie = (cookie or "").strip()
        cur_v = (app_version or "").strip()
        base_t = _version_tuple(BIEDRONKA_DEFAULT_APP_VERSION) or (2, 27, 0)
        cur_t = _version_tuple(cur_v)
        self.app_version = cur_v if (cur_t and cur_t >= base_t) else BIEDRONKA_DEFAULT_APP_VERSION
        self._on_app_version_upgraded = on_app_version_upgraded
        self.timeout = int(timeout)

    def _headers(self, access_token: str, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        hdrs = {
            "Accept": "application/json",
            "Accept-Language": "pl-PL",
            "User-Agent": f"Android/{self.app_version}",
        }
        if access_token:
            hdrs["Authorization"] = f"Bearer {access_token}"
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        if extra:
            hdrs.update(extra)
        return hdrs

    def _get_json(
        self,
        url: str,
        access_token: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
        retry_426: bool = True,
    ) -> tuple[Any, bytes]:
        hdrs = self._headers(access_token, extra=extra_headers)
        req = urllib.request.Request(url, method="GET", headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(6 * 1024 * 1024)
                txt = raw.decode("utf-8", errors="replace").strip()
                if not txt:
                    return {}, raw
                try:
                    parsed = json.loads(txt)
                except json.JSONDecodeError:
                    parsed = {"_raw_text": txt}
                return parsed, raw
        except urllib.error.HTTPError as exc:
            err_raw = b""
            try:
                err_raw = exc.read(65536)
            except Exception:
                pass
            err_txt = err_raw.decode("utf-8", errors="replace").strip()
            if exc.code == 426 and retry_426:
                new_ver = _extract_required_android_version(exc.headers, err_txt)
                cur_t = _version_tuple(self.app_version) or ()
                new_t = _version_tuple(new_ver) or ()
                if new_ver and new_t > cur_t:
                    log.info("Biedronka API requested min app version %s (was %s); retrying", new_ver, self.app_version)
                    self.app_version = new_ver
                    if self._on_app_version_upgraded is not None:
                        try:
                            self._on_app_version_upgraded(new_ver)
                        except Exception:
                            pass
                    return self._get_json(url, access_token, extra_headers=extra_headers, retry_426=False)
            if exc.code in (401, 403):
                cf_hint = (
                    " (ochrona Cloudflare / WAF — odśwież token sesji lub użyj synchronizacji IMAP / importu JSON)"
                    if ("cloudflare" in err_txt.lower() or "just a moment" in err_txt.lower() or exc.code == 403)
                    else ""
                )
                raise EReceiptAuthError(f"HTTP {exc.code}: brak autoryzacji lub sesja wygasła{cf_hint}") from exc
            raise EReceiptError(f"HTTP {exc.code} dla {url}: {err_txt[:220]}") from exc
        except EReceiptError:
            raise
        except Exception as exc:
            raise EReceiptError(f"Błąd połączenia z {url}: {exc}") from exc

    def get_user_profile(self, access_token: str) -> dict[str, Any]:
        """Fetch basic Moja Biedronka profile & selected store (`GET /users/me/`)."""
        data, _ = self._get_json(f"{self.api_base}/users/me/?refresh=false", access_token)
        return data if isinstance(data, dict) else {}

    def _paginate_transactions_path(
        self,
        base_url: str,
        access_token: str,
        *,
        max_pages: int,
        seen_ids: set[str],
        out: list[dict[str, Any]],
        cutoff_date: dt.date | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        stage_label: str = "Skanowanie stron Moja Biedronka",
    ) -> None:
        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        max_p = max(1, min(200, int(max_pages or 3)))
        for page in range(1, max_p + 1):
            check_current_job_cancelled()
            if page > 3:
                time.sleep(0.15)
            sep = "&" if "?" in base_url else "?"
            url = f"{base_url}{sep}page={page}"
            data, _ = self._get_json(url, access_token)
            rows = (
                data
                if isinstance(data, list)
                else (
                    data.get("transactions")
                    or data.get("receipts")
                    or data.get("content")
                    or data.get("items")
                    or data.get("data")
                    or []
                )
            )
            if not isinstance(rows, list):
                if isinstance(data, dict) and any(k in data for k in ("pozycje", "sellLine", "totalAmount", "header")):
                    out.append(data)
                break
            if not rows:
                break
            added = 0
            page_dates: list[dt.date] = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                raw_d = r.get("date") or r.get("purchaseDate") or r.get("dataZakupu")
                if raw_d:
                    pd_row, _ = _parse_receipt_date(raw_d)
                    page_dates.append(pd_row)
                rid = str(r.get("id") or r.get("transactionId") or r.get("receiptId") or "").strip()
                if rid:
                    if rid in seen_ids:
                        continue
                    seen_ids.add(rid)
                out.append(r)
                added += 1
            page_cnt = int(data.get("page_count") or 0) if isinstance(data, dict) else 0
            if progress_cb:
                progress_cb(
                    {
                        "stage": stage_label,
                        "done": page,
                        "total": page_cnt if page_cnt > 0 else (max_p if max_p <= 15 else 0),
                        "unit": "stron",
                        "detail": f"{stage_label}: strona {page}{f'/{page_cnt}' if page_cnt > 0 else ''} • znaleziono {len(out)} transakcji…",
                    }
                )
            if added == 0 or (page_cnt > 0 and page >= page_cnt):
                break
            if cutoff_date is not None and page_dates and max(page_dates) < cutoff_date:
                break

    def list_receipts(
        self,
        access_token: str,
        *,
        max_pages: int = 3,
        cutoff_date: dt.date | None = None,
        include_archived: bool = False,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[dict[str, Any]]:
        paths = (self.receipts_path,) if self.receipts_path else self.DEFAULT_LIST_PATHS
        last_err: Exception | None = None
        for pth in paths:
            base_url = pth if pth.startswith(("http://", "https://")) else f"{self.api_base}/{pth.lstrip('/')}"
            try:
                out: list[dict[str, Any]] = []
                seen_ids: set[str] = set()
                self._paginate_transactions_path(
                    base_url,
                    access_token,
                    max_pages=max_pages,
                    seen_ids=seen_ids,
                    out=out,
                    cutoff_date=cutoff_date,
                    progress_cb=progress_cb,
                    stage_label="Skanowanie bieżących transakcji Biedronka",
                )
                # Biedronka v8 keeps only ~14 days in `/transactions/`; older history (up to 2-3 yrs) lives in `/transactions/archived/`!
                if include_archived and not self.receipts_path and base_url.rstrip("/").endswith("/transactions"):
                    archived_url = f"{base_url.rstrip('/')}/archived/"
                    try:
                        self._paginate_transactions_path(
                            archived_url,
                            access_token,
                            max_pages=max_pages,
                            seen_ids=seen_ids,
                            out=out,
                            cutoff_date=cutoff_date,
                            progress_cb=progress_cb,
                            stage_label="Skanowanie archiwum Moja Biedronka",
                        )
                    except EReceiptAuthError:
                        raise
                    except Exception as arch_exc:
                        log.warning("Biedronka archived transactions fetch failed (continuing with recent): %s", arch_exc)
                return out
            except EReceiptAuthError:
                raise
            except Exception as exc:
                last_err = exc
                continue
        raise last_err or EReceiptError(
            "Nie udało się pobrać listy transakcji z API Moja Biedronka v8 — sprawdź połączenie lub użyj synchronizacji IMAP / importu JSON."
        )

    def get_e_receipt(self, access_token: str, transaction_id: str) -> tuple[Any, bytes] | None:
        """Download fiscal e-receipt JSON (`GET /transactions/{id}/e-receipt/` with `output-format: json`)."""
        tid = urllib.parse.quote(str(transaction_id).strip(), safe="")
        url = f"{self.api_base}/transactions/{tid}/e-receipt/"
        try:
            data, raw = self._get_json(url, access_token, extra_headers={"output-format": "json"})
            if isinstance(data, dict) and "_raw_text" in data:
                try:
                    data = json.loads(str(data["_raw_text"]))
                except Exception:
                    pass
            if data:
                return data, raw
        except EReceiptAuthError:
            raise
        except Exception:
            return None
        return None

    def get_receipt_detail(self, access_token: str, receipt_id: str, *, base_path: str = "") -> tuple[dict[str, Any], bytes] | None:
        """Fetch transaction details fallback (`GET /transactions/{id}/`)."""
        tid = urllib.parse.quote(str(receipt_id).strip(), safe="")
        if base_path or self.receipts_path:
            pth = (base_path or self.receipts_path).rstrip("/")
            url = f"{pth if pth.startswith(('http://', 'https://')) else self.api_base + '/' + pth.lstrip('/')}/{tid}/"
        else:
            url = f"{self.api_base}/transactions/{tid}/"
        try:
            data, raw = self._get_json(url, access_token)
            if isinstance(data, dict) and data:
                return data, raw
        except EReceiptAuthError:
            raise
        except Exception:
            return None
        return None


_FISCAL_LINE_KEYS = ("sellLine", "discountLine", "discountSummary", "vatSummary", "sumInCurrency")


def _extract_fiscal_lines(payload: Any) -> list[dict[str, Any]]:
    """Unwrap Polish fiscal e-receipt lines from nested Biedronka v8 / MF e-Paragony JSON payloads."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="ignore")
    if isinstance(payload, str):
        s = payload.strip()
        if not s:
            return []
        try:
            payload = json.loads(s)
        except json.JSONDecodeError:
            return []
    if isinstance(payload, list):
        if any(isinstance(it, Mapping) and any(k in it for k in _FISCAL_LINE_KEYS) for it in payload):
            return [dict(it) for it in payload if isinstance(it, Mapping)]
        for it in payload:
            found = _extract_fiscal_lines(it)
            if found:
                return found
        return []
    if not isinstance(payload, Mapping):
        return []
    for k in ("body", "lines", "receiptLines"):
        v = payload.get(k)
        if isinstance(v, list) and any(isinstance(it, Mapping) and any(fk in it for fk in _FISCAL_LINE_KEYS) for it in v):
            return [dict(it) for it in v if isinstance(it, Mapping)]
    for k in ("receipt", "data", "payload", "json"):
        nested = payload.get(k)
        if nested is not None:
            found = _extract_fiscal_lines(nested)
            if found:
                return found
    return []


def _parse_mf_eparagon_json(
    raw_obj: Any,
    *,
    provider_hint: str = "biedronka",
    raw_bytes: bytes | None = None,
    summary: Mapping[str, Any] | None = None,
) -> NormalizedEReceipt | None:
    """Parse Polish Ministry of Finance / Biedronka v8 fiscal e-receipt JSON (`sellLine` / `discountLine` / `sumInCurrency`)."""
    body = _extract_fiscal_lines(raw_obj)
    header_raw = raw_obj.get("header") if isinstance(raw_obj, Mapping) else None
    if not header_raw and not body:
        return None

    # Extract header metadata (seller name, address, fiscal date, receipt number)
    seller_name = ""
    seller_addr = ""
    raw_date: Any = None
    ext_id = ""
    total_dec = Decimal("0.00")
    currency = "PLN"
    items: list[dict[str, Any]] = []
    discount_sum = Decimal("0.00")

    header_blocks: list[Mapping[str, Any]] = []
    if isinstance(header_raw, Mapping):
        header_blocks = [header_raw]
    elif isinstance(header_raw, list):
        header_blocks = [b for b in header_raw if isinstance(b, Mapping)]
    for hb in header_blocks:
        hd = hb.get("headerData") if isinstance(hb.get("headerData"), Mapping) else hb
        seller_name = seller_name or str(hd.get("companyName") or hd.get("sellerName") or hd.get("nazwa") or "").strip()
        seller_addr = seller_addr or str(hd.get("address") or hd.get("city") or hd.get("adres") or "").strip()
        raw_date = raw_date or hd.get("date") or hd.get("issueDate") or hd.get("timestamp")
        ext_id = ext_id or str(hd.get("receiptNumber") or hd.get("fiscalNumber") or hd.get("documentId") or "").strip()

    if isinstance(summary, Mapping):
        seller_addr = seller_addr or str(summary.get("store_name") or summary.get("storeName") or "").strip()
        raw_date = raw_date or summary.get("date") or summary.get("purchaseDate")
        ext_id = str(summary.get("id") or summary.get("transactionId") or ext_id or summary.get("receipt_num") or "").strip()

    # Detect MF e-Paragon binary/protocol grosze (integer cents * 100, e.g. protoVersion + integer price/total/fiscalTotal)
    has_proto = isinstance(raw_obj, Mapping) and ("protoVersion" in raw_obj or "deviceType" in raw_obj)
    int_prices = 0
    float_prices = 0
    for entry in body:
        if isinstance(entry, Mapping) and isinstance(entry.get("sellLine"), Mapping):
            sl0 = entry["sellLine"]
            for fk in ("price", "total"):
                v0 = sl0.get(fk)
                if isinstance(v0, int) and not isinstance(v0, bool):
                    int_prices += 1
                elif isinstance(v0, (float, str)) and ("." in str(v0) or "," in str(v0)):
                    float_prices += 1
    scale_grosze = Decimal("100") if (has_proto and int_prices > 0 and float_prices == 0) else Decimal("1")
    if scale_grosze == Decimal("1") and int_prices > 0 and float_prices == 0 and isinstance(summary, Mapping) and summary.get("total_price") is not None:
        # Fallback grosze detection when summary total_price is ~100x smaller than sumInCurrency
        sum_tp = _to_decimal(summary.get("total_price"), Decimal("0.00"))
        for entry in body:
            if isinstance(entry, Mapping) and isinstance(entry.get("sumInCurrency"), Mapping):
                sc0 = entry["sumInCurrency"]
                ft0 = _to_decimal(sc0.get("fiscalTotal") or sc0.get("totalWithPacks") or sc0.get("total"), Decimal("0.00"))
                if sum_tp > 0 and ft0 > 0 and abs((ft0 / Decimal("100")) - sum_tp) <= max(Decimal("5.00"), sum_tp * Decimal("0.15")):
                    scale_grosze = Decimal("100")
                    break

    def _mf_money(val: Any) -> Decimal | None:
        if val is None or str(val).strip() == "":
            return None
        d = _to_decimal(val, Decimal("0.00"))
        return (d / scale_grosze).quantize(Decimal("0.01")) if scale_grosze != Decimal("1") else d

    for entry in body:
        if not isinstance(entry, Mapping):
            continue
        if isinstance(entry.get("sellLine"), Mapping):
            sl = entry["sellLine"]
            if bool(sl.get("isStorno", False)):
                continue
            raw_nm = str(sl.get("name") or sl.get("description") or "").strip()
            # Strip trailing single VAT fiscal code letter separated by spaces (e.g. "Mleko 1l       C")
            nm = re.sub(r"\s{2,}[A-G]$", "", raw_nm).strip() or raw_nm
            qty = sl.get("quantity")
            unit = str(sl.get("unit") or sl.get("measure") or "").strip().lower()
            if not unit:
                qf_u = _to_float_opt(qty)
                unit = "kg" if (qf_u is not None and abs(qf_u - round(qf_u)) > 1e-4) else "szt"
            up_raw = sl.get("price") if sl.get("price") is not None else sl.get("unitPrice")
            tot_raw_l = sl.get("total") if sl.get("total") is not None else (sl.get("grossAmount") if sl.get("grossAmount") is not None else sl.get("value"))
            up = _mf_money(up_raw)
            tot = _mf_money(tot_raw_l)
            it = _normalize_line_item(
                name=nm,
                quantity=qty if qty is not None else 1,
                unit=unit,
                unit_price=up,
                price=tot,
                vat_rate=sl.get("vatId"),
            )
            if it:
                items.append(it)
        elif isinstance(entry.get("discountLine"), Mapping):
            dl = entry["discountLine"]
            if bool(dl.get("isStorno", False)):
                continue
            d_raw = dl.get("value") if dl.get("value") is not None else dl.get("amount")
            d_val = abs(_mf_money(d_raw) or Decimal("0.00"))
            if d_val > 0 and dl.get("isDiscount", True) is not False:
                discount_sum += d_val
                if items and not bool(dl.get("isPercent", False)):
                    prev_p = _to_decimal(items[-1].get("amount") if items[-1].get("amount") is not None else items[-1].get("price"), Decimal("0.00"))
                    if prev_p >= d_val:
                        new_p = float((prev_p - d_val).quantize(Decimal("0.01")))
                        items[-1]["price"] = new_p
                        items[-1]["amount"] = new_p
                        items[-1]["discount"] = round(float(items[-1].get("discount") or 0) + float(d_val), 2)
        elif isinstance(entry.get("sumInCurrency"), Mapping):
            sc = entry["sumInCurrency"]
            ft_raw = (
                sc.get("fiscalTotal")
                if sc.get("fiscalTotal") is not None
                else (sc.get("totalWithPacks") if sc.get("totalWithPacks") is not None else (sc.get("total") or sc.get("grossTotal")))
            )
            parsed_ft = _mf_money(ft_raw)
            if parsed_ft is not None and parsed_ft > 0:
                total_dec = parsed_ft
            currency = str(sc.get("currency") or currency).upper()[:8]
        elif isinstance(entry.get("fiscalFooter"), Mapping):
            ff = entry["fiscalFooter"]
            raw_date = raw_date or ff.get("date") or ff.get("timestamp")
            ext_id = ext_id or str(ff.get("receiptNumber") or ff.get("uniqueNumber") or "").strip()

    if total_dec <= 0 and isinstance(summary, Mapping) and summary.get("total_price") is not None:
        total_dec = _to_decimal(summary.get("total_price"), Decimal("0.00"))

    if total_dec <= 0 and items:
        total_dec = sum((_to_decimal(it.get("price"), Decimal("0.00")) for it in items), Decimal("0.00"))
    if total_dec <= 0:
        return None

    low_seller = f"{seller_name} {seller_addr}".lower()
    provider = "lidl" if "lidl" in low_seller else ("biedronka" if ("biedronk" in low_seller or "jeronimo" in low_seller) else (provider_hint or "biedronka"))
    if provider not in VALID_ERECEIPT_PROVIDERS:
        provider = "biedronka"
    base_name = PROVIDER_DISPLAY[provider]["merchant_prefix"]
    merchant = f"{base_name} — {seller_addr[:80]}" if seller_addr else (seller_name[:100] or base_name)
    p_date, p_iso = _parse_receipt_date(raw_date)
    if not ext_id:
        ext_id = hashlib.sha256(f"{provider}|{p_iso or p_date.isoformat()}|{total_dec:.2f}|{len(items)}".encode("utf-8")).hexdigest()[:24]

    return NormalizedEReceipt(
        provider=provider,
        external_id=ext_id,
        external_key=f"{provider}:PL:{ext_id}",
        merchant=merchant,
        purchase_date=p_date,
        purchase_datetime=p_iso,
        total_amount=total_dec.quantize(Decimal("0.01")),
        currency=currency or "PLN",
        items=items,
        discount_total=discount_sum.quantize(Decimal("0.01")),
        raw_payload=raw_bytes or json.dumps(raw_obj, ensure_ascii=False).encode("utf-8"),
        raw_mime="application/json",
        notes=f"E-paragon MF #{ext_id[:18]}",
    )


def parse_biedronka_receipt(
    raw_obj: Any,
    *,
    provider_hint: str = "biedronka",
    raw_bytes: bytes | None = None,
    summary: Mapping[str, Any] | None = None,
) -> NormalizedEReceipt | None:
    """Parse Moja Biedronka v8 e-receipt / transaction details, MF e-Paragon HUB JSON, or generic Polish store receipt JSON."""
    if raw_obj is None:
        return None

    # 1. Detect MF e-Paragon HUB / Biedronka v8 fiscal schema (`sellLine`, `discountLine`, `sumInCurrency`)
    mf = _parse_mf_eparagon_json(raw_obj, provider_hint=provider_hint, raw_bytes=raw_bytes, summary=summary)
    if mf is not None:
        return mf

    if not isinstance(raw_obj, Mapping):
        return None

    # 2. Detect Lidl Plus schema passed via file upload
    if "itemsLine" in raw_obj or (isinstance(raw_obj.get("ticket"), Mapping) and "itemsLine" in raw_obj["ticket"]):
        return parse_lidl_ticket(raw_obj, raw_bytes=raw_bytes)

    # 3. Standard Moja Biedronka / generic Polish e-paragon JSON
    node = raw_obj.get("receipt") if isinstance(raw_obj.get("receipt"), Mapping) else raw_obj
    sum_m = summary if isinstance(summary, Mapping) else {}
    ext_id = str(
        sum_m.get("id")
        or node.get("id")
        or node.get("receiptId")
        or node.get("receiptNumber")
        or node.get("receipt_num")
        or sum_m.get("receipt_num")
        or node.get("fiscalNumber")
        or node.get("transactionId")
        or node.get("numer")
        or ""
    ).strip()

    raw_date = (
        node.get("purchaseDate")
        or node.get("transactionDate")
        or node.get("date")
        or sum_m.get("date")
        or node.get("issueDate")
        or node.get("createdAt")
        or node.get("data")
        or node.get("dataZakupu")
    )
    p_date, p_iso = _parse_receipt_date(raw_date)

    store_node = node.get("store") if isinstance(node.get("store"), Mapping) else (node.get("sklep") if isinstance(node.get("sklep"), Mapping) else {})
    store_addr = str(
        store_node.get("address")
        or store_node.get("adres")
        or store_node.get("name")
        or node.get("store_name")
        or sum_m.get("store_name")
        or node.get("storeAddress")
        or node.get("storeName")
        or node.get("shopAddress")
        or node.get("merchant")
        or (node.get("sklep") if not isinstance(node.get("sklep"), Mapping) else "")
    ).strip()
    store_city = str(store_node.get("city") or store_node.get("miasto") or "").strip()
    if store_addr and store_city and store_city.lower() not in store_addr.lower():
        store_addr = f"{store_addr}, {store_city}"

    hay_merch = f"{store_addr} {node.get('merchant') or ''} {node.get('seller') or ''}".lower()
    provider = "lidl" if "lidl" in hay_merch else ("biedronka" if ("biedronk" in hay_merch or "jeronimo" in hay_merch) else (provider_hint or "biedronka"))
    if provider not in VALID_ERECEIPT_PROVIDERS:
        provider = "biedronka"
    base_name = PROVIDER_DISPLAY[provider]["merchant_prefix"]
    if store_addr and base_name.lower() not in store_addr.lower():
        merchant = f"{base_name} — {store_addr[:80]}"
    else:
        merchant = store_addr[:100] or base_name

    currency = str(node.get("currency") or node.get("waluta") or "PLN").strip().upper()[:8] or "PLN"
    if currency in ("ZŁ", "ZL"):
        currency = "PLN"

    items: list[dict[str, Any]] = []
    discount_sum = Decimal("0.00")
    raw_items = (
        node.get("items")
        or node.get("pozycje")
        or node.get("products")
        or node.get("positions")
        or node.get("lines")
        or node.get("basket")
        or []
    )
    if isinstance(raw_items, list):
        for it in raw_items:
            if not isinstance(it, Mapping):
                continue
            nm = str(
                it.get("name")
                or it.get("nazwa")
                or it.get("productName")
                or it.get("description")
                or it.get("title")
                or ""
            ).strip()
            if not nm:
                continue
            qty = it.get("quantity") if it.get("quantity") is not None else (it.get("ilosc") if it.get("ilosc") is not None else it.get("qty"))
            raw_unit = str(it.get("unit") or it.get("measure_unit") or it.get("jednostka") or it.get("measure") or "szt").strip().lower()
            unit_map = {"szt": "szt.", "szt.": "szt.", "pus": "szt.", "but": "szt.", "pcs": "szt.", "op": "opak.", "opak": "opak.", "opak.": "opak.", "kg": "kg", "g": "g", "l": "l", "ml": "ml"}
            unit = unit_map.get(raw_unit, raw_unit)
            up = (
                it.get("unitPrice")
                if it.get("unitPrice") is not None
                else (it.get("unit_price") if it.get("unit_price") is not None else (it.get("cena") if it.get("cena") is not None else it.get("pricePerUnit")))
            )
            gross = (
                it.get("totalPrice")
                if it.get("totalPrice") is not None
                else (
                    it.get("total_price")
                    if it.get("total_price") is not None
                    else (
                        it.get("total")
                        if it.get("total") is not None
                        else (
                            it.get("wartosc")
                            if it.get("wartosc") is not None
                            else (it.get("grossAmount") if it.get("grossAmount") is not None else it.get("price"))
                        )
                    )
                )
            )
            disc_raw = (
                it.get("total_discount")
                if it.get("total_discount") is not None
                else (it.get("discount") if it.get("discount") is not None else it.get("rabat"))
            )
            disc = abs(_to_decimal(disc_raw, Decimal("0.00")))
            discount_sum += disc
            net_gross = _to_decimal(gross, Decimal("0.00"))
            # Only subtract discount when finalPrice/netAmount wasn't already provided (Biedronka `total_price` is already post-discount when `total_price_without_discount` exists!)
            if disc > 0 and it.get("finalPrice") is not None:
                net_gross = _to_decimal(it.get("finalPrice"), net_gross)
            elif disc > 0 and it.get("total_price_without_discount") is not None:
                # Biedronka v8 detail JSON: `total_price` is ALREADY final price after `total_discount`!
                pass
            elif disc > 0 and net_gross > disc and it.get("netPrice") is None:
                # If gross looks like pre-discount (`qty * up ≈ gross`), subtract discount
                qf_chk = _to_decimal(qty, Decimal("1"))
                up_chk = _to_decimal(up, Decimal("0"))
                if up_chk > 0 and abs((qf_chk * up_chk) - net_gross) <= Decimal("0.03"):
                    net_gross = max(Decimal("0.00"), net_gross - disc)
            norm_it = _normalize_line_item(
                name=nm,
                quantity=qty if qty is not None else 1,
                unit=unit,
                unit_price=up,
                price=net_gross,
                discount=disc if disc > 0 else None,
                vat_rate=it.get("vat_rate"),
            )
            if norm_it:
                items.append(norm_it)

    tot_raw = (
        node.get("totalAmount")
        if node.get("totalAmount") is not None
        else (
            node.get("total_price")
            if node.get("total_price") is not None
            else (
                sum_m.get("total_price")
                if sum_m.get("total_price") is not None
                else (
                    node.get("grossTotal")
                    if node.get("grossTotal") is not None
                    else (
                        node.get("total")
                        if node.get("total") is not None
                        else (node.get("suma") if node.get("suma") is not None else (node.get("kwota") if node.get("kwota") is not None else node.get("amount")))
                    )
                )
            )
        )
    )
    total_dec = _to_decimal(tot_raw, Decimal("0.00"))
    if total_dec <= 0 and items:
        total_dec = sum((_to_decimal(it.get("price"), Decimal("0.00")) for it in items), Decimal("0.00"))
    if total_dec <= 0:
        return None

    if not ext_id:
        ext_id = hashlib.sha256(f"{provider}|{p_iso or p_date.isoformat()}|{total_dec:.2f}|{len(items)}|{merchant}".encode("utf-8")).hexdigest()[:24]

    top_disc = abs(_to_decimal(node.get("totalDiscount") if node.get("totalDiscount") is not None else node.get("rabat"), Decimal("0.00")))
    eff_disc = max(discount_sum, top_disc)
    note_parts = [f"{PROVIDER_DISPLAY[provider]['name']} #{ext_id[:18]}"]
    if eff_disc > 0:
        note_parts.append(f"rabat: -{eff_disc:.2f} {currency}")

    return NormalizedEReceipt(
        provider=provider,
        external_id=ext_id,
        external_key=f"{provider}:PL:{ext_id}",
        merchant=merchant,
        purchase_date=p_date,
        purchase_datetime=p_iso,
        total_amount=total_dec.quantize(Decimal("0.01")),
        currency=currency,
        items=items,
        discount_total=eff_disc.quantize(Decimal("0.01")),
        raw_payload=raw_bytes or json.dumps(raw_obj, ensure_ascii=False).encode("utf-8"),
        raw_mime="application/json",
        notes=" • ".join(note_parts),
    )


def parse_eparagon_file(
    raw_bytes: bytes,
    *,
    filename: str = "",
    provider_hint: str = "",
) -> list[NormalizedEReceipt]:
    """Parse an uploaded or email-attached e-receipt file (JSON single/array, Lidl/Biedronka HTML, or plain text)."""
    if not raw_bytes:
        return []
    fname_low = (filename or "").strip().lower()
    hint = provider_hint.strip().lower()
    if not hint:
        if "lidl" in fname_low:
            hint = "lidl"
        elif "biedronk" in fname_low:
            hint = "biedronka"
        elif "rossmann" in fname_low:
            hint = "rossmann"
        elif "myorlen" in fname_low or "pgnig" in fname_low or "ebok" in fname_low:
            hint = "myorlen"
        elif "tauron" in fname_low or "prad" in fname_low or "energia" in fname_low:
            hint = "tauron"

    txt = raw_bytes.decode("utf-8", errors="replace").strip()
    if not txt:
        return []

    # 1. JSON payload (single receipt OR array of receipts)
    if txt.startswith("{") or txt.startswith("[") or fname_low.endswith(".json"):
        try:
            parsed = json.loads(txt)
        except json.JSONDecodeError:
            parsed = None
        if parsed is not None:
            if isinstance(parsed, dict) and str(parsed.get("provider") or "").strip().lower() == "rossmann" and not hint:
                hint = "rossmann"
            if isinstance(parsed, dict) and isinstance(parsed.get("InvoicesList"), list) and not hint:
                hint = "myorlen"
            if isinstance(parsed, dict) and isinstance(parsed.get("Documents"), list) and not hint:
                hint = "tauron"
            objs = parsed if isinstance(parsed, list) else [parsed]
            if isinstance(parsed, dict):
                for list_k in ("tickets", "receipts", "transactions", "paragony", "orders", "InvoicesList", "Documents"):
                    if isinstance(parsed.get(list_k), list):
                        objs = parsed[list_k]
                        break
            out: list[NormalizedEReceipt] = []
            for obj in objs:
                if not isinstance(obj, Mapping):
                    continue
                is_tauron_obj = hint == "tauron" or (
                    ("DocNumber" in obj or "DocSignature" in obj) and ("AmountGross" in obj or "SodId" in obj or "PaymentDate" in obj)
                )
                is_myorlen_obj = hint == "myorlen" or (
                    "GrossAmount" in obj and ("PayingDeadlineDate" in obj or "WearM3" in obj or "AgreementNumber" in obj or "Number" in obj)
                )
                is_rossmann_obj = (
                    hint == "rossmann"
                    or str(obj.get("provider") or "").strip().lower() == "rossmann"
                    or str(obj.get("external_key") or "").startswith("rossmann:")
                    or ("productsSummary" in obj and ("transactionId" in obj or "orderDetails" in obj))
                )
                if is_tauron_obj:
                    rec = parse_tauron_invoice_json(obj)
                elif is_myorlen_obj:
                    rec = parse_myorlen_invoice_json(obj)
                elif is_rossmann_obj:
                    rec = parse_rossmann_receipt_json(obj, raw_bytes=raw_bytes if len(objs) == 1 else None)
                elif hint == "lidl" or "itemsLine" in obj or (isinstance(obj.get("ticket"), Mapping) and "itemsLine" in obj["ticket"]):
                    rec = parse_lidl_ticket(obj, raw_bytes=raw_bytes if len(objs) == 1 else None)
                else:
                    rec = parse_biedronka_receipt(obj, provider_hint=hint or "biedronka", raw_bytes=raw_bytes if len(objs) == 1 else None)
                if rec is not None:
                    out.append(rec)
            return out

    # 2. HTML or plain text fiscal e-receipt (Lidl Plus HTML / Biedronka email HTML)
    items, html_total = _parse_lidl_html_lines(txt)
    if html_total is None and items:
        html_total = sum((_to_decimal(it.get("price"), Decimal("0.00")) for it in items), Decimal("0.00"))
    if html_total is None or html_total <= 0:
        return []

    low = txt.lower()
    eff_prov = hint or ("lidl" if "lidl" in low else ("biedronka" if ("biedronk" in low or "jeronimo" in low) else "biedronka"))
    if eff_prov not in VALID_ERECEIPT_PROVIDERS:
        eff_prov = "biedronka"
    m_date = re.search(r"(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})", txt)
    p_date, p_iso = _parse_receipt_date(m_date.group(1) if m_date else None)
    sha_id = hashlib.sha256(raw_bytes).hexdigest()[:24]
    return [
        NormalizedEReceipt(
            provider=eff_prov,
            external_id=sha_id,
            external_key=f"{eff_prov}:HTML:{sha_id}",
            merchant=PROVIDER_DISPLAY[eff_prov]["merchant_prefix"],
            purchase_date=p_date,
            purchase_datetime=p_iso,
            total_amount=html_total.quantize(Decimal("0.01")),
            currency="PLN",
            items=items,
            raw_payload=raw_bytes,
            raw_mime="text/html" if "<html" in low or "<div" in low else "text/plain",
            notes=f"Import e-paragonu ({filename or 'HTML'})",
        )
    ]


# ---------------------------------------------------------------------------
# 3. IMAP Automatic E-Paragon Email Fetcher (zero-breakage for Biedronka & Lidl!)
# ---------------------------------------------------------------------------


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts: list[str] = []
    for chunk, enc in email.header.decode_header(raw_val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts)


class ImapEReceiptClient:
    """Pure-stdlib IMAP4_SSL client scanning user mailbox for Biedronka / Lidl e-receipts."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 993,
        username: str,
        password: str,
        folder: str = "INBOX",
        timeout: int = 20,
    ) -> None:
        self.host = (host or "").strip()
        self.port = int(port or 993)
        self.username = (username or "").strip()
        self.password = str(password or "")
        self.folder = (folder or "INBOX").strip() or "INBOX"
        self.timeout = int(timeout)

    def fetch_receipts(
        self,
        *,
        provider: str,
        days: int = 30,
        max_emails: int = 40,
        image_ocr_fn: Callable[[bytes, str], dict[str, Any] | None] | None = None,
    ) -> list[NormalizedEReceipt]:
        if not self.host or not self.username or not self.password:
            raise EReceiptAuthError("Uzupełnij dane serwera IMAP (host, login, hasło aplikacji)")
        prov = provider.strip().lower()
        if prov == "lidl":
            keywords = ("lidl", "lidlplus")
        elif prov == "rossmann":
            keywords = ("rossmann", "rossmann.pl")
        elif prov == "myorlen":
            keywords = ("myorlen", "pgnig", "ebok", "faktura za gaz")
        elif prov == "tauron":
            keywords = ("tauron", "moj tauron", "energia elektryczna", "faktura za energie", "faktura za prad")
        else:
            keywords = ("biedronka", "eparagon", "e-paragon", "jeronimo")
        eff_imap_days = 3650 if int(days or 0) == 0 else max(1, min(3650, int(days)))
        since_str = (dt.date.today() - dt.timedelta(days=eff_imap_days)).strftime("%d-%b-%Y")

        ctx = ssl.create_default_context()
        out: list[NormalizedEReceipt] = []
        conn: imaplib.IMAP4_SSL | None = None
        try:
            conn = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=ctx, timeout=self.timeout)
            conn.login(self.username, self.password)
            st_sel, _ = conn.select(self.folder, readonly=True)
            if st_sel != "OK":
                raise EReceiptError(f"Nie znaleziono folderu IMAP: {self.folder}")
            st_s, data_s = conn.search(None, "SINCE", since_str)
            if st_s != "OK" or not data_s or not data_s[0]:
                return []
            msg_ids = data_s[0].split()[-max(1, min(500, int(max_emails or 40))) :]
            for mid in reversed(msg_ids):
                st_h, hdr_data = conn.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
                if st_h != "OK" or not hdr_data or not isinstance(hdr_data[0], tuple):
                    continue
                hdr_msg = email.message_from_bytes(hdr_data[0][1])
                frm = _decode_mime_header(hdr_msg.get("From")).lower()
                subj = _decode_mime_header(hdr_msg.get("Subject")).lower()
                if not any(k in frm or k in subj for k in keywords):
                    continue
                if "paragon" not in subj and "receipt" not in subj and "rachunek" not in subj and "zakup" not in subj and prov not in frm:
                    continue

                st_f, full_data = conn.fetch(mid, "(RFC822)")
                if st_f != "OK" or not full_data or not isinstance(full_data[0], tuple):
                    continue
                msg = email.message_from_bytes(full_data[0][1])
                msg_uid = hashlib.sha256((msg.get("Message-ID") or f"{frm}:{subj}:{msg.get('Date')}").encode("utf-8")).hexdigest()[:20]

                parsed_here: list[NormalizedEReceipt] = []
                html_parts: list[bytes] = []
                for part in msg.walk():
                    ctype = (part.get_content_type() or "").lower()
                    fname = _decode_mime_header(part.get_filename())
                    payload = part.get_payload(decode=True)
                    if not payload:
                        continue
                    if ctype == "application/json" or fname.lower().endswith(".json"):
                        parsed_here.extend(parse_eparagon_file(payload, filename=fname, provider_hint=prov))
                    elif ctype in ("text/html", "text/plain") and (fname or ctype == "text/html"):
                        html_parts.append(payload)
                    elif image_ocr_fn is not None and ctype.startswith("image/") and len(payload) > 4096:
                        try:
                            ocr = image_ocr_fn(payload, ctype)
                            if isinstance(ocr, dict) and ocr.get("amount"):
                                p_d, p_iso = _parse_receipt_date(ocr.get("expense_date") or msg.get("Date"))
                                parsed_here.append(
                                    NormalizedEReceipt(
                                        provider=prov,
                                        external_id=f"imap-{msg_uid}",
                                        external_key=f"{prov}:IMAP:{msg_uid}",
                                        merchant=str(ocr.get("merchant") or PROVIDER_DISPLAY[prov]["merchant_prefix"]),
                                        purchase_date=p_d,
                                        purchase_datetime=p_iso,
                                        total_amount=_to_decimal(ocr["amount"]).quantize(Decimal("0.01")),
                                        currency=str(ocr.get("currency") or "PLN"),
                                        items=list(ocr.get("items") or []),
                                        raw_payload=payload,
                                        raw_mime=ctype,
                                        notes=f"E-paragon IMAP (OCR) • {subj[:60]}",
                                    )
                                )
                        except Exception:
                            pass

                if not parsed_here:
                    for hb in html_parts:
                        parsed_here.extend(parse_eparagon_file(hb, filename=f"imap-{msg_uid}.html", provider_hint=prov))
                        if parsed_here:
                            break
                out.extend(parsed_here)
        except imaplib.IMAP4.error as exc:
            raise EReceiptAuthError(f"Błąd logowania IMAP ({self.host}): {exc}") from exc
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass
        return out


# ---------------------------------------------------------------------------
# 4. Unified Sync & Ledger Persistence Service
# ---------------------------------------------------------------------------


def _fold_norm(text: str) -> str:
    s = (text or "").strip().lower().replace("ł", "l")
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


class EReceiptSyncService:
    """Coordinates Lidl Plus, Moja Biedronka, IMAP, and file imports into Alfred's ExpenseManager + L3 + Assets."""

    def __init__(
        self,
        *,
        pg: Any,
        redis_client: Any = None,
        asset_store: Any = None,
        on_changed: Callable[[], None] | None = None,
        image_ocr_fn: Callable[[bytes, str], dict[str, Any] | None] | None = None,
    ) -> None:
        self.pg = pg
        self.redis_client = redis_client
        self.asset_store = asset_store
        self.on_changed = on_changed
        self.image_ocr_fn = image_ocr_fn

    def _expense_mgr(self) -> ExpenseManager:
        return ExpenseManager(self.pg, on_changed=self.on_changed)

    def _shopping_mgr(self) -> ShoppingListManager:
        return ShoppingListManager(self.pg, on_changed=self.on_changed)

    def _find_soft_duplicate_expense(
        self,
        *,
        purchase_date: dt.date,
        provider: str,
        total_amount: Decimal,
    ) -> int | None:
        """Detect an already-recorded OCR/manual receipt for the same store chain, date, and amount (±0.01 PLN)."""
        if self.pg is None or not hasattr(self.pg, "_tx"):
            return None
        if provider == "lidl":
            chain_kw = "%lidl%"
        elif provider == "rossmann":
            chain_kw = "%rossmann%"
        elif provider == "myorlen":
            chain_kw = "%gaz%"
        elif provider == "tauron":
            chain_kw = "%tauron%"
        else:
            chain_kw = "%biedronk%"
        try:
            with self.pg._tx() as cur:
                if provider == "myorlen":
                    cur.execute(
                        """
                        SELECT expense_id
                        FROM expenses
                        WHERE external_receipt_key IS NULL
                          AND expense_date BETWEEN (%s::date - INTERVAL '5 days') AND (%s::date + INTERVAL '5 days')
                          AND ABS(amount - %s) <= 0.02
                          AND (
                              LOWER(merchant) LIKE '%%orlen%%'
                              OR LOWER(merchant) LIKE '%%pgnig%%'
                              OR LOWER(merchant) LIKE '%%gaz%%'
                              OR LOWER(title) LIKE '%%gaz%%'
                              OR LOWER(title) LIKE '%%pgnig%%'
                              OR LOWER(title) LIKE '%%myorlen%%'
                          )
                        ORDER BY expense_id ASC
                        LIMIT 1
                        """,
                        (purchase_date, purchase_date, total_amount),
                    )
                elif provider == "tauron":
                    cur.execute(
                        """
                        SELECT expense_id
                        FROM expenses
                        WHERE external_receipt_key IS NULL
                          AND expense_date BETWEEN (%s::date - INTERVAL '5 days') AND (%s::date + INTERVAL '5 days')
                          AND ABS(amount - %s) <= 0.02
                          AND (
                              LOWER(merchant) LIKE '%%tauron%%'
                              OR LOWER(merchant) LIKE '%%prad%%'
                              OR LOWER(merchant) LIKE '%%prąd%%'
                              OR LOWER(merchant) LIKE '%%energi%%'
                              OR LOWER(title) LIKE '%%tauron%%'
                              OR LOWER(title) LIKE '%%prad%%'
                              OR LOWER(title) LIKE '%%prąd%%'
                              OR LOWER(title) LIKE '%%energi%%'
                          )
                        ORDER BY expense_id ASC
                        LIMIT 1
                        """,
                        (purchase_date, purchase_date, total_amount),
                    )
                else:
                    cur.execute(
                        """
                        SELECT expense_id
                        FROM expenses
                        WHERE expense_date = %s
                          AND ABS(amount - %s) <= 0.01
                          AND (LOWER(merchant) LIKE %s OR LOWER(title) LIKE %s)
                        ORDER BY expense_id ASC
                        LIMIT 1
                        """,
                        (purchase_date, total_amount, chain_kw, chain_kw),
                    )
                row = cur.fetchone()
                return int(row[0]) if row else None
        except Exception:
            return None

    def _persist_raw_receipt_asset(self, rec: NormalizedEReceipt) -> str | None:
        if self.asset_store is None or not rec.raw_payload:
            return None
        try:
            saved = self.asset_store.save_bytes(
                rec.raw_payload,
                category="receipts",
                mime=rec.raw_mime or "application/json",
                source_ref=rec.external_key,
                occurred_at=dt.datetime.combine(rec.purchase_date, dt.time(12, 0), tzinfo=dt.timezone.utc),
                metadata={
                    "provider": rec.provider,
                    "external_id": rec.external_id,
                    "merchant": rec.merchant,
                    "date": rec.purchase_date.isoformat(),
                    "total": float(rec.total_amount),
                },
            )
            uri = getattr(saved, "local_uri", None)
            if not uri and isinstance(saved, Mapping):
                uri = saved.get("local_uri") or saved.get("uri")
            return str(uri or "") or None
        except Exception as exc:
            log.debug("Could not persist e-receipt asset %s: %s", rec.external_key, exc)
            return None

    def _mark_matching_shopping_items(self, items: Sequence[Mapping[str, Any]], *, scope: str) -> int:
        if not items or self.pg is None:
            return 0
        try:
            smgr = self._shopping_mgr()
            open_res = smgr.list_items(status="open", include_vaults=scope.startswith("PRIVATE:"), limit=120)
            open_items = open_res.get("items") or []
            if not open_items:
                return 0
            rec_names = [_fold_norm(str(it.get("name") or "")) for it in items if it.get("name")]
            matched_ids: list[int] = []
            for oi in open_items:
                oname = _fold_norm(str(oi.get("name") or ""))
                if len(oname) < 3:
                    continue
                if any(oname in rn or rn in oname for rn in rec_names if len(rn) >= 3):
                    matched_ids.append(int(oi["item_id"]))
            checked = 0
            for iid in matched_ids:
                try:
                    smgr.update_item(iid, status="bought", include_vaults=True)
                    checked += 1
                except Exception:
                    pass
            return checked
        except Exception as exc:
            log.debug("Shopping auto-checkoff skipped: %s", exc)
        return 0

    def persist_receipts(
        self,
        receipts: Sequence[NormalizedEReceipt],
        *,
        paid_by: str = "przemek",
        beneficiary: str = "wspolne",
        scope: str = "HOUSEHOLD",
        auto_mark_shopping: bool = False,
        linked_recurring: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .household_ledger import recompute_payer_splits_for_amount  # noqa: PLC0415

        emgr = self._expense_mgr()
        eff_payer = normalize_payer(paid_by, fallback="przemek")
        eff_scope = normalize_scope(scope, requester_id=eff_payer)
        eff_ben = normalize_beneficiary(beneficiary, scope=eff_scope)

        saved_ids: list[int] = []
        skipped_exact = 0
        skipped_soft = 0
        shopping_checked = 0

        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        for rec in receipts:
            check_current_job_cancelled()
            # 1. Exact external_receipt_key fast-check (avoids unnecessary disk writes on re-import)
            if self.pg is not None and hasattr(self.pg, "_tx"):
                try:
                    with self.pg._tx() as cur:
                        cur.execute(
                            "SELECT expense_id FROM expenses WHERE external_receipt_key = %s LIMIT 1",
                            (rec.external_key,),
                        )
                        if cur.fetchone() is not None:
                            skipped_exact += 1
                            continue
                except Exception:
                    pass

            # 2. Soft duplicate guard against existing OCR/manual receipt from the same day/store/amount
            existing_soft = self._find_soft_duplicate_expense(
                purchase_date=rec.purchase_date,
                provider=rec.provider,
                total_amount=rec.total_amount,
            )
            if existing_soft is not None:
                skipped_soft += 1
                continue

            asset_uri = self._persist_raw_receipt_asset(rec)
            src_key = PROVIDER_DISPLAY.get(rec.provider, {}).get("source_key", f"eparagon_{rec.provider}")

            item_preview = ", ".join(str(it.get("name") or "") for it in rec.items[:3] if it.get("name"))
            cat_guess = (
                str(linked_recurring.get("category") or "dom i rachunki")
                if (linked_recurring and rec.provider in ("myorlen", "tauron"))
                else guess_expense_category(f"{rec.merchant} {item_preview}", rec.merchant)
            )
            title = rec.title_override or f"E-paragon: {rec.merchant}"

            # If linked to a recurring bill with split payers, inherit & scale its split cleanly
            row_payer = eff_payer
            row_splits: Any = None
            row_ben = eff_ben
            row_scope = eff_scope
            eff_rid = rec.recurring_id or (int(linked_recurring["recurring_id"]) if isinstance(linked_recurring, Mapping) and linked_recurring.get("recurring_id") else None)
            if isinstance(linked_recurring, Mapping) and eff_rid is not None:
                row_ben = str(linked_recurring.get("beneficiary") or eff_ben)
                row_scope = str(linked_recurring.get("scope") or eff_scope)
                if linked_recurring.get("payer_splits"):
                    row_payer, row_splits = recompute_payer_splits_for_amount(
                        linked_recurring["payer_splits"],
                        new_amount=rec.total_amount,
                        currency=rec.currency,
                        fallback_payer=str(linked_recurring.get("paid_by") or eff_payer),
                    )
                elif linked_recurring.get("paid_by"):
                    row_payer = str(linked_recurring["paid_by"])

            res = emgr.add_expense(
                title=title,
                amount=rec.total_amount,
                currency=rec.currency,
                category=cat_guess,
                merchant=rec.merchant,
                scope=row_scope,
                paid_by=row_payer,
                payer_splits=row_splits,
                beneficiary=row_ben,
                expense_date=rec.purchase_date,
                source=src_key,
                expense_section=rec.expense_section,
                document_type=rec.document_type,
                document_number=rec.document_number,
                recurring_id=eff_rid,
                receipt_asset_uri=asset_uri,
                external_receipt_key=rec.external_key,
                items=rec.items,
                utility_meta=rec.utility_meta if rec.utility_meta else None,
                notes=rec.notes,
                allow_negative=bool(rec.total_amount < Decimal("0.00")),
            )
            if res.get("duplicate"):
                skipped_exact += 1
                continue
            saved_ids.append(int(res["expense_id"]))
            if auto_mark_shopping and rec.items:
                shopping_checked += self._mark_matching_shopping_items(rec.items, scope=eff_scope)

        return {
            "fetched": len(receipts),
            "saved_new": len(saved_ids),
            "saved_expense_ids": saved_ids,
            "skipped_duplicate": skipped_exact + skipped_soft,
            "skipped_exact": skipped_exact,
            "skipped_soft_ocr_match": skipped_soft,
            "shopping_checked_off": shopping_checked,
        }

    BIEDRONKA_PROACTIVE_REFRESH_MARGIN_S = 12 * 3600

    def _ensure_account_access_token(
        self,
        account: Mapping[str, Any],
        *,
        force_refresh: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        creds = dict(account.get("credentials") or {})
        provider = str(account.get("provider") or "").lower()
        now_ts = int(time.time())
        access_token = str(creds.get("access_token") or "").strip()
        refresh_token = str(creds.get("refresh_token") or "").strip()
        expires_at = int(creds.get("expires_at") or 0)

        # Biedronka Keycloak access JWT lives 24h while online SSO idle timeout is also ~24h:
        # waiting until the last 2 min guarantees `Session not active` whenever hourly sync lands >24h after login.
        # Refreshing proactively once <12h remain keeps the Keycloak session sliding indefinitely!
        margin_s = self.BIEDRONKA_PROACTIVE_REFRESH_MARGIN_S if (provider == "biedronka" and refresh_token) else 120
        if not force_refresh and access_token and (expires_at == 0 or expires_at > now_ts + margin_s):
            return access_token, creds

        if not refresh_token:
            if access_token and not force_refresh:
                return access_token, creds
            raise EReceiptAuthError("Brak aktywnego tokenu dostępu ani refresh_token — odnów połączenie konta")

        refreshed = (
            refresh_lidl_token(refresh_token)
            if provider == "lidl"
            else refresh_biedronka_token(
                refresh_token,
                client_id=str(creds.get("client_id") or BIEDRONKA_CLIENT_ID),
                app_version=str(creds.get("app_version") or BIEDRONKA_DEFAULT_APP_VERSION),
            )
        )
        new_creds = {**creds, **refreshed}
        if hasattr(self.pg, "update_receipt_provider_account_tokens"):
            try:
                self.pg.update_receipt_provider_account_tokens(int(account["account_id"]), new_creds)
            except Exception as exc:
                log.debug("Could not persist rotated token for receipt account #%s: %s", account.get("account_id"), exc)
        return str(new_creds["access_token"]), new_creds

    @staticmethod
    def _auto_max_pages(days: int, explicit_max_pages: int | None) -> int:
        if explicit_max_pages is not None and int(explicit_max_pages) > 0:
            return max(1, min(200, int(explicit_max_pages)))
        d = int(days or 0)
        if d == 0 or d > 730:
            return 150
        if d <= 30:
            return 6
        if d <= 90:
            return 15
        if d <= 180:
            return 30
        if d <= 365:
            return 60
        return 100

    def sync_account(
        self,
        account_id: int,
        *,
        max_pages: int | None = None,
        days: int = 90,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        acc = self.pg.get_receipt_provider_account(int(account_id), include_secrets=True)
        if acc is None:
            raise FileNotFoundError(f"Nie znaleziono konta e-paragonów #{account_id}")
        provider = str(acc["provider"]).lower()
        auth_mode = str(acc.get("auth_mode") or "oauth_token").lower()
        creds = dict(acc.get("credentials") or {})
        raw_days = int(days) if days is not None else 90
        eff_days = 3650 if raw_days <= 0 else max(1, min(3650, raw_days))
        cutoff_date = dt.date(2000, 1, 1) if raw_days <= 0 else (dt.date.today() - dt.timedelta(days=eff_days))
        eff_max_pages = self._auto_max_pages(raw_days, max_pages)

        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        try:
            check_current_job_cancelled()
            receipts: list[NormalizedEReceipt] = []
            preflight_skipped = 0
            linked_rec_for_persist: dict[str, Any] | None = None
            myorlen_earliest_unpaid_due: dt.date | None = None
            myorlen_newest_paid_date: dt.date | None = None
            myorlen_retro_linked = 0
            myorlen_updated_meta = 0
            auto_booked_prepaid_count = 0
            pending_forecasts_list: list[dict[str, Any]] = []
            sync_today = dt.date.today()
            if auth_mode == "imap_email":
                if progress_cb:
                    progress_cb({"stage": "Skanowanie IMAP", "done": 0, "total": 1, "unit": "skrzynek", "detail": f"Łączenie z {creds.get('imap_host')}…"})
                imap_cli = ImapEReceiptClient(
                    host=str(creds.get("imap_host") or ""),
                    port=int(creds.get("imap_port") or 993),
                    username=str(creds.get("imap_user") or ""),
                    password=str(creds.get("imap_password") or ""),
                    folder=str(creds.get("imap_folder") or "INBOX"),
                )
                imap_max_emails = 400 if raw_days <= 0 or eff_days > 180 else (150 if eff_days > 60 else 60)
                receipts = imap_cli.fetch_receipts(
                    provider=provider,
                    days=raw_days if raw_days <= 0 else eff_days,
                    max_emails=imap_max_emails,
                    image_ocr_fn=self.image_ocr_fn,
                )
            elif provider == "lidl":
                token, creds = self._ensure_account_access_token(acc)
                lidl = LidlPlusClient(
                    country=str(acc.get("country") or "PL"),
                    language=str(acc.get("language") or "pl"),
                    app_version=str(creds.get("app_version") or LIDL_DEFAULT_APP_VERSION),
                )
                summaries = lidl.list_tickets(
                    token,
                    max_pages=eff_max_pages,
                    cutoff_date=cutoff_date if raw_days > 0 else None,
                    progress_cb=progress_cb,
                )
                tot_s = len(summaries)
                if progress_cb:
                    progress_cb({"stage": "Pobieranie paragonów Lidl", "done": 0, "total": tot_s, "unit": "paragonów", "detail": f"Znaleziono {tot_s} paragonów Lidl Plus…"})
                detail_errors: list[str] = []
                for idx, sm in enumerate(summaries, start=1):
                    check_current_job_cancelled()
                    tid = str(sm.get("id") or sm.get("ticketId") or "").strip()
                    p_d, _ = _parse_receipt_date(sm.get("date"))
                    if p_d < cutoff_date:
                        continue
                    ext_key_probe = f"lidl:{lidl.country}:{tid}"
                    # Fast skip detail HTTP call when ticket is already archived in DB!
                    already = False
                    if tid and hasattr(self.pg, "_tx"):
                        try:
                            with self.pg._tx() as cur:
                                cur.execute("SELECT 1 FROM expenses WHERE external_receipt_key = %s LIMIT 1", (ext_key_probe,))
                                already = cur.fetchone() is not None
                        except Exception:
                            already = False
                    if already:
                        preflight_skipped += 1
                        if progress_cb:
                            progress_cb({"stage": "Pobieranie paragonów Lidl", "done": idx, "total": tot_s, "unit": "paragonów", "detail": f"Paragon {idx}/{tot_s} już w bazie"})
                        continue
                    if tid:
                        try:
                            det_obj, det_raw = lidl.get_ticket_detail(token, tid)
                            rec = parse_lidl_ticket(det_obj, country=lidl.country, raw_bytes=det_raw)
                        except EReceiptAuthError:
                            raise
                        except Exception as det_exc:
                            log.warning("Failed to fetch Lidl ticket detail %s: %s", tid, det_exc)
                            detail_errors.append(f"#{tid}: {det_exc}")
                            rec = None
                    else:
                        rec = parse_lidl_ticket(sm, country=lidl.country)
                    if rec is not None:
                        receipts.append(rec)
                    if progress_cb:
                        progress_cb({"stage": "Pobieranie paragonów Lidl", "done": idx, "total": tot_s, "unit": "paragonów", "detail": f"Pobrano {idx}/{tot_s} paragonów Lidl Plus"})
                if not receipts and preflight_skipped == 0 and detail_errors:
                    raise EReceiptError(detail_errors[0])
            elif provider == "rossmann":
                rc = _import_rossmann_client()
                access_token = str(creds.get("access_token") or "").strip()
                expires_at_raw = int(creds.get("expires_at") or 0) or None
                api_base = str(creds.get("api_base_url") or ROSSMANN_DEFAULT_BASE_URL).strip() or ROSSMANN_DEFAULT_BASE_URL
                if not access_token:
                    raise EReceiptAuthError("Brak aktywnej sesji JWT Rossmann PL — zaloguj się ponownie w panelu E-Paragony")

                def _persist_rossmann_session(new_sess: Any) -> None:
                    exp_ts = int(new_sess.expires_at.timestamp()) if getattr(new_sess, "expires_at", None) else 0
                    updated = {
                        **creds,
                        "access_token": new_sess.access_token,
                        "expires_at": exp_ts,
                    }
                    if getattr(new_sess, "username", ""):
                        updated["username"] = new_sess.username
                    if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                        try:
                            self.pg.update_receipt_provider_account_tokens(int(account_id), updated)
                        except Exception as exc:
                            log.debug("Could not persist rotated Rossmann JWT for account #%s: %s", account_id, exc)

                try:
                    with rc.RossmannClient.from_token(
                        access_token,
                        expires_at=expires_at_raw,
                        username=str(creds.get("username") or ""),
                        base_url=api_base,
                        on_session_update=_persist_rossmann_session,
                    ) as rcli:
                        if progress_cb:
                            progress_cb({"stage": "Pobieranie historii Rossmann", "done": 0, "total": 1, "unit": "stron", "detail": "Pobieram listę zakupów z Rossmann PL…"})
                        summaries = list(
                            rcli.iter_history(
                                since=cutoff_date if raw_days > 0 else None,
                                rows_count=10,
                                max_pages=eff_max_pages,
                            )
                        )
                        tot_r = len(summaries)
                        if progress_cb:
                            progress_cb({"stage": "Pobieranie paragonów Rossmann", "done": 0, "total": tot_r, "unit": "paragonów", "detail": f"Znaleziono {tot_r} zakupów Rossmann PL…"})
                        detail_errors: list[str] = []
                        for idx, sm in enumerate(summaries, start=1):
                            check_current_job_cancelled()
                            did = sm.detail_id
                            kind = "offline" if sm.is_offline else (
                                "rossmann_go" if sm.order_type == rc.OrderType.ROSSMANN_GO else (
                                    "gift_card" if sm.order_type == rc.OrderType.GIFT_CARDS else "online"
                                )
                            )
                            ext_probe = f"rossmann:{kind}:{did}" if did else ""
                            already = False
                            if ext_probe and hasattr(self.pg, "_tx"):
                                try:
                                    with self.pg._tx() as cur:
                                        cur.execute("SELECT 1 FROM expenses WHERE external_receipt_key = %s LIMIT 1", (ext_probe,))
                                        already = cur.fetchone() is not None
                                except Exception:
                                    already = False
                            if already:
                                preflight_skipped += 1
                                if progress_cb:
                                    progress_cb({"stage": "Pobieranie paragonów Rossmann", "done": idx, "total": tot_r, "unit": "paragonów", "detail": f"Zakup {idx}/{tot_r} już w bazie"})
                                continue
                            rec: NormalizedEReceipt | None = None
                            if did:
                                try:
                                    det = rcli.get_order_detail(sm)
                                    norm_r = rcli.normalize_order(summary=sm, detail=det)
                                    rec = convert_rossmann_receipt(norm_r)
                                except rc.RossmannAuthError:
                                    raise
                                except Exception as det_exc:
                                    log.warning("Failed to fetch Rossmann detail %s (%s): %s", did, kind, det_exc)
                                    detail_errors.append(f"#{did}: {det_exc}")
                                    rec = convert_rossmann_receipt(rcli.normalize_order(summary=sm))
                            else:
                                rec = convert_rossmann_receipt(rcli.normalize_order(summary=sm))
                            if rec is not None and rec.purchase_date >= cutoff_date:
                                receipts.append(rec)
                            if progress_cb:
                                progress_cb({"stage": "Pobieranie paragonów Rossmann", "done": idx, "total": tot_r, "unit": "paragonów", "detail": f"Pobrano {idx}/{tot_r} zakupów Rossmann PL"})
                        if not receipts and preflight_skipped == 0 and detail_errors:
                            raise EReceiptError(detail_errors[0])
                except rc.RossmannAuthError as exc:
                    raise EReceiptAuthError(str(exc)) from exc
                except rc.RossmannError as exc:
                    raise EReceiptError(str(exc)) from exc
            elif provider == "myorlen":
                mc = _import_myorlen_client()
                api_base = str(creds.get("api_base_url") or MYORLEN_DEFAULT_BASE_URL).strip() or MYORLEN_DEFAULT_BASE_URL
                if not (creds.get("access_token") or creds.get("automatic_login_token") or creds.get("cookies")):
                    raise EReceiptAuthError("Brak aktywnej sesji eBOK myORLEN — zaloguj się ponownie w panelu E-Paragony")

                emgr = self._expense_mgr()
                req_rid_raw = creds.get("linked_recurring_id")
                req_rid = int(req_rid_raw) if str(req_rid_raw or "").isdigit() and int(req_rid_raw) > 0 else None
                linked_rec_for_persist = emgr.find_matching_gas_recurring(
                    linked_recurring_id=req_rid,
                    scope=str(acc.get("default_scope") or "HOUSEHOLD"),
                    include_vaults=True,
                )
                if linked_rec_for_persist is not None:
                    try:
                        lnk = emgr.link_provider_expenses_to_recurring(
                            int(linked_rec_for_persist["recurring_id"]),
                            provider_source="eparagon_myorlen",
                            include_vaults=True,
                        )
                        myorlen_retro_linked = int(lnk.get("linked_count") or 0)
                    except Exception:
                        pass

                def _persist_myorlen_session(new_sess: Any) -> None:
                    updated = {**creds, **new_sess.to_dict(), "api_base_url": api_base}
                    if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                        try:
                            self.pg.update_receipt_provider_account_tokens(int(account_id), updated)
                        except Exception as exc:
                            log.debug("Could not persist rotated myORLEN session for account #%s: %s", account_id, exc)

                try:
                    with mc.MyOrlenClient.from_session_dict(
                        creds,
                        base_url=api_base,
                        on_session_update=_persist_myorlen_session,
                    ) as mcli:
                        if progress_cb:
                            progress_cb({"stage": "Pobieranie faktur myORLEN", "done": 0, "total": 1, "unit": "stron", "detail": "Łączenie z eBOK myORLEN…"})
                        include_fc = bool(creds.get("include_forecasts", True))
                        auto_book_prepaid = bool(creds.get("auto_book_prepaid_forecasts", True))
                        book_unpaid_fc = bool(creds.get("book_unpaid_forecasts", False))
                        agr_no = str(creds.get("agreement_number") or "").strip()
                        invs = list(
                            mcli.iter_invoices(
                                date_from=cutoff_date if raw_days > 0 else None,
                                agreement_number=agr_no,
                                page_size=50,
                                max_pages=min(eff_max_pages, 40),
                                include_forecasts=(include_fc or auto_book_prepaid),
                                progress_cb=progress_cb,
                            )
                        )
                        # Fetch client payments once to attach exact bank paid_date to paid invoices
                        payments_list = mcli.get_client_payments() if hasattr(mcli, "get_client_payments") else []
                        paid_map = mc.match_payments_to_invoices(invs, payments_list) if hasattr(mc, "match_payments_to_invoices") else {}
                        tot_m = len(invs)
                        myorlen_updated_meta = 0
                        if progress_cb:
                            progress_cb({"stage": "Przetwarzanie faktur myORLEN", "done": 0, "total": tot_m, "unit": "faktur", "detail": f"Znaleziono {tot_m} faktur za gaz…"})
                        for idx, inv in enumerate(invs, start=1):
                            check_current_job_cancelled()
                            if not inv.is_paid and inv.due_date is not None:
                                if myorlen_earliest_unpaid_due is None or inv.due_date < myorlen_earliest_unpaid_due:
                                    myorlen_earliest_unpaid_due = inv.due_date
                            elif inv.is_paid and inv.effective_date is not None:
                                if myorlen_newest_paid_date is None or inv.effective_date > myorlen_newest_paid_date:
                                    myorlen_newest_paid_date = inv.effective_date

                            matched_p = paid_map.get(inv.number) if inv.number else None
                            p_date = matched_p[0] if matched_p else None
                            p_src = matched_p[1] if matched_p else ""

                            ext_probe = f"myorlen:PL:{inv.number}" if inv.number else ""
                            existing_row = None
                            if ext_probe and hasattr(self.pg, "_tx"):
                                try:
                                    with self.pg._tx() as cur:
                                        cur.execute(
                                            "SELECT expense_id, expense_date, utility_meta_json, l3_fact_id FROM expenses WHERE external_receipt_key = %s LIMIT 1",
                                            (ext_probe,),
                                        )
                                        existing_row = cur.fetchone()
                                except Exception:
                                    existing_row = None
                            if existing_row is not None:
                                # Keep billing-period attribution, issue_date, paid_date & utility_meta fresh on existing invoices!
                                ex_meta = existing_row[2] if isinstance(existing_row[2], dict) else {}
                                rec_meta = convert_myorlen_invoice(
                                    inv,
                                    linked_recurring=linked_rec_for_persist,
                                    paid_date=p_date,
                                    paid_date_source=p_src,
                                    today=sync_today,
                                    existing_meta=ex_meta,
                                )
                                if rec_meta is not None and len(existing_row) >= 3:
                                    ex_id = int(existing_row[0])
                                    ex_date = existing_row[1]
                                    ex_l3 = existing_row[3] if len(existing_row) >= 4 else None
                                    nm = rec_meta.utility_meta
                                    need_upd = (
                                        ex_date != rec_meta.purchase_date
                                        or not ex_meta
                                        or ex_meta.get("paid_date") != nm.get("paid_date")
                                        or ex_meta.get("is_paid") != nm.get("is_paid")
                                        or ex_meta.get("prepaid_in_advance") != nm.get("prepaid_in_advance")
                                        or ex_meta.get("paid_detected_date") != nm.get("paid_detected_date")
                                        or ex_meta.get("issue_date") != nm.get("issue_date")
                                        or ex_meta.get("wear_m3") != nm.get("wear_m3")
                                    )
                                    if need_upd:
                                        try:
                                            with self.pg._tx() as cur:
                                                cur.execute(
                                                    """
                                                    UPDATE expenses
                                                    SET expense_date = %s,
                                                        utility_meta_json = %s::jsonb,
                                                        notes = %s,
                                                        updated_at = NOW()
                                                    WHERE expense_id = %s
                                                    """,
                                                    (
                                                        rec_meta.purchase_date,
                                                        json.dumps(nm, ensure_ascii=False),
                                                        rec_meta.notes,
                                                        ex_id,
                                                    ),
                                                )
                                                if ex_l3 is not None and ex_date != rec_meta.purchase_date:
                                                    old_d_str = ex_date.isoformat() if isinstance(ex_date, dt.date) else str(ex_date or "")[:10]
                                                    new_d_str = rec_meta.purchase_date.isoformat()
                                                    cur.execute(
                                                        """
                                                        UPDATE memory_l3
                                                        SET fact_date = %s,
                                                            content = CASE
                                                                WHEN %s <> '' AND position('Wydatek (' || %s || ')' in content) > 0
                                                                THEN replace(content, 'Wydatek (' || %s || ')', 'Wydatek (' || %s || ')')
                                                                ELSE content
                                                            END
                                                        WHERE fact_id = %s
                                                        """,
                                                        (rec_meta.purchase_date, old_d_str, old_d_str, old_d_str, new_d_str, int(ex_l3)),
                                                    )
                                            myorlen_updated_meta += 1
                                            if ex_meta.get("is_paid") is False and nm.get("is_paid") is True and nm.get("prepaid_in_advance"):
                                                auto_booked_prepaid_count += 1
                                        except Exception as upd_exc:
                                            log.warning("Could not refresh myORLEN metadata for expense #%s: %s", ex_id, upd_exc)
                                preflight_skipped += 1
                                if progress_cb:
                                    progress_cb({"stage": "Przetwarzanie faktur myORLEN", "done": idx, "total": tot_m, "unit": "faktur", "detail": f"Faktura {idx}/{tot_m} już w bazie"})
                                continue

                            # Unpaid forecasts stay in the upcoming schedule (`pending_forecasts`) until paid (unless explicitly forced)
                            if inv.is_forecast and not inv.is_paid:
                                if not book_unpaid_fc:
                                    if include_fc:
                                        rec_pend = convert_myorlen_invoice(
                                            inv,
                                            linked_recurring=linked_rec_for_persist,
                                            paid_date=p_date,
                                            paid_date_source=p_src,
                                            today=sync_today,
                                        )
                                        if rec_pend is not None:
                                            pending_forecasts_list.append(_build_pending_forecast_entry(rec_pend, account_id=int(account_id)))
                                    if progress_cb:
                                        progress_cb({"stage": "Przetwarzanie faktur myORLEN", "done": idx, "total": tot_m, "unit": "faktur", "detail": f"Prognoza {idx}/{tot_m} oczekuje na płatność"})
                                    continue

                            # Paid forecasts (incl. paid-in-advance!) auto-book automatically when `auto_book_prepaid` or `include_fc` is on
                            if inv.is_forecast and inv.is_paid and not (auto_book_prepaid or include_fc):
                                continue

                            pdf_b = None
                            if inv.number and getattr(inv, "pdf_print_allowed", True) and self.asset_store is not None:
                                pdf_b = mcli.download_invoice_pdf(inv.number)
                            rec = convert_myorlen_invoice(
                                inv,
                                linked_recurring=linked_rec_for_persist,
                                pdf_bytes=pdf_b,
                                paid_date=p_date,
                                paid_date_source=p_src,
                                today=sync_today,
                            )
                            is_prepaid_new = bool(rec is not None and rec.utility_meta.get("prepaid_in_advance"))
                            if rec is not None and (
                                is_prepaid_new
                                or raw_days <= 0
                                or rec.purchase_date >= cutoff_date
                                or (inv.issue_date and inv.issue_date >= cutoff_date)
                            ):
                                receipts.append(rec)
                                if is_prepaid_new:
                                    auto_booked_prepaid_count += 1
                            if progress_cb:
                                progress_cb({"stage": "Przetwarzanie faktur myORLEN", "done": idx, "total": tot_m, "unit": "faktur", "detail": f"Przetworzono {idx}/{tot_m} faktur myORLEN"})
                        if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                            try:
                                self.pg.update_receipt_provider_account_tokens(int(account_id), {"pending_forecasts": pending_forecasts_list})
                            except Exception:
                                pass
                except mc.MyOrlenAuthError as exc:
                    raise EReceiptAuthError(str(exc)) from exc
                except mc.MyOrlenError as exc:
                    raise EReceiptError(str(exc)) from exc
            elif provider == "tauron":
                tc = _import_mojtauron_client()
                creds = dict(acc.get("credentials") or {})
                portal_base = str(creds.get("portal_base_url") or creds.get("api_base_url") or TAURON_DEFAULT_PORTAL_URL).strip() or TAURON_DEFAULT_PORTAL_URL

                from .household_ledger import ExpenseManager  # noqa: PLC0415

                emgr = ExpenseManager(self.pg)
                req_rid_raw = creds.get("linked_recurring_id")
                req_rid = int(req_rid_raw) if str(req_rid_raw or "").isdigit() and int(req_rid_raw) > 0 else None
                linked_rec_for_persist = emgr.find_matching_electricity_recurring(
                    linked_recurring_id=req_rid,
                    scope=str(acc.get("default_scope") or "HOUSEHOLD"),
                    include_vaults=True,
                )
                if linked_rec_for_persist is not None:
                    try:
                        lnk = emgr.link_provider_expenses_to_recurring(
                            int(linked_rec_for_persist["recurring_id"]),
                            provider_source="eparagon_tauron",
                            include_vaults=True,
                        )
                        myorlen_retro_linked = int(lnk.get("linked_count") or 0)
                    except Exception:
                        pass

                def _persist_tauron_session(new_sess: Any) -> None:
                    updated = {**creds, **new_sess.to_dict(), "api_base_url": portal_base}
                    if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                        try:
                            self.pg.update_receipt_provider_account_tokens(int(account_id), updated)
                        except Exception as exc:
                            log.debug("Could not persist rotated Mój TAURON session for account #%s: %s", account_id, exc)

                try:
                    with tc.MojTauronClient.from_session_dict(
                        creds,
                        on_session_update=_persist_tauron_session,
                    ) as tcli:
                        if progress_cb:
                            progress_cb({"stage": "Pobieranie faktur Mój TAURON", "done": 0, "total": 1, "unit": "stron", "detail": "Łączenie z Mój TAURON…"})
                        include_fc = bool(creds.get("include_forecasts", True))
                        auto_book_prepaid = bool(creds.get("auto_book_prepaid_forecasts", True))
                        book_unpaid_fc = bool(creds.get("book_unpaid_forecasts", False))
                        cli_no = str(creds.get("client_number") or "").strip()
                        # Fetch 6 months extra lookback when bounded so the prior half-year bundle's forecasts
                        # can reconcile the earliest settlement in the requested window!
                        fetch_from = (cutoff_date - dt.timedelta(days=190)) if raw_days > 0 else None
                        # TAURON paginates at 5 docs/page; ensure at least 6 pages (30 docs) so auto-sync never truncates a bundle!
                        tauron_max_pages = min(max(eff_max_pages, 6), 80)
                        invs = list(
                            tcli.iter_invoices(
                                date_from=fetch_from,
                                client_number=cli_no,
                                include_forecasts=(include_fc or auto_book_prepaid),
                                include_credit_notes=True,
                                max_pages=tauron_max_pages,
                                progress_cb=progress_cb,
                            )
                        )

                        # Download & parse each semi-annual bundle PDF ONLY ONCE per `(customer_number, bundle_number)`!
                        pdf_bytes_by_bundle: dict[tuple[str, str], bytes] = {}
                        pdf_details_by_bundle: dict[tuple[str, str], dict[str, Any]] = {}
                        bundle_candidates: dict[tuple[str, str], Any] = {}
                        for inv0 in invs:
                            bkey = (inv0.customer_number, inv0.bundle_number or inv0.number)
                            # Prefer root settlement document's download URL when available
                            prev_cand = bundle_candidates.get(bkey)
                            if prev_cand is None or (inv0.billing_role == "settlement" and prev_cand.billing_role != "settlement"):
                                if inv0.download_url:
                                    bundle_candidates[bkey] = inv0
                            # Also inspect NB/correction docs to detect "NIE WYMAGA PŁATNOŚCI"
                            if inv0.billing_role == "correction" and inv0.download_url:
                                bundle_candidates[(inv0.customer_number, inv0.number)] = inv0

                        # Try reusing already-archived PDFs from local asset_store before downloading again
                        existing_uris_by_key: dict[str, str] = {}
                        if hasattr(self.pg, "_tx"):
                            try:
                                with self.pg._tx() as cur:
                                    cur.execute(
                                        "SELECT external_receipt_key, receipt_asset_uri FROM expenses WHERE source = 'eparagon_tauron' AND receipt_asset_uri IS NOT NULL"
                                    )
                                    for r_u in cur.fetchall():
                                        if r_u[0] and r_u[1]:
                                            existing_uris_by_key[str(r_u[0])] = str(r_u[1])
                            except Exception:
                                pass

                        def _read_archived_pdf(uri_s: str) -> bytes | None:
                            if not uri_s or not str(uri_s).lower().endswith(".pdf"):
                                return None
                            try:
                                if self.asset_store is not None and hasattr(self.asset_store, "read_local_uri"):
                                    res_u = self.asset_store.read_local_uri(uri_s)
                                    if res_u and res_u[0]:
                                        return res_u[0]
                                if self.asset_store is not None and hasattr(self.asset_store, "resolve_asset"):
                                    ass_u = self.asset_store.resolve_asset(uri_s)
                                    if ass_u and ass_u.abs_path.is_file():
                                        return ass_u.abs_path.read_bytes()
                            except Exception:
                                pass
                            try:
                                rel = str(uri_s).replace("local://", "").replace("asset://", "").lstrip("/")
                                for root in (Path("/data/assets"), Path("deploy/alfred-vm/data/assets")):
                                    cand = root / rel
                                    if cand.is_file():
                                        return cand.read_bytes()
                            except Exception:
                                pass
                            return None

                        tot_bundles = len(bundle_candidates)
                        for b_idx, (bkey, cand_inv) in enumerate(bundle_candidates.items(), start=1):
                            check_current_job_cancelled()
                            pdf_b: bytes | None = None
                            # Check if any invoice in this bundle already has a locally archived PDF
                            for inv_chk in invs:
                                if (inv_chk.customer_number, inv_chk.bundle_number or inv_chk.number) == bkey or (inv_chk.customer_number, inv_chk.number) == bkey:
                                    ex_u = existing_uris_by_key.get(f"tauron:PL:{inv_chk.number}")
                                    if ex_u:
                                        pdf_b = _read_archived_pdf(ex_u)
                                        if pdf_b:
                                            break
                            if pdf_b is None and cand_inv.download_url:
                                if progress_cb:
                                    progress_cb({"stage": "Pobieranie PDF Mój TAURON", "done": b_idx, "total": tot_bundles, "unit": "pakietów", "detail": f"Pakiet {b_idx}/{tot_bundles}: {bkey[1]}…"})
                                pdf_b = tcli.download_invoice_pdf(cand_inv)
                            if pdf_b:
                                pdf_bytes_by_bundle[bkey] = pdf_b
                                det = tc.extract_invoice_details_from_pdf_bytes(pdf_b)
                                if det:
                                    pdf_details_by_bundle[bkey] = det

                        # Reconcile all semi-annual settlements + forecast installments + zero-net NB/FK pairs!
                        if hasattr(tc, "reconcile_tauron_bundles"):
                            invs = tc.reconcile_tauron_bundles(invs, pdf_details_by_bundle=pdf_details_by_bundle)

                        # Optional kWh enrichment from EnergyConsumption/ByPoint ONLY for docs still lacking kWh (strictly per PPE!)
                        if any(
                            not i.is_zero_net_adjustment and not i.is_interest_note
                            and i.wear_kwh is None and i.settlement_actual_kwh is None
                            for i in invs
                        ):
                            try:
                                hist_accs = list(creds.get("history_accounts") or [])
                                ppes = sorted({i.ppe_number for i in invs if i.ppe_number} | set(creds.get("ppe_numbers") or []))
                                if not hist_accs:
                                    disc_h, disc_p = tcli.discover_history_accounts()
                                    if disc_h:
                                        hist_accs = [a.to_dict() for a in disc_h]
                                    if disc_p:
                                        ppes = sorted(set(ppes) | set(disc_p))
                                all_readings: list[Any] = []
                                if ppes and hist_accs:
                                    e_from = max(dt.date(2024, 1, 1), (cutoff_date - dt.timedelta(days=35)) if raw_days > 0 else dt.date(2024, 1, 1))
                                    for ha in hist_accs:
                                        for ppe_id in ppes:
                                            try:
                                                all_readings.extend(
                                                    tcli.get_energy_consumption(
                                                        billing_number=str(ha.get("billing") or ""),
                                                        pod=ppe_id,
                                                        date_from=e_from,
                                                        date_to=dt.date.today(),
                                                    )
                                                )
                                            except Exception:
                                                pass
                                if all_readings:
                                    invs = tc.match_consumption_to_invoices(invs, all_readings)
                            except Exception as e_exc:
                                log.debug("Mój TAURON EnergyConsumption/ByPoint enrichment skipped: %s", e_exc)

                        tot_t = len(invs)
                        tauron_has_semi_annual = False
                        tauron_latest_forecast_date: dt.date | None = None
                        if progress_cb:
                            progress_cb({"stage": "Przetwarzanie faktur Mój TAURON", "done": 0, "total": tot_t, "unit": "faktur", "detail": f"Znaleziono {tot_t} dokumentów za prąd…"})
                        for idx, inv in enumerate(invs, start=1):
                            check_current_job_cancelled()
                            ext_probe = f"tauron:PL:{inv.number}" if inv.number else ""
                            # Automatically clean up any zero-net NB/FK accounting pairs ("NIE WYMAGA PŁATNOŚCI")
                            if getattr(inv, "is_zero_net_adjustment", False):
                                if ext_probe and hasattr(self.pg, "_tx"):
                                    try:
                                        with self.pg._tx() as cur:
                                            cur.execute(
                                                "SELECT expense_id, l3_fact_id FROM expenses WHERE external_receipt_key = %s",
                                                (ext_probe,),
                                            )
                                            stale = cur.fetchall()
                                            for st_eid, st_l3 in stale:
                                                cur.execute("DELETE FROM expenses WHERE expense_id = %s", (int(st_eid),))
                                                if st_l3 is not None:
                                                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (int(st_l3),))
                                                myorlen_updated_meta += 1
                                    except Exception as cl_exc:
                                        log.debug("Zero-net TAURON cleanup skipped for %s: %s", ext_probe, cl_exc)
                                continue

                            if (inv.billing_cycle_months or 0) == 6 or (inv.installments_total or 0) >= 4:
                                tauron_has_semi_annual = True
                            if inv.billing_role == "forecast":
                                fc_ref = inv.due_date or inv.period_end
                                if fc_ref and (tauron_latest_forecast_date is None or fc_ref > tauron_latest_forecast_date):
                                    tauron_latest_forecast_date = fc_ref

                            if not inv.is_paid and inv.due_date is not None:
                                if myorlen_earliest_unpaid_due is None or inv.due_date < myorlen_earliest_unpaid_due:
                                    myorlen_earliest_unpaid_due = inv.due_date
                            elif inv.is_paid:
                                eff_p_d = inv.cashflow_date or inv.effective_date
                                if eff_p_d is not None and (myorlen_newest_paid_date is None or eff_p_d > myorlen_newest_paid_date):
                                    myorlen_newest_paid_date = eff_p_d

                            bkey = (inv.customer_number, inv.bundle_number or inv.number)
                            pdf_b = pdf_bytes_by_bundle.get(bkey)

                            existing_row = None
                            if ext_probe and hasattr(self.pg, "_tx"):
                                try:
                                    with self.pg._tx() as cur:
                                        cur.execute(
                                            "SELECT expense_id, expense_date, amount, title, utility_meta_json, l3_fact_id FROM expenses WHERE external_receipt_key = %s LIMIT 1",
                                            (ext_probe,),
                                        )
                                        existing_row = cur.fetchone()
                                except Exception:
                                    existing_row = None

                            ex_meta_for_conv = existing_row[4] if (existing_row is not None and isinstance(existing_row[4], dict)) else None
                            rec_new = convert_tauron_invoice(
                                inv,
                                linked_recurring=linked_rec_for_persist,
                                pdf_bytes=pdf_b,
                                today=sync_today,
                                existing_meta=ex_meta_for_conv,
                            )
                            if rec_new is None:
                                continue

                            if existing_row is not None:
                                ex_id = int(existing_row[0])
                                ex_date = existing_row[1]
                                ex_amt = _to_decimal(existing_row[2], Decimal("0.00")).quantize(Decimal("0.01"))
                                ex_title = str(existing_row[3] or "")
                                ex_meta = existing_row[4] if isinstance(existing_row[4], dict) else {}
                                ex_l3 = existing_row[5] if len(existing_row) >= 6 else None
                                nm = rec_new.utility_meta
                                need_upd = (
                                    ex_date != rec_new.purchase_date
                                    or ex_amt != rec_new.total_amount
                                    or ex_title != (rec_new.title_override or ex_title)
                                    or not ex_meta
                                    or ex_meta.get("billing_role") != nm.get("billing_role")
                                    or ex_meta.get("billing_cycle") != nm.get("billing_cycle")
                                    or ex_meta.get("period_start") != nm.get("period_start")
                                    or ex_meta.get("period_end") != nm.get("period_end")
                                    or ex_meta.get("is_paid") != nm.get("is_paid")
                                    or ex_meta.get("is_forecast") != nm.get("is_forecast")
                                    or ex_meta.get("prepaid_in_advance") != nm.get("prepaid_in_advance")
                                    or ex_meta.get("paid_detected_date") != nm.get("paid_detected_date")
                                    or ex_meta.get("wear_kwh") != nm.get("wear_kwh")
                                    or ex_meta.get("settlement_actual_kwh") != nm.get("settlement_actual_kwh")
                                    or ex_meta.get("settlement_actual_cost_pln") != nm.get("settlement_actual_cost_pln")
                                    or ex_meta.get("ppe_number") != nm.get("ppe_number")
                                )
                                if need_upd:
                                    try:
                                        with self.pg._tx() as cur:
                                            cur.execute(
                                                """
                                                UPDATE expenses
                                                SET expense_date = %s,
                                                    amount = %s,
                                                    title = %s,
                                                    utility_meta_json = %s::jsonb,
                                                    notes = %s,
                                                    updated_at = NOW()
                                                WHERE expense_id = %s
                                                """,
                                                (
                                                    rec_new.purchase_date,
                                                    rec_new.total_amount,
                                                    rec_new.title_override or ex_title,
                                                    json.dumps(nm, ensure_ascii=False),
                                                    rec_new.notes,
                                                    ex_id,
                                                ),
                                            )
                                            if ex_l3 is not None and ex_date != rec_new.purchase_date:
                                                old_d_str = ex_date.isoformat() if isinstance(ex_date, dt.date) else str(ex_date or "")[:10]
                                                new_d_str = rec_new.purchase_date.isoformat()
                                                cur.execute(
                                                    """
                                                    UPDATE memory_l3
                                                    SET fact_date = %s,
                                                        content = CASE
                                                            WHEN %s <> '' AND position('Wydatek (' || %s || ')' in content) > 0
                                                            THEN replace(content, 'Wydatek (' || %s || ')', 'Wydatek (' || %s || ')')
                                                            ELSE content
                                                        END
                                                    WHERE fact_id = %s
                                                    """,
                                                    (rec_new.purchase_date, old_d_str, old_d_str, old_d_str, new_d_str, int(ex_l3)),
                                                )
                                        myorlen_updated_meta += 1
                                        if ex_meta.get("is_paid") is False and nm.get("is_paid") is True and nm.get("prepaid_in_advance"):
                                            auto_booked_prepaid_count += 1
                                    except Exception as upd_exc:
                                        log.warning("Could not refresh TAURON metadata for expense #%s: %s", ex_id, upd_exc)
                                preflight_skipped += 1
                                if progress_cb:
                                    progress_cb({"stage": "Przetwarzanie faktur Mój TAURON", "done": idx, "total": tot_t, "unit": "faktur", "detail": f"Dokument {idx}/{tot_t} zaktualizowany / w bazie"})
                                continue

                            # Unpaid forecasts stay in the upcoming schedule (`pending_forecasts`) until paid (unless explicitly forced)
                            if (inv.billing_role == "forecast" or inv.is_forecast) and not inv.is_paid:
                                if not book_unpaid_fc:
                                    if include_fc:
                                        pending_forecasts_list.append(_build_pending_forecast_entry(rec_new, account_id=int(account_id)))
                                    if progress_cb:
                                        progress_cb({"stage": "Przetwarzanie faktur Mój TAURON", "done": idx, "total": tot_t, "unit": "faktur", "detail": f"Prognoza {idx}/{tot_t} oczekuje na płatność"})
                                    continue

                            # Paid forecasts (incl. paid-in-advance!) auto-book automatically when `auto_book_prepaid` or `include_fc` is on
                            if (inv.billing_role == "forecast" or inv.is_forecast) and inv.is_paid and not (auto_book_prepaid or include_fc):
                                continue

                            is_prepaid_new = bool(rec_new.utility_meta.get("prepaid_in_advance"))
                            # Respect user's requested cutoff window (always include paid-in-advance forecasts!)
                            in_window = (
                                is_prepaid_new
                                or raw_days <= 0
                                or rec_new.purchase_date >= cutoff_date
                                or (inv.issue_date and inv.issue_date >= cutoff_date)
                                or (inv.period_end and inv.period_end >= cutoff_date)
                            )
                            if in_window:
                                receipts.append(rec_new)
                                if is_prepaid_new:
                                    auto_booked_prepaid_count += 1
                            if progress_cb:
                                progress_cb({"stage": "Przetwarzanie faktur Mój TAURON", "done": idx, "total": tot_t, "unit": "faktur", "detail": f"Przetworzono {idx}/{tot_t} dokumentów Mój TAURON"})
                        if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                            try:
                                self.pg.update_receipt_provider_account_tokens(int(account_id), {"pending_forecasts": pending_forecasts_list})
                            except Exception:
                                pass
                        # For semi-annual TAURON billing where all current-cycle forecasts are paid, next due event is the next Jan/Jul settlement!
                        if tauron_has_semi_annual and myorlen_earliest_unpaid_due is None and tauron_latest_forecast_date is not None:
                            if tauron_latest_forecast_date.month >= 7:
                                myorlen_earliest_unpaid_due = dt.date(tauron_latest_forecast_date.year + 1, 1, 20)
                            else:
                                myorlen_earliest_unpaid_due = dt.date(tauron_latest_forecast_date.year, 7, 20)
                except tc.MojTauronAuthError as exc:
                    raise EReceiptAuthError(str(exc)) from exc
                except tc.MojTauronError as exc:
                    raise EReceiptError(str(exc)) from exc
            else:  # biedronka v8 API (modeled on home-assistant-mojabiedronka)
                orig_access = str(creds.get("access_token") or "").strip()
                token, creds = self._ensure_account_access_token(acc)
                already_refreshed = token != orig_access

                def _persist_bied_ver(new_ver: str) -> None:
                    creds["app_version"] = new_ver
                    if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                        self.pg.update_receipt_provider_account_tokens(int(account_id), creds)

                bied = BiedronkaClient(
                    api_base=str(creds.get("api_base_url") or BIEDRONKA_API_BASE),
                    receipts_path=str(creds.get("receipts_endpoint") or ""),
                    cookie=str(creds.get("cookie") or ""),
                    app_version=str(creds.get("app_version") or BIEDRONKA_DEFAULT_APP_VERSION),
                    on_app_version_upgraded=_persist_bied_ver,
                )
                try:
                    raw_list = bied.list_receipts(
                        token,
                        max_pages=eff_max_pages,
                        cutoff_date=cutoff_date if raw_days > 0 else None,
                        include_archived=(raw_days <= 0 or eff_days > 10),
                        progress_cb=progress_cb,
                    )
                except EReceiptAuthError:
                    if not already_refreshed and str(creds.get("refresh_token") or "").strip():
                        token, creds = self._ensure_account_access_token({**acc, "credentials": creds}, force_refresh=True)
                        raw_list = bied.list_receipts(
                            token,
                            max_pages=eff_max_pages,
                            cutoff_date=cutoff_date if raw_days > 0 else None,
                            include_archived=(raw_days <= 0 or eff_days > 10),
                            progress_cb=progress_cb,
                        )
                    else:
                        raise
                tot_b = len(raw_list)
                if progress_cb:
                    progress_cb({"stage": "Pobieranie paragonów Biedronka", "done": 0, "total": tot_b, "unit": "paragonów", "detail": f"Znaleziono {tot_b} transakcji Moja Biedronka…"})
                for idx, item in enumerate(raw_list, start=1):
                    check_current_job_cancelled()
                    rid = str(item.get("id") or item.get("transactionId") or item.get("receiptId") or "").strip()
                    p_d, _ = _parse_receipt_date(item.get("date") or item.get("purchaseDate") or item.get("dataZakupu"))
                    if item.get("date") and p_d < cutoff_date:
                        continue
                    if rid and hasattr(self.pg, "_tx"):
                        ext_probe = f"biedronka:PL:{rid}"
                        already = False
                        try:
                            with self.pg._tx() as cur:
                                cur.execute("SELECT 1 FROM expenses WHERE external_receipt_key = %s LIMIT 1", (ext_probe,))
                                already = cur.fetchone() is not None
                        except Exception:
                            already = False
                        if already:
                            preflight_skipped += 1
                            if progress_cb:
                                progress_cb({"stage": "Pobieranie paragonów Biedronka", "done": idx, "total": tot_b, "unit": "paragonów", "detail": f"Transakcja {idx}/{tot_b} już w bazie"})
                            continue

                    rec: NormalizedEReceipt | None = None
                    has_embedded_items = isinstance(item.get("items") or item.get("pozycje") or item.get("body"), list) and bool(
                        item.get("items") or item.get("pozycje") or item.get("body")
                    )
                    if has_embedded_items:
                        rec = parse_biedronka_receipt(item, provider_hint="biedronka")
                    elif rid:
                        # Prefer /transactions/{id}/ detail JSON (clean PLN floats, measure_unit, total_discount, works for active & archived even without fiscal e-receipt)
                        det = bied.get_receipt_detail(token, rid)
                        if det is not None:
                            rec = parse_biedronka_receipt(det[0], provider_hint="biedronka", raw_bytes=det[1], summary=item)
                        if (rec is None or not rec.items) and item.get("is_e_receipt_available", True):
                            er = bied.get_e_receipt(token, rid)
                            if er is not None:
                                er_rec = parse_biedronka_receipt(er[0], provider_hint="biedronka", raw_bytes=er[1], summary=item)
                                if er_rec is not None:
                                    rec = er_rec
                        if rec is None:
                            rec = parse_biedronka_receipt(item, provider_hint="biedronka")
                    else:
                        rec = parse_biedronka_receipt(item, provider_hint="biedronka")

                    if rec is not None and rec.purchase_date >= cutoff_date:
                        receipts.append(rec)
                    if progress_cb:
                        progress_cb({"stage": "Pobieranie paragonów Biedronka", "done": idx, "total": tot_b, "unit": "paragonów", "detail": f"Przetworzono {idx}/{tot_b} paragonów Biedronka"})

            res = self.persist_receipts(
                receipts,
                paid_by=str(acc.get("owner_id") or "przemek"),
                beneficiary=str(acc.get("default_beneficiary") or ("dom" if provider in ("myorlen", "tauron") else "wspolne")),
                scope=str(acc.get("default_scope") or "HOUSEHOLD"),
                auto_mark_shopping=bool(acc.get("auto_mark_shopping", False)) if provider not in ("myorlen", "tauron") else False,
                linked_recurring=linked_rec_for_persist,
            )
            # Keep linked variable utility bill's `next_due_date` in sync with real myORLEN / Mój TAURON due dates!
            if provider in ("myorlen", "tauron") and linked_rec_for_persist is not None and hasattr(self.pg, "_tx"):
                try:
                    from .household_ledger import advance_due_date  # noqa: PLC0415

                    rid_l = int(linked_rec_for_persist["recurring_id"])
                    new_due: dt.date | None = None
                    if myorlen_earliest_unpaid_due is not None:
                        new_due = myorlen_earliest_unpaid_due
                    elif myorlen_newest_paid_date is not None and linked_rec_for_persist.get("cadence") != "once":
                        cur_due = parse_date_safe(linked_rec_for_persist["next_due_date"])
                        if myorlen_newest_paid_date >= cur_due:
                            new_due = advance_due_date(
                                myorlen_newest_paid_date,
                                str(linked_rec_for_persist.get("cadence") or "monthly"),
                                interval_count=int(linked_rec_for_persist.get("interval_count") or 1),
                                day_of_month=linked_rec_for_persist.get("day_of_month"),
                            )
                    if new_due is not None:
                        with self.pg._tx() as cur:
                            cur.execute(
                                "UPDATE recurring_expenses SET next_due_date = %s, updated_at = NOW() WHERE recurring_id = %s",
                                (new_due, rid_l),
                            )
                except Exception as exc:
                    log.debug("Could not update linked gas bill next_due_date: %s", exc)
            if preflight_skipped:
                res["fetched"] = int(res.get("fetched", 0)) + preflight_skipped
                res["skipped_duplicate"] = int(res.get("skipped_duplicate", 0)) + preflight_skipped
                res["skipped_exact"] = int(res.get("skipped_exact", 0)) + preflight_skipped
            if myorlen_retro_linked:
                res["linked_to_recurring_count"] = myorlen_retro_linked
            if myorlen_updated_meta:
                res["updated_existing"] = myorlen_updated_meta
            if auto_booked_prepaid_count:
                res["auto_booked_prepaid_count"] = auto_booked_prepaid_count
            if provider in ("myorlen", "tauron"):
                res["pending_forecasts_count"] = len(pending_forecasts_list)
                res["pending_forecasts_total_pln"] = round(sum(float(p.get("amount") or 0.0) for p in pending_forecasts_list), 2)
            if linked_rec_for_persist is not None:
                res["linked_recurring_id"] = int(linked_rec_for_persist["recurring_id"])
                res["linked_recurring_title"] = str(linked_rec_for_persist.get("title") or "")
            if hasattr(self.pg, "update_receipt_provider_account_sync"):
                self.pg.update_receipt_provider_account_sync(
                    int(account_id),
                    status="connected",
                    last_error="",
                    added_count=int(res["saved_new"]),
                )
            if provider in KEEPALIVE_ERECEIPT_PROVIDERS and hasattr(self.pg, "update_receipt_provider_account_tokens"):
                try:
                    self.pg.update_receipt_provider_account_tokens(
                        int(account_id),
                        {
                            "last_keepalive_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                            "last_keepalive_status": "ok",
                            "last_keepalive_error": "",
                        },
                    )
                except Exception:
                    pass
            dates_seen = [r.purchase_date for r in receipts if r.purchase_date]
            return {
                "ok": True,
                "account_id": int(account_id),
                "provider": provider,
                "label": acc["label"],
                "days_requested": raw_days,
                "max_pages_used": eff_max_pages,
                "oldest_new_date": min(dates_seen).isoformat() if dates_seen else None,
                "newest_new_date": max(dates_seen).isoformat() if dates_seen else None,
                **res,
            }
        except JobCancelledError:
            raise
        except EReceiptAuthError as exc:
            if hasattr(self.pg, "update_receipt_provider_account_sync"):
                self.pg.update_receipt_provider_account_sync(
                    int(account_id),
                    status="needs_reauth",
                    last_error=str(exc)[:300],
                    added_count=0,
                )
            raise
        except Exception as exc:
            if hasattr(self.pg, "update_receipt_provider_account_sync"):
                self.pg.update_receipt_provider_account_sync(
                    int(account_id),
                    status="error",
                    last_error=str(exc)[:300],
                    added_count=0,
                )
            raise

    def import_files(
        self,
        files: Sequence[tuple[str, bytes]],
        *,
        provider_hint: str = "",
        paid_by: str = "przemek",
        beneficiary: str = "wspolne",
        scope: str = "HOUSEHOLD",
        auto_mark_shopping: bool = False,
    ) -> dict[str, Any]:
        parsed_all: list[NormalizedEReceipt] = []
        failed_files: list[str] = []
        for fname, raw_b in files:
            recs = parse_eparagon_file(raw_b, filename=fname, provider_hint=provider_hint)
            if recs:
                parsed_all.extend(recs)
            else:
                failed_files.append(fname or "(bez nazwy)")
        res = self.persist_receipts(
            parsed_all,
            paid_by=paid_by,
            beneficiary=beneficiary,
            scope=scope,
            auto_mark_shopping=auto_mark_shopping,
        )
        return {"ok": True, "files_total": len(files), "files_unparsed": failed_files, **res}

    def sync_all_due(
        self,
        *,
        force: bool = False,
        max_pages: int | None = None,
        days: int = 30,
        account_ids: Sequence[int] | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if not hasattr(self.pg, "list_receipt_provider_accounts"):
            return {"ok": True, "synced_accounts": 0, "saved_new": 0, "skipped_duplicate": 0, "results": []}
        selected_ids = {int(x) for x in (account_ids or []) if str(x).strip()}
        accounts = self.pg.list_receipt_provider_accounts(enabled_only=not bool(selected_ids), include_secrets=False)
        if selected_ids:
            accounts = [a for a in accounts if int(a.get("account_id") or 0) in selected_ids]
        now_utc = dt.datetime.now(dt.timezone.utc)
        due: list[dict[str, Any]] = []
        for acc in accounts:
            if selected_ids:
                due.append(acc)
                continue
            if str(acc.get("status") or "") == "needs_reauth" and not force:
                continue
            if force or not acc.get("last_sync_at"):
                due.append(acc)
                continue
            try:
                last_dt = dt.datetime.fromisoformat(str(acc["last_sync_at"]))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=dt.timezone.utc)
                iv_min = max(5, int(acc.get("auto_sync_interval_minutes") or 60))
                if (now_utc - last_dt).total_seconds() >= iv_min * 60:
                    due.append(acc)
            except Exception:
                due.append(acc)

        from .job_tracker import JobCancelledError, check_current_job_cancelled  # noqa: PLC0415

        results: list[dict[str, Any]] = []
        total_new = 0
        total_dup = 0
        total_prepaid = 0
        total_pending_fc = 0
        tot_acc = len(due)
        for idx, acc in enumerate(due, start=1):
            check_current_job_cancelled()
            acc_lbl = str(acc.get("label") or f"konto #{acc.get('account_id')}")

            def _scoped_progress(p: dict[str, Any], *, _idx: int = idx, _tot: int = tot_acc, _lbl: str = acc_lbl) -> None:
                if not progress_cb:
                    return
                prefix = f"[{_idx}/{_tot} {_lbl}] " if _tot > 1 else f"[{_lbl}] "
                progress_cb({**p, "detail": prefix + str(p.get("detail") or "")})

            try:
                r = self.sync_account(
                    int(acc["account_id"]),
                    max_pages=max_pages,
                    days=days,
                    progress_cb=_scoped_progress if progress_cb else None,
                )
                total_new += int(r.get("saved_new") or 0)
                total_dup += int(r.get("skipped_duplicate") or 0)
                total_prepaid += int(r.get("auto_booked_prepaid_count") or 0)
                total_pending_fc += int(r.get("pending_forecasts_count") or 0)
                results.append(r)
            except JobCancelledError:
                raise
            except Exception as exc:
                log.warning("E-receipt sync failed for account #%s (%s): %s", acc.get("account_id"), acc.get("label"), exc)
                is_auth_err = isinstance(exc, EReceiptAuthError)
                was_conn = str(acc.get("status") or "") == "connected"
                results.append(
                    {
                        "ok": False,
                        "account_id": int(acc["account_id"]),
                        "provider": acc.get("provider"),
                        "label": acc.get("label"),
                        "owner_id": acc.get("owner_id"),
                        "expired": is_auth_err,
                        "newly_expired": bool(is_auth_err and was_conn),
                        "error": str(exc)[:220],
                    }
                )
        if self.redis_client is not None and due:
            try:
                self.redis_client.set(
                    ERECEIPTS_LAST_SYNC_KEY,
                    json.dumps(
                        {
                            "status": "ok" if all(r.get("ok") for r in results) else "partial",
                            "synced_accounts": len(due),
                            "saved_new": total_new,
                            "skipped_duplicate": total_dup,
                            "auto_booked_prepaid_count": total_prepaid,
                            "pending_forecasts_count": total_pending_fc,
                            "finished_ts": time.time(),
                            "finished_at": dt.datetime.now().astimezone().isoformat(),
                        },
                        ensure_ascii=False,
                    ),
                )
            except Exception:
                pass
        return {
            "ok": True,
            "synced_accounts": len(due),
            "saved_new": total_new,
            "skipped_duplicate": total_dup,
            "auto_booked_prepaid_count": total_prepaid,
            "pending_forecasts_count": total_pending_fc,
            "results": results,
        }

    def keepalive_account(self, account_id: int, *, touch_sso: bool = True) -> dict[str, Any]:
        """Lightweight session keep-alive for utility portal accounts (`myorlen`, `tauron`) without storing passwords.

        Touches both the portal session (`AuthToken` / `ASP.NET_SessionId`) and Keycloak SSO cookies so idle
        timeouts slide forward without downloading invoices or touching `last_sync_at`.
        """
        acc = self.pg.get_receipt_provider_account(int(account_id), include_secrets=True)
        if acc is None:
            raise FileNotFoundError(f"Nie znaleziono konta #{account_id}")
        provider = str(acc.get("provider") or "").strip().lower()
        mode = str(acc.get("auth_mode") or "").strip().lower()
        if provider not in KEEPALIVE_ERECEIPT_PROVIDERS:
            return {
                "ok": False,
                "skipped": True,
                "account_id": int(account_id),
                "provider": provider,
                "label": acc.get("label"),
                "reason": "keepalive_not_supported",
                "error": f"Keep-alive dotyczy wyłącznie kont mediów (Mój TAURON / eBOK myORLEN), nie {provider}.",
            }
        if mode == "imap_email":
            return {
                "ok": False,
                "skipped": True,
                "account_id": int(account_id),
                "provider": provider,
                "label": acc.get("label"),
                "reason": "imap_no_keepalive_needed",
            }
        creds = dict(acc.get("credentials") or {})
        prev_status = str(acc.get("status") or "")
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        streak = int(creds.get("keepalive_ok_streak") or 0)

        def _update_status_only(st: str, err: str) -> None:
            if not hasattr(self.pg, "update_receipt_provider_account_sync"):
                return
            try:
                self.pg.update_receipt_provider_account_sync(
                    int(account_id),
                    status=st,
                    last_error=err,
                    added_count=0,
                    touch_last_sync=False,
                )
            except TypeError:
                # Backward compatibility with test doubles lacking `touch_last_sync` kwarg
                self.pg.update_receipt_provider_account_sync(
                    int(account_id),
                    status=st,
                    last_error=err,
                    added_count=0,
                )

        try:
            if provider == "myorlen":
                mc = _import_myorlen_client()
                api_base = str(creds.get("api_base_url") or MYORLEN_DEFAULT_BASE_URL).strip() or MYORLEN_DEFAULT_BASE_URL
                if not (creds.get("access_token") or creds.get("automatic_login_token") or creds.get("cookies")):
                    raise EReceiptAuthError("Brak aktywnej sesji eBOK myORLEN — zaloguj się ponownie w Połączonych kontach.")

                def _persist_myorlen_ka(new_sess: Any) -> None:
                    d_s = new_sess.to_dict() if hasattr(new_sess, "to_dict") else {}
                    patch = {
                        "access_token": d_s.get("access_token") or creds.get("access_token") or "",
                        "expires_at": d_s.get("expires_at") or creds.get("expires_at"),
                        "automatic_login_token": d_s.get("automatic_login_token") or creds.get("automatic_login_token") or "",
                        "device_id": d_s.get("device_id") or creds.get("device_id") or "",
                        "username": d_s.get("username") or creds.get("username") or "",
                        "auth_method": d_s.get("auth_method") or creds.get("auth_method") or "",
                        "cookies": d_s.get("cookies") if isinstance(d_s.get("cookies"), list) else (creds.get("cookies") or []),
                        "api_base_url": api_base,
                    }
                    if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                        self.pg.update_receipt_provider_account_tokens(int(account_id), patch)

                try:
                    with mc.MyOrlenClient.from_session_dict(
                        creds,
                        base_url=api_base,
                        on_session_update=_persist_myorlen_ka,
                    ) as mcli:
                        sess = mcli.keepalive_session(touch_sso=touch_sso)
                except mc.MyOrlenAuthError as exc:
                    raise EReceiptAuthError(str(exc)) from exc
                except mc.MyOrlenError as exc:
                    raise EReceiptError(str(exc)) from exc

                exp_iso = sess.expires_at.isoformat() if getattr(sess, "expires_at", None) else None
            else:  # tauron
                tc = _import_mojtauron_client()
                portal_base = str(creds.get("portal_base_url") or creds.get("api_base_url") or TAURON_DEFAULT_PORTAL_URL).strip() or TAURON_DEFAULT_PORTAL_URL
                login_base = str(creds.get("login_base_url") or TAURON_DEFAULT_LOGIN_URL).strip() or TAURON_DEFAULT_LOGIN_URL
                if not (creds.get("cookies") or creds.get("cookie")):
                    raise EReceiptAuthError("Brak aktywnej sesji Mój TAURON — zaloguj się ponownie w Połączonych kontach.")

                def _persist_tauron_ka(new_sess: Any) -> None:
                    d_s = new_sess.to_dict() if hasattr(new_sess, "to_dict") else {}
                    patch = {
                        "cookies": d_s.get("cookies") if isinstance(d_s.get("cookies"), list) else (creds.get("cookies") or []),
                        "username": d_s.get("username") or creds.get("username") or "",
                        "portal_base_url": portal_base,
                        "login_base_url": login_base,
                        "updated_at": d_s.get("updated_at") or time.time(),
                    }
                    if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                        self.pg.update_receipt_provider_account_tokens(int(account_id), patch)

                sess_seed = dict(creds)
                if not sess_seed.get("cookies") and sess_seed.get("cookie"):
                    sess_seed["cookies"] = _parse_cookie_header_to_list(str(sess_seed["cookie"]), domain="moj.tauron.pl")
                try:
                    with tc.MojTauronClient.from_session_dict(
                        sess_seed,
                        on_session_update=_persist_tauron_ka,
                    ) as tcli:
                        sess = tcli.keepalive_session(touch_sso=touch_sso)
                except tc.MojTauronAuthError as exc:
                    raise EReceiptAuthError(str(exc)) from exc
                except tc.MojTauronError as exc:
                    raise EReceiptError(str(exc)) from exc

                exp_iso = None
                for ck in getattr(sess, "cookies", []) or []:
                    if isinstance(ck, Mapping) and str(ck.get("name") or "").upper() in ("KEYCLOAK_SESSION", "KEYCLOAK_IDENTITY") and ck.get("expires"):
                        try:
                            exp_iso = dt.datetime.fromtimestamp(int(ck["expires"]), tz=dt.timezone.utc).isoformat()
                            break
                        except (OverflowError, OSError, ValueError):
                            pass

            if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                self.pg.update_receipt_provider_account_tokens(
                    int(account_id),
                    {
                        "last_keepalive_at": now_iso,
                        "last_keepalive_status": "ok",
                        "last_keepalive_error": "",
                        "keepalive_ok_streak": streak + 1,
                    },
                )
            if prev_status != "connected":
                _update_status_only("connected", "")
            return {
                "ok": True,
                "account_id": int(account_id),
                "provider": provider,
                "label": acc.get("label"),
                "owner_id": acc.get("owner_id"),
                "last_keepalive_at": now_iso,
                "keepalive_ok_streak": streak + 1,
                "session_expires_hint": exp_iso,
            }
        except EReceiptAuthError as exc:
            err_msg = str(exc)[:300]
            if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                try:
                    self.pg.update_receipt_provider_account_tokens(
                        int(account_id),
                        {
                            "last_keepalive_at": now_iso,
                            "last_keepalive_status": "expired",
                            "last_keepalive_error": err_msg[:220],
                            "keepalive_ok_streak": 0,
                        },
                    )
                except Exception:
                    pass
            _update_status_only("needs_reauth", err_msg)
            return {
                "ok": False,
                "expired": True,
                "newly_expired": prev_status == "connected",
                "account_id": int(account_id),
                "provider": provider,
                "label": acc.get("label"),
                "owner_id": acc.get("owner_id"),
                "error": err_msg,
            }
        except Exception as exc:
            # Transient network / 5xx error: do NOT mark account as needs_reauth! Retry on next tick.
            err_msg = str(exc)[:220]
            if hasattr(self.pg, "update_receipt_provider_account_tokens"):
                try:
                    self.pg.update_receipt_provider_account_tokens(
                        int(account_id),
                        {
                            "last_keepalive_at": now_iso,
                            "last_keepalive_status": "error",
                            "last_keepalive_error": err_msg,
                        },
                    )
                except Exception:
                    pass
            log.debug("Keep-alive transient error for account #%s (%s): %s", account_id, acc.get("label"), err_msg)
            return {
                "ok": False,
                "expired": False,
                "newly_expired": False,
                "transient": True,
                "account_id": int(account_id),
                "provider": provider,
                "label": acc.get("label"),
                "owner_id": acc.get("owner_id"),
                "error": err_msg,
            }

    def keepalive_all_due(self, *, force: bool = False) -> dict[str, Any]:
        """Run lightweight keep-alive pings for all enabled connected utility accounts whose interval elapsed."""
        if not hasattr(self.pg, "list_receipt_provider_accounts"):
            return {"ok": True, "checked_accounts": 0, "alive_count": 0, "expired_count": 0, "results": []}
        accounts = self.pg.list_receipt_provider_accounts(enabled_only=True, include_secrets=False)
        now_utc = dt.datetime.now(dt.timezone.utc)
        due: list[dict[str, Any]] = []
        for acc in accounts:
            prov = str(acc.get("provider") or "").strip().lower()
            if prov not in KEEPALIVE_ERECEIPT_PROVIDERS:
                continue
            if str(acc.get("auth_mode") or "").strip().lower() == "imap_email":
                continue
            if str(acc.get("status") or "") != "connected" and not force:
                continue
            cm = acc.get("credentials_meta") if isinstance(acc.get("credentials_meta"), Mapping) else (acc.get("credentials") if isinstance(acc.get("credentials"), Mapping) else {})
            if cm.get("session_keepalive_enabled") is False and not force:
                continue
            try:
                iv_min = max(5, min(60, int(cm.get("keepalive_interval_minutes") or DEFAULT_KEEPALIVE_INTERVAL_MINUTES)))
            except (TypeError, ValueError):
                iv_min = DEFAULT_KEEPALIVE_INTERVAL_MINUTES
            anchor_raw = cm.get("last_keepalive_at") or acc.get("last_sync_at") or acc.get("updated_at")
            if force or not anchor_raw:
                due.append(acc)
                continue
            try:
                adt = dt.datetime.fromisoformat(str(anchor_raw))
                if adt.tzinfo is None:
                    adt = adt.replace(tzinfo=dt.timezone.utc)
                if (now_utc - adt).total_seconds() >= iv_min * 60:
                    due.append(acc)
            except Exception:
                due.append(acc)

        results: list[dict[str, Any]] = []
        alive_cnt = 0
        expired_cnt = 0
        newly_expired: list[dict[str, Any]] = []
        for acc in due:
            res = self.keepalive_account(int(acc["account_id"]), touch_sso=True)
            results.append(res)
            if res.get("ok"):
                alive_cnt += 1
            elif res.get("expired"):
                expired_cnt += 1
                if res.get("newly_expired"):
                    newly_expired.append(res)
        return {
            "ok": True,
            "checked_accounts": len(due),
            "alive_count": alive_cnt,
            "expired_count": expired_cnt,
            "newly_expired": newly_expired,
            "results": results,
        }
