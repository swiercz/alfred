"""Typed data models, date attribution, and lightweight PDF extraction for Mój TAURON."""

from __future__ import annotations

import calendar
import datetime as dt
import re
import time
import zlib
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence


def parse_tauron_date(val: Any) -> dt.date | None:
    """Parse ISO, Polish DD.MM.YYYY, or /Date(ms)/ timestamps into `datetime.date`."""
    if val is None or val == "":
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    s = str(val).strip()
    if not s:
        return None
    m_ms = re.match(r"^/Date\((-?\d+)(?:[+-]\d+)?\)/$", s)
    if m_ms:
        try:
            return dt.datetime.fromtimestamp(int(m_ms.group(1)) / 1000.0, tz=dt.timezone.utc).date()
        except Exception:
            return None
    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        try:
            return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    m_pl = re.match(r"^(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{4})", s)
    if m_pl:
        try:
            return dt.date(int(m_pl.group(3)), int(m_pl.group(2)), int(m_pl.group(1)))
        except ValueError:
            return None
    return None


def parse_tauron_decimal(val: Any) -> Decimal | None:
    """Parse PLN/kWh values like `'312,45 zł'`, `'1 234,50'`, or floats into `Decimal`."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, (int, float)):
        try:
            d = Decimal(str(val))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    s = str(val).strip()
    if not s:
        return None
    s = s.replace("\xa0", "").replace(" ", "")
    s = re.sub(r"(?i)(?:pln|zł|zl|kwh|mwh)$", "", s).strip()
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    else:
        s = s.replace(",", ".")
    if not s or not re.match(r"^[+-]?\d+(?:\.\d+)?$", s):
        return None
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def compute_attributed_period_date(
    period_start: dt.date | None,
    period_end: dt.date | None,
    fallback_date: dt.date | None = None,
) -> dt.date | None:
    """Attribute an invoice to its dominant consumption billing month (NOT its issue date).

    Handles 1–2 day meter-reading overhangs cleanly (e.g. `2026-07-31..2026-08-31` -> `2026-08-31`,
    `2026-01-02..2026-02-01` -> `2026-01-31`).
    """
    if period_start is None and period_end is None:
        return fallback_date
    if period_start is None:
        return period_end
    if period_end is None:
        return period_start
    p_start, p_end = (period_start, period_end) if period_start <= period_end else (period_end, period_start)
    if p_start.year == p_end.year and p_start.month == p_end.month:
        return p_end

    # Count days covered in each calendar month; pick the dominant month (tie -> later month)
    month_days: dict[tuple[int, int], int] = {}
    cur = dt.date(p_start.year, p_start.month, 1)
    while (cur.year, cur.month) <= (p_end.year, p_end.month):
        last_dom = calendar.monthrange(cur.year, cur.month)[1]
        m_start = max(p_start, cur)
        m_end = min(p_end, dt.date(cur.year, cur.month, last_dom))
        days_in_m = (m_end - m_start).days + 1
        if days_in_m > 0:
            month_days[(cur.year, cur.month)] = days_in_m
        cur = dt.date(cur.year + 1, 1, 1) if cur.month == 12 else dt.date(cur.year, cur.month + 1, 1)

    if not month_days:
        return p_end
    best_ym = max(month_days.keys(), key=lambda ym: (month_days[ym], ym))
    best_last = dt.date(best_ym[0], best_ym[1], calendar.monthrange(best_ym[0], best_ym[1])[1])
    return min(p_end, best_last)


def _extract_pdf_text_stdlib(pdf_bytes: bytes) -> str:
    """Best-effort stdlib-only text extraction from Polish utility invoice PDFs (no pypdf needed)."""
    if not pdf_bytes or not pdf_bytes.lstrip().startswith(b"%PDF"):
        return ""
    chunks: list[str] = []
    # Collect raw uncompressed text and zlib-decompressed FlateDecode content streams
    raw_streams = [pdf_bytes]
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.S):
        payload = m.group(1)
        if not payload or len(payload) > 4_000_000:
            continue
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                dec = zlib.decompressobj(wbits).decompress(payload)
                if dec:
                    raw_streams.append(dec)
                    break
            except Exception:
                pass
    for buf in raw_streams:
        # Extract PDF literal strings `(...)` from Tj/TJ operators
        for sm in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", buf):
            s_raw = sm.group(1)
            if len(s_raw) < 2 or len(s_raw) > 400:
                continue
            s_unesc = (
                s_raw.replace(rb"\(", b"(")
                .replace(rb"\)", b")")
                .replace(rb"\\", b"\\")
                .replace(rb"\n", b" ")
                .replace(rb"\r", b" ")
                .replace(rb"\t", b" ")
            )
            try:
                txt = s_unesc.decode("utf-8")
            except UnicodeDecodeError:
                txt = s_unesc.decode("cp1250", errors="ignore")
            txt = re.sub(r"[\x00-\x1f]+", " ", txt).strip()
            if txt:
                chunks.append(txt)
    return " ".join(chunks)


_PDF_PERIOD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:za\s+okres|okres\s+rozliczeniow\w*|okres\s+fakturowan\w*|rozliczenie\s+za\s+okres)\s*(?:od|:)?\s*"
        r"(\d{2}[.\-/]\d{2}[.\-/]\d{4}|\d{4}-\d{2}-\d{2})\s*(?:do|[-–—])\s*"
        r"(\d{2}[.\-/]\d{2}[.\-/]\d{4}|\d{4}-\d{2}-\d{2})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bod\s+(\d{2}\.\d{2}\.\d{4})\s+do\s+(\d{2}\.\d{2}\.\d{4})\b",
        re.IGNORECASE,
    ),
)
_PDF_KWH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:razem\s+zu[zż]ycie|zu[zż]ycie\s+(?:energii|całkowite|w\s+okresie)|energia\s+czynna\s+pobrana)[^0-9]{0,40}(\d[\d\s]{0,8}(?:[.,]\d{1,3})?)\s*kWh\b", re.IGNORECASE),
    re.compile(r"\b(\d[\d\s]{0,7}(?:[.,]\d{1,2})?)\s*kWh\b", re.IGNORECASE),
)
_PDF_PPE_RE = re.compile(r"\b(590\d{15}|PL[A-Z0-9]{14,28})\b")
_PDF_SALE_DATE_RE = re.compile(
    r"data\s+sprzeda[zż]y\s*:?\s*(\d{2}[.\-/]\d{2}[.\-/]\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def extract_invoice_details_from_pdf_bytes(pdf_bytes: bytes) -> dict[str, Any]:
    """Extract billing period (`period_start`, `period_end`), `wear_kwh`, `ppe_number`, and `sell_date` from a TAURON PDF."""
    txt = _extract_pdf_text_stdlib(pdf_bytes)
    if not txt:
        return {}
    out: dict[str, Any] = {}
    for pat in _PDF_PERIOD_PATTERNS:
        m = pat.search(txt)
        if m:
            d1 = parse_tauron_date(m.group(1))
            d2 = parse_tauron_date(m.group(2))
            if d1 and d2 and abs((d2 - d1).days) <= 400:
                out["period_start"], out["period_end"] = (d1, d2) if d1 <= d2 else (d2, d1)
                break
    for idx, pat in enumerate(_PDF_KWH_PATTERNS):
        matches = list(pat.finditer(txt))
        if not matches:
            continue
        vals: list[Decimal] = []
        for m in matches:
            v = parse_tauron_decimal(m.group(1))
            if v is not None and Decimal("0") < v <= Decimal("50000"):
                vals.append(v)
        if vals:
            out["wear_kwh"] = vals[0] if idx == 0 else max(vals)
            break
    m_ppe = _PDF_PPE_RE.search(txt)
    if m_ppe:
        out["ppe_number"] = m_ppe.group(1)
    m_sale = _PDF_SALE_DATE_RE.search(txt)
    if m_sale:
        sd = parse_tauron_date(m_sale.group(1))
        if sd:
            out["sell_date"] = sd
    return out


@dataclass(frozen=True)
class TauronAccount:
    """Billing archive context discovered on `/Home/Pages/archiwum-dokumentow`."""

    system: str
    customer: str
    checksum: str
    api_url: str = "/api/sitecore/EbokArchiveDocuments/GetDocuments"
    per_page: int = 5
    download_key: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "system": self.system,
            "customer": self.customer,
            "checksum": self.checksum,
            "api_url": self.api_url,
            "per_page": self.per_page,
            "download_key": self.download_key,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TauronAccount":
        return cls(
            system=str(data.get("system") or ""),
            customer=str(data.get("customer") or ""),
            checksum=str(data.get("checksum") or ""),
            api_url=str(data.get("api_url") or "/api/sitecore/EbokArchiveDocuments/GetDocuments"),
            per_page=max(1, min(100, int(data.get("per_page") or 5))),
            download_key=str(data.get("download_key") or ""),
        )


@dataclass(frozen=True)
class TauronHistoryAccount:
    """Active billing account discovered on portal home page (`sid` + `pp`) for `EnergyConsumption/ByPoint`."""

    system: str
    billing: str
    ppe_numbers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "system": self.system,
            "billing": self.billing,
            "ppe_numbers": list(self.ppe_numbers),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TauronHistoryAccount":
        raw_ppes = data.get("ppe_numbers") or ()
        ppes = tuple(str(x).strip() for x in raw_ppes if str(x).strip()) if isinstance(raw_ppes, (list, tuple)) else ()
        return cls(
            system=str(data.get("system") or ""),
            billing=str(data.get("billing") or ""),
            ppe_numbers=ppes,
        )


@dataclass(frozen=True)
class TauronEnergyReading:
    """Single meter reading / consumption entry returned by `/api/sitecore/EnergyConsumption/ByPoint`."""

    reading_date: dt.date
    reading_type: int
    kwh: Decimal | None
    ppe_number: str = ""
    zones: dict[str, float | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reading_date": self.reading_date.isoformat(),
            "reading_type": self.reading_type,
            "kwh": round(float(self.kwh), 3) if self.kwh is not None else None,
            "ppe_number": self.ppe_number,
            "zones": dict(self.zones),
        }


@dataclass
class MojTauronSession:
    """Serializable session state for Mój TAURON (cookies only — NEVER stores plaintext password)."""

    cookies: list[dict[str, Any]] = field(default_factory=list)
    username: str = ""
    portal_base_url: str = "https://moj.tauron.pl"
    login_base_url: str = "https://logowanie.tauron.pl"
    accounts: list[dict[str, Any]] = field(default_factory=list)
    history_accounts: list[dict[str, Any]] = field(default_factory=list)
    ppe_numbers: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cookies": list(self.cookies),
            "username": self.username,
            "portal_base_url": self.portal_base_url,
            "login_base_url": self.login_base_url,
            "accounts": list(self.accounts),
            "history_accounts": list(self.history_accounts),
            "ppe_numbers": list(self.ppe_numbers),
            "auth_method": "keycloak_cas_cookies",
            "updated_at": float(self.updated_at or time.time()),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MojTauronSession":
        raw_c = data.get("cookies")
        cookies: list[dict[str, Any]] = [dict(c) for c in raw_c if isinstance(c, Mapping)] if isinstance(raw_c, list) else []
        # Optional browser Cookie header fallback ("ASP.NET_SessionId=...; KEYCLOAK_IDENTITY=...")
        raw_cookie_hdr = str(data.get("cookie") or "").strip()
        if raw_cookie_hdr and not cookies:
            for part in raw_cookie_hdr.split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    k = k.strip()
                    v = v.strip()
                    if k:
                        cookies.append(
                            {
                                "name": k,
                                "value": v,
                                "domain": "moj.tauron.pl",
                                "path": "/",
                                "secure": True,
                            }
                        )
        return cls(
            cookies=cookies,
            username=str(data.get("username") or "").strip(),
            portal_base_url=str(data.get("portal_base_url") or data.get("api_base_url") or "https://moj.tauron.pl").strip().rstrip("/"),
            login_base_url=str(data.get("login_base_url") or "https://logowanie.tauron.pl").strip().rstrip("/"),
            accounts=[dict(a) for a in (data.get("accounts") or []) if isinstance(a, Mapping)],
            history_accounts=[dict(a) for a in (data.get("history_accounts") or []) if isinstance(a, Mapping)],
            ppe_numbers=[str(x).strip() for x in (data.get("ppe_numbers") or []) if str(x).strip()],
            updated_at=float(data.get("updated_at") or time.time()),
        )


def _fold_pl(text: str) -> str:
    return (
        str(text or "")
        .lower()
        .translate(str.maketrans("ąćęłńóśźż", "acelnoszz"))
    )


@dataclass(frozen=True)
class MojTauronInvoice:
    """Normalized Mój TAURON electricity invoice / billing document."""

    doc_id: str
    number: str
    doc_type: str
    doc_kind: str = ""
    customer_number: str = ""
    system: str = ""
    sod_id: str = ""
    ppe_number: str = ""
    gross_amount: Decimal | None = None
    net_amount: Decimal | None = None
    amount_to_pay: Decimal | None = None
    status: str = ""
    is_paid: bool = False
    is_correction: bool = False
    is_forecast: bool = False
    is_interest_note: bool = False
    is_credit_note: bool = False
    issue_date: dt.date | None = None
    sell_date: dt.date | None = None
    due_date: dt.date | None = None
    paid_date: dt.date | None = None
    period_start: dt.date | None = None
    period_end: dt.date | None = None
    wear_kwh: Decimal | None = None
    download_url: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def effective_amount(self) -> Decimal:
        for cand in (self.gross_amount, self.amount_to_pay, self.net_amount):
            if cand is not None and cand > Decimal("0.00"):
                return cand.quantize(Decimal("0.01"))
        return Decimal("0.00")

    @property
    def attributed_period_date(self) -> dt.date | None:
        """Dominant consumption month date (falls back to `sell_date` -> `issue_date` -> `due_date`)."""
        fb = self.sell_date or self.issue_date or self.due_date
        return compute_attributed_period_date(self.period_start, self.period_end, fallback_date=fb)

    @property
    def effective_date(self) -> dt.date | None:
        return self.attributed_period_date

    @property
    def kind_label(self) -> str:
        if self.is_interest_note:
            return "Nota odsetkowa"
        if self.is_credit_note:
            return "Korekta / nadpłata"
        if self.is_forecast:
            return "Prognoza"
        if self.is_correction:
            return "Korekta"
        return self.doc_type or self.doc_kind or "Faktura"

    def with_enrichment(
        self,
        *,
        period_start: dt.date | None = None,
        period_end: dt.date | None = None,
        wear_kwh: Decimal | None = None,
        ppe_number: str = "",
        sell_date: dt.date | None = None,
        paid_date: dt.date | None = None,
    ) -> "MojTauronInvoice":
        return replace(
            self,
            period_start=self.period_start or period_start,
            period_end=self.period_end or period_end,
            wear_kwh=self.wear_kwh if (self.wear_kwh is not None and self.wear_kwh > 0) else wear_kwh,
            ppe_number=self.ppe_number or ppe_number,
            sell_date=self.sell_date or sell_date,
            paid_date=self.paid_date or paid_date,
        )

    @classmethod
    def from_api(
        cls,
        raw: Mapping[str, Any],
        *,
        account: TauronAccount | None = None,
        download_key: str = "",
    ) -> "MojTauronInvoice":
        doc_num = str(raw.get("DocNumber") or raw.get("DocumentNumber") or raw.get("Id") or "").strip()
        doc_sig = str(raw.get("DocSignature") or raw.get("Signature") or raw.get("Number") or doc_num).strip()
        doc_type = str(raw.get("DocType") or raw.get("Type") or raw.get("DocumentType") or "").strip()
        doc_kind = str(raw.get("DocKind") or raw.get("Kind") or "").strip()
        sod_id = str(raw.get("SodId") or "").strip()
        cust = str(raw.get("CustomerNumber") or (account.customer if account else "") or "").strip()
        sys_id = str(raw.get("System") or (account.system if account else "") or "").strip()
        ppe = str(raw.get("UsagePointNumber") or raw.get("PpeNumber") or raw.get("PodNumber") or raw.get("PPE") or "").strip()

        gross = parse_tauron_decimal(raw.get("AmountGross") if raw.get("AmountGross") is not None else raw.get("GrossAmount"))
        net = parse_tauron_decimal(raw.get("AmountNet") if raw.get("AmountNet") is not None else raw.get("NetAmount"))
        to_pay = parse_tauron_decimal(
            raw.get("AmountToPay")
            if raw.get("AmountToPay") is not None
            else (raw.get("RemainingAmount") if raw.get("RemainingAmount") is not None else raw.get("LeftToPay"))
        )

        status_raw = str(raw.get("Status") or raw.get("PaymentStatus") or "").strip()
        st_fold = _fold_pl(status_raw)
        dt_fold = _fold_pl(f"{doc_type} {doc_kind} {doc_sig}")

        is_correction = bool(raw.get("IsDocumentCorrection")) or ("korekt" in dt_fold)
        is_interest = ("odsetk" in dt_fold) or ("nota" in dt_fold and (gross is not None and gross < Decimal("20.00"))) or doc_sig.upper().startswith("NO/")
        is_forecast = any(tok in dt_fold for tok in ("prognoz", "szacunk", "zalicz"))
        is_credit = (gross is not None and gross < Decimal("0")) or ("nadplat" in st_fold)

        if any(tok in st_fold for tok in ("oplacon", "zaplac", "rozliczon", "uregulow", "paid", "nadplat")):
            is_paid = True
        elif any(tok in st_fold for tok in ("nieoplac", "do zaplat", "po terminie", "zalegl", "unpaid", "oczekuj")):
            is_paid = False
        elif to_pay is not None and gross is not None and gross > Decimal("0") and to_pay == Decimal("0"):
            is_paid = True
        else:
            is_paid = False

        issue_d = parse_tauron_date(raw.get("IssueDate") or raw.get("DateOfIssue") or raw.get("CreateDate"))
        sell_d = parse_tauron_date(raw.get("SaleDate") or raw.get("SellDate") or raw.get("DateOfSale"))
        due_d = parse_tauron_date(raw.get("PaymentDate") or raw.get("DueDate") or raw.get("PayingDeadlineDate"))
        paid_d = parse_tauron_date(raw.get("PaidDate") or raw.get("DateOfPayment") or raw.get("PaymentRealizationDate"))
        p_start = parse_tauron_date(raw.get("PeriodFrom") or raw.get("DateFrom") or raw.get("StartDate") or raw.get("BillingPeriodFrom"))
        p_end = parse_tauron_date(raw.get("PeriodTo") or raw.get("DateTo") or raw.get("EndDate") or raw.get("BillingPeriodTo"))
        wear_kwh = parse_tauron_decimal(
            raw.get("WearKwh")
            if raw.get("WearKwh") is not None
            else (raw.get("ConsumptionKwh") if raw.get("ConsumptionKwh") is not None else raw.get("Consumption"))
        )

        # Discover PDF download URL from template key or known URL keys
        dl_url = ""
        cand_keys = ([download_key] if download_key else []) + [
            "DownloadUrl",
            "DocumentUrl",
            "PdfUrl",
            "FileUrl",
            "DownloadLink",
            "Link",
            "Url",
            "DocumentLink",
            "PdfLink",
        ]
        for ck in cand_keys:
            if not ck:
                continue
            v = raw.get(ck)
            if isinstance(v, str) and v.strip() and ("/" in v or v.startswith("http")):
                dl_url = v.strip()
                break
        if not dl_url:
            for k, v in raw.items():
                if isinstance(v, str) and ("/api/sitecore/" in v.lower() or "download" in k.lower() or "pdf" in k.lower()):
                    if "/" in v:
                        dl_url = v.strip()
                        break

        return cls(
            doc_id=doc_num or doc_sig,
            number=doc_sig or doc_num,
            doc_type=doc_type or "Faktura",
            doc_kind=doc_kind,
            customer_number=cust,
            system=sys_id,
            sod_id=sod_id,
            ppe_number=ppe,
            gross_amount=gross,
            net_amount=net,
            amount_to_pay=to_pay,
            status=status_raw,
            is_paid=is_paid,
            is_correction=is_correction,
            is_forecast=is_forecast,
            is_interest_note=is_interest,
            is_credit_note=is_credit,
            issue_date=issue_d,
            sell_date=sell_d,
            due_date=due_d,
            paid_date=paid_d,
            period_start=p_start,
            period_end=p_end,
            wear_kwh=wear_kwh,
            download_url=dl_url,
            raw=dict(raw),
        )


def match_consumption_to_invoices(
    invoices: Sequence[MojTauronInvoice],
    readings: Sequence[TauronEnergyReading],
) -> list[MojTauronInvoice]:
    """Attach `wear_kwh` from `EnergyConsumption/ByPoint` readings to electricity invoices that lack kWh."""
    valid_readings = [r for r in readings if r.kwh is not None and r.kwh > Decimal("0")]
    if not valid_readings:
        return list(invoices)
    by_ym: dict[str, Decimal] = {}
    for r in valid_readings:
        ym = r.reading_date.strftime("%Y-%m")
        by_ym[ym] = by_ym.get(ym, Decimal("0")) + (r.kwh or Decimal("0"))

    out: list[MojTauronInvoice] = []
    for inv in invoices:
        if inv.is_interest_note or inv.is_credit_note or (inv.wear_kwh is not None and inv.wear_kwh > Decimal("0")):
            out.append(inv)
            continue
        matched_kwh: Decimal | None = None
        if inv.period_start and inv.period_end:
            in_range = [r for r in valid_readings if inv.period_start <= r.reading_date <= inv.period_end]
            if in_range:
                matched_kwh = sum((r.kwh or Decimal("0") for r in in_range), Decimal("0"))
        if matched_kwh is None:
            ref_d = inv.attributed_period_date or inv.issue_date
            if ref_d:
                ym = ref_d.strftime("%Y-%m")
                if ym in by_ym:
                    matched_kwh = by_ym[ym]
        if matched_kwh is not None and matched_kwh > Decimal("0"):
            out.append(inv.with_enrichment(wear_kwh=matched_kwh.quantize(Decimal("0.01"))))
        else:
            out.append(inv)
    return out
