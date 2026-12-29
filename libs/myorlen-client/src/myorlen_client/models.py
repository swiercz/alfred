"""Typed domain models for eBOK myORLEN gas invoices, agreements, meters, and sessions."""

from __future__ import annotations

import calendar
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


def parse_decimal(value: Any, default: Decimal | None = Decimal("0.00")) -> Decimal | None:
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    try:
        cleaned = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
        return Decimal(cleaned)
    except (InvalidOperation, ValueError, TypeError):
        return default


def parse_datetime(value: Any) -> dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    if not s:
        return None
    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        return dt.datetime.fromisoformat(iso)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


def parse_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    d = parse_datetime(value)
    return d.date() if d else None


def _s(value: Any) -> str:
    return str(value).strip() if value is not None else ""


@dataclass
class MyOrlenSession:
    """Persistent session state for eBOK myORLEN (never stores plaintext password)."""

    auth_token: str = ""
    expires_at: dt.datetime | None = None
    automatic_login_token: str = ""
    device_id: str = ""
    username: str = ""
    auth_method: str = "classic"  # 'classic' | 'orlenid' | 'token'
    cookies: list[dict[str, str]] = field(default_factory=list)

    def is_expired(self, *, leeway_seconds: int = 90, now: dt.datetime | None = None) -> bool:
        if not self.auth_token:
            return True
        if self.expires_at is None:
            return False
        ref = now or dt.datetime.now(dt.timezone.utc)
        exp = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=dt.timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=dt.timezone.utc)
        return ref + dt.timedelta(seconds=max(0, int(leeway_seconds))) >= exp

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.auth_token,
            "expires_at": int(self.expires_at.timestamp()) if self.expires_at else 0,
            "automatic_login_token": self.automatic_login_token,
            "device_id": self.device_id,
            "username": self.username,
            "auth_method": self.auth_method,
            "cookies": list(self.cookies),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MyOrlenSession":
        raw_cookies = data.get("cookies") if isinstance(data.get("cookies"), list) else []
        return cls(
            auth_token=_s(data.get("access_token") or data.get("auth_token") or data.get("Token")),
            expires_at=parse_datetime(data.get("expires_at") or data.get("DateExpirationUtc")),
            automatic_login_token=_s(data.get("automatic_login_token") or data.get("AutomaticLoginToken")),
            device_id=_s(data.get("device_id") or data.get("DeviceId")),
            username=_s(data.get("username")),
            auth_method=_s(data.get("auth_method") or "classic") or "classic",
            cookies=[dict(c) for c in raw_cookies if isinstance(c, Mapping)],
        )


@dataclass(frozen=True)
class MyOrlenAgreement:
    """Gas supply agreement from `/crm/get-all-agreements` or `/crm/get-agreements`."""

    agreement_number: str
    client_number: str = ""
    pp_number: str = ""
    tariff: str = ""
    name: str = ""
    active: bool = True
    iban: str = ""
    saldo: Decimal = Decimal("0.00")
    address: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "MyOrlenAgreement":
        addr = data.get("Address") or data.get("ClientAddress") or {}
        addr_s = ""
        if isinstance(addr, Mapping):
            street = " ".join(p for p in (_s(addr.get("UlicaTyp")), _s(addr.get("Ulica")), _s(addr.get("NrBudynku"))) if p)
            if _s(addr.get("NrLokalu")):
                street = f"{street}/{_s(addr.get('NrLokalu'))}"
            city = " ".join(p for p in (_s(addr.get("KodPocztowy")), _s(addr.get("Miejscowosc"))) if p)
            addr_s = ", ".join(p for p in (street, city) if p)
        elif isinstance(addr, str):
            addr_s = addr.strip()
        return cls(
            agreement_number=_s(data.get("AgreementNumber") or data.get("ContractNumber")),
            client_number=_s(data.get("ClientNumber")),
            pp_number=_s(data.get("PpNumber") or data.get("IdPPG")),
            tariff=_s(data.get("Tariff")),
            name=_s(data.get("AgreementName") or data.get("ClientName")),
            active=bool(data.get("Active", True)),
            iban=_s(data.get("Iban")),
            saldo=parse_decimal(data.get("Saldo"), Decimal("0.00")) or Decimal("0.00"),
            address=addr_s,
            raw=dict(data),
        )


@dataclass(frozen=True)
class MyOrlenPayment:
    """Recorded customer payment from `/crm/get-client-payments`."""

    document_date: dt.date | None
    document_number: str
    value: Decimal
    payment_type: str = ""
    description: str = ""
    client_number: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "MyOrlenPayment":
        val = parse_decimal(data.get("Value"), Decimal("0.00")) or Decimal("0.00")
        return cls(
            document_date=parse_date(data.get("DocumentDate") or data.get("Date")),
            document_number=_s(data.get("DocumentNumber")),
            value=val.quantize(Decimal("0.01")),
            payment_type=_s(data.get("PaymentType")),
            description=_s(data.get("Description")),
            client_number=_s(data.get("ClientNumber")),
            raw=dict(data),
        )


def compute_attributed_period_date(
    period_start: dt.date | None,
    period_end: dt.date | None,
    *,
    sell_date: dt.date | None = None,
    issue_date: dt.date | None = None,
    due_date: dt.date | None = None,
) -> dt.date:
    """Determine the accounting date attributed to the invoice's billing period (NOT its issue date).

    Rules:
    - If both `period_start` and `period_end` are present and valid (`period_start <= period_end`):
      - Count days covered in each `(year, month)` across `[period_start, period_end]`.
      - When the period spans 1 dominant calendar month (e.g. `2026-11-01..2026-11-30`, or
        `2026-07-31..2026-08-31` with a 1-day meter overhang, or `2026-10-01..2026-11-01`),
        pick the last covered day of that dominant month!
      - When the period genuinely spans multiple full months (e.g. 2-month settlement
        `2026-09-01..2026-10-31`), pick `period_end` (the closing month of the settlement;
        analytics pro-rates multi-month periods across all covered months).
    - Fallbacks: `period_end` -> `period_start` -> `sell_date` -> `issue_date` -> `due_date` -> today.
    """
    if period_start is not None and period_end is not None and period_start <= period_end:
        if period_start == period_end:
            return period_end
        # Count days per (year, month) in [period_start, period_end]
        counts: list[tuple[tuple[int, int], int, dt.date]] = []
        y, m = period_start.year, period_start.month
        while (y, m) <= (period_end.year, period_end.month):
            m_first = dt.date(y, m, 1)
            m_last = dt.date(y, m, calendar.monthrange(y, m)[1])
            seg_lo = max(period_start, m_first)
            seg_hi = min(period_end, m_last)
            days_in_m = (seg_hi - seg_lo).days + 1
            if days_in_m > 0:
                counts.append(((y, m), days_in_m, seg_hi))
            if m == 12:
                y, m = y + 1, 1
            else:
                m += 1
        if counts:
            total_days = sum(c[1] for c in counts)
            # If the last month has only a tiny 1-2 day boundary overhang (e.g. 2026-10-01..2026-11-01),
            # attribute to the dominant preceding month instead of leaking into the next month!
            best_ym, best_days, best_hi = max(counts, key=lambda c: (c[1], c[0]))
            if best_days / max(1, total_days) >= 0.70:
                return best_hi
            return period_end
    return period_end or period_start or sell_date or issue_date or due_date or dt.date.today()


@dataclass(frozen=True)
class MyOrlenInvoice:
    """Gas invoice / forecast instalment from `/crm/get-invoices-v2`."""

    number: str
    issue_date: dt.date | None
    due_date: dt.date | None
    sell_date: dt.date | None
    period_start: dt.date | None
    period_end: dt.date | None
    gross_amount: Decimal
    amount_to_pay: Decimal
    is_paid: bool
    status: str = ""
    invoice_type: str = ""
    temp_type: str = ""  # 'R'/'E' settlement, 'P'/'B' forecast instalment
    is_credit_note: bool = False
    is_interest_note: bool = False
    agreement_number: str = ""
    meter_id: str = ""
    wear_m3: Decimal | None = None
    wear_kwh: Decimal | None = None
    iban: str = ""
    pdf_print_allowed: bool = True
    automatic_payment_date: dt.date | None = None
    paid_date: dt.date | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_forecast(self) -> bool:
        tt = self.temp_type.strip().upper()
        it = self.invoice_type.strip().upper()
        return tt in ("P", "B") or "PROGNOZ" in tt or "FORECAST" in tt or "PROGNOZ" in it

    @property
    def attributed_period_date(self) -> dt.date:
        """Accounting date attributed to the invoice's billing period (for monthly attribution)."""
        return compute_attributed_period_date(
            self.period_start,
            self.period_end,
            sell_date=self.sell_date,
            issue_date=self.issue_date,
            due_date=self.due_date,
        )

    @property
    def effective_date(self) -> dt.date:
        """Billing-period attributed date (use `issue_date` for invoice issuance date)."""
        return self.attributed_period_date

    @property
    def effective_amount(self) -> Decimal:
        """Positive invoice gross amount (or amount_to_pay if gross_amount is zero)."""
        if self.gross_amount != Decimal("0.00"):
            return self.gross_amount
        return self.amount_to_pay

    @property
    def kind_label(self) -> str:
        if self.is_credit_note:
            return "Korekta"
        if self.is_interest_note:
            return "Nota odsetkowa"
        if self.is_forecast:
            return "Prognoza"
        tt = self.temp_type.strip().upper()
        if tt == "R" or "ROZLICZ" in tt:
            return "Rozliczeniowa"
        return self.invoice_type or "Faktura"

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "MyOrlenInvoice":
        gross = parse_decimal(data.get("GrossAmount"), Decimal("0.00")) or Decimal("0.00")
        to_pay = parse_decimal(data.get("AmountToPay"), Decimal("0.00")) or Decimal("0.00")
        wear_m3 = parse_decimal(data.get("WearM3"), None)
        wear_kwh = parse_decimal(data.get("WearKWH"), None)
        status_s = _s(data.get("Status"))
        st_low = status_s.lower()
        is_unpaid_status = any(tok in st_low for tok in ("unpaid", "nieopłac", "nieoplac", "do zapłat", "do zaplat", "overdue"))
        is_paid_status = (not is_unpaid_status) and any(
            tok in st_low for tok in ("paid", "opłacon", "oplacon", "zapłacon", "zaplac", "rozliczon")
        )
        is_paid = bool(data.get("IsPaid", False)) or (is_paid_status and to_pay == Decimal("0.00"))
        return cls(
            number=_s(data.get("Number") or data.get("DocumentNumber") or data.get("InvoiceNumber")),
            issue_date=parse_date(data.get("Date") or data.get("DateCreated")),
            due_date=parse_date(data.get("PayingDeadlineDate") or data.get("DatePaymentDeadline")),
            sell_date=parse_date(data.get("SellDate") or data.get("DateSell")),
            period_start=parse_date(data.get("StartDate")),
            period_end=parse_date(data.get("EndDate")),
            gross_amount=gross.quantize(Decimal("0.01")),
            amount_to_pay=to_pay.quantize(Decimal("0.01")),
            is_paid=is_paid,
            status=status_s,
            invoice_type=_s(data.get("Type")),
            temp_type=_s(data.get("TempType")),
            is_credit_note=bool(data.get("IsCreditNote", False)),
            is_interest_note=bool(data.get("IsInterestNote", False)),
            agreement_number=_s(data.get("AgreementNumber")),
            meter_id=_s(data.get("IdPP") or data.get("IdPPG")),
            wear_m3=wear_m3,
            wear_kwh=wear_kwh,
            iban=_s(data.get("Iban")),
            pdf_print_allowed=bool(data.get("PDFPrintAllowed", True)),
            automatic_payment_date=parse_date(data.get("AutomaticPaymentDate")),
            paid_date=parse_date(data.get("PaymentDate") or data.get("DatePaid") or data.get("PaidDate")),
            raw=dict(data),
        )
