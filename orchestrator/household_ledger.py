"""Dedicated Household Shopping List, Expenses (Single & Recurring), and In-Place Editable Signal Boards.

Design invariants:
- Vault isolation: `PRIVATE:przemek` and `PRIVATE:marta` items/expenses are strictly hidden when
  `include_vaults=False` (normal mode) or outside `allowed_scopes` during chat/voice turns.
- Memory separation: shopping items synchronize with `memory_l3` under dedicated category `shopping`
  (tag `shopping_list`), and expenses synchronize under category `finance` (tag `expense`), keeping
  them cleanly separated from general household facts and tasks.
- Anti-noise Signal messaging: Signal Protocol allows up to 10 in-place edits within 24 hours by
  targeting the root/original message's `original_timestamp` (`edit_timestamp`). `SignalHouseholdBoard`
  persists anchors in PostgreSQL (`signal_editable_messages`), safely refreshes before hitting 9 edits
  or 22 hours, and falls back to a fresh message seamlessly if Signal rejects an edit.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import logging
import math
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Sequence

from .household import get_household_config, is_valid_scope_syntax, parse_private_scope_owner
from .purchase_categories import (
    PURCHASE_ITEM_CATEGORIES,
    build_receipt_items_analytics,
    summarize_single_receipt_categories,
)

log = logging.getLogger("alfred.ledger")

SHOPPING_CATEGORIES: tuple[str, ...] = (
    "nabiał",
    "pieczywo",
    "warzywa i owoce",
    "mięso i ryby",
    "spiżarnia",
    "napoje",
    "chemia i dom",
    "apteka",
    "dziecko",
    "inne",
)

EXPENSE_CATEGORIES: tuple[str, ...] = (
    "spożywcze",
    "dom i rachunki",
    "przedszkole i dziecko",
    "zdrowie",
    "transport i auto",
    "rozrywka i wyjścia",
    "ubrania",
    "subskrypcje",
    "inne",
)

RECURRING_CADENCES: tuple[str, ...] = ("once", "daily", "weekly", "monthly", "quarterly", "yearly")
EXPENSE_SECTIONS: tuple[str, ...] = ("purchases", "bills", "vehicles")
EXPENSE_SECTION_LABELS: dict[str, str] = {
    "purchases": "Zakupy i wydatki",
    "bills": "Opłaty",
    "vehicles": "Pojazdy",
}
DOCUMENT_TYPES: tuple[str, ...] = (
    "receipt",
    "ereceipt",
    "invoice",
    "payment_confirmation",
    "bill",
    "policy",
    "manual",
    "other",
)
DOCUMENT_TYPE_LABELS: dict[str, str] = {
    "receipt": "Paragon",
    "ereceipt": "E-paragon",
    "invoice": "Faktura",
    "payment_confirmation": "Potwierdzenie płatności",
    "bill": "Rachunek / opłata",
    "policy": "Polisa",
    "manual": "Wpis ręczny",
    "other": "Dokument",
}
VEHICLE_TYPES: tuple[str, ...] = ("car", "motorcycle", "other")
VEHICLE_TYPE_LABELS: dict[str, str] = {
    "car": "Samochód",
    "motorcycle": "Motocykl",
    "other": "Inny pojazd",
}
VEHICLE_FUEL_TYPES: tuple[str, ...] = ("PB95", "PB98", "ON", "LPG", "HYBRID", "EV", "other")
VEHICLE_EXPENSE_TYPES: tuple[str, ...] = (
    "fuel",
    "service",
    "insurance",
    "inspection",
    "tires",
    "parts",
    "wash",
    "tolls",
    "tax_fees",
    "other",
)
VEHICLE_EXPENSE_TYPE_LABELS: dict[str, str] = {
    "fuel": "Paliwo / ładowanie",
    "service": "Serwis i naprawy",
    "insurance": "Ubezpieczenie (OC/AC)",
    "inspection": "Przegląd techniczny",
    "tires": "Opony i wulkanizacja",
    "parts": "Części i akcesoria",
    "wash": "Myjnia i kosmetyka",
    "tolls": "Autostrady i parking",
    "tax_fees": "Podatki i rejestracja",
    "other": "Inne (pojazd)",
}
VALID_SCOPES: tuple[str, ...] = ("HOUSEHOLD", "PRIVATE:przemek", "PRIVATE:marta")
VALID_SHOPPING_STATUSES: tuple[str, ...] = ("open", "bought", "dismissed")
RESIDENT_PAYERS: tuple[str, ...] = ("przemek", "marta")
EXPENSE_BENEFICIARIES: tuple[str, ...] = ("wspolne", "dom", "przemek", "marta", "romek")
BENEFICIARY_LABELS: dict[str, str] = {
    "wspolne": "Wspólne",
    "dom": "Dom",
    "przemek": "Przemek",
    "marta": "Marta",
    "romek": "Romek",
}
_UNSET: Any = object()

# Signal Protocol edit constraints (10 edits / 24h -> use safe margin 9 edits / 22h)
SIGNAL_MAX_EDITS_PER_ANCHOR = 9
SIGNAL_MAX_EDIT_AGE_S = 22 * 3600

_SHOPPING_CAT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "nabiał": ("mlek", "masl", "masł", "ser", "jogurt", "kefir", "smietan", "śmietan", "twarog", "twaróg", "jajk", "jaja", "kremowk"),
    "pieczywo": ("chleb", "bulk", "bułk", "bagiet", "rogal", "pieczyw", "tost", "kajzerk"),
    "warzywa i owoce": (
        "pomidor", "ogor", "ogór", "ziemniak", "marchew", "cebul", "czosn", "salat", "sałat",
        "jablk", "jabłk", "banan", "truskawk", "borowk", "borówk", "malin", "cytryn", "awokado",
        "papryk", "brokul", "brokuł", "szpinak", "owoc", "warzyw", "gruszk", "mandarynk", "pomarancz",
    ),
    "mięso i ryby": ("kurczak", "indyk", "schab", "mielon", "szynk", "kielbas", "kiełbas", "losos", "łosoś", "ryb", "wedlin", "wędlin", "wolowin", "wieprz"),
    "spiżarnia": ("makaron", "ryz", "ryż", "kasz", "mak", "mąk", "cukier", "sol", "sól", "olej", "oliw", "kaw", "herbat", "platk", "płatk", "konserw", "sos", "przypraw", "miod", "miód", "dzem", "dżem"),
    "napoje": ("wod", "sok", "piw", "win", "napoj", "napój", "cola", "izotonik", "kompot"),
    "chemia i dom": (
        "papier toalet", "recznik", "ręcznik", "proszek", "plyn", "płyn", "kapsulk", "kapsułk",
        "zmywark", "prani", "mydl", "mydł", "szampon", "pasta do zeb", "szczoteczk", "worki na smieci",
        "folia", "bateri", "zarowk", "żarówk", "gąbk", "gabk", "chusteczk",
    ),
    "apteka": ("lek", "ibuprom", "paracetamol", "apap", "witamin", "syrop", "plastr", "bandaz", "bandaż", "aptek", "spray do nosa", "termometr"),
    "dziecko": ("pieluch", "pampers", "mokre chusteczk", "krem dla dzieci", "romk", "przedszkol", "kredk", "zabawk", "smoczek", "kaszk"),
}

_EXPENSE_CAT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "spożywcze": (
        "biedronk", "lidl", "auchan", "carrefour", "dino", "zabk", "żabk", "kaufland", "netto",
        "lewiatan", "stokrotk", "piekarni", "warzywniak", "spożywcz", "spozywcz", "zakup", "jedzen", "market", "delikates",
    ),
    "dom i rachunki": (
        "czynsz", "prad", "prąd", "energi", "gaz", "pgnig", "myorlen", "woda", "internet", "swiatlowod", "światłowód",
        "media", "castorama", "leroy", "ikea", "obi", "remont", "kredyt", "hipotek", "ubezpieczen", "rachun", "opłat", "oplat",
    ),
    "przedszkole i dziecko": ("przedszkol", "maple bear", "czeszne", "czesne", "romek", "romk", "dzieck", "zajęci", "zajeci", "zabawk", "smyk"),
    "zdrowie": ("aptek", "lekarz", "dentyst", "stomatolog", "badani", "alablaborat", "diagnostyk", "leki", "fizjo", "okulist", "recept", "rossmann", "hebe", "drogeri", "super-pharm"),
    "transport i auto": ("paliw", "orlen", "bp ", "shell", "circle k", "moya", "mechanik", "warsztat", "opony", "myjni", "parking", "autostrad", "uber", "bolt", "bilet", "pkp", "mpk", "oc/ac"),
    "rozrywka i wyjścia": ("restaurac", "trattori", "pizzeri", "bistro", "kawiarni", "cukierni", "pizz", "sushi", "burger", "ramen", "kino", "teatr", "koncert", "kregl", "kręgl", "wakacj", "hotel", "wycieczk", "bar ", "pub", "wolt", "pyszne", "glovo"),
    "ubrania": ("ubrani", "buty", "zara", "hm", "h&m", "reserved", "ccc", "decathlon", "kurtk", "spodni", "koszul"),
    "subskrypcje": ("netflix", "spotify", "youtube", "apple", "icloud", "google one", "amazon prime", "hbo", "max", "disney", "chatgpt", "openai", "abonament", "telefon", "orange", "play", "t-mobile", "plus"),
}


def _fold(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomp = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch))


def normalize_item_name(name: str) -> str:
    s = re.sub(r"\s+", " ", _fold(name)).strip()
    return re.sub(r"[^a-z0-9 ]+", "", s).strip()


def guess_shopping_category(name: str, explicit: str = "") -> str:
    exp = (explicit or "").strip().lower()
    if exp in SHOPPING_CATEGORIES:
        return exp
    hay = _fold(name)
    for cat, kws in _SHOPPING_CAT_KEYWORDS.items():
        if any(_fold(kw) in hay for kw in kws):
            return cat
    return "inne"


def guess_expense_category(title: str, merchant: str = "", explicit: str = "") -> str:
    exp = (explicit or "").strip().lower()
    if exp in EXPENSE_CATEGORIES:
        return exp
    hay = _fold(f"{merchant} {title}")
    for cat, kws in _EXPENSE_CAT_KEYWORDS.items():
        if any(_fold(kw) in hay for kw in kws):
            return cat
    return "inne"


def parse_decimal_amount(raw: Any, *, allow_negative: bool = False) -> Decimal:
    if isinstance(raw, Decimal):
        val = raw
    elif isinstance(raw, (int, float)):
        val = Decimal(str(raw))
    else:
        s = str(raw or "").strip()
        s = re.sub(r"(?:pln|zł|zl|eur|usd|€|\$)", "", s, flags=re.IGNORECASE).strip()
        s = s.replace("\u00a0", "").replace(" ", "")
        # Handle Polish comma decimals ("45,90" or "1.234,50")
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "," in s:
            s = s.replace(",", ".")
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        if not m:
            raise ValueError(f"Nieprawidłowa kwota: {raw!r}")
        val = Decimal(m.group(0))
    val = val.quantize(Decimal("0.01"))
    if allow_negative:
        if val == Decimal("0.00"):
            raise ValueError("Kwota wydatku/korekty nie może wynosić 0")
    elif val <= Decimal("0.00"):
        raise ValueError("Kwota wydatku musi być większa od 0")
    return val


def parse_optional_decimal_amount(raw: Any) -> Decimal | None:
    """Parse an optional expense amount: returns None for empty/variable values, else positive Decimal."""
    if raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip().lower()
        if not s or s in ("none", "null", "brak", "zmienna", "zmienne", "variable", "-", "—"):
            return None
    return parse_decimal_amount(raw)


def _matches_member_alias(folded_input: str, member_id: str, display_name: str) -> bool:
    mf = _fold(member_id)
    df = _fold(display_name)
    s = folded_input
    if s in (mf, df, f"dla {mf}", f"dla {df}") or s.startswith(mf + " ") or s.startswith(df + " "):
        return True
    # Match common Polish full-name / inflected forms only against configured household members
    stem = mf[:-2] if mf.endswith("ek") and len(mf) >= 5 else (mf[:-1] if mf.endswith(("a", "o")) and len(mf) >= 4 else mf)
    if len(stem) >= 4 and (s.startswith(stem) or s.startswith(f"dla {stem}")):
        return True
    if mf == "romek" and (s.startswith("romk") or s.startswith("roman") or s.startswith("dla rom")):
        return True
    return False


def normalize_payer(raw: Any, *, fallback: str = "") -> str:
    """Normalize payer (domownik) slug cleanly using dynamic HouseholdConfig."""
    hh = get_household_config()
    eff_fb = (fallback or "").strip().lower() or hh.primary_adult_id
    s = _fold(str(raw or "")).strip()
    if not s:
        return eff_fb
    for m in hh.adults:
        if _matches_member_alias(s, m.member_id, m.display_name):
            return m.member_id
    if s in ("household", "wspolne", "wspolne konto", "dom"):
        return eff_fb
    return re.sub(r"[^a-z0-9_.-]+", "_", s)[:40] or eff_fb


def _parse_nonneg_decimal(raw: Any) -> Decimal | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, Decimal):
        val = raw
    elif isinstance(raw, (int, float)):
        val = Decimal(str(raw))
    else:
        s = str(raw).strip()
        s = re.sub(r"(?:pln|zł|zl|eur|usd|gbp|chf|€|\$|%)", "", s, flags=re.IGNORECASE).strip()
        s = s.replace("\u00a0", "").replace(" ", "")
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "," in s:
            s = s.replace(",", ".")
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        if not m:
            return None
        val = Decimal(m.group(0))
    return val if val >= Decimal("0") else None


def normalize_payer_splits(
    raw_splits: Any,
    *,
    total_amount: Decimal | float | None = None,
    currency: str = "PLN",
    fallback_payer: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """Validate and normalize optional multi-payer splits (`percent` or `amount` mode).

    Returns `(lead_payer, normalized_splits)`:
    - Single payer (empty input or 1 positive payer) -> `(payer_id, [])`.
    - 2+ distinct payers -> `(largest_share_payer, [{payer, mode, pct, amount}, ...])`.
    """
    hh = get_household_config()
    eff_fb = normalize_payer(fallback_payer, fallback=hh.primary_adult_id)
    if raw_splits is None:
        return eff_fb, []
    parsed = raw_splits
    if isinstance(raw_splits, str):
        s = raw_splits.strip()
        if not s or s in ("[]", "null", "none"):
            return eff_fb, []
        try:
            parsed = json.loads(s)
        except Exception as exc:
            raise ValueError(f"Nieprawidłowy format podziału płatników: {exc}") from exc
    if not isinstance(parsed, (list, tuple)) or len(parsed) == 0:
        return eff_fb, []

    total_dec: Decimal | None = None
    if total_amount is not None:
        total_dec = (
            total_amount.quantize(Decimal("0.01"))
            if isinstance(total_amount, Decimal)
            else Decimal(str(total_amount)).quantize(Decimal("0.01"))
        )
        if total_dec <= Decimal("0.00"):
            total_dec = None

    raw_dicts = [it for it in parsed if isinstance(it, Mapping)]
    if not raw_dicts:
        return eff_fb, []

    has_amount_mode = any(
        str(it.get("mode") or "").strip().lower() in ("amount", "fixed", "kwota", "pln")
        for it in raw_dicts
    )
    has_pct_mode = any(
        str(it.get("mode") or "").strip().lower() in ("percent", "pct", "procent", "%")
        for it in raw_dicts
    )
    if has_amount_mode and not has_pct_mode:
        eff_mode = "amount"
    elif has_pct_mode:
        eff_mode = "percent"
    else:
        any_pct = any(it.get("pct") not in (None, "") or it.get("percent") not in (None, "") for it in raw_dicts)
        any_amt = any(it.get("amount") not in (None, "") for it in raw_dicts)
        eff_mode = "amount" if (any_amt and not any_pct) else "percent"

    if eff_mode == "amount" and total_dec is None:
        raise ValueError("Dla opłaty o zmiennej kwocie wybierz podział procentowy (%) zamiast kwotowego.")

    ordered_payers: list[str] = []
    acc_vals: dict[str, Decimal] = {}
    for it in raw_dicts:
        p_raw = it.get("payer") or it.get("paid_by") or it.get("id") or ""
        if not str(p_raw).strip():
            continue
        pid = normalize_payer(p_raw, fallback=eff_fb)
        if eff_mode == "percent":
            val = _parse_nonneg_decimal(it.get("pct") if it.get("pct") not in (None, "") else it.get("percent"))
        else:
            val = _parse_nonneg_decimal(it.get("amount"))
        if val is None or val <= Decimal("0"):
            continue
        if pid not in acc_vals:
            ordered_payers.append(pid)
            acc_vals[pid] = Decimal("0")
        acc_vals[pid] += val

    if not ordered_payers:
        raise ValueError("Podaj dodatnie udziały dla płatników (lub wyłącz podział płatności).")
    if len(ordered_payers) == 1:
        return ordered_payers[0], []

    out: list[dict[str, Any]] = []
    if eff_mode == "percent":
        pct_sum = sum(acc_vals.values(), Decimal("0"))
        if pct_sum < Decimal("99.5") or pct_sum > Decimal("100.5"):
            raise ValueError(f"Suma udziałów procentowych płatników musi wynosić 100% (podano {float(pct_sum):.1f}%).")
        norm_pcts: list[Decimal] = [
            (acc_vals[pid] * Decimal("100") / pct_sum).quantize(Decimal("0.01"))
            for pid in ordered_payers
        ]
        pct_diff = Decimal("100.00") - sum(norm_pcts, Decimal("0"))
        max_idx = max(range(len(norm_pcts)), key=lambda i: norm_pcts[i])
        norm_pcts[max_idx] = (norm_pcts[max_idx] + pct_diff).quantize(Decimal("0.01"))

        norm_amts: list[Decimal | None] = [None] * len(ordered_payers)
        if total_dec is not None:
            amts = [(total_dec * p / Decimal("100")).quantize(Decimal("0.01")) for p in norm_pcts]
            amt_diff = total_dec - sum(amts, Decimal("0"))
            amts[max_idx] = (amts[max_idx] + amt_diff).quantize(Decimal("0.01"))
            norm_amts = [a for a in amts]

        for pid, pct_d, amt_d in zip(ordered_payers, norm_pcts, norm_amts):
            out.append(
                {
                    "payer": pid,
                    "mode": "percent",
                    "pct": round(float(pct_d), 2),
                    "amount": round(float(amt_d), 2) if amt_d is not None else None,
                }
            )
    else:
        assert total_dec is not None
        norm_amts_d = [acc_vals[pid].quantize(Decimal("0.01")) for pid in ordered_payers]
        amt_sum = sum(norm_amts_d, Decimal("0"))
        amt_diff = total_dec - amt_sum
        if abs(amt_diff) > Decimal("0.02"):
            raise ValueError(
                f"Suma kwot płatników ({format_pln(amt_sum, currency)}) musi być równa kwocie wydatku ({format_pln(total_dec, currency)})."
            )
        max_idx = max(range(len(norm_amts_d)), key=lambda i: norm_amts_d[i])
        if amt_diff != Decimal("0.00"):
            norm_amts_d[max_idx] = (norm_amts_d[max_idx] + amt_diff).quantize(Decimal("0.01"))
        norm_pcts = [(a * Decimal("100") / total_dec).quantize(Decimal("0.01")) for a in norm_amts_d]
        pct_diff = Decimal("100.00") - sum(norm_pcts, Decimal("0"))
        norm_pcts[max_idx] = (norm_pcts[max_idx] + pct_diff).quantize(Decimal("0.01"))
        for pid, pct_d, amt_d in zip(ordered_payers, norm_pcts, norm_amts_d):
            out.append(
                {
                    "payer": pid,
                    "mode": "amount",
                    "pct": round(float(pct_d), 2),
                    "amount": round(float(amt_d), 2),
                }
            )

    lead_entry = max(out, key=lambda e: (float(e.get("pct") or 0.0), float(e.get("amount") or 0.0)))
    return str(lead_entry["payer"]), out


def recompute_payer_splits_for_amount(
    payer_splits: Sequence[Mapping[str, Any]] | None,
    *,
    new_amount: Decimal | float | None,
    currency: str = "PLN",
    fallback_payer: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """Recalculate stored payer splits cleanly when the expense amount changes or a recurring bill is logged."""
    hh = get_household_config()
    eff_fb = normalize_payer(fallback_payer, fallback=hh.primary_adult_id)
    splits = [dict(s) for s in (payer_splits or []) if isinstance(s, Mapping)]
    if len(splits) < 2:
        return eff_fb, []
    mode = str(splits[0].get("mode") or "percent").strip().lower()
    if new_amount is None:
        pct_input = [{"payer": s.get("payer"), "mode": "percent", "pct": s.get("pct")} for s in splits]
        return normalize_payer_splits(pct_input, total_amount=None, currency=currency, fallback_payer=eff_fb)
    new_dec = (
        new_amount.quantize(Decimal("0.01"))
        if isinstance(new_amount, Decimal)
        else Decimal(str(new_amount)).quantize(Decimal("0.01"))
    )
    if mode == "amount":
        old_sum = sum((Decimal(str(s.get("amount") or 0)).quantize(Decimal("0.01")) for s in splits), Decimal("0"))
        if abs(old_sum - new_dec) <= Decimal("0.02"):
            return normalize_payer_splits(splits, total_amount=new_dec, currency=currency, fallback_payer=eff_fb)
        _, pct_res = normalize_payer_splits(
            [{"payer": s.get("payer"), "mode": "percent", "pct": s.get("pct")} for s in splits],
            total_amount=new_dec,
            currency=currency,
            fallback_payer=eff_fb,
        )
        scaled = [{**e, "mode": "amount"} for e in pct_res]
        lead = max(scaled, key=lambda e: (float(e.get("pct") or 0.0), float(e.get("amount") or 0.0)))["payer"] if scaled else eff_fb
        return str(lead), scaled
    pct_input = [{"payer": s.get("payer"), "mode": "percent", "pct": s.get("pct")} for s in splits]
    return normalize_payer_splits(pct_input, total_amount=new_dec, currency=currency, fallback_payer=eff_fb)


def resolve_expense_payer_shares(expense: Mapping[str, Any]) -> list[tuple[str, float]]:
    """Return `[(payer_id, amount_float), ...]` summing accurately to `expense['amount']` (supports negative credit notes)."""
    hh = get_household_config()
    amt = round(float(expense.get("amount") or 0.0), 2)
    splits = expense.get("payer_splits")
    if isinstance(splits, list) and len(splits) >= 2 and amt != 0:
        raw_shares: list[tuple[str, float]] = []
        for s in splits:
            if not isinstance(s, Mapping):
                continue
            pid = str(s.get("payer") or "").strip().lower()
            if not pid:
                continue
            if amt > 0 and s.get("amount") is not None:
                val = round(float(s["amount"]), 2)
            elif s.get("pct") is not None:
                val = round(amt * float(s["pct"]) / 100.0, 2)
            elif s.get("amount") is not None:
                val = round(float(s["amount"]), 2)
            else:
                continue
            if (amt > 0 and val > 0) or (amt < 0 and val < 0):
                raw_shares.append((pid, val))
        if len(raw_shares) >= 2:
            total_s = round(sum(v for _, v in raw_shares), 2)
            if total_s != 0:
                if abs(total_s - amt) > 0.02:
                    raw_shares = [(pid, round(amt * (v / total_s), 2)) for pid, v in raw_shares]
                    total_s = round(sum(v for _, v in raw_shares), 2)
                diff = round(amt - total_s, 2)
                if abs(diff) >= 0.01:
                    max_i = max(range(len(raw_shares)), key=lambda i: abs(raw_shares[i][1]))
                    p_i, v_i = raw_shares[max_i]
                    raw_shares[max_i] = (p_i, round(v_i + diff, 2))
                return raw_shares
    pb = str(expense.get("paid_by") or hh.primary_adult_id).strip().lower()
    return [(pb, amt)]


def format_payer_splits_label(
    paid_by: str,
    payer_splits: Sequence[Mapping[str, Any]] | None,
    *,
    currency: str = "PLN",
    include_amounts: bool = False,
) -> str:
    """Format a compact or detailed human-readable label for single or split payers."""
    hh = get_household_config()
    splits = [s for s in (payer_splits or []) if isinstance(s, Mapping) and s.get("payer")]
    if len(splits) < 2:
        return hh.display_name(paid_by or hh.primary_adult_id)
    mode = str(splits[0].get("mode") or "percent").strip().lower()
    parts: list[str] = []
    for s in splits:
        name = hh.display_name(str(s.get("payer") or ""))
        pct = s.get("pct")
        amt = s.get("amount")
        pct_s = f"{int(round(float(pct)))}%" if (pct is not None and abs(float(pct) - round(float(pct))) < 0.05) else (f"{float(pct):.1f}%".replace(".", ",") if pct is not None else "")
        if include_amounts:
            if pct_s and amt is not None:
                parts.append(f"{name} {pct_s} ({format_pln(amt, currency)})")
            elif amt is not None:
                parts.append(f"{name} {format_pln(amt, currency)}")
            elif pct_s:
                parts.append(f"{name} {pct_s}")
            else:
                parts.append(name)
        elif mode == "amount" and amt is not None:
            parts.append(f"{name} {format_pln(amt, currency)}")
        elif pct_s:
            parts.append(f"{name} {pct_s}")
        else:
            parts.append(name)
    return " / ".join(parts) if not include_amounts else " + ".join(parts)


def normalize_beneficiary(
    raw: Any,
    *,
    scope: str = "HOUSEHOLD",
    category: str = "",
    title: str = "",
    merchant: str = "",
) -> str:
    """Normalize who/what an expense concerns (`wspolne`, `dom`, `<member_id>`, or person slug)."""
    hh = get_household_config()
    s = _fold(str(raw or "")).strip()
    if s:
        if s in ("wspolne", "wspolny", "wspolna", "oboje", "razem", "rodzina", "rodzinne", "household", "shared", "both"):
            return "wspolne"
        if s in ("dom", "mieszkanie", "oplaty", "rachunki", "home", "house"):
            return "dom"
        for m in hh.members:
            if _matches_member_alias(s, m.member_id, m.display_name):
                return m.member_id
        if s in ("dziecko", "synek", "corka", "przedszkole") and hh.child_ids:
            return hh.child_ids[0]
        return re.sub(r"[^a-z0-9_.-]+", "_", s)[:40] or "wspolne"

    # Smart auto-inference when omitted
    priv_owner = parse_private_scope_owner(scope)
    if priv_owner:
        return priv_owner
    hay = _fold(f"{category} {title} {merchant}")
    if hh.child_ids:
        first_child = hh.child_ids[0]
        if category == "przedszkole i dziecko" or any(k in hay for k in (_fold(first_child), "przedszkol", "maple bear", "smyk")):
            return first_child
    if category == "dom i rachunki" or any(k in hay for k in ("czynsz", "prad", "gaz", "woda", "internet", "swiatlowod", "ubezpieczen", "kredyt", "hipotek", "remont")):
        return "dom"
    return "wspolne"


def beneficiary_label(val: str) -> str:
    v = (val or "wspolne").strip().lower()
    hh_labels = get_household_config().beneficiary_labels()
    if v in hh_labels:
        return hh_labels[v]
    return BENEFICIARY_LABELS.get(v, v[:1].upper() + v[1:] if v else "Wspólne")


def parse_date_safe(raw: Any, default: dt.date | None = None) -> dt.date:
    if isinstance(raw, dt.datetime):
        return raw.date()
    if isinstance(raw, dt.date):
        return raw
    s = str(raw or "").strip()
    if not s:
        return default or dt.date.today()
    m_iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
    m_pl = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s)
    if m_pl:
        return dt.date(int(m_pl.group(3)), int(m_pl.group(2)), int(m_pl.group(1)))
    return default or dt.date.today()


def normalize_scope(scope: str | None, *, private: bool = False, requester_id: str = "") -> str:
    hh = get_household_config()
    sc = (scope or "").strip()
    if sc in hh.valid_scopes or is_valid_scope_syntax(sc):
        return sc
    if private:
        req = (requester_id or "").strip().lower()
        return f"PRIVATE:{req}" if req in hh.adult_ids else f"PRIVATE:{hh.primary_adult_id}"
    return "HOUSEHOLD"


def advance_due_date(
    current: dt.date,
    cadence: str,
    *,
    interval_count: int = 1,
    day_of_month: int | None = None,
) -> dt.date:
    """Compute the next due date for a recurring expense (handles 29-31 day months & 'once' bills cleanly)."""
    n = max(1, int(interval_count or 1))
    cad = (cadence or "monthly").strip().lower()
    if cad == "once":
        return current
    if cad == "daily":
        return current + dt.timedelta(days=n)
    if cad == "weekly":
        return current + dt.timedelta(weeks=n)
    months_add = 1 * n if cad == "monthly" else (3 * n if cad == "quarterly" else 12 * n)
    total_m = (current.year * 12 + (current.month - 1)) + months_add
    ny, nm = divmod(total_m, 12)
    nm += 1
    target_day = int(day_of_month) if day_of_month else current.day
    last_day = calendar.monthrange(ny, nm)[1]
    return dt.date(ny, nm, min(max(1, target_day), last_day))


def iter_recurring_dates_in_range(
    anchor_date: dt.date,
    cadence: str,
    *,
    interval_count: int = 1,
    day_of_month: int | None = None,
    date_from: dt.date,
    date_to: dt.date,
    max_items: int = 400,
) -> list[dt.date]:
    """Generate all scheduled occurrence dates for a recurring rule within `[date_from, date_to]` inclusive."""
    if date_from > date_to:
        return []
    cad = (cadence or "monthly").strip().lower()
    if cad == "once":
        return [anchor_date] if (date_from <= anchor_date <= date_to) else []
    n = max(1, int(interval_count or 1))
    out: list[dt.date] = []
    if cad in ("daily", "weekly"):
        step = dt.timedelta(days=n if cad == "daily" else 7 * n)
        step_days = step.days
        cur = anchor_date
        if cur > date_from:
            back = ((cur - date_from).days // step_days) + 1
            cur = cur - dt.timedelta(days=back * step_days)
        while cur < date_from:
            cur += step
        while cur <= date_to and len(out) < max_items:
            out.append(cur)
            cur += step
        return out

    months_step = 1 * n if cad == "monthly" else (3 * n if cad == "quarterly" else 12 * n)
    target_day = int(day_of_month) if day_of_month else anchor_date.day

    def _date_for_m(m_idx: int) -> dt.date:
        y, m0 = divmod(m_idx, 12)
        m = m0 + 1
        ld = calendar.monthrange(y, m)[1]
        return dt.date(y, m, min(max(1, target_day), ld))

    am = anchor_date.year * 12 + (anchor_date.month - 1)
    fm = date_from.year * 12 + (date_from.month - 1)
    if am > fm:
        steps_back = ((am - fm) // months_step) + 1
        cur_m = am - steps_back * months_step
    else:
        steps_fwd = (fm - am) // months_step
        cur_m = am + steps_fwd * months_step
    while _date_for_m(cur_m) < date_from:
        cur_m += months_step
    while len(out) < max_items:
        d = _date_for_m(cur_m)
        if d > date_to:
            break
        out.append(d)
        cur_m += months_step
    return out


def monthly_equivalent(amount: float | None, cadence: str, interval_count: int = 1) -> float | None:
    """Normalize a recurring expense amount to its approximate monthly equivalent (None when variable or one-time)."""
    if amount is None:
        return None
    n = max(1, int(interval_count or 1))
    cad = (cadence or "monthly").strip().lower()
    if cad == "once":
        return None
    if cad == "daily":
        return (amount * 30.4375) / n
    if cad == "weekly":
        return (amount * 4.345) / n
    if cad == "quarterly":
        return amount / (3.0 * n)
    if cad == "yearly":
        return amount / (12.0 * n)
    return amount / n


def normalize_amount_history(raw_history: Any) -> list[dict[str, Any]]:
    """Normalize recurring fixed-fee rate history entries `[{effective_from, amount, note}]`, sorted ascending by date."""
    if isinstance(raw_history, str):
        try:
            raw_history = json.loads(raw_history)
        except Exception:
            return []
    if not isinstance(raw_history, (list, tuple)):
        return []
    by_date: dict[str, dict[str, Any]] = {}
    for item in raw_history:
        if not isinstance(item, Mapping):
            continue
        raw_d = item.get("effective_from") or item.get("from") or item.get("date")
        if not raw_d:
            continue
        try:
            d_iso = parse_date_safe(raw_d).isoformat()
        except Exception:
            continue
        try:
            dec = parse_optional_decimal_amount(item.get("amount"))
        except ValueError:
            continue
        if dec is None:
            continue
        note = str(item.get("note") or "").strip()[:140]
        by_date[d_iso] = {
            "effective_from": d_iso,
            "amount": round(float(dec), 2),
            "note": note,
        }
    return [by_date[k] for k in sorted(by_date.keys())]


def resolve_recurring_amount_for_date(
    raw_amount: Any,
    amount_history: Any,
    target_date: Any,
) -> Decimal | None:
    """Resolve the fixed recurring bill amount effective on `target_date`.

    Variable-amount rules (`raw_amount is None`) always return `None`.
    Never affects already-booked `expenses` rows — used solely when logging/materializing/backfilling new entries.
    """
    base_dec = parse_optional_decimal_amount(raw_amount) if not isinstance(raw_amount, Decimal) else raw_amount
    if base_dec is None:
        return None
    hist = normalize_amount_history(amount_history)
    if not hist:
        return base_dec.quantize(Decimal("0.01"))
    td_iso = parse_date_safe(target_date).isoformat()
    chosen: dict[str, Any] | None = None
    for entry in hist:
        if entry["effective_from"] <= td_iso:
            chosen = entry
        else:
            break
    if chosen is not None:
        return Decimal(str(chosen["amount"])).quantize(Decimal("0.01"))
    return Decimal(str(hist[0]["amount"])).quantize(Decimal("0.01"))


def effective_current_and_next_rate(
    raw_amount: Any,
    amount_history: Any,
    *,
    today: dt.date | None = None,
) -> tuple[Decimal | None, dict[str, Any] | None]:
    """Return `(current_effective_amount_today, next_scheduled_rate_change_or_None)`."""
    base_dec = parse_optional_decimal_amount(raw_amount) if not isinstance(raw_amount, Decimal) else raw_amount
    if base_dec is None:
        return None, None
    hist = normalize_amount_history(amount_history)
    if not hist:
        return base_dec.quantize(Decimal("0.01")), None
    ref_iso = (today or dt.date.today()).isoformat()
    past_or_cur = [e for e in hist if e["effective_from"] <= ref_iso]
    future = [e for e in hist if e["effective_from"] > ref_iso]
    cur_amt = Decimal(str(past_or_cur[-1]["amount"])).quantize(Decimal("0.01")) if past_or_cur else base_dec.quantize(Decimal("0.01"))
    next_chg: dict[str, Any] | None = None
    for f_entry in future:
        f_dec = Decimal(str(f_entry["amount"])).quantize(Decimal("0.01"))
        if f_dec != cur_amt:
            next_chg = dict(f_entry)
            break
    return cur_amt, next_chg


def record_recurring_amount_change(
    existing_history: Any,
    *,
    old_amount: Decimal | None,
    new_amount: Decimal,
    effective_from: Any,
    baseline_date: Any,
    note: str = "",
) -> list[dict[str, Any]]:
    """Append/upsert a fixed-amount change into `amount_history_json`, seeding the prior baseline rate if empty."""
    hist = normalize_amount_history(existing_history)
    eff_d = parse_date_safe(effective_from, default=dt.date.today())
    base_d = parse_date_safe(baseline_date, default=eff_d)
    if not hist and old_amount is not None and old_amount != new_amount:
        seed_d = base_d if base_d < eff_d else (eff_d - dt.timedelta(days=1))
        hist.append(
            {
                "effective_from": seed_d.isoformat(),
                "amount": round(float(old_amount), 2),
                "note": "Poprzednia stawka",
            }
        )
    hist.append(
        {
            "effective_from": eff_d.isoformat(),
            "amount": round(float(new_amount), 2),
            "note": str(note or "").strip()[:140],
        }
    )
    return normalize_amount_history(hist)


def normalize_expense_section(
    raw: Any = "",
    *,
    source: str = "",
    recurring_id: int | None = None,
    vehicle_id: int | None = None,
    vehicle_expense_type: str = "",
) -> str:
    s = _fold(str(raw or "")).strip()
    if s in EXPENSE_SECTIONS:
        return s
    if s in ("zakupy", "zakup", "single", "paragon", "paragony", "shopping", "purchase"):
        return "purchases"
    if s in ("oplaty", "oplata", "rachunki", "rachunek", "recurring", "bill", "subscription", "subskrypcje"):
        return "bills"
    if s in ("pojazdy", "pojazd", "auto", "samochod", "motocykl", "moto", "vehicle", "car", "motorcycle"):
        return "vehicles"
    if vehicle_id is not None or (vehicle_expense_type or "").strip():
        return "vehicles"
    src_l = (source or "").strip().lower()
    if recurring_id is not None or src_l in ("recurring", "bill", "bill_onetime", "eparagon_myorlen"):
        return "bills"
    if src_l == "vehicle":
        return "vehicles"
    return "purchases"


def normalize_document_type(
    raw: Any = "",
    *,
    source: str = "",
    receipt_asset_uri: str | None = None,
) -> str:
    s = _fold(str(raw or "")).strip().replace("-", "_").replace(" ", "_")
    if s in DOCUMENT_TYPES:
        return s
    alias_map = {
        "paragon": "receipt",
        "e_paragon": "ereceipt",
        "eparagon": "ereceipt",
        "faktura": "invoice",
        "faktura_vat": "invoice",
        "fv": "invoice",
        "potwierdzenie": "payment_confirmation",
        "potwierdzenie_platnosci": "payment_confirmation",
        "potwierdzenie_przelewu": "payment_confirmation",
        "przelew": "payment_confirmation",
        "transfer": "payment_confirmation",
        "rachunek": "bill",
        "oplata": "bill",
        "polisa": "policy",
        "insurance": "policy",
        "ubezpieczenie": "policy",
        "vehicle_service": "invoice",
        "reczny": "manual",
    }
    if s in alias_map:
        return alias_map[s]
    src_l = (source or "").strip().lower()
    if src_l.startswith("eparagon_"):
        return "ereceipt"
    if src_l == "receipt":
        return "receipt"
    if src_l == "invoice":
        return "invoice"
    if src_l == "payment_confirmation":
        return "payment_confirmation"
    if src_l in ("recurring", "bill", "bill_onetime"):
        return "bill"
    if receipt_asset_uri:
        return "receipt"
    return "manual"


def normalize_vehicle_expense_type(raw: Any = "") -> str:
    s = _fold(str(raw or "")).strip().replace("-", "_").replace(" ", "_")
    if not s:
        return ""
    if s in VEHICLE_EXPENSE_TYPES:
        return s
    alias = {
        "paliwo": "fuel",
        "tankowanie": "fuel",
        "ladowanie": "fuel",
        "serwis": "service",
        "naprawa": "service",
        "mechanik": "service",
        "warsztat": "service",
        "ubezpieczenie": "insurance",
        "oc": "insurance",
        "ac": "insurance",
        "oc_ac": "insurance",
        "polisa": "insurance",
        "przeglad": "inspection",
        "badanie_techniczne": "inspection",
        "skp": "inspection",
        "opony": "tires",
        "wulkanizacja": "tires",
        "czesci": "parts",
        "akcesoria": "parts",
        "myjnia": "wash",
        "detailing": "wash",
        "autostrada": "tolls",
        "autostrady": "tolls",
        "parking": "tolls",
        "winieta": "tolls",
        "podatek": "tax_fees",
        "rejestracja": "tax_fees",
        "inne": "other",
    }
    return alias.get(s, "other")


def _clean_plate(val: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(val or "").upper())


def classify_scanned_document(
    parsed: Mapping[str, Any] | None,
    *,
    filename: str = "",
    vehicles: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Automatically classify a scanned receipt/invoice/payment confirmation/policy into section, doc type & vehicle.

    Combines structured hints from Gemini Vision OCR (when present) with deterministic Polish heuristics
    so local Gemma-4-12B scans are auto-categorized just as reliably.
    """
    p = dict(parsed or {})
    merchant = str(p.get("merchant") or p.get("store") or "").strip()
    items = p.get("items") if isinstance(p.get("items"), list) else []
    items_txt = " ".join(str(it.get("name") or it.get("raw_name") or "") for it in items[:20] if isinstance(it, dict))
    doc_num = str(p.get("document_number") or p.get("invoice_number") or "").strip()[:80]
    due_date = str(p.get("due_date") or "").strip()[:10] or None
    valid_until = str(p.get("valid_until") or "").strip()[:10] or None
    plate_raw = str(p.get("license_plate") or "").strip().upper()[:24]
    ai_section = str(p.get("expense_section") or "").strip().lower()
    ai_doc_type = str(p.get("document_type") or "").strip().lower()
    ai_veh_type = normalize_vehicle_expense_type(p.get("vehicle_expense_type") or "")
    ai_cat = str(p.get("category") or "").strip().lower()
    ai_rec_hint = bool(p.get("is_recurring_hint", False))
    ai_cadence = str(p.get("suggested_cadence") or "").strip().lower()
    if ai_cadence not in RECURRING_CADENCES:
        ai_cadence = ""

    hay = _fold(f"{merchant} {items_txt} {doc_num} {filename} {p.get('title') or ''} {p.get('vehicle_hint') or ''}")

    # 1. Detect fuel liters & odometer from OCR or line items
    fuel_liters: float | None = None
    if p.get("fuel_liters") not in (None, ""):
        try:
            fl = float(p["fuel_liters"])
            if 0.1 <= fl <= 500.0:
                fuel_liters = round(fl, 3)
        except (TypeError, ValueError):
            pass
    odometer_km: int | None = None
    if p.get("odometer_km") not in (None, ""):
        try:
            okm = int(float(p["odometer_km"]))
            if 0 < okm <= 2_500_000:
                odometer_km = okm
        except (TypeError, ValueError):
            pass

    # 2. Match against known household vehicles (by license plate or make+model/name)
    matched_vehicle_id: int | None = None
    matched_vehicle_name: str | None = None
    plate_clean = _clean_plate(plate_raw)
    hay_upper_alnum = _clean_plate(f"{merchant} {items_txt} {doc_num} {filename} {p.get('vehicle_hint') or ''} {plate_raw}")
    veh_list = list(vehicles or [])
    for v in veh_list:
        vp = _clean_plate(str(v.get("license_plate") or ""))
        if vp and len(vp) >= 4 and (vp == plate_clean or vp in hay_upper_alnum):
            matched_vehicle_id = int(v["vehicle_id"])
            matched_vehicle_name = str(v.get("name") or "")
            if not plate_raw:
                plate_raw = str(v.get("license_plate") or "").upper()
            break
    if matched_vehicle_id is None:
        for v in veh_list:
            v_name = _fold(str(v.get("name") or ""))
            v_mm = _fold(f"{v.get('make') or ''} {v.get('model') or ''}").strip()
            v_model = _fold(str(v.get("model") or "")).strip()
            if (len(v_name) >= 4 and v_name in hay) or (len(v_mm) >= 5 and v_mm in hay) or (len(v_model) >= 4 and re.search(rf"\b{re.escape(v_model)}\b", hay)):
                matched_vehicle_id = int(v["vehicle_id"])
                matched_vehicle_name = str(v.get("name") or "")
                break

    # 3. Heuristic detection for Vehicle expenses
    fuel_kws = (
        "orlen", "bp ", " bp", "shell", "circle k", "moya", "amic", "lotos", "mol ", "avia",
        "stacja paliw", "stacja benzynowa", "tankowanie", "paliwo", "benzyna", "olej napedowy",
        "verva", "v-power", "efect", "pb95", "pb98", "pb 95", "pb 98", "e10", "b7", "lpg",
        "supercharger", "greenway", "ionity", "orlen charge",
    )
    ins_kws = (
        "pzu", "warta", "ergo hestia", "allianz", "link4", "generali", "uniqa", "compensa",
        "wiener", "trasti", "beesafe", "polisa", "ubezpieczenie", "autocasco", "oc/ac", "oc + ac",
    )
    veh_context_kws = (
        "samochod", "motocykl", "pojazd", "auto ", "autocasco", "oc/ac", "nr rej", "vin",
        "warsztat", "mechanik", "serwis samochod", "serwis motocykl", "aso ", "wulkanizac",
        "opony", "oponeo", "inter cars", "iparts", "autodoc", "larsson", "4ride", "motul",
        "stacja kontroli", "badanie techniczne", "przeglad techniczny", "myjnia", "car wash",
        "klocki hamulc", "wymiana oleju", "filtr oleju", "rozrzad", "wycieraczk", "akumulator",
        "autostrad", "autopay", "e-toll", "etoll", "winiet", "amberone", "stalexport",
    )
    bill_kws = (
        "pge", "tauron", "enea", "energa", "e.on", "innogy", "pgnig", "veolia", "mpwik",
        "wodociag", "cieplown", "spoldzielni", "wspolnota mieszkaniowa", "czynsz", "fundusz remontowy",
        "wywoz smieci", "odpady komunalne", "podatek od nieruchomosci", "urzad skarbowy",
        "urzad miasta", "oplata skarbowa", "zus", "przedszkol", "zlobek", "czesne", "maple bear",
        "orange", "play", "t-mobile", "polkomtel", "vectra", "upc", "netia", "inea", "toya",
        "swiatlowod", "internet", "netflix", "spotify", "disney", "apple.com/bill", "icloud",
        "google one", "amazon prime", "hbo", "canal+", "polsat box", "rata kredytu", "hipotek",
        "energia elektryczna", "paliwo gazowe", "abonament",
    )

    veh_exp_type = ai_veh_type
    reason_parts: list[str] = []

    if not veh_exp_type:
        if any(k in hay for k in fuel_kws):
            veh_exp_type = "fuel"
        elif any(k in hay for k in ("stacja kontroli", "skp", "badanie techniczne", "przeglad techniczny")):
            veh_exp_type = "inspection"
        elif any(k in hay for k in ins_kws) and (matched_vehicle_id is not None or any(k in hay for k in ("oc", "ac", "autocasco", "pojazd", "samochod", "motocykl", "nr rej", "vin"))):
            veh_exp_type = "insurance"
        elif any(k in hay for k in ("wulkanizac", "opony", "oponeo", "wymiana opon")):
            veh_exp_type = "tires"
        elif any(k in hay for k in ("myjnia", "car wash", "detailing")):
            veh_exp_type = "wash"
        elif any(k in hay for k in ("autostrad", "autopay", "e-toll", "etoll", "winiet", "amberone", "stalexport", "strefa platnego parkowania")):
            veh_exp_type = "tolls"
        elif any(k in hay for k in ("inter cars", "iparts", "autodoc", "larsson", "4ride", "motul", "klocki hamulc", "filtr oleju", "wycieraczk", "akumulator")):
            veh_exp_type = "parts"
        elif any(k in hay for k in ("warsztat", "mechanik", "serwis samochod", "serwis motocykl", "aso ", "wymiana oleju", "rozrzad", "przeglad okresowy")):
            veh_exp_type = "service"

    # Extract fuel liters from fuel receipt items if not provided by AI directly
    if veh_exp_type == "fuel" and fuel_liters is None:
        fuel_item_kws = ("pb", "on ", " on", "diesel", "verva", "v-power", "efecta", "lpg", "benzyna", "olej nap", "paliw", "e10", "b7", "miles", "ultimate")
        for it in items:
            if not isinstance(it, dict):
                continue
            nm = _fold(str(it.get("name") or it.get("raw_name") or ""))
            u = _fold(str(it.get("unit") or ""))
            q = it.get("quantity")
            if q is not None and (u in ("l", "litr", "litry") or any(fk in nm for fk in fuel_item_kws)):
                try:
                    qv = float(q)
                    if 0.5 <= qv <= 250.0:
                        fuel_liters = round((fuel_liters or 0.0) + qv, 3)
                except (TypeError, ValueError):
                    pass

    # 4. Decide target expense_section
    is_bill_match = any(k in hay for k in bill_kws)
    is_veh_match = bool(veh_exp_type) or matched_vehicle_id is not None or any(k in hay for k in veh_context_kws)

    if ai_section in EXPENSE_SECTIONS:
        section = ai_section
        confidence = 0.92
        reason_parts.append("klasyfikacja AI")
    elif is_veh_match:
        section = "vehicles"
        confidence = 0.90 if (veh_exp_type or matched_vehicle_id) else 0.78
        reason_parts.append(f"wykryto koszt pojazdu ({VEHICLE_EXPENSE_TYPE_LABELS.get(veh_exp_type or 'other', 'pojazd')})")
    elif is_bill_match or ai_doc_type == "bill" or ai_rec_hint:
        section = "bills"
        confidence = 0.88
        reason_parts.append("wykryto opłatę / rachunek / subskrypcję")
    else:
        section = "purchases"
        confidence = 0.85
        reason_parts.append("zakupy / paragon / wydatek")

    # Override AI section if strong deterministic signal disagrees (e.g. fuel receipt marked as purchases)
    if section == "purchases" and veh_exp_type in ("fuel", "inspection", "insurance", "service", "tires"):
        section = "vehicles"
        reason_parts.append(f"rozpoznano {VEHICLE_EXPENSE_TYPE_LABELS.get(veh_exp_type, veh_exp_type)}")
    if section == "vehicles" and not veh_exp_type:
        veh_exp_type = "other"

    # Auto-pick single active vehicle only as suggestion when section == vehicles and no plate matched
    if section == "vehicles" and matched_vehicle_id is None and len(veh_list) == 1:
        matched_vehicle_id = int(veh_list[0]["vehicle_id"])
        matched_vehicle_name = str(veh_list[0].get("name") or "")

    # 5. Decide document_type
    if ai_doc_type in ("receipt", "ereceipt", "invoice", "payment_confirmation", "bill", "policy", "vehicle_service"):
        doc_type = normalize_document_type(ai_doc_type)
    elif veh_exp_type == "insurance" or any(k in hay for k in ("polisa", "ubezpieczenie oc", "autocasco")):
        doc_type = "policy"
    elif any(k in hay for k in ("potwierdzenie przelewu", "potwierdzenie platnosci", "potwierdzenie transakcji", "potwierdzenie wykonania", "zrealizowano przelew", "mbank", "ing bank", "pko bp", "santander", "bank millennium", "alior bank", "revolut")):
        doc_type = "payment_confirmation"
    elif doc_num or any(k in hay for k in ("faktura", "fv/", "fv ", "fvat", "proforma", "nip nabywcy", "nabywca", "sprzedawca")) or _fold(filename).endswith(".pdf"):
        doc_type = "invoice" if not (section == "bills" and "rachunek" in hay) else "bill"
    elif section == "bills":
        doc_type = "bill"
    else:
        doc_type = "receipt"

    # 6. Map document_type + section to canonical source
    if doc_type == "invoice":
        source = "invoice"
    elif doc_type == "payment_confirmation":
        source = "payment_confirmation"
    elif section == "bills" and doc_type == "bill":
        source = "bill"
    elif section == "vehicles" and doc_type == "policy":
        source = "invoice"
    else:
        source = "receipt"

    # 7. Category & recurring hint
    if section == "vehicles":
        eff_cat = "transport i auto"
    elif ai_cat in EXPENSE_CATEGORIES:
        eff_cat = ai_cat
    else:
        eff_cat = guess_expense_category(f"{merchant} {items_txt}", merchant, "")

    is_recurring_hint = ai_rec_hint or (section == "bills" and any(k in hay for k in (
        "czynsz", "prad", "energia", "gaz", "pgnig", "pge", "tauron", "enea", "energa", "internet",
        "swiatlowod", "orange", "play", "t-mobile", "vectra", "netia", "netflix", "spotify",
        "przedszkol", "czesne", "abonament", "fundusz remontowy", "kredyt",
    ))) or (veh_exp_type in ("insurance", "inspection"))
    if not ai_cadence and is_recurring_hint:
        ai_cadence = "yearly" if veh_exp_type in ("insurance", "inspection") else "monthly"

    if matched_vehicle_name:
        reason_parts.append(f"pojazd: {matched_vehicle_name}")
    if fuel_liters:
        reason_parts.append(f"{fuel_liters:.2f} L")
    if doc_num:
        reason_parts.append(f"nr {doc_num}")

    return {
        "expense_section": section,
        "section_label": EXPENSE_SECTION_LABELS.get(section, section),
        "document_type": doc_type,
        "document_type_label": DOCUMENT_TYPE_LABELS.get(doc_type, doc_type),
        "source": source,
        "category": eff_cat,
        "vehicle_id": matched_vehicle_id,
        "vehicle_name": matched_vehicle_name,
        "vehicle_expense_type": veh_exp_type or None,
        "vehicle_expense_type_label": VEHICLE_EXPENSE_TYPE_LABELS.get(veh_exp_type, "") if veh_exp_type else None,
        "fuel_liters": fuel_liters,
        "odometer_km": odometer_km,
        "license_plate": plate_raw or None,
        "valid_until": valid_until,
        "document_number": doc_num,
        "due_date": due_date,
        "is_recurring_hint": bool(is_recurring_hint),
        "suggested_cadence": ai_cadence or None,
        "confidence": round(confidence, 2),
        "reason": " • ".join(reason_parts),
    }


def format_pln(amount: float | Decimal | None, currency: str = "PLN") -> str:
    if amount is None:
        return "kwota zmienna"
    cur = (currency or "PLN").strip().upper()
    s = f"{float(amount):,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} zł" if cur == "PLN" else f"{s} {cur}"


# ---------------------------------------------------------------------------
# 1. ShoppingListManager (Dedicated Table + `memory_l3` category='shopping')
# ---------------------------------------------------------------------------


class ShoppingListManager:
    """Manages structured household/private shopping items + dedicated `memory_l3` category='shopping'."""

    def __init__(self, pg: Any, *, on_changed: Callable[[], None] | None = None) -> None:
        self.pg = pg
        self.on_changed = on_changed

    def _notify_changed(self) -> None:
        if self.on_changed is not None:
            try:
                self.on_changed()
            except Exception:
                pass

    def _sync_l3_shopping_fact(
        self,
        cur: Any,
        *,
        item_id: int,
        name: str,
        quantity: str,
        store: str,
        category: str,
        scope: str,
        status: str,
        priority: str,
        added_by: str,
        l3_fact_id: int | None,
    ) -> int | None:
        """Keep a matching `memory_l3` record under dedicated category='shopping' (tag 'shopping_list')."""
        qty_s = f" ({quantity})" if quantity else ""
        store_s = f" [{store}]" if store else ""
        urg_s = " [PILNE]" if priority == "urgent" else ""
        if status == "open":
            content = f"Lista zakupów: {name}{qty_s}{store_s}{urg_s} — kategoria: {category}"
            expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=45)
        elif status == "bought":
            content = f"Kupiono z listy zakupów: {name}{qty_s}{store_s}"
            expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=14)
        else:
            # Dismissed -> remove linked L3 fact cleanly so it doesn't clutter memory
            if l3_fact_id:
                try:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s AND category = 'shopping'", (int(l3_fact_id),))
                except Exception:
                    pass
            return None

        owner_id = scope.split(":", 1)[1] if scope.startswith("PRIVATE:") else (added_by or "przemek")
        try:
            cur.execute("SAVEPOINT sp_l3_shop")
            if l3_fact_id:
                cur.execute(
                    """
                    UPDATE memory_l3
                    SET content = %s,
                        scope = %s,
                        owner_id = %s,
                        category = 'shopping',
                        expires_at = %s,
                        confirmed = TRUE
                    WHERE fact_id = %s
                    RETURNING fact_id
                    """,
                    (content, scope, owner_id, expires, int(l3_fact_id)),
                )
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT sp_l3_shop")
                if row:
                    return int(row[0])
                cur.execute("SAVEPOINT sp_l3_shop")
            cur.execute(
                """
                INSERT INTO memory_l3 (
                    scope, owner_id, category, content, source, confirmed,
                    source_occurred_at, fact_date, fact_date_source, expires_at
                )
                VALUES (%s, %s, 'shopping', %s, 'shopping_list', TRUE, NOW(), CURRENT_DATE, 'source', %s)
                RETURNING fact_id
                """,
                (scope, owner_id, content, expires),
            )
            row = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT sp_l3_shop")
            return int(row[0]) if row else None
        except Exception as exc:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT sp_l3_shop")
            except Exception:
                pass
            log.warning("L3 shopping fact sync skipped for item #%s: %s", item_id, exc)
            return l3_fact_id

    @staticmethod
    def _row_to_dict(r: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "item_id": int(r[0]),
            "name": str(r[1]),
            "norm_name": str(r[2]),
            "quantity": str(r[3] or ""),
            "unit": str(r[4] or ""),
            "category": str(r[5] or "inne"),
            "store": str(r[6] or ""),
            "scope": str(r[7] or "HOUSEHOLD"),
            "status": str(r[8] or "open"),
            "priority": str(r[9] or "normal"),
            "estimated_price": float(r[10]) if r[10] is not None else None,
            "currency": str(r[11] or "PLN"),
            "added_by": str(r[12] or "przemek"),
            "source": str(r[13] or "manual"),
            "note": str(r[14] or ""),
            "l3_fact_id": int(r[15]) if r[15] is not None else None,
            "created_at": r[16].isoformat() if r[16] else None,
            "bought_at": r[17].isoformat() if r[17] else None,
            "updated_at": r[18].isoformat() if r[18] else None,
        }

    def add_item(
        self,
        name: str,
        *,
        quantity: str = "",
        unit: str = "",
        category: str = "",
        store: str = "",
        scope: str | None = None,
        private: bool = False,
        priority: str = "normal",
        estimated_price: Any = None,
        currency: str = "PLN",
        added_by: str = "przemek",
        source: str = "manual",
        note: str = "",
    ) -> dict[str, Any]:
        clean_name = re.sub(r"\s+", " ", str(name or "").strip())
        if not clean_name:
            raise ValueError("Podaj nazwę produktu do dodania na listę zakupów")
        norm = normalize_item_name(clean_name)
        eff_scope = normalize_scope(scope, private=private, requester_id=added_by)
        eff_cat = guess_shopping_category(clean_name, category)
        eff_store = str(store or "").strip()[:60]
        eff_qty = str(quantity or "").strip()[:40]
        eff_unit = str(unit or "").strip()[:24]
        eff_prio = "urgent" if str(priority or "").strip().lower() in ("urgent", "high", "pilne") else "normal"
        eff_price = parse_decimal_amount(estimated_price) if estimated_price not in (None, "", 0, "0") else None
        eff_cur = (str(currency or "PLN").strip().upper() or "PLN")[:8]
        eff_note = str(note or "").strip()[:300]

        merged = False
        with self.pg._tx() as cur:
            # Smart dedup: if an identical open item already exists in the same scope, merge cleanly!
            cur.execute(
                """
                SELECT item_id, name, quantity, unit, category, store, priority, note, l3_fact_id, estimated_price
                FROM shopping_items
                WHERE norm_name = %s AND scope = %s AND status = 'open'
                ORDER BY item_id DESC
                LIMIT 1
                """,
                (norm, eff_scope),
            )
            existing = cur.fetchone()
            if existing:
                merged = True
                eid = int(existing[0])
                new_qty = eff_qty or str(existing[2] or "")
                new_unit = eff_unit or str(existing[3] or "")
                new_cat = category.strip().lower() if category.strip().lower() in SHOPPING_CATEGORIES else str(existing[4] or eff_cat)
                new_store = eff_store or str(existing[5] or "")
                new_prio = "urgent" if (eff_prio == "urgent" or existing[6] == "urgent") else "normal"
                new_note = eff_note or str(existing[7] or "")
                new_price = eff_price if eff_price is not None else existing[9]
                l3_id = self._sync_l3_shopping_fact(
                    cur,
                    item_id=eid,
                    name=str(existing[1]),
                    quantity=f"{new_qty} {new_unit}".strip(),
                    store=new_store,
                    category=new_cat,
                    scope=eff_scope,
                    status="open",
                    priority=new_prio,
                    added_by=added_by,
                    l3_fact_id=existing[8],
                )
                cur.execute(
                    """
                    UPDATE shopping_items
                    SET quantity = %s, unit = %s, category = %s, store = %s, priority = %s,
                        note = %s, estimated_price = %s, l3_fact_id = %s, updated_at = NOW()
                    WHERE item_id = %s
                    RETURNING item_id, name, norm_name, quantity, unit, category, store, scope, status,
                              priority, estimated_price, currency, added_by, source, note, l3_fact_id,
                              created_at, bought_at, updated_at
                    """,
                    (new_qty, new_unit, new_cat, new_store, new_prio, new_note, new_price, l3_id, eid),
                )
                item = self._row_to_dict(cur.fetchone())
            else:
                cur.execute(
                    """
                    INSERT INTO shopping_items (
                        name, norm_name, quantity, unit, category, store, scope, status,
                        priority, estimated_price, currency, added_by, source, note
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'open', %s, %s, %s, %s, %s, %s)
                    RETURNING item_id, name, norm_name, quantity, unit, category, store, scope, status,
                              priority, estimated_price, currency, added_by, source, note, l3_fact_id,
                              created_at, bought_at, updated_at
                    """,
                    (
                        clean_name, norm, eff_qty, eff_unit, eff_cat, eff_store, eff_scope,
                        eff_prio, eff_price, eff_cur, added_by, source, eff_note,
                    ),
                )
                item = self._row_to_dict(cur.fetchone())
                l3_id = self._sync_l3_shopping_fact(
                    cur,
                    item_id=item["item_id"],
                    name=item["name"],
                    quantity=f"{eff_qty} {eff_unit}".strip(),
                    store=eff_store,
                    category=eff_cat,
                    scope=eff_scope,
                    status="open",
                    priority=eff_prio,
                    added_by=added_by,
                    l3_fact_id=None,
                )
                if l3_id is not None:
                    cur.execute("UPDATE shopping_items SET l3_fact_id = %s WHERE item_id = %s", (l3_id, item["item_id"]))
                    item["l3_fact_id"] = l3_id
        self._notify_changed()
        return {**item, "merged": merged}

    def add_many(self, raw_text: str, **kwargs: Any) -> list[dict[str, Any]]:
        parts = [p.strip() for p in re.split(r"[,;\n]+", str(raw_text or "")) if p.strip()]
        if not parts:
            raise ValueError("Podaj przynajmniej jeden produkt")
        return [self.add_item(p, **kwargs) for p in parts[:40]]

    def update_item(
        self,
        item_id: int,
        *,
        name: str | None = None,
        quantity: str | None = None,
        unit: str | None = None,
        category: str | None = None,
        store: str | None = None,
        scope: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        estimated_price: Any = ...,
        note: str | None = None,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT item_id, name, norm_name, quantity, unit, category, store, scope, status,
                       priority, estimated_price, currency, added_by, source, note, l3_fact_id,
                       created_at, bought_at, updated_at
                FROM shopping_items WHERE item_id = %s
                """,
                (int(item_id),),
            )
            row = cur.fetchone()
            if row is None:
                raise FileNotFoundError(f"Nie znaleziono produktu #{item_id}")
            cur_item = self._row_to_dict(row)
            if not include_vaults and cur_item["scope"].startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do produktu w sejfie (wymagany tryb DEBUG)")

            new_name = re.sub(r"\s+", " ", name.strip()) if name is not None and name.strip() else cur_item["name"]
            new_norm = normalize_item_name(new_name)
            new_qty = quantity.strip()[:40] if quantity is not None else cur_item["quantity"]
            new_unit = unit.strip()[:24] if unit is not None else cur_item["unit"]
            new_cat = guess_shopping_category(new_name, category) if category is not None else cur_item["category"]
            new_store = store.strip()[:60] if store is not None else cur_item["store"]
            new_scope = scope if scope in VALID_SCOPES else cur_item["scope"]
            new_status = status if status in VALID_SHOPPING_STATUSES else cur_item["status"]
            new_prio = (
                ("urgent" if priority.strip().lower() in ("urgent", "high", "pilne") else "normal")
                if priority is not None
                else cur_item["priority"]
            )
            if estimated_price is ...:
                new_price = cur_item["estimated_price"]
            elif estimated_price in (None, ""):
                new_price = None
            else:
                new_price = parse_decimal_amount(estimated_price)
            new_note = note.strip()[:300] if note is not None else cur_item["note"]

            bought_sql = "NOW()" if (new_status == "bought" and cur_item["status"] != "bought") else (
                "NULL" if new_status == "open" else "bought_at"
            )
            l3_id = self._sync_l3_shopping_fact(
                cur,
                item_id=int(item_id),
                name=new_name,
                quantity=f"{new_qty} {new_unit}".strip(),
                store=new_store,
                category=new_cat,
                scope=new_scope,
                status=new_status,
                priority=new_prio,
                added_by=cur_item["added_by"],
                l3_fact_id=cur_item["l3_fact_id"],
            )
            cur.execute(
                f"""
                UPDATE shopping_items
                SET name = %s, norm_name = %s, quantity = %s, unit = %s, category = %s, store = %s,
                    scope = %s, status = %s, priority = %s, estimated_price = %s, note = %s,
                    l3_fact_id = %s, bought_at = {bought_sql}, updated_at = NOW()
                WHERE item_id = %s
                RETURNING item_id, name, norm_name, quantity, unit, category, store, scope, status,
                          priority, estimated_price, currency, added_by, source, note, l3_fact_id,
                          created_at, bought_at, updated_at
                """,
                (
                    new_name, new_norm, new_qty, new_unit, new_cat, new_store,
                    new_scope, new_status, new_prio, new_price, new_note, l3_id, int(item_id),
                ),
            )
            updated = self._row_to_dict(cur.fetchone())
        self._notify_changed()
        if new_status == "bought" and cur_item["status"] != "bought":
            try:
                from .domain_agents import AgentEventBus  # noqa: PLC0415

                AgentEventBus(self.pg).emit(
                    "shopping_item_bought",
                    source_agent="shopping_list",
                    scope=updated["scope"],
                    payload={
                        "item_id": updated["item_id"],
                        "name": updated["name"],
                        "quantity": f"{updated['quantity']} {updated['unit']}".strip(),
                        "store": updated["store"],
                        "category": updated["category"],
                    },
                )
            except Exception:
                pass
        return updated

    def mark_by_name(
        self,
        name: str,
        *,
        action: str = "done",
        allowed_scopes: Sequence[str] = ("HOUSEHOLD",),
    ) -> dict[str, Any]:
        """Find the closest open shopping item by Polish fuzzy stem match and mark bought/removed/dismissed."""
        q_norm = normalize_item_name(name)
        if not q_norm:
            return {"matched": False, "item": None}
        act = (action or "done").strip().lower()
        target_status = "bought" if act in ("done", "bought", "check") else "dismissed"
        scopes = list(allowed_scopes) or ["HOUSEHOLD"]
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT item_id, name, norm_name
                FROM shopping_items
                WHERE status = 'open' AND scope = ANY(%s)
                ORDER BY updated_at DESC
                LIMIT 200
                """,
                (scopes,),
            )
            rows = cur.fetchall()
        best_id: int | None = None
        q_toks = [t for t in q_norm.split() if len(t) >= 2]
        for r_id, _r_name, r_norm in rows:
            rn = str(r_norm or "")
            if rn == q_norm:
                best_id = int(r_id)
                break
            if q_norm in rn or rn in q_norm:
                best_id = int(r_id)
                break
            if q_toks and all(any(rt.startswith(qt[:4]) or qt.startswith(rt[:4]) for rt in rn.split()) for qt in q_toks):
                best_id = int(r_id)
                break
        if best_id is None:
            return {"matched": False, "item": None, "query": name}
        if act == "remove":
            self.delete_items([best_id], include_vaults=True)
            return {"matched": True, "deleted": True, "item_id": best_id, "query": name}
        updated = self.update_item(best_id, status=target_status, include_vaults=True)
        return {"matched": True, "item": updated}

    def delete_items(self, item_ids: Sequence[int], *, include_vaults: bool = False) -> dict[str, Any]:
        ids = [int(x) for x in item_ids if str(x).isdigit()]
        if not ids:
            return {"deleted": 0}
        with self.pg._tx() as cur:
            scope_guard = "" if include_vaults else "AND scope = 'HOUSEHOLD'"
            cur.execute(
                f"SELECT item_id, l3_fact_id FROM shopping_items WHERE item_id = ANY(%s) {scope_guard}",
                (ids,),
            )
            found = cur.fetchall()
            del_ids = [int(r[0]) for r in found]
            l3_ids = [int(r[1]) for r in found if r[1] is not None]
            if l3_ids:
                cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s) AND category = 'shopping'", (l3_ids,))
            if del_ids:
                cur.execute("DELETE FROM shopping_items WHERE item_id = ANY(%s)", (del_ids,))
        if del_ids:
            self._notify_changed()
        return {"deleted": len(del_ids), "item_ids": del_ids}

    @staticmethod
    def _csv_tokens(raw: str | Sequence[str] | None, *, lower: bool = False) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, (list, tuple, set)):
            parts = [str(x).strip() for x in raw]
        else:
            s = str(raw).strip()
            if not s or s.lower() in ("all", "wszyscy", "wszystkie"):
                return []
            parts = [x.strip() for x in s.split(",")]
        out: list[str] = []
        for p in parts:
            if not p or p.lower() in ("all", "wszyscy", "wszystkie"):
                continue
            v = p.lower() if lower else p
            if v not in out:
                out.append(v)
        return out

    def list_items(
        self,
        *,
        status: str = "all",
        scope: str = "",
        category: str = "",
        store: str = "",
        q: str = "",
        date_from: str = "",
        date_to: str = "",
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        limit: int = 300,
    ) -> dict[str, Any]:
        conds: list[str] = []
        params: list[Any] = []
        if allowed_scopes is not None:
            conds.append("scope = ANY(%s)")
            params.append(list(allowed_scopes))
        elif not include_vaults:
            conds.append("scope = 'HOUSEHOLD'")
        scope_vals = [s for s in self._csv_tokens(scope) if s in VALID_SCOPES]
        if scope_vals:
            conds.append("scope = ANY(%s)")
            params.append(scope_vals)
        status_vals = self._csv_tokens(status, lower=True)
        if status_vals:
            conds.append("LOWER(status) = ANY(%s)")
            params.append(status_vals)
        cat_vals = self._csv_tokens(category, lower=True)
        if cat_vals:
            conds.append("LOWER(category) = ANY(%s)")
            params.append(cat_vals)
        store_vals = self._csv_tokens(store, lower=True)
        if store_vals:
            conds.append("LOWER(store) = ANY(%s)")
            params.append(store_vals)
        if q and q.strip():
            like = f"%{q.strip()}%"
            conds.append("(name ILIKE %s OR store ILIKE %s OR category ILIKE %s OR note ILIKE %s)")
            params.extend([like, like, like, like])
        if date_from and date_from.strip():
            conds.append("created_at >= %s::date")
            params.append(date_from.strip()[:10])
        if date_to and date_to.strip():
            conds.append("created_at < (%s::date + INTERVAL '1 day')")
            params.append(date_to.strip()[:10])

        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        lim = max(1, min(int(limit or 300), 1000))
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT item_id, name, norm_name, quantity, unit, category, store, scope, status,
                       priority, estimated_price, currency, added_by, source, note, l3_fact_id,
                       created_at, bought_at, updated_at
                FROM shopping_items
                {where}
                ORDER BY
                    CASE status WHEN 'open' THEN 0 WHEN 'bought' THEN 1 ELSE 2 END,
                    CASE priority WHEN 'urgent' THEN 0 ELSE 1 END,
                    updated_at DESC
                LIMIT %s
                """,
                (*params, lim),
            )
            items = [self._row_to_dict(r) for r in cur.fetchall()]

            # Aggregate summary counts respecting vault visibility
            vis_where = ""
            vis_params: list[Any] = []
            if allowed_scopes is not None:
                vis_where = "WHERE scope = ANY(%s)"
                vis_params.append(list(allowed_scopes))
            elif not include_vaults:
                vis_where = "WHERE scope = 'HOUSEHOLD'"
            cur.execute(
                f"""
                SELECT
                    COUNT(*) FILTER (WHERE status = 'open') AS open_cnt,
                    COUNT(*) FILTER (WHERE status = 'open' AND priority = 'urgent') AS urgent_cnt,
                    COUNT(*) FILTER (WHERE status = 'bought' AND bought_at >= NOW() - INTERVAL '7 days') AS bought_7d,
                    COALESCE(SUM(estimated_price) FILTER (WHERE status = 'open'), 0) AS est_total
                FROM shopping_items
                {vis_where}
                """,
                tuple(vis_params),
            )
            sr = cur.fetchone() or (0, 0, 0, 0)
            cur.execute(
                f"""
                SELECT DISTINCT store FROM shopping_items
                {vis_where}
                """,
                tuple(vis_params),
            )
            stores = sorted({str(r[0]).strip() for r in cur.fetchall() if r[0] and str(r[0]).strip()})

        return {
            "items": items,
            "summary": {
                "open_count": int(sr[0] or 0),
                "urgent_count": int(sr[1] or 0),
                "bought_7d": int(sr[2] or 0),
                "estimated_total_pln": round(float(sr[3] or 0), 2),
            },
            "categories": list(SHOPPING_CATEGORIES),
            "stores": stores,
        }

    def format_for_llm_context(self, *, allowed_scopes: Sequence[str], query: str = "") -> str:
        res = self.list_items(status="open", allowed_scopes=allowed_scopes, limit=60)
        items = res["items"]
        q_low = (query or "").lower()
        store_filter = ""
        for st_name in res.get("stores") or []:
            if st_name and st_name.lower() in q_low:
                store_filter = st_name
                break
        lines: list[str] = []
        if not items:
            lines.append("Lista zakupów jest obecnie pusta (0 otwartych pozycji).")
        else:
            shown = [it for it in items if not store_filter or str(it.get("store") or "").lower() == store_filter.lower()]
            if store_filter and shown:
                lines.append(f"Otwarte pozycje na liście zakupów dla sklepu {store_filter} ({len(shown)} z {len(items)}):")
            else:
                shown = items
                lines.append(f"Otwarte pozycje na liście zakupów ({len(items)}):")
            for it in shown[:40]:
                qty_raw = f"{it['quantity']} {it['unit']}".strip() if (it.get("quantity") or it.get("unit")) else ""
                qty = f" ({qty_raw})" if qty_raw else ""
                st = f" [{it['store']}]" if it.get("store") else ""
                urg = " [PILNE]" if it.get("priority") == "urgent" else ""
                est = f" (~{format_pln(it['estimated_price'])})" if it.get("estimated_price") else ""
                note = f" — uwaga: {it['note']}" if it.get("note") else ""
                sc = f" (sejf {it['scope']})" if it["scope"] != "HOUSEHOLD" else ""
                lines.append(f"- {it['name']}{qty}{st}{urg}{est} — {it['category']}{note}{sc}")
        # Include recently bought items (7 days) so Alfred can also answer "co kupiliśmy ostatnio / czy już kupione?"
        try:
            bought_res = self.list_items(status="bought", allowed_scopes=allowed_scopes, limit=12)
            cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).isoformat()
            recent_bought = [
                it for it in bought_res["items"]
                if (it.get("bought_at") or it.get("updated_at") or "") >= cutoff
            ][:8]
            if recent_bought:
                b_txt = ", ".join(
                    f"{it['name']}" + (f" ({it['quantity']} {it['unit']})" if (it.get("quantity") or it.get("unit")) else "").replace(" )", ")")
                    for it in recent_bought
                )
                lines.append(f"Ostatnio kupione (7 dni): {b_txt}.")
        except Exception:
            pass
        return "\n".join(lines)

    def format_signal_board(self, *, scope: str = "HOUSEHOLD") -> str:
        open_res = self.list_items(status="open", allowed_scopes=[scope], limit=80)
        bought_res = self.list_items(status="bought", allowed_scopes=[scope], limit=10)
        open_items = open_res["items"]
        recent_bought = [
            it for it in bought_res["items"]
            if it.get("bought_at") and str(it["bought_at"])[:10] == dt.date.today().isoformat()
        ][:6]

        now_lbl = dt.datetime.now().astimezone().strftime("%d.%m %H:%M")
        header = f"🛒 Lista zakupów (Dom) • {len(open_items)} do kupienia"
        lines = [header, ""]
        if not open_items:
            lines.append("✨ Wszystko kupione — lista jest pusta.")
        else:
            grouped: dict[str, list[dict[str, Any]]] = {}
            for it in open_items:
                grp_key = f"🏪 {it['store']}" if it["store"] else f"• {it['category'].capitalize()}"
                grouped.setdefault(grp_key, []).append(it)
            for grp, gitems in grouped.items():
                lines.append(grp)
                for it in gitems:
                    qty = f" ({(it['quantity'] + ' ' + it['unit']).strip()})" if (it["quantity"] or it["unit"]) else ""
                    urg = " ⚡" if it["priority"] == "urgent" else ""
                    lines.append(f"  ☐ {it['name']}{qty}{urg}")
        if recent_bought:
            lines.append("")
            lines.append("Kupione dzisiaj:")
            for it in recent_bought:
                lines.append(f"  ☑ {it['name']}")
        lines.append("")
        lines.append(f"Aktualizacja: {now_lbl} (edytowane w miejscu)")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 1b. VehicleManager (Household Cars & Motorcycles Garage + Cost Analytics)
# ---------------------------------------------------------------------------


class VehicleManager:
    """Manages household vehicles (cars, motorcycles) and computes fuel/service/insurance analytics."""

    def __init__(self, pg: Any, *, on_changed: Callable[[], None] | None = None) -> None:
        self.pg = pg
        self.on_changed = on_changed

    def _notify_changed(self) -> None:
        if self.on_changed is not None:
            try:
                self.on_changed()
            except Exception:
                pass

    @staticmethod
    def _vehicle_row(r: tuple[Any, ...], *, stats: Mapping[str, Any] | None = None) -> dict[str, Any]:
        today = dt.date.today()
        ins_d = r[10]
        insp_d = r[11]
        ins_days = (ins_d - today).days if isinstance(ins_d, dt.date) else None
        insp_days = (insp_d - today).days if isinstance(insp_d, dt.date) else None
        vtype = str(r[2] or "car")
        owner = str(r[12] or "wspolne")
        st = dict(stats or {})
        return {
            "vehicle_id": int(r[0]),
            "name": str(r[1]),
            "vehicle_type": vtype,
            "vehicle_type_label": VEHICLE_TYPE_LABELS.get(vtype, vtype),
            "make": str(r[3] or ""),
            "model": str(r[4] or ""),
            "year": int(r[5]) if r[5] is not None else None,
            "license_plate": str(r[6] or ""),
            "vin": str(r[7] or ""),
            "fuel_type": str(r[8] or "PB95"),
            "current_odometer_km": int(r[9]) if r[9] is not None else None,
            "insurance_valid_until": ins_d.isoformat() if isinstance(ins_d, dt.date) else None,
            "insurance_days_left": ins_days,
            "inspection_valid_until": insp_d.isoformat() if isinstance(insp_d, dt.date) else None,
            "inspection_days_left": insp_days,
            "owner_id": owner,
            "owner_label": beneficiary_label(owner),
            "scope": str(r[13] or "HOUSEHOLD"),
            "active": bool(r[14]),
            "notes": str(r[15] or ""),
            "created_at": r[16].isoformat() if r[16] else None,
            "updated_at": r[17].isoformat() if r[17] else None,
            "expenses_count": int(st.get("expenses_count") or 0),
            "total_spent_pln": round(float(st.get("total_spent_pln") or 0.0), 2),
            "fuel_spent_pln": round(float(st.get("fuel_spent_pln") or 0.0), 2),
            "service_spent_pln": round(float(st.get("service_spent_pln") or 0.0), 2),
            "insurance_spent_pln": round(float(st.get("insurance_spent_pln") or 0.0), 2),
            "other_spent_pln": round(float(st.get("other_spent_pln") or 0.0), 2),
            "total_fuel_liters": round(float(st.get("total_fuel_liters") or 0.0), 2),
            "avg_price_per_liter": round(float(st["avg_price_per_liter"]), 2) if st.get("avg_price_per_liter") is not None else None,
            "avg_consumption_l_100km": round(float(st["avg_consumption_l_100km"]), 2) if st.get("avg_consumption_l_100km") is not None else None,
            "last_expense_date": st.get("last_expense_date"),
            "recurring_count": int(st.get("recurring_count") or 0),
        }

    def add_vehicle(
        self,
        *,
        name: str,
        vehicle_type: str = "car",
        make: str = "",
        model: str = "",
        year: Any = None,
        license_plate: str = "",
        vin: str = "",
        fuel_type: str = "PB95",
        current_odometer_km: Any = None,
        insurance_valid_until: Any = None,
        inspection_valid_until: Any = None,
        owner_id: str = "wspolne",
        scope: str | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        clean_name = re.sub(r"\s+", " ", str(name or "").strip())[:100]
        clean_make = str(make or "").strip()[:60]
        clean_model = str(model or "").strip()[:60]
        if not clean_name:
            clean_name = f"{clean_make} {clean_model}".strip()
        if not clean_name:
            raise ValueError("Podaj nazwę lub markę i model pojazdu")
        vt = (vehicle_type or "car").strip().lower()
        if vt not in VEHICLE_TYPES:
            vt = "motorcycle" if vt in ("moto", "motocykl", "motor", "scooter", "skuter") else "car"
        yr_int: int | None = None
        if year not in (None, ""):
            try:
                y = int(str(year).strip())
                if 1950 <= y <= 2040:
                    yr_int = y
            except ValueError:
                pass
        plate = re.sub(r"\s+", " ", str(license_plate or "").strip().upper())[:24]
        vin_s = re.sub(r"\s+", "", str(vin or "").strip().upper())[:32]
        ft = (str(fuel_type or "PB95").strip().upper() or "PB95")[:16]
        odo_int: int | None = None
        if current_odometer_km not in (None, ""):
            try:
                ov = int(float(str(current_odometer_km).replace(" ", "").replace(",", ".")))
                if ov >= 0:
                    odo_int = ov
            except ValueError:
                pass
        ins_d = parse_date_safe(insurance_valid_until) if insurance_valid_until else None
        insp_d = parse_date_safe(inspection_valid_until) if inspection_valid_until else None
        eff_scope = normalize_scope(scope)
        eff_owner = normalize_beneficiary(owner_id or "wspolne", scope=eff_scope)
        eff_notes = str(notes or "").strip()[:500]

        with self.pg._tx() as cur:
            cur.execute(
                """
                INSERT INTO vehicles (
                    name, vehicle_type, make, model, year, license_plate, vin, fuel_type,
                    current_odometer_km, insurance_valid_until, inspection_valid_until,
                    owner_id, scope, active, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s)
                RETURNING vehicle_id, name, vehicle_type, make, model, year, license_plate, vin, fuel_type,
                          current_odometer_km, insurance_valid_until, inspection_valid_until,
                          owner_id, scope, active, notes, created_at, updated_at
                """,
                (
                    clean_name, vt, clean_make, clean_model, yr_int, plate, vin_s, ft,
                    odo_int, ins_d, insp_d, eff_owner, eff_scope, eff_notes,
                ),
            )
            out = self._vehicle_row(cur.fetchone())
        self._notify_changed()
        return out

    def update_vehicle(
        self,
        vehicle_id: int,
        *,
        name: str | None = None,
        vehicle_type: str | None = None,
        make: str | None = None,
        model: str | None = None,
        year: Any = _UNSET,
        license_plate: str | None = None,
        vin: str | None = None,
        fuel_type: str | None = None,
        current_odometer_km: Any = _UNSET,
        insurance_valid_until: Any = _UNSET,
        inspection_valid_until: Any = _UNSET,
        owner_id: str | None = None,
        scope: str | None = None,
        active: bool | None = None,
        notes: str | None = None,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT vehicle_id, name, vehicle_type, make, model, year, license_plate, vin, fuel_type,
                       current_odometer_km, insurance_valid_until, inspection_valid_until,
                       owner_id, scope, active, notes, created_at, updated_at
                FROM vehicles WHERE vehicle_id = %s
                """,
                (int(vehicle_id),),
            )
            row = cur.fetchone()
            if row is None:
                raise FileNotFoundError(f"Nie znaleziono pojazdu #{vehicle_id}")
            cur_v = self._vehicle_row(row)
            if not include_vaults and cur_v["scope"].startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do pojazdu w sejfie (wymagany tryb DEBUG)")

            n_name = re.sub(r"\s+", " ", name.strip())[:100] if (name is not None and name.strip()) else cur_v["name"]
            n_vt = vehicle_type.strip().lower() if (vehicle_type and vehicle_type.strip().lower() in VEHICLE_TYPES) else cur_v["vehicle_type"]
            n_make = make.strip()[:60] if make is not None else cur_v["make"]
            n_model = model.strip()[:60] if model is not None else cur_v["model"]
            if year is _UNSET:
                n_year = cur_v["year"]
            elif year in (None, ""):
                n_year = None
            else:
                n_year = int(str(year).strip())
            n_plate = re.sub(r"\s+", " ", license_plate.strip().upper())[:24] if license_plate is not None else cur_v["license_plate"]
            n_vin = re.sub(r"\s+", "", vin.strip().upper())[:32] if vin is not None else cur_v["vin"]
            n_ft = (fuel_type.strip().upper()[:16] if fuel_type else cur_v["fuel_type"])
            if current_odometer_km is _UNSET:
                n_odo = cur_v["current_odometer_km"]
            elif current_odometer_km in (None, ""):
                n_odo = None
            else:
                n_odo = max(0, int(float(str(current_odometer_km).replace(" ", "").replace(",", "."))))
            if insurance_valid_until is _UNSET:
                n_ins = parse_date_safe(cur_v["insurance_valid_until"]) if cur_v["insurance_valid_until"] else None
            elif insurance_valid_until in (None, ""):
                n_ins = None
            else:
                n_ins = parse_date_safe(insurance_valid_until)
            if inspection_valid_until is _UNSET:
                n_insp = parse_date_safe(cur_v["inspection_valid_until"]) if cur_v["inspection_valid_until"] else None
            elif inspection_valid_until in (None, ""):
                n_insp = None
            else:
                n_insp = parse_date_safe(inspection_valid_until)
            n_scope = normalize_scope(scope) if scope else cur_v["scope"]
            n_owner = normalize_beneficiary(owner_id, scope=n_scope) if owner_id is not None else cur_v["owner_id"]
            n_act = bool(active) if active is not None else cur_v["active"]
            n_notes = notes.strip()[:500] if notes is not None else cur_v["notes"]

            cur.execute(
                """
                UPDATE vehicles
                SET name = %s, vehicle_type = %s, make = %s, model = %s, year = %s,
                    license_plate = %s, vin = %s, fuel_type = %s, current_odometer_km = %s,
                    insurance_valid_until = %s, inspection_valid_until = %s,
                    owner_id = %s, scope = %s, active = %s, notes = %s, updated_at = NOW()
                WHERE vehicle_id = %s
                RETURNING vehicle_id, name, vehicle_type, make, model, year, license_plate, vin, fuel_type,
                          current_odometer_km, insurance_valid_until, inspection_valid_until,
                          owner_id, scope, active, notes, created_at, updated_at
                """,
                (
                    n_name, n_vt, n_make, n_model, n_year, n_plate, n_vin, n_ft, n_odo,
                    n_ins, n_insp, n_owner, n_scope, n_act, n_notes, int(vehicle_id),
                ),
            )
            out = self._vehicle_row(cur.fetchone())
        self._notify_changed()
        return out

    def delete_vehicle(self, vehicle_id: int, *, include_vaults: bool = False) -> dict[str, Any]:
        with self.pg._tx() as cur:
            guard = "" if include_vaults else "AND scope = 'HOUSEHOLD'"
            cur.execute(f"DELETE FROM vehicles WHERE vehicle_id = %s {guard} RETURNING vehicle_id", (int(vehicle_id),))
            r = cur.fetchone()
        if r:
            self._notify_changed()
        return {"deleted": 1 if r else 0, "vehicle_id": int(vehicle_id)}

    def list_vehicles(
        self,
        *,
        active_only: bool = False,
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if allowed_scopes is not None:
            conds.append("scope = ANY(%s)")
            params.append(list(allowed_scopes))
        elif not include_vaults:
            conds.append("scope = 'HOUSEHOLD'")
        if active_only:
            conds.append("active = TRUE")
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT vehicle_id, name, vehicle_type, make, model, year, license_plate, vin, fuel_type,
                       current_odometer_km, insurance_valid_until, inspection_valid_until,
                       owner_id, scope, active, notes, created_at, updated_at
                FROM vehicles
                {where}
                ORDER BY active DESC, vehicle_type ASC, name ASC, vehicle_id ASC
                """,
                tuple(params),
            )
            rows = cur.fetchall()
            vids = [int(r[0]) for r in rows]
            stats_map: dict[int, dict[str, Any]] = {}
            if vids:
                cur.execute(
                    """
                    SELECT
                        vehicle_id,
                        COUNT(*) AS cnt,
                        COALESCE(SUM(amount), 0) AS tot,
                        COALESCE(SUM(amount) FILTER (WHERE vehicle_expense_type = 'fuel'), 0) AS fuel_sum,
                        COALESCE(SUM(amount) FILTER (WHERE vehicle_expense_type IN ('service', 'tires', 'parts', 'inspection')), 0) AS srv_sum,
                        COALESCE(SUM(amount) FILTER (WHERE vehicle_expense_type = 'insurance'), 0) AS ins_sum,
                        COALESCE(SUM(fuel_liters) FILTER (WHERE fuel_liters IS NOT NULL AND fuel_liters > 0), 0) AS liters_sum,
                        MAX(expense_date) AS last_dt
                    FROM expenses
                    WHERE vehicle_id = ANY(%s)
                    GROUP BY vehicle_id
                    """,
                    (vids,),
                )
                for sr in cur.fetchall():
                    vid = int(sr[0])
                    tot = float(sr[2] or 0)
                    f_sum = float(sr[3] or 0)
                    s_sum = float(sr[4] or 0)
                    i_sum = float(sr[5] or 0)
                    l_sum = float(sr[6] or 0)
                    stats_map[vid] = {
                        "expenses_count": int(sr[1] or 0),
                        "total_spent_pln": tot,
                        "fuel_spent_pln": f_sum,
                        "service_spent_pln": s_sum,
                        "insurance_spent_pln": i_sum,
                        "other_spent_pln": max(0.0, round(tot - f_sum - s_sum - i_sum, 2)),
                        "total_fuel_liters": l_sum,
                        "avg_price_per_liter": (f_sum / l_sum) if (l_sum > 0 and f_sum > 0) else None,
                        "last_expense_date": sr[7].isoformat() if sr[7] else None,
                    }
                # Fuel consumption L/100km from consecutive odometer fuel logs
                cur.execute(
                    """
                    SELECT vehicle_id, odometer_km, fuel_liters
                    FROM expenses
                    WHERE vehicle_id = ANY(%s)
                      AND vehicle_expense_type = 'fuel'
                      AND odometer_km IS NOT NULL AND odometer_km > 0
                      AND fuel_liters IS NOT NULL AND fuel_liters > 0
                    ORDER BY vehicle_id ASC, odometer_km ASC, expense_date ASC
                    """,
                    (vids,),
                )
                by_v_fuel: dict[int, list[tuple[int, float]]] = {}
                for fr in cur.fetchall():
                    by_v_fuel.setdefault(int(fr[0]), []).append((int(fr[1]), float(fr[2])))
                for vid, pts in by_v_fuel.items():
                    if len(pts) >= 2:
                        dist = pts[-1][0] - pts[0][0]
                        liters_after_first = sum(p[1] for p in pts[1:])
                        if dist >= 30 and liters_after_first > 0:
                            l100 = (liters_after_first / dist) * 100.0
                            if 1.0 <= l100 <= 40.0:
                                stats_map.setdefault(vid, {})["avg_consumption_l_100km"] = l100
                cur.execute(
                    """
                    SELECT vehicle_id, COUNT(*)
                    FROM recurring_expenses
                    WHERE vehicle_id = ANY(%s) AND active = TRUE
                    GROUP BY vehicle_id
                    """,
                    (vids,),
                )
                for rr in cur.fetchall():
                    stats_map.setdefault(int(rr[0]), {})["recurring_count"] = int(rr[1] or 0)
            return [self._vehicle_row(r, stats=stats_map.get(int(r[0]))) for r in rows]


# ---------------------------------------------------------------------------
# 2. ExpenseManager (Purchases + Bills + Vehicles + Scan OCR + Analytics)
# ---------------------------------------------------------------------------


_EXPENSE_SELECT_COLS = """
    e.expense_id, e.title, e.amount, e.currency, e.category, e.merchant, e.scope, e.paid_by,
    e.expense_date, e.source, e.receipt_asset_uri, e.recurring_id, e.recurring_period_key,
    e.items_json, e.l3_fact_id, e.notes, e.created_at, e.updated_at, e.beneficiary,
    e.expense_section, e.document_type, e.document_number, e.vehicle_id,
    e.vehicle_expense_type, e.odometer_km, e.fuel_liters, e.valid_until,
    v.name AS vehicle_name, v.vehicle_type AS vehicle_type,
    e.payer_splits_json, e.utility_meta_json
"""

_RECURRING_SELECT_COLS = """
    r.recurring_id, r.title, r.amount, r.currency, r.category, r.merchant, r.scope, r.paid_by,
    r.cadence, r.interval_count, r.day_of_month, r.start_date, r.end_date, r.next_due_date,
    r.auto_log, r.remind_days_before, r.active, r.notes, r.last_generated_at, r.created_at,
    r.updated_at, r.beneficiary, r.vehicle_id, r.vehicle_expense_type, v.name AS vehicle_name,
    r.payer_splits_json, r.amount_history_json
"""


class ExpenseManager:
    """Manages purchases, bills (recurring & one-time), and vehicle expenses + `memory_l3` category='finance'."""

    def __init__(self, pg: Any, *, on_changed: Callable[[], None] | None = None) -> None:
        self.pg = pg
        self.on_changed = on_changed

    def _notify_changed(self) -> None:
        if self.on_changed is not None:
            try:
                self.on_changed()
            except Exception:
                pass

    @staticmethod
    def _normalize_expense_items(raw_items: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_items, (list, tuple)):
            return []
        try:
            from .connectors import SignalConnector  # noqa: PLC0415

            out: list[dict[str, Any]] = []
            for it in raw_items:
                norm = SignalConnector.normalize_receipt_item(it)
                if norm is not None:
                    out.append(norm)
            return out
        except Exception:
            return [it for it in raw_items if isinstance(it, dict)]

    def _sync_l3_finance_fact(
        self,
        cur: Any,
        *,
        title: str,
        amount: Decimal,
        currency: str,
        category: str,
        merchant: str,
        scope: str,
        paid_by: str,
        payer_splits: Sequence[Mapping[str, Any]] | None = None,
        beneficiary: str = "wspolne",
        expense_date: dt.date,
        source: str,
        l3_fact_id: int | None,
        items: Sequence[Any] | None = None,
    ) -> int | None:
        merch_s = f" w {merchant}" if merchant else ""
        ben_lbl = beneficiary_label(beneficiary)
        items_suffix = ""
        if items:
            try:
                from .connectors import SignalConnector  # noqa: PLC0415

                fmt_items = [
                    s for s in (SignalConnector.format_receipt_item_compact(it, currency) for it in list(items)[:12]) if s
                ]
                if fmt_items:
                    more = f" (+{len(items) - 12} więcej)" if len(items) > 12 else ""
                    items_suffix = f" • Pozycje: {', '.join(fmt_items)}{more}"
            except Exception:
                pass
        if payer_splits and len(payer_splits) >= 2:
            payer_part = f"płatnicy: {format_payer_splits_label(paid_by, payer_splits, currency=currency, include_amounts=True)}"
        else:
            payer_part = f"płatnik: {paid_by}"
        content = (
            f"Wydatek ({expense_date.isoformat()}): {title}{merch_s} — {format_pln(amount, currency)} "
            f"[{category}, {payer_part}, dotyczy: {ben_lbl}]{items_suffix}"
        )
        hh = get_household_config()
        owner_id = scope.split(":", 1)[1] if scope.startswith("PRIVATE:") else (paid_by if paid_by in hh.adult_ids else hh.primary_adult_id)
        try:
            cur.execute("SAVEPOINT sp_l3_fin")
            if l3_fact_id:
                cur.execute(
                    """
                    UPDATE memory_l3
                    SET content = %s, scope = %s, owner_id = %s, category = 'finance',
                        fact_date = %s
                    WHERE fact_id = %s
                    RETURNING fact_id
                    """,
                    (content, scope, owner_id, expense_date, int(l3_fact_id)),
                )
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT sp_l3_fin")
                if row:
                    return int(row[0])
                cur.execute("SAVEPOINT sp_l3_fin")
            cur.execute(
                """
                INSERT INTO memory_l3 (
                    scope, owner_id, category, content, source, confirmed,
                    source_occurred_at, fact_date, fact_date_source
                )
                VALUES (%s, %s, 'finance', %s, %s, TRUE, %s::date, %s, 'source')
                RETURNING fact_id
                """,
                (scope, owner_id, content, f"expense:{source}", expense_date, expense_date),
            )
            row = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT sp_l3_fin")
            return int(row[0]) if row else None
        except Exception as exc:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT sp_l3_fin")
            except Exception:
                pass
            log.warning("L3 finance fact sync skipped: %s", exc)
            return l3_fact_id

    @staticmethod
    def _expense_row(r: tuple[Any, ...], *, lightweight: bool = False) -> dict[str, Any]:
        ben = str(r[18] or "wspolne") if len(r) > 18 else "wspolne"
        merch_s = str(r[5] or "")
        cat_s = str(r[4] or "inne")
        src_s = str(r[9] or "manual")
        rec_id = int(r[11]) if r[11] is not None else None
        veh_id = int(r[22]) if (len(r) > 22 and r[22] is not None) else None
        veh_exp_t = str(r[23] or "") if len(r) > 23 else ""
        sec_raw = str(r[19] or "") if len(r) > 19 else ""
        sec = normalize_expense_section(sec_raw, source=src_s, recurring_id=rec_id, vehicle_id=veh_id, vehicle_expense_type=veh_exp_t)
        doc_raw = str(r[20] or "") if len(r) > 20 else ""
        doc_type = normalize_document_type(doc_raw, source=src_s, receipt_asset_uri=(str(r[10] or "") or None))
        doc_num = str(r[21] or "") if len(r) > 21 else ""
        odo = int(r[24]) if (len(r) > 24 and r[24] is not None) else None
        liters = round(float(r[25]), 3) if (len(r) > 25 and r[25] is not None) else None
        val_until = r[26].isoformat() if (len(r) > 26 and isinstance(r[26], dt.date)) else None
        veh_name = str(r[27] or "") if (len(r) > 27 and r[27]) else None
        veh_type = str(r[28] or "") if (len(r) > 28 and r[28]) else None
        raw_splits = r[29] if len(r) > 29 else []
        if isinstance(raw_splits, str):
            try:
                raw_splits = json.loads(raw_splits)
            except Exception:
                raw_splits = []
        payer_splits = [dict(s) for s in raw_splits if isinstance(s, Mapping) and s.get("payer")] if isinstance(raw_splits, list) else []
        if len(payer_splits) < 2:
            payer_splits = []
        raw_umeta = r[30] if len(r) > 30 else {}
        if isinstance(raw_umeta, str):
            try:
                raw_umeta = json.loads(raw_umeta)
            except Exception:
                raw_umeta = {}
        utility_meta = dict(raw_umeta) if isinstance(raw_umeta, Mapping) else {}
        paid_by_s = str(r[7] or "przemek")
        cur_s = str(r[3] or "PLN")
        split_mode = str(payer_splits[0].get("mode") or "percent") if payer_splits else "single"
        if lightweight:
            norm_items = r[13] if isinstance(r[13], list) else []
            item_breakdown: list[dict[str, Any]] = []
        else:
            norm_items = ExpenseManager._normalize_expense_items(r[13]) if isinstance(r[13], list) else []
            item_breakdown = (
                summarize_single_receipt_categories(norm_items, expense_category=cat_s, merchant=merch_s)
                if norm_items
                else []
            )
        return {
            "expense_id": int(r[0]),
            "title": str(r[1]),
            "amount": float(r[2]),
            "currency": cur_s,
            "category": cat_s,
            "merchant": merch_s,
            "scope": str(r[6] or "HOUSEHOLD"),
            "paid_by": paid_by_s,
            "payer_splits": payer_splits,
            "is_split_payer": len(payer_splits) >= 2,
            "payer_split_mode": split_mode,
            "payer_display": format_payer_splits_label(paid_by_s, payer_splits, currency=cur_s, include_amounts=False),
            "beneficiary": ben,
            "beneficiary_label": beneficiary_label(ben),
            "expense_date": r[8].isoformat() if r[8] else None,
            "source": src_s,
            "expense_section": sec,
            "expense_section_label": EXPENSE_SECTION_LABELS.get(sec, sec),
            "document_type": doc_type,
            "document_type_label": DOCUMENT_TYPE_LABELS.get(doc_type, doc_type),
            "document_number": doc_num,
            "receipt_asset_uri": str(r[10] or "") or None,
            "recurring_id": rec_id,
            "recurring_period_key": str(r[12] or "") or None,
            "vehicle_id": veh_id,
            "vehicle_name": veh_name,
            "vehicle_type": veh_type,
            "vehicle_expense_type": veh_exp_t or None,
            "vehicle_expense_type_label": VEHICLE_EXPENSE_TYPE_LABELS.get(veh_exp_t, "") if veh_exp_t else None,
            "odometer_km": odo,
            "fuel_liters": liters,
            "valid_until": val_until,
            "items": norm_items,
            "items_category_breakdown": item_breakdown,
            "utility_meta": utility_meta,
            "l3_fact_id": int(r[14]) if r[14] is not None else None,
            "notes": str(r[15] or ""),
            "created_at": r[16].isoformat() if r[16] else None,
            "updated_at": r[17].isoformat() if r[17] else None,
        }

    @staticmethod
    def _recurring_row(r: tuple[Any, ...], *, stats: Mapping[str, Any] | None = None) -> dict[str, Any]:
        raw_amt_dec = Decimal(str(r[2])).quantize(Decimal("0.01")) if r[2] is not None else None
        raw_hist = r[26] if len(r) > 26 else []
        amount_history = normalize_amount_history(raw_hist)
        cur_amt_dec, next_rate_change = effective_current_and_next_rate(raw_amt_dec, amount_history)
        amt = float(cur_amt_dec) if cur_amt_dec is not None else None
        next_due_iso = r[13].isoformat() if r[13] else None
        next_due_amt_dec = (
            resolve_recurring_amount_for_date(raw_amt_dec, amount_history, next_due_iso)
            if (raw_amt_dec is not None and next_due_iso)
            else cur_amt_dec
        )
        next_due_amt = float(next_due_amt_dec) if next_due_amt_dec is not None else None
        cad = str(r[8] or "monthly")
        ic = int(r[9] or 1)
        ben = str(r[21] or "dom") if len(r) > 21 else "dom"
        veh_id = int(r[22]) if (len(r) > 22 and r[22] is not None) else None
        veh_et = str(r[23] or "") if len(r) > 23 else ""
        veh_name = str(r[24] or "") if (len(r) > 24 and r[24]) else None
        raw_splits = r[25] if len(r) > 25 else []
        if isinstance(raw_splits, str):
            try:
                raw_splits = json.loads(raw_splits)
            except Exception:
                raw_splits = []
        payer_splits = [dict(s) for s in raw_splits if isinstance(s, Mapping) and s.get("payer")] if isinstance(raw_splits, list) else []
        if len(payer_splits) < 2:
            payer_splits = []
        paid_by_s = str(r[7] or "przemek")
        cur_s = str(r[3] or "PLN")
        split_mode = str(payer_splits[0].get("mode") or "percent") if payer_splits else "single"
        meq = monthly_equivalent(amt, cad, ic)
        st = dict(stats or {})
        last_act = st.get("last_actual_amount")
        avg_act = st.get("avg_actual_amount")
        est_meq = meq
        if est_meq is None and avg_act is not None and cad != "once":
            est_meq = monthly_equivalent(float(avg_act), cad, ic)
        return {
            "recurring_id": int(r[0]),
            "title": str(r[1]),
            "amount": amt,
            "base_amount": float(raw_amt_dec) if raw_amt_dec is not None else None,
            "next_due_amount": next_due_amt,
            "amount_history": amount_history,
            "next_rate_change": next_rate_change,
            "is_variable_amount": amt is None,
            "is_one_time": cad == "once",
            "monthly_equivalent": round(meq, 2) if meq is not None else None,
            "estimated_monthly_equivalent": round(est_meq, 2) if est_meq is not None else None,
            "last_actual_amount": round(float(last_act), 2) if last_act is not None else None,
            "avg_actual_amount": round(float(avg_act), 2) if avg_act is not None else None,
            "paid_this_month": bool(st.get("paid_this_month", False)),
            "prepaid_ahead_count": int(st.get("prepaid_ahead_count") or 0),
            "prepaid_ahead_total_pln": round(float(st.get("prepaid_ahead_total_pln") or 0.0), 2),
            "prepaid_until": st.get("prepaid_until"),
            "pending_forecasts": list(st.get("pending_forecasts") or []),
            "pending_forecasts_count": len(st.get("pending_forecasts") or []),
            "pending_forecasts_total_pln": round(
                sum(float(p.get("amount") or 0.0) for p in (st.get("pending_forecasts") or [])),
                2,
            ),
            "logged_count": int(st.get("logged_count") or 0),
            "utility_schedule": st.get("utility_schedule"),
            "currency": cur_s,
            "category": str(r[4] or "dom i rachunki"),
            "merchant": str(r[5] or ""),
            "scope": str(r[6] or "HOUSEHOLD"),
            "paid_by": paid_by_s,
            "payer_splits": payer_splits,
            "is_split_payer": len(payer_splits) >= 2,
            "payer_split_mode": split_mode,
            "payer_display": format_payer_splits_label(paid_by_s, payer_splits, currency=cur_s, include_amounts=False),
            "beneficiary": ben,
            "beneficiary_label": beneficiary_label(ben),
            "cadence": cad,
            "interval_count": ic,
            "day_of_month": int(r[10]) if r[10] is not None else None,
            "start_date": r[11].isoformat() if r[11] else None,
            "end_date": r[12].isoformat() if r[12] else None,
            "next_due_date": next_due_iso,
            "auto_log": bool(r[14]) if (amt is not None and cad != "once") else False,
            "remind_days_before": int(r[15] or 0),
            "active": bool(r[16]),
            "notes": str(r[17] or ""),
            "vehicle_id": veh_id,
            "vehicle_name": veh_name,
            "vehicle_expense_type": veh_et or None,
            "last_generated_at": r[18].isoformat() if r[18] else None,
            "created_at": r[19].isoformat() if r[19] else None,
            "updated_at": r[20].isoformat() if r[20] else None,
        }

    @staticmethod
    def _sync_vehicle_metadata_after_expense(
        cur: Any,
        *,
        vehicle_id: int | None,
        vehicle_expense_type: str,
        odometer_km: int | None,
        valid_until: dt.date | None,
    ) -> None:
        if not vehicle_id:
            return
        try:
            cur.execute("SAVEPOINT sp_veh_sync")
            if odometer_km is not None and odometer_km > 0:
                cur.execute(
                    """
                    UPDATE vehicles
                    SET current_odometer_km = GREATEST(COALESCE(current_odometer_km, 0), %s),
                        updated_at = NOW()
                    WHERE vehicle_id = %s
                    """,
                    (int(odometer_km), int(vehicle_id)),
                )
            if valid_until is not None:
                if vehicle_expense_type == "insurance":
                    cur.execute(
                        """
                        UPDATE vehicles
                        SET insurance_valid_until = %s, updated_at = NOW()
                        WHERE vehicle_id = %s
                          AND (insurance_valid_until IS NULL OR insurance_valid_until < %s)
                        """,
                        (valid_until, int(vehicle_id), valid_until),
                    )
                elif vehicle_expense_type == "inspection":
                    cur.execute(
                        """
                        UPDATE vehicles
                        SET inspection_valid_until = %s, updated_at = NOW()
                        WHERE vehicle_id = %s
                          AND (inspection_valid_until IS NULL OR inspection_valid_until < %s)
                        """,
                        (valid_until, int(vehicle_id), valid_until),
                    )
            cur.execute("RELEASE SAVEPOINT sp_veh_sync")
        except Exception as exc:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT sp_veh_sync")
            except Exception:
                pass
            log.debug("Vehicle metadata auto-sync skipped: %s", exc)

    def _fetch_expense_by_id(self, cur: Any, expense_id: int) -> dict[str, Any] | None:
        cur.execute(
            f"""
            SELECT {_EXPENSE_SELECT_COLS}
            FROM expenses e
            LEFT JOIN vehicles v ON v.vehicle_id = e.vehicle_id
            WHERE e.expense_id = %s
            """,
            (int(expense_id),),
        )
        row = cur.fetchone()
        return self._expense_row(row) if row is not None else None

    def add_expense(
        self,
        *,
        title: str,
        amount: Any,
        currency: str = "PLN",
        category: str = "",
        merchant: str = "",
        scope: str | None = None,
        private: bool = False,
        paid_by: str = "przemek",
        payer_splits: Any = None,
        beneficiary: str = "",
        expense_date: Any = None,
        source: str = "manual",
        expense_section: str = "",
        document_type: str = "",
        document_number: str = "",
        receipt_asset_uri: str | None = None,
        external_receipt_key: str | None = None,
        recurring_id: int | None = None,
        recurring_period_key: str | None = None,
        vehicle_id: Any = None,
        vehicle_expense_type: str = "",
        odometer_km: Any = None,
        fuel_liters: Any = None,
        valid_until: Any = None,
        items: Sequence[Any] | None = None,
        utility_meta: Mapping[str, Any] | None = None,
        notes: str = "",
        allow_negative: bool = False,
    ) -> dict[str, Any]:
        clean_title = re.sub(r"\s+", " ", str(title or "").strip())
        clean_merch = str(merchant or "").strip()[:120]
        if not clean_title:
            clean_title = f"Zakupy: {clean_merch}" if clean_merch else "Wydatek"
        dec_amount = parse_decimal_amount(amount, allow_negative=allow_negative)
        eff_cur = (str(currency or "PLN").strip().upper() or "PLN")[:8]
        eff_vid: int | None = None
        if vehicle_id not in (None, "", "none", "null"):
            try:
                v_i = int(vehicle_id)
                if v_i > 0:
                    eff_vid = v_i
            except (TypeError, ValueError):
                pass
        eff_vet = normalize_vehicle_expense_type(vehicle_expense_type)
        eff_sec = normalize_expense_section(
            expense_section,
            source=source,
            recurring_id=recurring_id,
            vehicle_id=eff_vid,
            vehicle_expense_type=eff_vet,
        )
        if eff_sec == "vehicles" and not eff_vet:
            eff_vet = "other"
        eff_doc_type = normalize_document_type(document_type, source=source, receipt_asset_uri=receipt_asset_uri)
        eff_doc_num = str(document_number or "").strip()[:80]
        eff_cat = guess_expense_category(
            clean_title,
            clean_merch,
            category or ("transport i auto" if eff_sec == "vehicles" else ("dom i rachunki" if eff_sec == "bills" else "")),
        )
        eff_payer, eff_splits = normalize_payer_splits(
            payer_splits,
            total_amount=dec_amount,
            currency=eff_cur,
            fallback_payer=paid_by or "przemek",
        )
        eff_scope = normalize_scope(scope, private=private, requester_id=eff_payer)
        eff_ben = normalize_beneficiary(
            beneficiary, scope=eff_scope, category=eff_cat, title=clean_title, merchant=clean_merch
        )
        eff_date = parse_date_safe(expense_date)
        eff_odo: int | None = None
        if odometer_km not in (None, ""):
            try:
                ov = int(float(str(odometer_km).replace(" ", "").replace(",", ".")))
                if ov > 0:
                    eff_odo = ov
            except (TypeError, ValueError):
                pass
        eff_liters: Decimal | None = None
        if fuel_liters not in (None, ""):
            try:
                lv = Decimal(str(fuel_liters).replace(" ", "").replace(",", ".")).quantize(Decimal("0.001"))
                if lv > Decimal("0"):
                    eff_liters = lv
            except (InvalidOperation, ValueError):
                pass
        eff_valid_until = parse_date_safe(valid_until) if valid_until else None
        eff_items = self._normalize_expense_items(items)
        eff_umeta = dict(utility_meta) if isinstance(utility_meta, Mapping) else {}
        eff_notes = str(notes or "").strip()[:500]
        eff_ext_key = str(external_receipt_key or "").strip()[:160] or None

        with self.pg._tx() as cur:
            if recurring_period_key:
                cur.execute(
                    f"""
                    SELECT {_EXPENSE_SELECT_COLS}
                    FROM expenses e
                    LEFT JOIN vehicles v ON v.vehicle_id = e.vehicle_id
                    WHERE e.recurring_period_key = %s
                    """,
                    (recurring_period_key,),
                )
                ex = cur.fetchone()
                if ex is not None:
                    return {**self._expense_row(ex), "duplicate": True}

            if eff_ext_key:
                cur.execute(
                    f"""
                    SELECT {_EXPENSE_SELECT_COLS}
                    FROM expenses e
                    LEFT JOIN vehicles v ON v.vehicle_id = e.vehicle_id
                    WHERE e.external_receipt_key = %s
                    """,
                    (eff_ext_key,),
                )
                ex_r = cur.fetchone()
                if ex_r is not None:
                    return {**self._expense_row(ex_r), "duplicate": True}

            cur.execute(
                """
                INSERT INTO expenses (
                    title, amount, currency, category, merchant, scope, paid_by, payer_splits_json, beneficiary,
                    expense_date, source, expense_section, document_type, document_number,
                    receipt_asset_uri, external_receipt_key, recurring_id, recurring_period_key,
                    vehicle_id, vehicle_expense_type, odometer_km, fuel_liters, valid_until,
                    items_json, utility_meta_json, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                RETURNING expense_id
                """,
                (
                    clean_title, dec_amount, eff_cur, eff_cat, clean_merch, eff_scope, eff_payer,
                    json.dumps(eff_splits, ensure_ascii=False), eff_ben,
                    eff_date, source, eff_sec, eff_doc_type, eff_doc_num,
                    receipt_asset_uri, eff_ext_key, recurring_id, recurring_period_key,
                    eff_vid, eff_vet, eff_odo, eff_liters, eff_valid_until,
                    json.dumps(eff_items, ensure_ascii=False),
                    json.dumps(eff_umeta, ensure_ascii=False),
                    eff_notes,
                ),
            )
            new_id = int(cur.fetchone()[0])
            self._sync_vehicle_metadata_after_expense(
                cur,
                vehicle_id=eff_vid,
                vehicle_expense_type=eff_vet,
                odometer_km=eff_odo,
                valid_until=eff_valid_until,
            )
            l3_id = self._sync_l3_finance_fact(
                cur,
                title=clean_title,
                amount=dec_amount,
                currency=eff_cur,
                category=eff_cat,
                merchant=clean_merch,
                scope=eff_scope,
                paid_by=eff_payer,
                payer_splits=eff_splits,
                beneficiary=eff_ben,
                expense_date=eff_date,
                source=source,
                l3_fact_id=None,
                items=eff_items,
            )
            if l3_id is not None:
                cur.execute("UPDATE expenses SET l3_fact_id = %s WHERE expense_id = %s", (l3_id, new_id))
            exp = self._fetch_expense_by_id(cur, new_id)
            assert exp is not None
        self._notify_changed()
        if eff_items:
            try:
                from .domain_agents import AgentEventBus  # noqa: PLC0415

                AgentEventBus(self.pg).emit(
                    "receipt_items_logged",
                    source_agent="expenses_ledger",
                    scope=eff_scope,
                    payload={
                        "expense_id": exp["expense_id"],
                        "merchant": clean_merch,
                        "expense_date": eff_date.isoformat(),
                        "items_count": len(eff_items),
                        "source": source,
                    },
                )
            except Exception:
                pass
        return exp

    def update_expense(
        self,
        expense_id: int,
        *,
        title: str | None = None,
        amount: Any = _UNSET,
        currency: str | None = None,
        category: str | None = None,
        merchant: str | None = None,
        scope: str | None = None,
        paid_by: str | None = None,
        payer_splits: Any = _UNSET,
        beneficiary: str | None = None,
        expense_date: Any = None,
        expense_section: str | None = None,
        document_type: str | None = None,
        document_number: str | None = None,
        vehicle_id: Any = _UNSET,
        vehicle_expense_type: Any = _UNSET,
        odometer_km: Any = _UNSET,
        fuel_liters: Any = _UNSET,
        valid_until: Any = _UNSET,
        notes: str | None = None,
        receipt_asset_uri: Any = _UNSET,
        items: Any = _UNSET,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        with self.pg._tx() as cur:
            cur_exp = self._fetch_expense_by_id(cur, int(expense_id))
            if cur_exp is None:
                raise FileNotFoundError(f"Nie znaleziono wydatku #{expense_id}")
            if not include_vaults and cur_exp["scope"].startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do wydatku w sejfie (wymagany tryb DEBUG)")

            n_title = re.sub(r"\s+", " ", title.strip()) if title is not None and title.strip() else cur_exp["title"]
            cur_is_credit = float(cur_exp.get("amount") or 0.0) < 0.0 or bool(
                isinstance(cur_exp.get("utility_meta"), Mapping) and cur_exp["utility_meta"].get("is_credit_note")
            )
            n_amt = (
                parse_decimal_amount(amount, allow_negative=cur_is_credit)
                if (amount is not _UNSET and amount is not None and str(amount).strip() != "")
                else Decimal(str(cur_exp["amount"])).quantize(Decimal("0.01"))
            )
            n_cur = (currency.strip().upper()[:8] if currency else cur_exp["currency"])
            n_merch = merchant.strip()[:120] if merchant is not None else cur_exp["merchant"]
            n_cat = guess_expense_category(n_title, n_merch, category) if category is not None else cur_exp["category"]
            n_scope = normalize_scope(scope) if (scope and (scope in VALID_SCOPES or is_valid_scope_syntax(scope))) else cur_exp["scope"]
            base_payer = normalize_payer(paid_by, fallback=cur_exp["paid_by"]) if paid_by else cur_exp["paid_by"]
            if payer_splits is _UNSET:
                if cur_exp.get("payer_splits"):
                    n_payer, n_splits = recompute_payer_splits_for_amount(
                        cur_exp["payer_splits"], new_amount=n_amt, currency=n_cur, fallback_payer=base_payer
                    )
                else:
                    n_payer, n_splits = base_payer, []
            else:
                n_payer, n_splits = normalize_payer_splits(
                    payer_splits, total_amount=n_amt, currency=n_cur, fallback_payer=base_payer
                )
            n_ben = (
                normalize_beneficiary(beneficiary, scope=n_scope, category=n_cat, title=n_title, merchant=n_merch)
                if beneficiary is not None
                else cur_exp["beneficiary"]
            )
            n_date = parse_date_safe(expense_date, default=parse_date_safe(cur_exp["expense_date"]))
            n_notes = notes.strip()[:500] if notes is not None else cur_exp["notes"]
            n_rec_uri = (
                (str(receipt_asset_uri).strip() or None)
                if receipt_asset_uri is not _UNSET
                else cur_exp["receipt_asset_uri"]
            )
            if vehicle_id is _UNSET:
                n_vid = cur_exp.get("vehicle_id")
            elif vehicle_id in (None, "", "none", "null", 0, "0"):
                n_vid = None
            else:
                n_vid = int(vehicle_id)
            if vehicle_expense_type is _UNSET:
                n_vet = cur_exp.get("vehicle_expense_type") or ""
            elif vehicle_expense_type in (None, ""):
                n_vet = ""
            else:
                n_vet = normalize_vehicle_expense_type(vehicle_expense_type)
            n_sec = (
                normalize_expense_section(expense_section, source=cur_exp["source"], recurring_id=cur_exp["recurring_id"], vehicle_id=n_vid, vehicle_expense_type=n_vet)
                if expense_section is not None and str(expense_section).strip()
                else cur_exp.get("expense_section", "purchases")
            )
            if n_sec == "vehicles" and not n_vet:
                n_vet = "other"
            n_doc_type = (
                normalize_document_type(document_type, source=cur_exp["source"], receipt_asset_uri=n_rec_uri)
                if document_type is not None and str(document_type).strip()
                else cur_exp.get("document_type", "manual")
            )
            n_doc_num = str(document_number).strip()[:80] if document_number is not None else (cur_exp.get("document_number") or "")
            if odometer_km is _UNSET:
                n_odo = cur_exp.get("odometer_km")
            elif odometer_km in (None, ""):
                n_odo = None
            else:
                n_odo = max(0, int(float(str(odometer_km).replace(" ", "").replace(",", ".")))) or None
            if fuel_liters is _UNSET:
                n_liters = Decimal(str(cur_exp["fuel_liters"])).quantize(Decimal("0.001")) if cur_exp.get("fuel_liters") is not None else None
            elif fuel_liters in (None, ""):
                n_liters = None
            else:
                n_liters = Decimal(str(fuel_liters).replace(" ", "").replace(",", ".")).quantize(Decimal("0.001"))
                if n_liters <= Decimal("0"):
                    n_liters = None
            if valid_until is _UNSET:
                n_valid = parse_date_safe(cur_exp["valid_until"]) if cur_exp.get("valid_until") else None
            elif valid_until in (None, ""):
                n_valid = None
            else:
                n_valid = parse_date_safe(valid_until)
            n_items = (
                self._normalize_expense_items(items)
                if (items is not _UNSET and isinstance(items, (list, tuple)))
                else cur_exp["items"]
            )

            l3_id = self._sync_l3_finance_fact(
                cur,
                title=n_title,
                amount=n_amt,
                currency=n_cur,
                category=n_cat,
                merchant=n_merch,
                scope=n_scope,
                paid_by=n_payer,
                payer_splits=n_splits,
                beneficiary=n_ben,
                expense_date=n_date,
                source=cur_exp["source"],
                l3_fact_id=cur_exp["l3_fact_id"],
                items=n_items,
            )
            cur.execute(
                """
                UPDATE expenses
                SET title = %s, amount = %s, currency = %s, category = %s, merchant = %s,
                    scope = %s, paid_by = %s, payer_splits_json = %s::jsonb, beneficiary = %s, expense_date = %s, notes = %s,
                    expense_section = %s, document_type = %s, document_number = %s,
                    vehicle_id = %s, vehicle_expense_type = %s, odometer_km = %s,
                    fuel_liters = %s, valid_until = %s,
                    receipt_asset_uri = %s, items_json = %s::jsonb, l3_fact_id = %s, updated_at = NOW()
                WHERE expense_id = %s
                """,
                (
                    n_title, n_amt, n_cur, n_cat, n_merch, n_scope, n_payer,
                    json.dumps(n_splits, ensure_ascii=False), n_ben,
                    n_date, n_notes, n_sec, n_doc_type, n_doc_num,
                    n_vid, n_vet, n_odo, n_liters, n_valid,
                    n_rec_uri, json.dumps(n_items, ensure_ascii=False),
                    l3_id, int(expense_id),
                ),
            )
            self._sync_vehicle_metadata_after_expense(
                cur,
                vehicle_id=n_vid,
                vehicle_expense_type=n_vet,
                odometer_km=n_odo,
                valid_until=n_valid,
            )
            out = self._fetch_expense_by_id(cur, int(expense_id))
            assert out is not None
        self._notify_changed()
        return out

    def delete_expenses(self, expense_ids: Sequence[int], *, include_vaults: bool = False) -> dict[str, Any]:
        ids = [int(x) for x in expense_ids if str(x).isdigit()]
        if not ids:
            return {"deleted": 0}
        with self.pg._tx() as cur:
            guard = "" if include_vaults else "AND scope = 'HOUSEHOLD'"
            cur.execute(f"SELECT expense_id, l3_fact_id FROM expenses WHERE expense_id = ANY(%s) {guard}", (ids,))
            found = cur.fetchall()
            del_ids = [int(r[0]) for r in found]
            l3_ids = [int(r[1]) for r in found if r[1] is not None]
            if l3_ids:
                cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s) AND category = 'finance'", (l3_ids,))
            if del_ids:
                cur.execute("DELETE FROM expenses WHERE expense_id = ANY(%s)", (del_ids,))
        if del_ids:
            self._notify_changed()
        return {"deleted": len(del_ids), "expense_ids": del_ids}

    def list_expenses(
        self,
        *,
        month: str = "",
        year: str | int = "",
        date_from: str = "",
        date_to: str = "",
        category: str = "",
        scope: str = "",
        paid_by: str = "",
        beneficiary: str = "",
        source: str = "",
        section: str = "",
        document_type: str = "",
        vehicle_id: str | int = "",
        vehicle_expense_type: str = "",
        q: str = "",
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        limit: int = 300,
        lightweight: bool = False,
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if allowed_scopes is not None:
            conds.append("e.scope = ANY(%s)")
            params.append(list(allowed_scopes))
        elif not include_vaults:
            conds.append("e.scope = 'HOUSEHOLD'")
        scope_vals = [s for s in ShoppingListManager._csv_tokens(scope) if s in VALID_SCOPES or is_valid_scope_syntax(s)]
        if scope_vals:
            conds.append("e.scope = ANY(%s)")
            params.append(scope_vals)
        year_s = str(year or "").strip()
        if date_from and date_from.strip() or date_to and date_to.strip():
            if date_from and date_from.strip():
                conds.append("e.expense_date >= %s::date")
                params.append(date_from.strip()[:10])
            if date_to and date_to.strip():
                conds.append("e.expense_date <= %s::date")
                params.append(date_to.strip()[:10])
        elif month and re.fullmatch(r"\d{4}-\d{2}", month.strip()):
            y, m = map(int, month.strip().split("-"))
            d0 = dt.date(y, m, 1)
            d1 = dt.date(y, m, calendar.monthrange(y, m)[1])
            conds.append("e.expense_date BETWEEN %s AND %s")
            params.extend([d0, d1])
        elif year_s and re.fullmatch(r"\d{4}", year_s):
            yr = int(year_s)
            conds.append("e.expense_date BETWEEN %s AND %s")
            params.extend([dt.date(yr, 1, 1), dt.date(yr, 12, 31)])
        cat_vals = ShoppingListManager._csv_tokens(category, lower=True)
        if cat_vals:
            conds.append("LOWER(e.category) = ANY(%s)")
            params.append(cat_vals)
        payer_vals = ShoppingListManager._csv_tokens(paid_by, lower=True)
        if payer_vals:
            want_split = "split" in payer_vals
            person_vals = [p for p in payer_vals if p != "split"]
            p_or: list[str] = []
            if person_vals:
                p_or.append(
                    "(LOWER(e.paid_by) = ANY(%s) OR EXISTS ("
                    "SELECT 1 FROM jsonb_array_elements(COALESCE(e.payer_splits_json, '[]'::jsonb)) _ps "
                    "WHERE LOWER(_ps->>'payer') = ANY(%s)))"
                )
                params.extend([person_vals, person_vals])
            if want_split:
                p_or.append("jsonb_array_length(COALESCE(e.payer_splits_json, '[]'::jsonb)) >= 2")
            if p_or:
                conds.append("(" + " OR ".join(p_or) + ")")
        ben_vals = ShoppingListManager._csv_tokens(beneficiary, lower=True)
        if ben_vals:
            conds.append("LOWER(e.beneficiary) = ANY(%s)")
            params.append(ben_vals)
        src_vals = ShoppingListManager._csv_tokens(source, lower=True)
        if src_vals:
            conds.append("LOWER(e.source) = ANY(%s)")
            params.append(src_vals)
        sec_vals = [normalize_expense_section(s) for s in ShoppingListManager._csv_tokens(section, lower=True)]
        if sec_vals:
            sec_or: list[str] = []
            for sv in dict.fromkeys(sec_vals):
                if sv == "vehicles":
                    sec_or.append("(e.expense_section = 'vehicles' OR e.vehicle_id IS NOT NULL)")
                elif sv == "bills":
                    sec_or.append("(e.expense_section = 'bills' OR e.recurring_id IS NOT NULL OR LOWER(e.source) IN ('recurring', 'bill', 'bill_onetime'))")
                else:
                    sec_or.append("e.expense_section = 'purchases'")
            conds.append("(" + " OR ".join(sec_or) + ")")
        doc_vals = [normalize_document_type(d) for d in ShoppingListManager._csv_tokens(document_type, lower=True)]
        if doc_vals:
            conds.append("LOWER(e.document_type) = ANY(%s)")
            params.append(list(dict.fromkeys(doc_vals)))
        vid_toks = ShoppingListManager._csv_tokens(str(vehicle_id or ""), lower=True)
        if vid_toks:
            want_none = any(t in ("none", "unassigned", "0") for t in vid_toks)
            num_vids = [int(t) for t in vid_toks if t.isdigit() and int(t) > 0]
            if want_none and num_vids:
                conds.append("(e.vehicle_id IS NULL OR e.vehicle_id = ANY(%s))")
                params.append(num_vids)
            elif want_none:
                conds.append("e.vehicle_id IS NULL")
            elif num_vids:
                conds.append("e.vehicle_id = ANY(%s)")
                params.append(num_vids)
        vet_vals = [normalize_vehicle_expense_type(t) for t in ShoppingListManager._csv_tokens(vehicle_expense_type, lower=True)]
        vet_vals = [t for t in vet_vals if t]
        if vet_vals:
            conds.append("LOWER(e.vehicle_expense_type) = ANY(%s)")
            params.append(list(dict.fromkeys(vet_vals)))
        if q and q.strip():
            like = f"%{q.strip()}%"
            conds.append("(e.title ILIKE %s OR e.merchant ILIKE %s OR e.category ILIKE %s OR e.notes ILIKE %s OR e.beneficiary ILIKE %s OR e.document_number ILIKE %s OR COALESCE(v.name, '') ILIKE %s OR e.items_json::text ILIKE %s)")
            params.extend([like, like, like, like, like, like, like, like])
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        lim = max(1, min(int(limit or 300), 5000))
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT {_EXPENSE_SELECT_COLS}
                FROM expenses e
                LEFT JOIN vehicles v ON v.vehicle_id = e.vehicle_id
                {where}
                ORDER BY e.expense_date DESC, e.expense_id DESC
                LIMIT %s
                """,
                (*params, lim),
            )
            return [self._expense_row(r, lightweight=lightweight) for r in cur.fetchall()]

    def _fetch_recurring_by_id(self, cur: Any, recurring_id: int) -> dict[str, Any] | None:
        cur.execute(
            f"""
            SELECT {_RECURRING_SELECT_COLS}
            FROM recurring_expenses r
            LEFT JOIN vehicles v ON v.vehicle_id = r.vehicle_id
            WHERE r.recurring_id = %s
            """,
            (int(recurring_id),),
        )
        row = cur.fetchone()
        return self._recurring_row(row) if row is not None else None

    def add_recurring(
        self,
        *,
        title: str,
        amount: Any = None,
        currency: str = "PLN",
        category: str = "",
        merchant: str = "",
        scope: str | None = None,
        private: bool = False,
        paid_by: str = "przemek",
        payer_splits: Any = None,
        beneficiary: str = "",
        cadence: str = "monthly",
        interval_count: int = 1,
        day_of_month: int | None = None,
        start_date: Any = None,
        end_date: Any = None,
        next_due_date: Any = None,
        auto_log: bool = True,
        remind_days_before: int = 3,
        vehicle_id: Any = None,
        vehicle_expense_type: str = "",
        notes: str = "",
        amount_history: Any = None,
    ) -> dict[str, Any]:
        clean_title = re.sub(r"\s+", " ", str(title or "").strip())
        if not clean_title:
            raise ValueError("Podaj nazwę opłaty")
        dec_amt = parse_optional_decimal_amount(amount)
        cad = (cadence or "monthly").strip().lower()
        if cad not in RECURRING_CADENCES:
            raise ValueError(f"Nieobsługiwana częstotliwość: {cadence!r}")
        ic = 1 if cad == "once" else max(1, min(int(interval_count or 1), 24))
        eff_vid: int | None = None
        if vehicle_id not in (None, "", "none", "null", 0, "0"):
            try:
                v_i = int(vehicle_id)
                if v_i > 0:
                    eff_vid = v_i
            except (TypeError, ValueError):
                pass
        eff_vet = normalize_vehicle_expense_type(vehicle_expense_type) if (eff_vid or vehicle_expense_type) else ""
        eff_merch = str(merchant or "").strip()[:120]
        eff_cur = (currency or "PLN").strip().upper()[:8]
        eff_cat = guess_expense_category(clean_title, eff_merch, category or ("transport i auto" if eff_vid else "dom i rachunki"))
        eff_payer, eff_splits = normalize_payer_splits(
            payer_splits,
            total_amount=dec_amt,
            currency=eff_cur,
            fallback_payer=paid_by or "przemek",
        )
        eff_scope = normalize_scope(scope, private=private, requester_id=eff_payer)
        eff_ben = normalize_beneficiary(
            beneficiary, scope=eff_scope, category=eff_cat, title=clean_title, merchant=eff_merch
        )
        sd = parse_date_safe(start_date, default=dt.date.today())
        ed = parse_date_safe(end_date) if end_date else None
        dom = max(1, min(31, int(day_of_month))) if day_of_month not in (None, "") else (sd.day if cad in ("monthly", "quarterly", "yearly") else None)
        if next_due_date:
            nd = parse_date_safe(next_due_date)
        elif dom and cad in ("monthly", "quarterly", "yearly"):
            last_d = calendar.monthrange(sd.year, sd.month)[1]
            cand = dt.date(sd.year, sd.month, min(dom, last_d))
            nd = cand if cand >= sd else advance_due_date(cand, cad, interval_count=ic, day_of_month=dom)
        else:
            nd = sd
        rem_days = max(0, min(30, int(remind_days_before if remind_days_before is not None else 3)))
        # Variable-amount or one-time bills cannot auto-log blindly without explicit confirmation
        eff_auto_log = bool(auto_log) if (dec_amt is not None and cad != "once") else False
        eff_hist = normalize_amount_history(amount_history)
        if not eff_hist and dec_amt is not None and cad != "once":
            eff_hist = [{"effective_from": sd.isoformat(), "amount": round(float(dec_amt), 2), "note": "Stawka początkowa"}]
        if dec_amt is not None and eff_hist:
            cur_eff, _ = effective_current_and_next_rate(dec_amt, eff_hist)
            if cur_eff is not None:
                dec_amt = cur_eff

        with self.pg._tx() as cur:
            cur.execute(
                """
                INSERT INTO recurring_expenses (
                    title, amount, currency, category, merchant, scope, paid_by, payer_splits_json, beneficiary,
                    cadence, interval_count, day_of_month, start_date, end_date,
                    next_due_date, auto_log, remind_days_before, active, notes,
                    vehicle_id, vehicle_expense_type, amount_history_json
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s, %s, %s::jsonb)
                RETURNING recurring_id
                """,
                (
                    clean_title, dec_amt, eff_cur, eff_cat, eff_merch,
                    eff_scope, eff_payer, json.dumps(eff_splits, ensure_ascii=False), eff_ben,
                    cad, ic, dom, sd, ed, nd, eff_auto_log, rem_days,
                    str(notes or "").strip()[:500], eff_vid, eff_vet,
                    json.dumps(eff_hist, ensure_ascii=False),
                ),
            )
            new_rid = int(cur.fetchone()[0])
            rec = self._fetch_recurring_by_id(cur, new_rid)
            assert rec is not None
        # Retroactively link already-synced utility provider invoices if this new rule tracks gas or electricity!
        if self.is_gas_utility_recurring(rec):
            try:
                linked = self.link_provider_expenses_to_recurring(new_rid, provider_source="eparagon_myorlen", include_vaults=True)
                if linked.get("linked_count"):
                    with self.pg._tx() as cur2:
                        refreshed = self._fetch_recurring_by_id(cur2, new_rid)
                        if refreshed is not None:
                            rec = refreshed
            except Exception as exc:
                log.debug("Retroactive myORLEN link on add_recurring skipped: %s", exc)
        if self.is_electricity_utility_recurring(rec):
            try:
                linked = self.link_provider_expenses_to_recurring(new_rid, provider_source="eparagon_tauron", include_vaults=True)
                if linked.get("linked_count"):
                    with self.pg._tx() as cur2:
                        refreshed = self._fetch_recurring_by_id(cur2, new_rid)
                        if refreshed is not None:
                            rec = refreshed
            except Exception as exc:
                log.debug("Retroactive TAURON link on add_recurring skipped: %s", exc)
        self._notify_changed()
        return rec

    def update_recurring(
        self,
        recurring_id: int,
        *,
        title: str | None = None,
        amount: Any = _UNSET,
        currency: str | None = None,
        category: str | None = None,
        merchant: str | None = None,
        scope: str | None = None,
        paid_by: str | None = None,
        payer_splits: Any = _UNSET,
        beneficiary: str | None = None,
        cadence: str | None = None,
        interval_count: int | None = None,
        day_of_month: Any = _UNSET,
        start_date: Any = _UNSET,
        end_date: Any = _UNSET,
        next_due_date: Any = None,
        auto_log: bool | None = None,
        remind_days_before: int | None = None,
        active: bool | None = None,
        vehicle_id: Any = _UNSET,
        vehicle_expense_type: Any = _UNSET,
        notes: str | None = None,
        amount_effective_from: Any = None,
        amount_change_note: str = "",
        amount_history: Any = _UNSET,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Update a recurring bill rule WITHOUT ever altering already-booked `expenses` instances.

        When a fixed recurring rule's amount changes, the prior and new amounts are recorded in
        `amount_history_json` with their `effective_from` dates so future bookings & historical
        backfills resolve the right rate per date while every existing booked instance stays intact.
        """
        with self.pg._tx() as cur:
            cur_r = self._fetch_recurring_by_id(cur, int(recurring_id))
            if cur_r is None:
                raise FileNotFoundError(f"Nie znaleziono opłaty #{recurring_id}")
            if not include_vaults and cur_r["scope"].startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do wydatku w sejfie (wymagany tryb DEBUG)")

            n_title = re.sub(r"\s+", " ", title.strip()) if title is not None and title.strip() else cur_r["title"]
            old_amt_dec = Decimal(str(cur_r["amount"])).quantize(Decimal("0.01")) if cur_r["amount"] is not None else None
            if amount is _UNSET:
                n_amt = old_amt_dec
            else:
                n_amt = parse_optional_decimal_amount(amount)
            n_cur = currency.strip().upper()[:8] if currency else cur_r["currency"]
            n_merch = merchant.strip()[:120] if merchant is not None else cur_r["merchant"]
            n_cat = guess_expense_category(n_title, n_merch, category) if category is not None else cur_r["category"]
            n_scope = normalize_scope(scope) if (scope and (scope in VALID_SCOPES or is_valid_scope_syntax(scope))) else cur_r["scope"]
            n_cad = cadence.strip().lower() if (cadence and cadence.strip().lower() in RECURRING_CADENCES) else cur_r["cadence"]
            n_ic = 1 if n_cad == "once" else (max(1, min(24, int(interval_count))) if interval_count is not None else cur_r["interval_count"])
            if day_of_month is _UNSET or day_of_month is ...:
                n_dom = cur_r["day_of_month"]
            elif day_of_month in (None, ""):
                n_dom = None
            else:
                n_dom = max(1, min(31, int(day_of_month)))
            if start_date is _UNSET or start_date in (None, ""):
                n_start = parse_date_safe(cur_r["start_date"])
            else:
                n_start = parse_date_safe(start_date, default=parse_date_safe(cur_r["start_date"]))
            if end_date is _UNSET:
                n_end = parse_date_safe(cur_r["end_date"]) if cur_r.get("end_date") else None
            elif end_date in (None, ""):
                n_end = None
            else:
                n_end = parse_date_safe(end_date)
            n_due = parse_date_safe(next_due_date, default=parse_date_safe(cur_r["next_due_date"]))

            # Preserve exact count & earliest date of already-booked instances (never mutated!)
            earliest_booked: dt.date | None = None
            booked_count = 0
            try:
                cur.execute(
                    "SELECT COUNT(*), MIN(expense_date) FROM expenses WHERE recurring_id = %s",
                    (int(recurring_id),),
                )
                b_row = cur.fetchone()
                if b_row is not None:
                    booked_count = int(b_row[0] or 0)
                    if b_row[1] is not None:
                        earliest_booked = parse_date_safe(b_row[1])
            except Exception:
                pass
            baseline_d = min(d for d in (n_start, earliest_booked) if d is not None) if earliest_booked else n_start

            # Track fixed-fee amount changes in `amount_history_json`
            cur_hist = normalize_amount_history(cur_r.get("amount_history"))
            if amount_history is not _UNSET:
                n_hist = normalize_amount_history(amount_history)
                if n_amt is not None:
                    if amount is not _UNSET and old_amt_dec != n_amt and (amount_effective_from or not n_hist):
                        eff_d = parse_date_safe(amount_effective_from, default=dt.date.today()) if amount_effective_from else dt.date.today()
                        n_hist = record_recurring_amount_change(
                            n_hist,
                            old_amount=old_amt_dec,
                            new_amount=n_amt,
                            effective_from=eff_d,
                            baseline_date=baseline_d,
                            note=amount_change_note,
                        )
                    if n_hist:
                        cur_eff, _ = effective_current_and_next_rate(n_hist[-1]["amount"], n_hist)
                        if cur_eff is not None:
                            n_amt = cur_eff
            else:
                n_hist = cur_hist
                if n_amt is not None and n_cad != "once" and (old_amt_dec != n_amt or bool(amount_effective_from)):
                    eff_d = parse_date_safe(amount_effective_from, default=dt.date.today()) if amount_effective_from else dt.date.today()
                    n_hist = record_recurring_amount_change(
                        n_hist,
                        old_amount=old_amt_dec,
                        new_amount=n_amt,
                        effective_from=eff_d,
                        baseline_date=baseline_d,
                        note=amount_change_note,
                    )
                    cur_eff, _ = effective_current_and_next_rate(n_amt, n_hist)
                    if cur_eff is not None:
                        n_amt = cur_eff

            base_payer = normalize_payer(paid_by, fallback=cur_r["paid_by"]) if paid_by else cur_r["paid_by"]
            if payer_splits is _UNSET:
                if cur_r.get("payer_splits"):
                    n_payer, n_splits = recompute_payer_splits_for_amount(
                        cur_r["payer_splits"], new_amount=n_amt, currency=n_cur, fallback_payer=base_payer
                    )
                else:
                    n_payer, n_splits = base_payer, []
            else:
                n_payer, n_splits = normalize_payer_splits(
                    payer_splits, total_amount=n_amt, currency=n_cur, fallback_payer=base_payer
                )
            n_ben = (
                normalize_beneficiary(beneficiary, scope=n_scope, category=n_cat, title=n_title, merchant=n_merch)
                if beneficiary is not None
                else cur_r["beneficiary"]
            )
            n_auto = (bool(auto_log) if auto_log is not None else cur_r["auto_log"]) if (n_amt is not None and n_cad != "once") else False
            n_rem = max(0, min(30, int(remind_days_before))) if remind_days_before is not None else cur_r["remind_days_before"]
            n_act = bool(active) if active is not None else cur_r["active"]
            n_notes = notes.strip()[:500] if notes is not None else cur_r["notes"]
            if vehicle_id is _UNSET:
                n_vid = cur_r.get("vehicle_id")
            elif vehicle_id in (None, "", "none", "null", 0, "0"):
                n_vid = None
            else:
                n_vid = int(vehicle_id)
            if vehicle_expense_type is _UNSET:
                n_vet = cur_r.get("vehicle_expense_type") or ""
            elif vehicle_expense_type in (None, ""):
                n_vet = ""
            else:
                n_vet = normalize_vehicle_expense_type(vehicle_expense_type)

            cur.execute(
                """
                UPDATE recurring_expenses
                SET title = %s, amount = %s, currency = %s, category = %s, merchant = %s,
                    scope = %s, paid_by = %s, payer_splits_json = %s::jsonb, beneficiary = %s, cadence = %s, interval_count = %s,
                    day_of_month = %s, start_date = %s, end_date = %s, next_due_date = %s,
                    auto_log = %s, remind_days_before = %s, active = %s, notes = %s,
                    vehicle_id = %s, vehicle_expense_type = %s, amount_history_json = %s::jsonb,
                    updated_at = NOW()
                WHERE recurring_id = %s
                """,
                (
                    n_title, n_amt, n_cur, n_cat, n_merch, n_scope, n_payer,
                    json.dumps(n_splits, ensure_ascii=False), n_ben, n_cad, n_ic,
                    n_dom, n_start, n_end, n_due, n_auto, n_rem, n_act, n_notes,
                    n_vid, n_vet, json.dumps(n_hist, ensure_ascii=False), int(recurring_id),
                ),
            )
            out = self._fetch_recurring_by_id(cur, int(recurring_id))
            assert out is not None
            out["preserved_booked_count"] = booked_count
        if self.is_gas_utility_recurring(out):
            try:
                self.link_provider_expenses_to_recurring(int(recurring_id), provider_source="eparagon_myorlen", include_vaults=include_vaults)
            except Exception as exc:
                log.debug("Retroactive myORLEN link on update_recurring skipped: %s", exc)
        if self.is_electricity_utility_recurring(out):
            try:
                self.link_provider_expenses_to_recurring(int(recurring_id), provider_source="eparagon_tauron", include_vaults=include_vaults)
            except Exception as exc:
                log.debug("Retroactive TAURON link on update_recurring skipped: %s", exc)
        self._notify_changed()
        return out

    def delete_recurring(self, recurring_ids: Sequence[int], *, include_vaults: bool = False) -> dict[str, Any]:
        ids = [int(x) for x in recurring_ids if str(x).isdigit()]
        if not ids:
            return {"deleted": 0}
        with self.pg._tx() as cur:
            guard = "" if include_vaults else "AND scope = 'HOUSEHOLD'"
            cur.execute(f"DELETE FROM recurring_expenses WHERE recurring_id = ANY(%s) {guard} RETURNING recurring_id", (ids,))
            deleted = [int(r[0]) for r in cur.fetchall()]
        if deleted:
            self._notify_changed()
        return {"deleted": len(deleted), "recurring_ids": deleted}

    def list_recurring(
        self,
        *,
        active_only: bool = False,
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        paid_by: str = "",
        beneficiary: str = "",
        category: str = "",
        vehicle_id: str | int = "",
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if allowed_scopes is not None:
            conds.append("r.scope = ANY(%s)")
            params.append(list(allowed_scopes))
        elif not include_vaults:
            conds.append("r.scope = 'HOUSEHOLD'")
        if active_only:
            conds.append("r.active = TRUE")
        payer_vals = ShoppingListManager._csv_tokens(paid_by, lower=True)
        if payer_vals:
            want_split = "split" in payer_vals
            person_vals = [p for p in payer_vals if p != "split"]
            p_or: list[str] = []
            if person_vals:
                p_or.append(
                    "(LOWER(r.paid_by) = ANY(%s) OR EXISTS ("
                    "SELECT 1 FROM jsonb_array_elements(COALESCE(r.payer_splits_json, '[]'::jsonb)) _ps "
                    "WHERE LOWER(_ps->>'payer') = ANY(%s)))"
                )
                params.extend([person_vals, person_vals])
            if want_split:
                p_or.append("jsonb_array_length(COALESCE(r.payer_splits_json, '[]'::jsonb)) >= 2")
            if p_or:
                conds.append("(" + " OR ".join(p_or) + ")")
        ben_vals = ShoppingListManager._csv_tokens(beneficiary, lower=True)
        if ben_vals:
            conds.append("LOWER(r.beneficiary) = ANY(%s)")
            params.append(ben_vals)
        cat_vals = ShoppingListManager._csv_tokens(category, lower=True)
        if cat_vals:
            conds.append("LOWER(r.category) = ANY(%s)")
            params.append(cat_vals)
        vid_toks = [int(t) for t in ShoppingListManager._csv_tokens(str(vehicle_id or "")) if t.isdigit() and int(t) > 0]
        if vid_toks:
            conds.append("r.vehicle_id = ANY(%s)")
            params.append(vid_toks)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        today = dt.date.today()
        month_start = dt.date(today.year, today.month, 1)
        month_end = dt.date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT {_RECURRING_SELECT_COLS}
                FROM recurring_expenses r
                LEFT JOIN vehicles v ON v.vehicle_id = r.vehicle_id
                {where}
                ORDER BY r.active DESC, r.next_due_date ASC, r.recurring_id ASC
                """,
                tuple(params),
            )
            rows = cur.fetchall()
            rids = [int(r[0]) for r in rows]
            stats_map: dict[int, dict[str, Any]] = {}
            booked_ext_keys: set[str] = set()
            util_by_rid: dict[int, list[tuple[Any, Any, Any, Any]]] = {}
            if rids:
                cur.execute(
                    """
                    SELECT
                        recurring_id,
                        COUNT(*) AS cnt,
                        AVG(amount) AS avg_amt,
                        BOOL_OR(expense_date >= %s AND COALESCE((utility_meta_json->>'is_paid')::boolean, TRUE) = TRUE) AS paid_this_month,
                        (ARRAY_AGG(amount ORDER BY expense_date DESC, expense_id DESC))[1] AS last_amt
                    FROM expenses
                    WHERE recurring_id = ANY(%s)
                    GROUP BY recurring_id
                    """,
                    (month_start, rids),
                )
                for sr in cur.fetchall():
                    stats_map[int(sr[0])] = {
                        "logged_count": int(sr[1] or 0),
                        "avg_actual_amount": float(sr[2]) if sr[2] is not None else None,
                        "paid_this_month": bool(sr[3]),
                        "last_actual_amount": float(sr[4]) if sr[4] is not None else None,
                    }
                # Enrich recurring rules linked to utility bills (semi-annual TAURON, myORLEN, prepaid-in-advance forecasts)
                try:
                    cur.execute(
                        """
                        SELECT recurring_id, expense_date, amount, source, utility_meta_json
                        FROM expenses
                        WHERE recurring_id = ANY(%s)
                          AND (
                              source IN ('eparagon_tauron', 'eparagon_myorlen')
                              OR COALESCE(utility_meta_json->>'billing_cycle', '') = 'semi_annual'
                              OR COALESCE(utility_meta_json->>'billing_role', '') IN ('settlement', 'forecast')
                              OR COALESCE((utility_meta_json->>'is_forecast')::boolean, FALSE) = TRUE
                          )
                        ORDER BY expense_date DESC, expense_id DESC
                        """,
                        (rids,),
                    )
                    for ur in cur.fetchall():
                        util_by_rid.setdefault(int(ur[0]), []).append((ur[1], ur[2], ur[3], ur[4]))
                except Exception as exc:
                    log.debug("Utility recurring enrichment skipped: %s", exc)
                try:
                    cur.execute(
                        "SELECT external_receipt_key FROM expenses WHERE external_receipt_key IS NOT NULL AND recurring_id = ANY(%s)",
                        (rids,),
                    )
                    for kr in cur.fetchall():
                        if kr and kr[0]:
                            booked_ext_keys.add(str(kr[0]))
                except Exception:
                    pass

            # Attach pending unpaid forecasts from connected utility accounts (deduped against booked expenses!)
            all_pending_fc = self._load_pending_utility_forecasts(
                include_vaults=include_vaults,
                allowed_scopes=allowed_scopes,
                booked_keys=booked_ext_keys,
            )
            pending_by_rid: dict[int, list[dict[str, Any]]] = {}
            if all_pending_fc and rows:
                base_recs = [self._recurring_row(r) for r in rows]
                elec_rids = [r["recurring_id"] for r in base_recs if self.is_electricity_utility_recurring(r)]
                gas_rids = [r["recurring_id"] for r in base_recs if self.is_gas_utility_recurring(r)]
                valid_rid_set = {r["recurring_id"] for r in base_recs}
                for pf in all_pending_fc:
                    target_rid: int | None = None
                    lrid = pf.get("linked_recurring_id")
                    if lrid is not None and str(lrid).isdigit() and int(lrid) in valid_rid_set:
                        target_rid = int(lrid)
                    elif pf.get("utility_type") == "electricity" and elec_rids:
                        target_rid = elec_rids[0]
                    elif pf.get("utility_type") == "gas" and gas_rids:
                        target_rid = gas_rids[0]
                    if target_rid is not None:
                        pending_by_rid.setdefault(target_rid, []).append(pf)

            for rid_u in set(util_by_rid.keys()) | set(pending_by_rid.keys()):
                urows = util_by_rid.get(rid_u, [])
                prows = pending_by_rid.get(rid_u, [])
                st_u = stats_map.setdefault(rid_u, {})
                if prows:
                    st_u["pending_forecasts"] = prows
                # Compute exact `paid_this_month` (period-aware & paid-only) and future prepaid-ahead forecast stats
                if urows:
                    paid_cur_mo = False
                    prepaid_months: set[str] = set()
                    prepaid_rows_cnt = 0
                    prepaid_total = 0.0
                    prepaid_max_d: dt.date | None = None
                    for ed_raw, amt_raw, _src_raw, um_raw in urows:
                        um = um_raw if isinstance(um_raw, Mapping) else {}
                        if isinstance(um_raw, str):
                            try:
                                um = json.loads(um_raw)
                            except Exception:
                                um = {}
                        if bool(um.get("is_zero_net_adjustment")) or str(um.get("billing_role") or "") == "zero_net_adjustment":
                            continue
                        if not bool(um.get("is_paid", True)):
                            continue
                        ed = parse_date_safe(ed_raw)
                        ps = parse_date_safe(um.get("period_start")) if um.get("period_start") else None
                        pe = parse_date_safe(um.get("period_end")) if um.get("period_end") else None
                        due_d = parse_date_safe(um.get("due_date")) if um.get("due_date") else ed
                        if (month_start <= ed <= month_end) or (ps and pe and ps <= month_end and pe >= month_start):
                            paid_cur_mo = True
                        is_fc = bool(um.get("is_forecast", False)) or str(um.get("billing_role") or "") == "forecast"
                        if is_fc and (due_d > month_end or ed > month_end or (pe is not None and pe > month_end)):
                            prepaid_rows_cnt += 1
                            prepaid_months.add((due_d or ed).strftime("%Y-%m"))
                            prepaid_total += float(amt_raw or 0.0)
                            cov_d = pe or due_d or ed
                            if prepaid_max_d is None or cov_d > prepaid_max_d:
                                prepaid_max_d = cov_d
                    st_u["paid_this_month"] = bool(paid_cur_mo)
                    st_u["prepaid_ahead_count"] = len(prepaid_months) if prepaid_months else prepaid_rows_cnt
                    st_u["prepaid_ahead_total_pln"] = round(prepaid_total, 2)
                    st_u["prepaid_until"] = prepaid_max_d.isoformat() if prepaid_max_d else None
                sched = self._build_semi_annual_recurring_schedule(urows, pending_forecasts=prows, today=today)
                if sched:
                    st_u["utility_schedule"] = sched
                    if sched.get("monthly_real_avg_pln") is not None:
                        st_u["avg_actual_amount"] = sched["monthly_real_avg_pln"]
                    if sched.get("last_monthly_installment_pln") is not None:
                        st_u["last_actual_amount"] = sched["last_monthly_installment_pln"]
            return [self._recurring_row(r, stats=stats_map.get(int(r[0]))) for r in rows]

    def log_recurring_now(
        self,
        recurring_id: int,
        *,
        as_of: dt.date | None = None,
        amount: Any = None,
        paid_by: str | None = None,
        payer_splits: Any = _UNSET,
        beneficiary: str | None = None,
        notes: str | None = None,
        update_rule_amount: bool = False,
        update_rule_effective_from: Any = None,
        update_rule_note: str = "",
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Materialize one occurrence of a bill/recurring rule immediately and advance `next_due_date` (or close if 'once').

        For variable-amount rules (`amount is None`), caller MUST pass an explicit `amount`.
        For fixed-amount rules, resolves the rate effective on `as_of` / `next_due_date` from `amount_history`.
        When `update_rule_amount=True`, also updates the recurring rule for future occurrences WITHOUT
        altering any previously booked `expenses` instances.
        """
        recs = self.list_recurring(include_vaults=include_vaults)
        rec = next((r for r in recs if r["recurring_id"] == int(recurring_id)), None)
        if rec is None:
            raise FileNotFoundError(f"Nie znaleziono opłaty #{recurring_id}")
        due_d = parse_date_safe(as_of, default=parse_date_safe(rec["next_due_date"])) if as_of is not None else parse_date_safe(rec["next_due_date"])
        raw_base = rec.get("base_amount") if rec.get("base_amount") is not None else rec.get("amount")
        eff_amt = parse_optional_decimal_amount(amount) if amount not in (None, "") else resolve_recurring_amount_for_date(
            raw_base, rec.get("amount_history"), due_d
        )
        if eff_amt is None:
            raise ValueError(
                f"Opłata „{rec['title']}” ma zmienną kwotę — podaj rzeczywistą kwotę do zaksięgowania"
            )
        is_once = rec["cadence"] == "once"
        pkey = f"rec:{rec['recurring_id']}:{due_d.isoformat()}"
        if payer_splits is _UNSET:
            if rec.get("payer_splits") and (paid_by is None or paid_by == rec["paid_by"]):
                eff_payer, eff_splits = recompute_payer_splits_for_amount(
                    rec["payer_splits"],
                    new_amount=eff_amt,
                    currency=rec["currency"],
                    fallback_payer=paid_by or rec["paid_by"],
                )
            else:
                eff_payer, eff_splits = (paid_by or rec["paid_by"]), []
        else:
            eff_payer, eff_splits = normalize_payer_splits(
                payer_splits,
                total_amount=eff_amt,
                currency=rec["currency"],
                fallback_payer=paid_by or rec["paid_by"],
            )
        created = self.add_expense(
            title=rec["title"],
            amount=eff_amt,
            currency=rec["currency"],
            category=rec["category"],
            merchant=rec["merchant"],
            scope=rec["scope"],
            paid_by=eff_payer,
            payer_splits=eff_splits,
            beneficiary=beneficiary or rec["beneficiary"],
            expense_date=due_d,
            source=("bill_onetime" if is_once else "recurring"),
            expense_section="bills",
            document_type="bill",
            recurring_id=rec["recurring_id"],
            recurring_period_key=pkey,
            vehicle_id=rec.get("vehicle_id"),
            vehicle_expense_type=rec.get("vehicle_expense_type") or "",
            notes=notes if notes is not None else rec["notes"],
        )
        base_due = parse_date_safe(rec["next_due_date"])
        if is_once:
            next_d = due_d
            still_active = False
        else:
            next_d = advance_due_date(
                base_due if as_of is None else max(base_due, due_d),
                rec["cadence"],
                interval_count=rec["interval_count"],
                day_of_month=rec["day_of_month"],
            )
            end_d = parse_date_safe(rec["end_date"]) if rec.get("end_date") else None
            still_active = False if (end_d and next_d > end_d) else True
        with self.pg._tx() as cur:
            cur.execute(
                """
                UPDATE recurring_expenses
                SET next_due_date = %s, last_generated_at = NOW(), active = %s, updated_at = NOW()
                WHERE recurring_id = %s
                """,
                (next_d, still_active, rec["recurring_id"]),
            )
        rule_updated = False
        if update_rule_amount and not is_once and raw_base is not None:
            self.update_recurring(
                int(rec["recurring_id"]),
                amount=eff_amt,
                amount_effective_from=(update_rule_effective_from or due_d),
                amount_change_note=(update_rule_note or "Aktualizacja stawki przy księgowaniu"),
                include_vaults=include_vaults,
            )
            rule_updated = True
        self._notify_changed()
        return {"expense": created, "next_due_date": next_d.isoformat(), "active": still_active, "rule_amount_updated": rule_updated}

    def materialize_due_recurring(self, *, today: dt.date | None = None) -> dict[str, Any]:
        """Idempotently materialize all due fixed-amount `auto_log=True` recurring expenses and return upcoming bills."""
        ref_today = today or dt.date.today()
        generated: list[dict[str, Any]] = []
        upcoming_reminders: list[dict[str, Any]] = []
        recs = self.list_recurring(active_only=True, include_vaults=True)
        for rec in recs:
            due = parse_date_safe(rec["next_due_date"])
            end_d = parse_date_safe(rec["end_date"]) if rec.get("end_date") else None
            if end_d and due > end_d:
                continue
            # Catch up at most 3 missed periods safely (ONLY for fixed-amount recurring rules; variable & 'once' require manual confirmation)
            loops = 0
            while rec["auto_log"] and rec["cadence"] != "once" and rec["amount"] is not None and due <= ref_today and loops < 3:
                if end_d and due > end_d:
                    break
                r = self.log_recurring_now(rec["recurring_id"], as_of=due, include_vaults=True)
                generated.append(r["expense"])
                due = parse_date_safe(r["next_due_date"])
                loops += 1
            rem_days = int(rec.get("remind_days_before") or 0)
            days_until = (due - ref_today).days
            # Skip redundant reminders when this billing period is already covered by a paid-in-advance forecast!
            covered_by_prepaid = False
            if rec.get("is_variable_amount"):
                if rec.get("paid_this_month") and due.year == ref_today.year and due.month == ref_today.month:
                    covered_by_prepaid = True
                elif rec.get("prepaid_until"):
                    try:
                        if due <= dt.date.fromisoformat(str(rec["prepaid_until"])[:10]):
                            covered_by_prepaid = True
                    except ValueError:
                        pass
            # Notify on: (a) overdue unpaid/variable bills up to 14d past due, (b) due today, (c) within remind window
            should_remind = (not covered_by_prepaid) and (
                (-14 <= days_until < 0) or (days_until == 0) or (rem_days > 0 and 0 < days_until <= rem_days)
            )
            if should_remind:
                raw_b = rec.get("base_amount") if rec.get("base_amount") is not None else rec.get("amount")
                due_amt_dec = resolve_recurring_amount_for_date(raw_b, rec.get("amount_history"), due) if raw_b is not None else None
                upcoming_reminders.append(
                    {
                        "recurring_id": rec["recurring_id"],
                        "title": rec["title"],
                        "amount": float(due_amt_dec) if due_amt_dec is not None else rec["amount"],
                        "is_variable_amount": rec["is_variable_amount"],
                        "is_one_time": rec.get("is_one_time", False),
                        "last_actual_amount": rec.get("last_actual_amount"),
                        "currency": rec["currency"],
                        "due_date": due.isoformat(),
                        "days_until": days_until,
                        "status": "overdue" if days_until < 0 else ("due_today" if days_until == 0 else "upcoming"),
                        "scope": rec["scope"],
                        "paid_by": rec["paid_by"],
                        "beneficiary": rec["beneficiary"],
                        "auto_log": rec["auto_log"],
                    }
                )
        return {"generated": generated, "generated_count": len(generated), "upcoming_reminders": upcoming_reminders}

    _GAS_RECURRING_RE = re.compile(r"\b(?:gaz\w*|pgnig|myorlen|orlen\s+gaz)\b", re.IGNORECASE)
    _ELECTRICITY_RECURRING_RE = re.compile(r"\b(?:prad\w*|energi\w*\s+elektr\w*|elektr\w*|tauron\w*|pge|enea|energa|eon|stoxen)\b", re.IGNORECASE)

    @classmethod
    def is_gas_utility_recurring(cls, rec: Mapping[str, Any] | None) -> bool:
        if not isinstance(rec, Mapping):
            return False
        hay = _fold(f"{rec.get('title') or ''} {rec.get('merchant') or ''} {rec.get('notes') or ''}")
        return bool(cls._GAS_RECURRING_RE.search(hay))

    @classmethod
    def is_electricity_utility_recurring(cls, rec: Mapping[str, Any] | None) -> bool:
        if not isinstance(rec, Mapping):
            return False
        if rec.get("vehicle_id"):
            return False
        hay = _fold(f"{rec.get('title') or ''} {rec.get('merchant') or ''} {rec.get('notes') or ''}")
        return bool(cls._ELECTRICITY_RECURRING_RE.search(hay))

    def find_matching_gas_recurring(
        self,
        *,
        linked_recurring_id: int | None = None,
        scope: str = "HOUSEHOLD",
        include_vaults: bool = True,
    ) -> dict[str, Any] | None:
        """Resolve an existing variable (or fixed) gas bill rule for myORLEN auto-integration."""
        recs = self.list_recurring(include_vaults=include_vaults)
        if linked_recurring_id:
            for r in recs:
                if int(r["recurring_id"]) == int(linked_recurring_id):
                    return r
        candidates = [r for r in recs if self.is_gas_utility_recurring(r)]
        if not candidates:
            return None
        candidates.sort(
            key=lambda r: (
                0 if r.get("active", True) else 1,
                0 if r.get("is_variable_amount", False) else 1,
                0 if str(r.get("scope") or "HOUSEHOLD") == str(scope or "HOUSEHOLD") else 1,
                int(r["recurring_id"]),
            )
        )
        return candidates[0]

    def find_matching_electricity_recurring(
        self,
        *,
        linked_recurring_id: int | None = None,
        scope: str = "HOUSEHOLD",
        include_vaults: bool = True,
    ) -> dict[str, Any] | None:
        """Resolve an existing variable (or fixed) electricity bill rule for Mój TAURON auto-integration."""
        recs = self.list_recurring(include_vaults=include_vaults)
        if linked_recurring_id:
            for r in recs:
                if int(r["recurring_id"]) == int(linked_recurring_id):
                    return r
        candidates = [r for r in recs if self.is_electricity_utility_recurring(r)]
        if not candidates:
            return None
        candidates.sort(
            key=lambda r: (
                0 if r.get("active", True) else 1,
                0 if r.get("is_variable_amount", False) else 1,
                0 if str(r.get("scope") or "HOUSEHOLD") == str(scope or "HOUSEHOLD") else 1,
                int(r["recurring_id"]),
            )
        )
        return candidates[0]

    def link_provider_expenses_to_recurring(
        self,
        recurring_id: int,
        *,
        provider_source: str = "eparagon_myorlen",
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Retroactively attach unlinked provider bill expenses (e.g. myORLEN) to a recurring rule."""
        if not hasattr(self.pg, "_tx"):
            return {"linked_count": 0}
        with self.pg._tx() as cur:
            rec = self._fetch_recurring_by_id(cur, int(recurring_id))
            if rec is None:
                return {"linked_count": 0}
            if not include_vaults and str(rec.get("scope") or "").startswith("PRIVATE:"):
                return {"linked_count": 0}
            rec_scope = str(rec.get("scope") or "HOUSEHOLD")
            cur.execute(
                """
                UPDATE expenses
                SET recurring_id = %s,
                    expense_section = 'bills',
                    updated_at = NOW()
                WHERE source = %s
                  AND recurring_id IS NULL
                  AND (scope = %s OR %s = 'HOUSEHOLD')
                RETURNING expense_id, expense_date
                """,
                (int(recurring_id), str(provider_source), rec_scope, rec_scope),
            )
            linked_rows = cur.fetchall()
            linked_cnt = len(linked_rows)
            if linked_rows:
                newest_d = max((parse_date_safe(r[1]) for r in linked_rows if r[1]), default=None)
                cur_due = parse_date_safe(rec["next_due_date"])
                if newest_d and rec.get("cadence") != "once" and newest_d >= cur_due:
                    next_d = advance_due_date(
                        newest_d,
                        rec["cadence"],
                        interval_count=rec["interval_count"],
                        day_of_month=rec["day_of_month"],
                    )
                    cur.execute(
                        "UPDATE recurring_expenses SET next_due_date = %s, updated_at = NOW() WHERE recurring_id = %s",
                        (next_d, int(recurring_id)),
                    )
        if linked_cnt:
            self._notify_changed()
        return {"linked_count": linked_cnt, "recurring_id": int(recurring_id)}

    def backfill_recurring_expenses(
        self,
        *,
        date_from: Any,
        date_to: Any = None,
        recurring_ids: Sequence[int] | None = None,
        amount_overrides: Mapping[Any, Any] | None = None,
        respect_start_date: bool = False,
        include_inactive: bool = False,
        dry_run: bool = False,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Idempotently log historical occurrences of fixed-amount recurring bills across `[date_from, date_to]`.

        Safe against duplicates and existing instances: checks BOTH exact `recurring_period_key` (`rec:{id}:{date}`)
        AND whether an expense for that `recurring_id` was already booked in the same billing month/date — already
        booked instances are NEVER modified or overwritten. For missing historical occurrences, resolves the rate
        effective on each occurrence date from `amount_history` (or an explicit per-rule `amount_overrides`).
        """
        df = parse_date_safe(date_from)
        dt_end = parse_date_safe(date_to, default=dt.date.today()) if date_to else dt.date.today()
        if df > dt_end:
            raise ValueError("Data początkowa backfillu nie może być późniejsza niż data końcowa.")
        if (dt_end - df).days > 3660:
            raise ValueError("Maksymalny zakres jednorazowego backfillu opłat stałych to 10 lat.")

        ov_map: dict[int, Decimal] = {}
        if isinstance(amount_overrides, Mapping):
            for k, v in amount_overrides.items():
                if str(k).strip().isdigit() and v not in (None, ""):
                    ov_dec = parse_optional_decimal_amount(v)
                    if ov_dec is not None:
                        ov_map[int(str(k).strip())] = ov_dec

        recs = self.list_recurring(active_only=not include_inactive, include_vaults=include_vaults)
        sel_ids = {int(x) for x in (recurring_ids or []) if str(x).strip().isdigit()}
        if sel_ids:
            recs = [r for r in recs if int(r["recurring_id"]) in sel_ids]

        created_count = 0
        skipped_existing_count = 0
        skipped_variable_count = 0
        skipped_once_count = 0
        total_amount = Decimal("0.00")
        per_rule: list[dict[str, Any]] = []

        for rec in recs:
            rid = int(rec["recurring_id"])
            if rec.get("cadence") == "once":
                skipped_once_count += 1
                per_rule.append({"recurring_id": rid, "title": rec["title"], "status": "skipped_once", "created": 0, "skipped_existing": 0, "total_pln": 0.0, "dates": []})
                continue
            raw_base = rec.get("base_amount") if rec.get("base_amount") is not None else rec.get("amount")
            if raw_base is None and rid not in ov_map:
                skipped_variable_count += 1
                per_rule.append({"recurring_id": rid, "title": rec["title"], "status": "skipped_variable", "created": 0, "skipped_existing": 0, "total_pln": 0.0, "dates": []})
                continue

            fallback_amt = ov_map[rid] if rid in ov_map else Decimal(str(raw_base)).quantize(Decimal("0.01"))
            rule_hist = rec.get("amount_history") or []
            rule_from = df
            if respect_start_date and rec.get("start_date"):
                rule_from = max(df, parse_date_safe(rec["start_date"]))
            rule_to = dt_end
            if rec.get("end_date"):
                rule_to = min(dt_end, parse_date_safe(rec["end_date"]))
            if rule_from > rule_to:
                per_rule.append({"recurring_id": rid, "title": rec["title"], "status": "out_of_range", "created": 0, "skipped_existing": 0, "total_pln": 0.0, "dates": []})
                continue

            anchor = parse_date_safe(rec["next_due_date"])
            cad = str(rec.get("cadence") or "monthly")
            ic = int(rec.get("interval_count") or 1)
            dom = rec.get("day_of_month")
            occ_dates = iter_recurring_dates_in_range(
                anchor,
                cad,
                interval_count=ic,
                day_of_month=dom,
                date_from=rule_from,
                date_to=rule_to,
            )

            existing_keys: set[str] = set()
            existing_dates: set[dt.date] = set()
            existing_ym: set[tuple[int, int]] = set()
            if hasattr(self.pg, "_tx"):
                with self.pg._tx() as cur:
                    cur.execute(
                        "SELECT expense_date, recurring_period_key FROM expenses WHERE recurring_id = %s",
                        (rid,),
                    )
                    for er in cur.fetchall():
                        if er[1]:
                            existing_keys.add(str(er[1]))
                        if er[0]:
                            ed = parse_date_safe(er[0])
                            existing_dates.add(ed)
                            existing_ym.add((ed.year, ed.month))

            rule_created = 0
            rule_skipped = 0
            rule_dates: list[str] = []
            rule_total = Decimal("0.00")
            rule_amts_used: set[Decimal] = set()
            last_created_date: dt.date | None = None
            eff_section = "vehicles" if rec.get("vehicle_id") else "bills"

            for occ_d in occ_dates:
                pkey = f"rec:{rid}:{occ_d.isoformat()}"
                is_dup = (
                    pkey in existing_keys
                    or occ_d in existing_dates
                    or (cad in ("monthly", "quarterly", "yearly") and (occ_d.year, occ_d.month) in existing_ym)
                )
                if is_dup:
                    rule_skipped += 1
                    skipped_existing_count += 1
                    continue

                occ_amt = (
                    ov_map[rid]
                    if rid in ov_map
                    else (resolve_recurring_amount_for_date(raw_base, rule_hist, occ_d) or fallback_amt)
                )
                if rec.get("payer_splits"):
                    eff_payer, eff_splits = recompute_payer_splits_for_amount(
                        rec["payer_splits"],
                        new_amount=occ_amt,
                        currency=rec["currency"],
                        fallback_payer=rec["paid_by"],
                    )
                else:
                    eff_payer, eff_splits = rec["paid_by"], []

                rule_dates.append(occ_d.isoformat())
                if not dry_run:
                    created = self.add_expense(
                        title=rec["title"],
                        amount=occ_amt,
                        currency=rec["currency"],
                        category=rec["category"],
                        merchant=rec["merchant"],
                        scope=rec["scope"],
                        paid_by=eff_payer,
                        payer_splits=eff_splits,
                        beneficiary=rec["beneficiary"],
                        expense_date=occ_d,
                        source="recurring",
                        expense_section=eff_section,
                        document_type="bill",
                        recurring_id=rid,
                        recurring_period_key=pkey,
                        vehicle_id=rec.get("vehicle_id"),
                        vehicle_expense_type=rec.get("vehicle_expense_type") or "",
                        notes=rec.get("notes") or "",
                    )
                    if created.get("duplicate"):
                        rule_skipped += 1
                        skipped_existing_count += 1
                        continue
                    last_created_date = occ_d
                existing_keys.add(pkey)
                existing_dates.add(occ_d)
                existing_ym.add((occ_d.year, occ_d.month))
                rule_created += 1
                created_count += 1
                rule_total += occ_amt
                total_amount += occ_amt
                rule_amts_used.add(occ_amt)

            # Never pull `next_due_date` backwards; only advance if backfill caught up past current `next_due_date`
            if not dry_run and last_created_date is not None and anchor <= last_created_date and hasattr(self.pg, "_tx"):
                next_d = advance_due_date(last_created_date, cad, interval_count=ic, day_of_month=dom)
                end_d = parse_date_safe(rec["end_date"]) if rec.get("end_date") else None
                still_active = False if (end_d and next_d > end_d) else bool(rec.get("active", True))
                with self.pg._tx() as cur:
                    cur.execute(
                        "UPDATE recurring_expenses SET next_due_date = %s, last_generated_at = NOW(), active = %s, updated_at = NOW() WHERE recurring_id = %s",
                        (next_d, still_active, rid),
                    )

            sorted_amts = sorted(float(a) for a in rule_amts_used)
            per_rule.append(
                {
                    "recurring_id": rid,
                    "title": rec["title"],
                    "status": "ok" if rule_created else "up_to_date",
                    "created": rule_created,
                    "skipped_existing": rule_skipped,
                    "amount_per_entry": sorted_amts[-1] if len(sorted_amts) == 1 else float(fallback_amt),
                    "amounts_used": sorted_amts,
                    "total_pln": float(rule_total.quantize(Decimal("0.01"))),
                    "dates": rule_dates,
                }
            )

        if not dry_run and created_count:
            self._notify_changed()

        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "date_from": df.isoformat(),
            "date_to": dt_end.isoformat(),
            "created_count": created_count,
            "skipped_existing_count": skipped_existing_count,
            "skipped_variable_count": skipped_variable_count,
            "skipped_once_count": skipped_once_count,
            "total_amount_pln": float(total_amount.quantize(Decimal("0.01"))),
            "per_rule": per_rule,
        }

    # ------------------------------------------------------------------
    # Media / Utilities Analytics (Gas m3/kWh/PLN + YoY Shadow Comparison)
    # ------------------------------------------------------------------

    _UTILITY_TYPE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("gas", re.compile(r"\b(?:gaz\w*|pgnig|myorlen|orlen\s+gaz)\b", re.IGNORECASE)),
        ("electricity", re.compile(r"\b(?:prad\w*|energi\w*|tauron|pge|enea|energa|stoen|e\.on|innogy)\b", re.IGNORECASE)),
        ("water", re.compile(r"\b(?:wod\w*|sciek\w*|mpwik|wodociag\w*)\b", re.IGNORECASE)),
        ("heating", re.compile(r"\b(?:ogrzewan\w*|ciepl\w*|fortum|veolia|mpec)\b", re.IGNORECASE)),
    )
    _UTILITY_LABELS: dict[str, dict[str, str]] = {
        "gas": {"label": "Gaz", "icon": "🔥", "unit": "m³", "energy_unit": "kWh"},
        "electricity": {"label": "Prąd", "icon": "⚡", "unit": "kWh", "energy_unit": "kWh"},
        "energy": {"label": "Energia (Gaz + Prąd)", "icon": "⚡🔥", "unit": "kWh", "energy_unit": "kWh"},
        "water": {"label": "Woda i ścieki", "icon": "💧", "unit": "m³", "energy_unit": ""},
        "heating": {"label": "Ogrzewanie / Ciepło", "icon": "🌡️", "unit": "GJ", "energy_unit": ""},
        "all": {"label": "Wszystkie media", "icon": "🌐", "unit": "", "energy_unit": ""},
    }
    _UTILITY_ALLOWED_METRICS: dict[str, tuple[str, ...]] = {
        "gas": ("wear_m3", "wear_kwh", "cost_pln", "unit_price_m3", "unit_price_kwh"),
        "electricity": ("wear_kwh", "cost_pln", "unit_price_kwh"),
        "energy": ("wear_kwh", "cost_pln", "unit_price_kwh"),
        "water": ("wear_m3", "cost_pln", "unit_price_m3"),
        "heating": ("cost_pln",),
        "all": ("cost_pln",),
    }
    _PL_MONTH_SHORT = ("", "Sty", "Lut", "Mar", "Kwi", "Maj", "Cze", "Lip", "Sie", "Wrz", "Paź", "Lis", "Gru")
    _PL_MONTH_FULL = (
        "",
        "Styczeń", "Luty", "Marzec", "Kwiecień", "Maj", "Czerwiec",
        "Lipiec", "Sierpień", "Wrzesień", "Październik", "Listopad", "Grudzień",
    )
    _NOTE_PERIOD_RE = re.compile(r"okres\s+(\d{4}-\d{2}-\d{2})\s*[–-]\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
    _NOTE_M3_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*m[³3]", re.IGNORECASE)
    _NOTE_KWH_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*kwh", re.IGNORECASE)
    _NOTE_ISSUE_RE = re.compile(r"wystawiona:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
    _NOTE_PAID_RE = re.compile(r"opłacona:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
    _NOTE_DUE_RE = re.compile(r"termin\s+płatności:\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)

    @classmethod
    def _detect_utility_type(cls, exp: Mapping[str, Any]) -> str | None:
        um = exp.get("utility_meta") if isinstance(exp.get("utility_meta"), Mapping) else {}
        explicit = str(um.get("utility_type") or "").strip().lower()
        if explicit in ("gas", "electricity", "water", "heating"):
            return explicit
        src = str(exp.get("source") or "").strip().lower()
        if src == "eparagon_myorlen":
            return "gas"
        if src == "eparagon_tauron":
            return "electricity"
        hay = _fold(f"{exp.get('title') or ''} {exp.get('merchant') or ''} {exp.get('notes') or ''}")
        if not hay:
            return None
        # Exclude fuel/car expenses ("gaz LPG", "orlen paliwo") and grocery/retail receipts ("Woda mineralna")
        if str(exp.get("expense_section") or "") == "vehicles" or exp.get("vehicle_id"):
            return None
        if src in ("eparagon_lidl", "eparagon_biedronka", "eparagon_rossmann"):
            return None
        if str(exp.get("expense_section") or "") == "purchases" and str(exp.get("category") or "").strip().lower() in (
            "spożywcze",
            "zdrowie",
            "rozrywka",
        ):
            return None
        if re.search(r"\b(?:lpg|tankowan|paliw|stacja\s+paliw)\b", hay):
            return None
        for utype, pat in cls._UTILITY_TYPE_PATTERNS:
            if pat.search(hay):
                return utype
        return None

    def _load_pending_utility_forecasts(
        self,
        *,
        utility_type: str = "",
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        scope: str = "",
        booked_keys: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Load unpaid upcoming utility forecasts stored on connected Mój TAURON / myORLEN accounts.

        Strictly deduplicates against already-booked `external_receipt_key`s in `expenses` so a
        forecast that was auto-booked (or manually booked) never appears twice.
        """
        if self.pg is None or not hasattr(self.pg, "list_receipt_provider_accounts"):
            return []
        try:
            accounts = self.pg.list_receipt_provider_accounts(enabled_only=False, include_secrets=False)
        except Exception:
            return []
        ut_want = (utility_type or "").strip().lower()
        sc_filter = (scope or "").strip()
        seen_keys: set[str] = set(booked_keys or set())
        out: list[dict[str, Any]] = []
        for acc in accounts or []:
            prov = str(acc.get("provider") or "").strip().lower()
            if prov not in ("tauron", "myorlen"):
                continue
            acc_scope = str(acc.get("default_scope") or "HOUSEHOLD").strip()
            if allowed_scopes is not None:
                if acc_scope not in allowed_scopes:
                    continue
            elif not include_vaults and acc_scope.startswith("PRIVATE:"):
                continue
            if sc_filter and acc_scope != sc_filter:
                continue
            cm = acc.get("credentials_meta") if isinstance(acc.get("credentials_meta"), Mapping) else {}
            if not cm and isinstance(acc.get("credentials"), Mapping):
                cm = acc["credentials"]
            raw_list = cm.get("pending_forecasts") if isinstance(cm, Mapping) else None
            if not isinstance(raw_list, list):
                continue
            acc_id = int(acc.get("account_id") or 0)
            acc_linked_rid = cm.get("linked_recurring_id") if isinstance(cm, Mapping) else None
            for pf in raw_list:
                if not isinstance(pf, Mapping):
                    continue
                ek = str(pf.get("external_key") or "").strip()
                doc_n = str(pf.get("document_number") or "").strip()
                dedup_k = ek or f"{prov}:PL:{doc_n}"
                if not dedup_k or dedup_k in seen_keys:
                    continue
                pf_ut = str(pf.get("utility_type") or ("electricity" if prov == "tauron" else "gas")).strip().lower()
                if ut_want and ut_want != "all" and pf_ut != ut_want:
                    continue
                seen_keys.add(dedup_k)
                entry = dict(pf)
                entry["account_id"] = acc_id
                entry["provider"] = prov
                entry["utility_type"] = pf_ut
                entry["external_key"] = dedup_k
                entry["scope"] = acc_scope
                entry["paid_by"] = str(acc.get("owner_id") or "przemek")
                entry["beneficiary"] = str(acc.get("default_beneficiary") or "dom")
                if not entry.get("linked_recurring_id") and acc_linked_rid:
                    entry["linked_recurring_id"] = acc_linked_rid
                out.append(entry)
        out.sort(key=lambda p: (str(p.get("due_date") or "9999-12-31"), str(p.get("document_number") or "")))
        return out

    def book_pending_utility_forecast(
        self,
        *,
        account_id: int,
        external_key: str = "",
        document_number: str = "",
        paid_date: Any = None,
        amount: Any = None,
        paid_by: str | None = None,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Manually book a pending unpaid utility forecast into `expenses` (idempotent with future portal syncs)."""
        if self.pg is None or not hasattr(self.pg, "get_receipt_provider_account"):
            raise RuntimeError("Brak dostępu do połączonych kont mediów")
        acc = self.pg.get_receipt_provider_account(int(account_id), include_secrets=True)
        if acc is None:
            raise FileNotFoundError(f"Nie znaleziono połączonego konta #{account_id}")
        acc_scope = str(acc.get("default_scope") or "HOUSEHOLD")
        if not include_vaults and acc_scope.startswith("PRIVATE:"):
            raise PermissionError("Brak dostępu do prywatnego konta (wymagany tryb DEBUG)")
        creds = dict(acc.get("credentials") or {})
        raw_pending = list(creds.get("pending_forecasts") or []) if isinstance(creds.get("pending_forecasts"), list) else []
        ek_want = (external_key or "").strip()
        dn_want = (document_number or "").strip()
        if not ek_want and not dn_want:
            raise ValueError("Podaj identyfikator prognozy (external_key lub document_number)")

        match_idx: int | None = None
        for i, pf in enumerate(raw_pending):
            if not isinstance(pf, Mapping):
                continue
            if (ek_want and str(pf.get("external_key") or "").strip() == ek_want) or (
                dn_want and str(pf.get("document_number") or "").strip() == dn_want
            ):
                match_idx = i
                break
        if match_idx is None:
            raise FileNotFoundError("Nie znaleziono oczekującej prognozy (mogła zostać już automatycznie zaksięgowana).")

        pf = dict(raw_pending[match_idx])
        prov = str(acc.get("provider") or pf.get("provider") or "tauron").strip().lower()
        today = dt.date.today()
        eff_paid_d = parse_date_safe(paid_date, default=today) if paid_date else today
        eff_amt = parse_decimal_amount(amount if amount not in (None, "") else pf.get("amount"), allow_negative=False)
        due_d = parse_date_safe(pf.get("due_date")) if pf.get("due_date") else None
        p_start = parse_date_safe(pf.get("period_start")) if pf.get("period_start") else None
        p_end = parse_date_safe(pf.get("period_end")) if pf.get("period_end") else None
        exp_d = (
            parse_date_safe(pf.get("expense_date"))
            if pf.get("expense_date")
            else (due_d or p_end or eff_paid_d)
        )
        is_prepaid = bool(
            (due_d is not None and due_d > today)
            or (p_end is not None and p_end > today)
            or (p_start is not None and eff_paid_d < p_start)
            or (due_d is not None and (due_d - eff_paid_d).days >= 14)
        )

        # Resolve linked recurring bill for consistent title, splits, beneficiary & scope
        req_rid_raw = pf.get("linked_recurring_id") or creds.get("linked_recurring_id")
        req_rid = int(req_rid_raw) if str(req_rid_raw or "").isdigit() and int(req_rid_raw) > 0 else None
        linked_rec = (
            self.find_matching_electricity_recurring(linked_recurring_id=req_rid, scope=acc_scope, include_vaults=True)
            if prov == "tauron"
            else self.find_matching_gas_recurring(linked_recurring_id=req_rid, scope=acc_scope, include_vaults=True)
        )
        row_payer = normalize_payer(paid_by or (linked_rec.get("paid_by") if linked_rec else None) or str(acc.get("owner_id") or "przemek"))
        row_splits: Any = None
        row_ben = str((linked_rec.get("beneficiary") if linked_rec else None) or acc.get("default_beneficiary") or "dom")
        row_scope = str((linked_rec.get("scope") if linked_rec else None) or acc_scope)
        eff_rid = int(linked_rec["recurring_id"]) if linked_rec else req_rid
        if linked_rec and linked_rec.get("payer_splits") and (paid_by is None or paid_by == linked_rec.get("paid_by")):
            row_payer, row_splits = recompute_payer_splits_for_amount(
                linked_rec["payer_splits"],
                new_amount=eff_amt,
                currency=str(pf.get("currency") or "PLN"),
                fallback_payer=row_payer,
            )

        um = dict(pf.get("utility_meta") or {}) if isinstance(pf.get("utility_meta"), Mapping) else {}
        um.update(
            {
                "utility_type": str(pf.get("utility_type") or ("electricity" if prov == "tauron" else "gas")),
                "provider": prov,
                "billing_role": "forecast",
                "billing_cycle": pf.get("billing_cycle") or um.get("billing_cycle") or ("semi_annual" if prov == "tauron" else None),
                "billing_cycle_months": pf.get("billing_cycle_months") or um.get("billing_cycle_months") or (6 if prov == "tauron" else None),
                "bundle_number": pf.get("bundle_number") or um.get("bundle_number"),
                "installment_index": pf.get("installment_index") or um.get("installment_index"),
                "installments_total": pf.get("installments_total") or um.get("installments_total"),
                "attributed_month": str(pf.get("attributed_month") or exp_d.strftime("%Y-%m")),
                "period_start": p_start.isoformat() if p_start else um.get("period_start"),
                "period_end": p_end.isoformat() if p_end else um.get("period_end"),
                "issue_date": pf.get("issue_date") or um.get("issue_date"),
                "due_date": due_d.isoformat() if due_d else um.get("due_date"),
                "paid_date": eff_paid_d.isoformat(),
                "paid_date_source": "manual",
                "paid_detected_date": eff_paid_d.isoformat(),
                "is_paid": True,
                "is_forecast": True,
                "prepaid_in_advance": is_prepaid,
                "auto_booked": False,
                "kind_label": str(pf.get("kind_label") or um.get("kind_label") or "Prognoza"),
                "wear_kwh": pf.get("wear_kwh") if pf.get("wear_kwh") is not None else um.get("wear_kwh"),
                "wear_m3": pf.get("wear_m3") if pf.get("wear_m3") is not None else um.get("wear_m3"),
                "agreement_number": str(pf.get("agreement_number") or um.get("agreement_number") or ""),
                "ppe_number": str(pf.get("ppe_number") or um.get("ppe_number") or ""),
                "ppe_address": str(pf.get("ppe_address") or um.get("ppe_address") or ""),
            }
        )
        doc_num = str(pf.get("document_number") or "")
        ext_key = str(pf.get("external_key") or f"{prov}:PL:{doc_num}").strip()
        base_notes = str(pf.get("notes") or "")
        paid_tag = f"opłacona do przodu: {eff_paid_d.isoformat()}" if is_prepaid else f"opłacona: {eff_paid_d.isoformat()}"
        if "termin płatności:" in base_notes.lower():
            eff_notes = re.sub(r"termin płatności:\s*\d{4}-\d{2}-\d{2}", paid_tag, base_notes, flags=re.IGNORECASE)
        elif "opłacona" not in base_notes.lower():
            eff_notes = f"{base_notes} • {paid_tag}".strip(" •")
        else:
            eff_notes = base_notes

        created = self.add_expense(
            title=str(pf.get("title") or (f"Prąd (prognoza) — {doc_num}" if prov == "tauron" else f"Gaz (prognoza) — {doc_num}")),
            amount=eff_amt,
            currency=str(pf.get("currency") or "PLN"),
            category=str((linked_rec.get("category") if linked_rec else None) or "dom i rachunki"),
            merchant=str(pf.get("merchant") or ("Mój TAURON (Prąd)" if prov == "tauron" else "myORLEN (PGNiG Gaz)")),
            scope=row_scope,
            paid_by=row_payer,
            payer_splits=row_splits,
            beneficiary=row_ben,
            expense_date=exp_d,
            source=f"eparagon_{prov}",
            expense_section="bills",
            document_type="invoice",
            document_number=doc_num[:80],
            recurring_id=eff_rid,
            external_receipt_key=ext_key,
            utility_meta=um,
            notes=eff_notes,
        )

        # Remove booked forecast from pending_forecasts and advance linked recurring rule's `next_due_date`
        remaining = [p for j, p in enumerate(raw_pending) if j != match_idx]
        if hasattr(self.pg, "update_receipt_provider_account_tokens"):
            self.pg.update_receipt_provider_account_tokens(int(account_id), {"pending_forecasts": remaining})

        next_due_iso: str | None = None
        if eff_rid and hasattr(self.pg, "_tx"):
            rem_dues = [parse_date_safe(p.get("due_date")) for p in remaining if isinstance(p, Mapping) and p.get("due_date")]
            new_due: dt.date | None = min(rem_dues) if rem_dues else None
            if new_due is None and prov == "tauron":
                ref_fc = due_d or p_end or exp_d
                new_due = dt.date(ref_fc.year + 1, 1, 20) if ref_fc.month >= 7 else dt.date(ref_fc.year, 7, 20)
            if new_due is not None:
                with self.pg._tx() as cur:
                    cur.execute(
                        "UPDATE recurring_expenses SET next_due_date = %s, updated_at = NOW() WHERE recurring_id = %s",
                        (new_due, int(eff_rid)),
                    )
                next_due_iso = new_due.isoformat()

        self._notify_changed()
        return {
            "ok": True,
            "expense": created,
            "prepaid_in_advance": is_prepaid,
            "remaining_pending_count": len(remaining),
            "next_due_date": next_due_iso,
        }

    @classmethod
    def _build_semi_annual_recurring_schedule(
        cls,
        raw_rows: Sequence[tuple[Any, Any, Any, Any]],
        *,
        pending_forecasts: Sequence[Mapping[str, Any]] | None = None,
        today: dt.date | None = None,
    ) -> dict[str, Any] | None:
        """Build a semi-annual billing schedule summary (Jan/Jul settlements + 6m forecasts) for `list_recurring`."""
        ref_today = today or dt.date.today()
        month_end = dt.date(ref_today.year, ref_today.month, calendar.monthrange(ref_today.year, ref_today.month)[1])
        parsed: list[dict[str, Any]] = []
        has_semi = False
        seen_fc_sigs: set[str] = set()
        for ed_raw, amt_raw, src_raw, um_raw in raw_rows:
            um = um_raw if isinstance(um_raw, Mapping) else {}
            if isinstance(um_raw, str):
                try:
                    um = json.loads(um_raw)
                except Exception:
                    um = {}
            if bool(um.get("is_zero_net_adjustment")) or str(um.get("billing_role") or "") == "zero_net_adjustment":
                continue
            role = str(um.get("billing_role") or ("forecast" if um.get("is_forecast") else "settlement")).strip().lower()
            cycle = str(um.get("billing_cycle") or "").strip().lower()
            if cycle == "semi_annual" or str(src_raw or "") == "eparagon_tauron":
                has_semi = True
            ed = parse_date_safe(ed_raw)
            due_d = parse_date_safe(um.get("due_date")) if um.get("due_date") else ed
            is_paid = bool(um.get("is_paid", True))
            p_end_s = str(um.get("period_end") or "")[:10] or None
            p_end_d = parse_date_safe(p_end_s) if p_end_s else None
            is_prepaid = bool(
                role == "forecast"
                and is_paid
                and (
                    bool(um.get("prepaid_in_advance", False))
                    or due_d > month_end
                    or ed > month_end
                    or (p_end_d is not None and p_end_d > month_end)
                )
            )
            doc_sig = f"{um.get('agreement_number') or ''}|{um.get('bundle_number') or ''}|{um.get('installment_index') or ''}|{due_d.isoformat()}"
            if role == "forecast":
                seen_fc_sigs.add(doc_sig)
            parsed.append(
                {
                    "expense_date": ed,
                    "due_date": due_d,
                    "amount": float(amt_raw or 0.0),
                    "role": role,
                    "is_paid": is_paid,
                    "prepaid_in_advance": is_prepaid,
                    "is_pending_unbooked": False,
                    "agreement_number": str(um.get("agreement_number") or ""),
                    "ppe_number": str(um.get("ppe_number") or um.get("meter_id") or ""),
                    "bundle_number": str(um.get("bundle_number") or ""),
                    "period_start": str(um.get("period_start") or "")[:10] or None,
                    "period_end": p_end_s,
                    "issue_date": str(um.get("issue_date") or "")[:10] or None,
                    "actual_cost_pln": float(um["settlement_actual_cost_pln"]) if um.get("settlement_actual_cost_pln") not in (None, "") else None,
                    "actual_kwh": float(um["settlement_actual_kwh"]) if um.get("settlement_actual_kwh") not in (None, "") else None,
                    "prior_forecast_pln": float(um["settlement_prior_forecast_pln"]) if um.get("settlement_prior_forecast_pln") not in (None, "") else None,
                    "balance_pln": float(um["settlement_balance_pln"]) if um.get("settlement_balance_pln") not in (None, "") else None,
                    "next_fc_start": str(um.get("next_forecast_period_start") or "")[:10] or None,
                    "next_fc_end": str(um.get("next_forecast_period_end") or "")[:10] or None,
                }
            )

        # Merge unpaid pending forecasts stored on connected TAURON/myORLEN accounts
        pending_entries: list[dict[str, Any]] = []
        for pf in pending_forecasts or []:
            if not isinstance(pf, Mapping):
                continue
            if str(pf.get("provider") or "") == "tauron" or str(pf.get("billing_cycle") or "") == "semi_annual":
                has_semi = True
            due_d = parse_date_safe(pf.get("due_date") or pf.get("expense_date"))
            ed = parse_date_safe(pf.get("expense_date") or pf.get("due_date"))
            doc_sig = f"{pf.get('agreement_number') or ''}|{pf.get('bundle_number') or ''}|{pf.get('installment_index') or ''}|{due_d.isoformat()}"
            if doc_sig in seen_fc_sigs:
                continue
            seen_fc_sigs.add(doc_sig)
            p_item = {
                "expense_date": ed,
                "due_date": due_d,
                "amount": float(pf.get("amount") or 0.0),
                "role": "forecast",
                "is_paid": False,
                "prepaid_in_advance": False,
                "is_pending_unbooked": True,
                "account_id": pf.get("account_id"),
                "external_key": str(pf.get("external_key") or ""),
                "document_number": str(pf.get("document_number") or ""),
                "kind_label": str(pf.get("kind_label") or "Prognoza"),
                "agreement_number": str(pf.get("agreement_number") or ""),
                "ppe_number": str(pf.get("ppe_number") or ""),
                "bundle_number": str(pf.get("bundle_number") or ""),
                "period_start": str(pf.get("period_start") or "")[:10] or None,
                "period_end": str(pf.get("period_end") or "")[:10] or None,
                "issue_date": str(pf.get("issue_date") or "")[:10] or None,
                "wear_kwh": pf.get("wear_kwh"),
                "actual_cost_pln": None,
                "actual_kwh": None,
                "prior_forecast_pln": None,
                "balance_pln": None,
                "next_fc_start": None,
                "next_fc_end": None,
            }
            parsed.append(p_item)
            pending_entries.append(dict(pf))

        if not has_semi or not parsed:
            return None

        # True trailing-12m monthly average (sums booked rows across distinct months; falls back if all are future prepaid)
        booked_rows = [r for r in parsed if not r["is_pending_unbooked"] and r["is_paid"]]
        cutoff_12m = ref_today - dt.timedelta(days=366)
        recent_rows = [r for r in booked_rows if r["expense_date"] >= cutoff_12m and r["expense_date"] <= ref_today + dt.timedelta(days=185)]
        by_ym: dict[str, float] = {}
        for r in (recent_rows or booked_rows):
            if r["expense_date"] <= ref_today:
                ym = r["expense_date"].strftime("%Y-%m")
                by_ym[ym] = by_ym.get(ym, 0.0) + r["amount"]
        if not by_ym:
            for r in (recent_rows or booked_rows):
                ym = r["expense_date"].strftime("%Y-%m")
                by_ym[ym] = by_ym.get(ym, 0.0) + r["amount"]
        # Calculate average across calendar span in months (max 12), so Feb/Aug settlement deltas normalize cleanly
        if by_ym:
            yms_sorted = sorted(by_ym.keys())
            y0, m0 = int(yms_sorted[0][:4]), int(yms_sorted[0][5:7])
            y1, m1 = int(yms_sorted[-1][:4]), int(yms_sorted[-1][5:7])
            span_m = max(1, min(12, (y1 - y0) * 12 + (m1 - m0) + 1))
            monthly_real_avg = round(sum(by_ym.values()) / span_m, 2)
        else:
            monthly_real_avg = None

        # Group latest semi-annual settlement cycle across meters (same period_end / issue month)
        settlements = [r for r in parsed if r["role"] == "settlement"]
        last_settlement: dict[str, Any] | None = None
        last_settled_end: dt.date | None = None
        if settlements:
            settlements.sort(key=lambda r: (r["period_end"] or r["issue_date"] or r["expense_date"].isoformat()), reverse=True)
            top_pe = settlements[0]["period_end"] or settlements[0]["issue_date"] or settlements[0]["expense_date"].isoformat()
            latest_cycle = [
                s for s in settlements
                if (s["period_end"] or s["issue_date"] or s["expense_date"].isoformat())[:7] == top_pe[:7]
            ]
            tot_act_pln = round(sum((s["actual_cost_pln"] or 0.0) for s in latest_cycle), 2)
            tot_act_kwh = round(sum((s["actual_kwh"] or 0.0) for s in latest_cycle), 0)
            tot_bal = round(sum((s["balance_pln"] if s["balance_pln"] is not None else s["amount"]) for s in latest_cycle), 2)
            last_settlement = {
                "period_start": latest_cycle[0]["period_start"],
                "period_end": latest_cycle[0]["period_end"],
                "issue_date": latest_cycle[0]["issue_date"],
                "actual_cost_pln": tot_act_pln if tot_act_pln > 0 else None,
                "actual_kwh": tot_act_kwh if tot_act_kwh > 0 else None,
                "balance_pln": tot_bal,
                "balance_type": "overpayment" if tot_bal < -0.005 else ("underpayment" if tot_bal > 0.005 else "balanced"),
                "meters_count": len({s["agreement_number"] or s["ppe_number"] for s in latest_cycle if (s["agreement_number"] or s["ppe_number"])}) or 1,
            }
            if latest_cycle[0]["period_end"]:
                try:
                    last_settled_end = dt.date.fromisoformat(latest_cycle[0]["period_end"])
                except ValueError:
                    pass

        # Current open half-year forecast cycle (forecasts covering dates AFTER last_settled_end)
        forecasts = [r for r in parsed if r["role"] == "forecast"]
        open_fc = [
            f for f in forecasts
            if (last_settled_end is None)
            or (f["period_end"] and f["period_end"] > last_settled_end.isoformat())
            or (not f["period_end"] and f["due_date"] > last_settled_end)
        ]
        # Keep only the most recent forecast wave (by issue_date month)
        if open_fc:
            max_iss_ym = max((f["issue_date"] or f["expense_date"].isoformat())[:7] for f in open_fc)
            open_fc = [f for f in open_fc if (f["issue_date"] or f["expense_date"].isoformat())[:7] == max_iss_ym]
            open_fc.sort(key=lambda f: (f["due_date"], f["agreement_number"]))

        unpaid_fc = [f for f in open_fc if not f["is_paid"]]
        paid_fc = [f for f in open_fc if f["is_paid"]]
        prepaid_fc = [f for f in paid_fc if f["prepaid_in_advance"]]
        # Group forecasts by due_date month to compute typical monthly installment across meters
        fc_by_due_m: dict[str, float] = {}
        for f in open_fc:
            dm = f["due_date"].strftime("%Y-%m")
            fc_by_due_m[dm] = round(fc_by_due_m.get(dm, 0.0) + f["amount"], 2)
        last_monthly_inst = fc_by_due_m[sorted(fc_by_due_m.keys())[-1]] if fc_by_due_m else None

        next_unpaid_due: str | None = None
        next_unpaid_amt: float | None = None
        if unpaid_fc:
            first_due_m = unpaid_fc[0]["due_date"].strftime("%Y-%m")
            same_m_unpaid = [f for f in unpaid_fc if f["due_date"].strftime("%Y-%m") == first_due_m]
            next_unpaid_due = min(f["due_date"] for f in same_m_unpaid).isoformat()
            next_unpaid_amt = round(sum(f["amount"] for f in same_m_unpaid), 2)

        # Next semi-annual settlement month (Jan or Jul following last_settled_end / open forecasts)
        if last_settled_end is not None:
            if last_settled_end.month <= 2:
                ns_y, ns_m = last_settled_end.year, 7
            elif last_settled_end.month <= 8:
                ns_y, ns_m = last_settled_end.year + 1, 1
            else:
                ns_y, ns_m = last_settled_end.year + 1, 7
        else:
            ns_y, ns_m = (ref_today.year, 7) if ref_today.month < 7 else (ref_today.year + 1, 1)
        next_settlement_ym = f"{ns_y:04d}-{ns_m:02d}"
        next_settlement_label = f"{cls._PL_MONTH_FULL[ns_m]} {ns_y}"

        # Distinct installments (grouped by due_date month so 2 PPEs count cleanly as 5 monthly payment dates)
        distinct_fc_months = sorted({f["due_date"].strftime("%Y-%m") for f in open_fc})
        paid_fc_months = sorted({
            ym for ym in distinct_fc_months
            if all(f["is_paid"] for f in open_fc if f["due_date"].strftime("%Y-%m") == ym)
        })
        prepaid_fc_months = sorted({
            f["due_date"].strftime("%Y-%m") for f in prepaid_fc
            if f["due_date"] > month_end or (f["period_end"] and f["period_end"] > month_end.isoformat())
        })
        prepaid_until_s = max(
            (f["period_end"] or f["due_date"].isoformat() for f in prepaid_fc),
            default=None,
        )

        return {
            "billing_cycle": "semi_annual_with_forecasts",
            "settlement_months": [1, 7],
            "settlement_months_label": "Styczeń i Lipiec",
            "monthly_real_avg_pln": monthly_real_avg,
            "last_monthly_installment_pln": last_monthly_inst,
            "meters_count": len({r["agreement_number"] or r["ppe_number"] for r in parsed if (r["agreement_number"] or r["ppe_number"])}) or 1,
            "last_settlement": last_settlement,
            "current_forecasts": {
                "installments_count": len(distinct_fc_months),
                "paid_count": len(paid_fc_months),
                "prepaid_ahead_count": len(prepaid_fc_months),
                "prepaid_ahead_total_pln": round(sum(f["amount"] for f in prepaid_fc if f["due_date"] > month_end or (f["period_end"] and f["period_end"] > month_end.isoformat())), 2),
                "prepaid_until": prepaid_until_s,
                "unpaid_count": max(0, len(distinct_fc_months) - len(paid_fc_months)),
                "booked_total_pln": round(sum(f["amount"] for f in paid_fc), 2),
                "pending_total_pln": round(sum(f["amount"] for f in unpaid_fc), 2),
                "total_pln": round(sum(f["amount"] for f in open_fc), 2),
                "next_due_date": next_unpaid_due,
                "next_amount_pln": next_unpaid_amt,
                "period_start": min((f["period_start"] for f in open_fc if f["period_start"]), default=None),
                "period_end": max((f["period_end"] for f in open_fc if f["period_end"]), default=None),
                "pending_items": pending_entries,
            } if open_fc else None,
            "next_settlement_month": next_settlement_ym,
            "next_settlement_label": next_settlement_label,
        }

    @classmethod
    def _extract_utility_record(cls, exp: Mapping[str, Any], utype: str) -> dict[str, Any]:
        """Extract normalized billing period, semi-annual reconciliation metadata, dates, and consumption."""
        um = exp.get("utility_meta") if isinstance(exp.get("utility_meta"), Mapping) else {}
        notes = str(exp.get("notes") or "")
        exp_date = parse_date_safe(exp.get("expense_date"))
        amt = round(float(exp.get("amount") or 0.0), 2)

        def _opt_date(val: Any) -> dt.date | None:
            if isinstance(val, dt.date) and not isinstance(val, dt.datetime):
                return val
            s = str(val or "").strip()[:10]
            if len(s) == 10 and s[4] == "-" and s[7] == "-":
                try:
                    return dt.date.fromisoformat(s)
                except ValueError:
                    return None
            return None

        def _opt_float(val: Any, *, digits: int = 2, positive_only: bool = False) -> float | None:
            if val in (None, ""):
                return None
            try:
                fv = float(val)
                if positive_only and fv <= 0:
                    return None
                return round(fv, digits)
            except (TypeError, ValueError):
                return None

        p_start = _opt_date(um.get("period_start"))
        p_end = _opt_date(um.get("period_end"))
        if p_start is None and p_end is None:
            m_per = cls._NOTE_PERIOD_RE.search(notes)
            if m_per:
                p_start = _opt_date(m_per.group(1))
                p_end = _opt_date(m_per.group(2))

        issue_d = _opt_date(um.get("issue_date"))
        if issue_d is None:
            m_iss = cls._NOTE_ISSUE_RE.search(notes)
            if m_iss:
                issue_d = _opt_date(m_iss.group(1))

        paid_d = _opt_date(um.get("paid_date"))
        if paid_d is None:
            m_pd = cls._NOTE_PAID_RE.search(notes)
            if m_pd:
                paid_d = _opt_date(m_pd.group(1))

        due_d = _opt_date(um.get("due_date"))
        if due_d is None:
            m_due = cls._NOTE_DUE_RE.search(notes)
            if m_due:
                due_d = _opt_date(m_due.group(1))

        wear_m3 = _opt_float(um.get("wear_m3"), digits=3, positive_only=True)
        if wear_m3 is None:
            m_m3 = cls._NOTE_M3_RE.search(notes)
            if m_m3:
                wear_m3 = _opt_float(m_m3.group(1).replace(",", "."), digits=3, positive_only=True)

        wear_kwh = _opt_float(um.get("wear_kwh"), digits=2, positive_only=False)
        if wear_kwh is None:
            m_kw = cls._NOTE_KWH_RE.search(notes)
            if m_kw:
                wear_kwh = _opt_float(m_kw.group(1).replace(",", "."), digits=2, positive_only=True)

        doc_num = str(exp.get("document_number") or "").strip()
        is_interest = bool(um.get("is_interest_note", False)) or "nota odsetkowa" in notes.lower() or doc_num.upper().startswith("NO/")
        is_zero_net = bool(um.get("is_zero_net_adjustment", False)) or str(um.get("billing_role") or "") == "zero_net_adjustment"
        is_forecast = bool(um.get("is_forecast", False)) or str(um.get("billing_role") or "") == "forecast" or "prognoza" in notes.lower()
        is_credit = bool(um.get("is_credit_note", False)) or amt < 0 or "korekta" in notes.lower()
        billing_role = str(um.get("billing_role") or "").strip().lower()
        if not billing_role:
            if is_zero_net:
                billing_role = "zero_net_adjustment"
            elif is_interest:
                billing_role = "interest_note"
            elif is_forecast:
                billing_role = "forecast"
            elif str(um.get("invoice_type") or "").upper() in ("NB", "FK"):
                billing_role = "correction"
            else:
                billing_role = "settlement"
        billing_cycle = str(um.get("billing_cycle") or "").strip().lower()
        cycle_months = int(um["billing_cycle_months"]) if str(um.get("billing_cycle_months") or "").isdigit() else None
        if not billing_cycle and cycle_months == 6:
            billing_cycle = "semi_annual"

        if "is_paid" in um:
            is_paid = bool(um.get("is_paid"))
        elif "do zapłaty" in notes.lower() or ("termin płatności:" in notes.lower() and "opłacona" not in notes.lower()):
            is_paid = False
        else:
            is_paid = True

        # Canonical attributed date from billing period (NOT issue date!)
        if p_start and p_end and p_start <= p_end:
            span_d = (p_end - p_start).days + 1
            if span_d > 45:
                attr_date = p_end
            else:
                attr_ym_counts: list[tuple[tuple[int, int], int, dt.date]] = []
                cy, cm = p_start.year, p_start.month
                while (cy, cm) <= (p_end.year, p_end.month):
                    mf = dt.date(cy, cm, 1)
                    ml = dt.date(cy, cm, calendar.monthrange(cy, cm)[1])
                    lo, hi = max(p_start, mf), min(p_end, ml)
                    d_cnt = (hi - lo).days + 1
                    if d_cnt > 0:
                        attr_ym_counts.append(((cy, cm), d_cnt, hi))
                    cy, cm = (cy + 1, 1) if cm == 12 else (cy, cm + 1)
                tot_d = sum(c[1] for c in attr_ym_counts) or 1
                best_ym, best_d, best_hi = max(attr_ym_counts, key=lambda c: (c[1], c[0]))
                attr_date = best_hi if (best_d / tot_d) >= 0.70 else p_end
        else:
            attr_date = p_end or p_start or exp_date

        # Semi-annual reconciliation metrics (when present on settlement docs)
        s_act_kwh = _opt_float(um.get("settlement_actual_kwh"), digits=2, positive_only=False)
        s_act_pln = _opt_float(um.get("settlement_actual_cost_pln"), digits=2, positive_only=False)
        s_eng_pln = _opt_float(um.get("settlement_energy_cost_pln"), digits=2, positive_only=False)
        s_dist_pln = _opt_float(um.get("settlement_distribution_cost_pln"), digits=2, positive_only=False)
        s_prior_pln = _opt_float(um.get("settlement_prior_forecast_pln"), digits=2, positive_only=False)
        s_prior_kwh = _opt_float(um.get("settlement_prior_forecast_kwh"), digits=2, positive_only=False)
        s_bal_pln = _opt_float(um.get("settlement_balance_pln"), digits=2, positive_only=False)
        if s_bal_pln is None and billing_role == "settlement" and billing_cycle == "semi_annual":
            s_bal_pln = amt
        s_bal_type = str(um.get("settlement_balance_type") or "").strip().lower() or None
        if s_bal_type is None and billing_role == "settlement" and s_bal_pln is not None:
            s_bal_type = "overpayment" if s_bal_pln < -0.005 else ("underpayment" if s_bal_pln > 0.005 else "balanced")

        eff_kwh_for_unit = s_act_kwh if (billing_role == "settlement" and s_act_kwh and s_act_kwh > 0 and s_act_pln and s_act_pln > 0) else wear_kwh
        eff_pln_for_unit = s_act_pln if (billing_role == "settlement" and s_act_kwh and s_act_kwh > 0 and s_act_pln and s_act_pln > 0) else amt
        unit_m3 = round(amt / wear_m3, 4) if (wear_m3 and wear_m3 > 0 and amt > 0 and not is_interest) else None
        unit_kwh = round(eff_pln_for_unit / eff_kwh_for_unit, 4) if (eff_kwh_for_unit and eff_kwh_for_unit > 0 and eff_pln_for_unit > 0 and not is_interest) else None

        kind_lbl = str(um.get("kind_label") or "").strip()
        if not kind_lbl:
            kind_lbl = "Nota odsetkowa" if is_interest else ("Prognoza" if is_forecast else ("Korekta" if is_credit else "Rozliczeniowa"))

        inst_idx = int(um["installment_index"]) if str(um.get("installment_index") or "").isdigit() else None
        inst_tot = int(um["installments_total"]) if str(um.get("installments_total") or "").isdigit() else None

        paid_det_d = _opt_date(um.get("paid_detected_date"))
        prepaid_ahead = bool(um.get("prepaid_in_advance", False)) or bool(
            is_forecast
            and is_paid
            and (
                (paid_d is not None and p_start is not None and paid_d < p_start)
                or (paid_d is not None and due_d is not None and (due_d - paid_d).days >= 14)
            )
        )

        return {
            "expense_id": int(exp["expense_id"]),
            "external_key": str(exp.get("external_receipt_key") or ""),
            "account_id": None,
            "is_pending_unbooked": False,
            "utility_type": utype,
            "title": str(exp.get("title") or ""),
            "merchant": str(exp.get("merchant") or ""),
            "document_number": doc_num,
            "amount": amt,
            "currency": str(exp.get("currency") or "PLN"),
            "expense_date": exp_date.isoformat(),
            "attributed_date": attr_date.isoformat(),
            "attributed_month": attr_date.strftime("%Y-%m"),
            "period_start": p_start.isoformat() if p_start else None,
            "period_end": p_end.isoformat() if p_end else None,
            "issue_date": issue_d.isoformat() if issue_d else None,
            "due_date": due_d.isoformat() if due_d else None,
            "paid_date": paid_d.isoformat() if paid_d else None,
            "paid_date_source": um.get("paid_date_source"),
            "paid_detected_date": paid_det_d.isoformat() if paid_det_d else None,
            "is_paid": is_paid,
            "is_forecast": is_forecast,
            "prepaid_in_advance": prepaid_ahead,
            "auto_booked": bool(um.get("auto_booked", False)),
            "is_interest_note": is_interest,
            "is_credit_note": is_credit,
            "is_zero_net_adjustment": is_zero_net,
            "billing_role": billing_role,
            "billing_cycle": billing_cycle,
            "billing_cycle_months": cycle_months,
            "bundle_number": str(um.get("bundle_number") or ""),
            "installment_index": inst_idx,
            "installments_total": inst_tot,
            "kind_label": kind_lbl,
            "wear_m3": wear_m3,
            "wear_kwh": wear_kwh,
            "unit_price_pln_m3": unit_m3,
            "unit_price_pln_kwh": unit_kwh,
            "settlement_actual_kwh": s_act_kwh,
            "settlement_actual_cost_pln": s_act_pln,
            "settlement_energy_cost_pln": s_eng_pln,
            "settlement_distribution_cost_pln": s_dist_pln,
            "settlement_prior_forecast_pln": s_prior_pln,
            "settlement_prior_forecast_kwh": s_prior_kwh,
            "settlement_balance_pln": s_bal_pln,
            "settlement_balance_type": s_bal_type,
            "next_forecast_period_start": str(um.get("next_forecast_period_start") or "")[:10] or None,
            "next_forecast_period_end": str(um.get("next_forecast_period_end") or "")[:10] or None,
            "next_forecast_total_pln": _opt_float(um.get("next_forecast_total_pln"), digits=2),
            "next_forecast_total_kwh": _opt_float(um.get("next_forecast_total_kwh"), digits=2),
            "reconciled_by_settlement": False,
            "agreement_number": str(um.get("agreement_number") or ""),
            "ppe_number": str(um.get("ppe_number") or um.get("meter_id") or ""),
            "ppe_address": str(um.get("ppe_address") or ""),
            "receipt_asset_uri": exp.get("receipt_asset_uri"),
            "source": str(exp.get("source") or ""),
            "notes": notes,
        }

    @staticmethod
    def _allocate_record_to_months(rec: Mapping[str, Any], *, allocation_mode: str = "period") -> list[tuple[str, float]]:
        """Return `[(YYYY-MM, weight_fraction), ...]` summing to 1.0 for a utility invoice."""
        if allocation_mode == "booked":
            return [(str(rec["expense_date"])[:7], 1.0)]
        ps_s = rec.get("period_start")
        pe_s = rec.get("period_end")
        if ps_s and pe_s:
            try:
                ps = dt.date.fromisoformat(str(ps_s)[:10])
                pe = dt.date.fromisoformat(str(pe_s)[:10])
                if ps <= pe:
                    if ps == pe:
                        return [(pe.strftime("%Y-%m"), 1.0)]
                    segs: list[tuple[str, int]] = []
                    cy, cm = ps.year, ps.month
                    while (cy, cm) <= (pe.year, pe.month):
                        mf = dt.date(cy, cm, 1)
                        ml = dt.date(cy, cm, calendar.monthrange(cy, cm)[1])
                        lo, hi = max(ps, mf), min(pe, ml)
                        d_cnt = (hi - lo).days + 1
                        if d_cnt > 0:
                            segs.append((f"{cy:04d}-{cm:02d}", d_cnt))
                        cy, cm = (cy + 1, 1) if cm == 12 else (cy, cm + 1)
                    if segs:
                        tot = sum(s[1] for s in segs)
                        dom_m, dom_d = max(segs, key=lambda s: (s[1], s[0]))
                        if len(segs) >= 2 and (tot - dom_d) <= 2 and (dom_d / max(1, tot)) >= 0.85:
                            return [(dom_m, 1.0)]
                        return [(m_k, d_cnt / tot) for m_k, d_cnt in segs]
            except ValueError:
                pass
        return [(str(rec.get("attributed_month") or str(rec["expense_date"])[:7]), 1.0)]

    @staticmethod
    def _pct_delta(cur: float, prev: float) -> float | None:
        if prev <= 0.0:
            return None
        return round(((cur - prev) / prev) * 100.0, 1)

    @staticmethod
    def _intervals_overlap_majority(
        p_start: dt.date | None,
        p_end: dt.date | None,
        ref_date: dt.date,
        settled_intervals: Sequence[tuple[dt.date, dt.date]],
    ) -> bool:
        """Return True if a forecast installment's billing window is already reconciled inside a settled 6m period."""
        if not settled_intervals:
            return False
        if p_start and p_end and p_start <= p_end:
            tot_days = (p_end - p_start).days + 1
            overlap_days = 0
            for s0, s1 in settled_intervals:
                lo, hi = max(p_start, s0), min(p_end, s1)
                if lo <= hi:
                    overlap_days += (hi - lo).days + 1
            return (overlap_days / max(1, tot_days)) >= 0.50
        return any(s0 <= ref_date <= s1 for s0, s1 in settled_intervals)

    def get_utilities_analytics(
        self,
        *,
        utility_type: str = "gas",
        period_mode: str = "rolling_12m",
        year: str | int | None = None,
        include_forecasts: bool = True,
        include_interest_notes: bool = False,
        allocation_mode: str = "period",
        agreement_number: str = "",
        scope: str = "",
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        today_override: dt.date | None = None,
    ) -> dict[str, Any]:
        """Compute utility/media trend analytics with YoY shadow comparison and semi-annual settlement reconciliation.

        For semi-annual utilities (e.g. Mój TAURON settled in January & July with 6-month forecasts):
        - `allocation_mode='period'` allocates each settled 6-month invoice's true metered `settlement_actual_kwh`
          & `settlement_actual_cost_pln` across its settled period (`period_start..period_end`), suppresses
          already-settled historical forecasts (zero double-counting!), and smoothly overlays currently open
          unsettled forecast installments (`/1..N`) marked `has_forecast=True`.
        - `allocation_mode='booked'` shows exact cash-flow by payment date (`forecasts + settlement deltas`,
          including negative overpayments).
        """
        today = today_override or dt.date.today()
        ut_req = (utility_type or "gas").strip().lower()
        if ut_req not in self._UTILITY_LABELS:
            ut_req = "gas"
        pmode = (period_mode or "rolling_12m").strip().lower()
        if pmode not in ("rolling_12m", "year", "rolling_24m"):
            pmode = "rolling_12m"
        alloc = "booked" if (allocation_mode or "").strip().lower() == "booked" else "period"
        agr_filter = str(agreement_number or "").strip()

        all_exps = self.list_expenses(
            scope=scope,
            include_vaults=include_vaults,
            allowed_scopes=allowed_scopes,
            limit=2500,
            lightweight=True,
        )

        def _matches_ut_req(ut_val: str) -> bool:
            if ut_req == "all":
                return True
            if ut_req == "energy":
                return ut_val in ("gas", "electricity")
            return ut_val == ut_req

        # Classify all utility bills and tally available utility types
        util_counts: dict[str, int] = {"gas": 0, "electricity": 0, "water": 0, "heating": 0}
        records_unfiltered: list[dict[str, Any]] = []
        booked_ext_keys: set[str] = set()
        for ex in all_exps:
            if ex.get("external_receipt_key"):
                booked_ext_keys.add(str(ex["external_receipt_key"]))
            ut = self._detect_utility_type(ex)
            if not ut:
                continue
            rec = self._extract_utility_record(ex, ut)
            if rec["is_zero_net_adjustment"]:
                continue
            # Also mark future paid forecasts as prepaid_in_advance relative to `today`
            if rec["is_forecast"] and rec["is_paid"] and not rec["prepaid_in_advance"]:
                due_s = str(rec.get("due_date") or "")[:10]
                ps_s = str(rec.get("period_start") or "")[:10]
                due_dt = parse_date_safe(due_s) if due_s else None
                ps_dt = parse_date_safe(ps_s) if ps_s else None
                if (
                    (ps_dt is not None and ps_dt > today)
                    or (due_dt is not None and (due_dt.year, due_dt.month) > (today.year, today.month))
                    or (due_dt is not None and (due_dt - today).days >= 14)
                ):
                    rec["prepaid_in_advance"] = True
            util_counts[ut] = util_counts.get(ut, 0) + 1
            if not _matches_ut_req(ut):
                continue
            records_unfiltered.append(rec)

        # Merge unpaid upcoming forecasts from connected accounts (never double-counted with booked expenses!)
        pending_raw = self._load_pending_utility_forecasts(
            utility_type="",
            include_vaults=include_vaults,
            allowed_scopes=allowed_scopes,
            scope=scope,
            booked_keys=booked_ext_keys,
        )
        for pf in pending_raw:
            ut_p = str(pf.get("utility_type") or "electricity")
            util_counts[ut_p] = util_counts.get(ut_p, 0) + 1
            if not _matches_ut_req(ut_p):
                continue
            due_s = str(pf.get("due_date") or pf.get("expense_date") or today.isoformat())[:10]
            ps_s = str(pf.get("period_start") or "")[:10] or None
            pe_s = str(pf.get("period_end") or "")[:10] or None
            attr_s = pe_s or due_s
            amt_f = round(float(pf.get("amount") or 0.0), 2)
            kw_f = round(float(pf["wear_kwh"]), 2) if pf.get("wear_kwh") not in (None, "") else None
            m3_f = round(float(pf["wear_m3"]), 3) if pf.get("wear_m3") not in (None, "") else None
            records_unfiltered.append(
                {
                    "expense_id": None,
                    "external_key": str(pf.get("external_key") or ""),
                    "account_id": pf.get("account_id"),
                    "is_pending_unbooked": True,
                    "utility_type": ut_p,
                    "title": str(pf.get("title") or "Prognoza"),
                    "merchant": str(pf.get("merchant") or ""),
                    "document_number": str(pf.get("document_number") or ""),
                    "amount": amt_f,
                    "currency": str(pf.get("currency") or "PLN"),
                    "expense_date": str(pf.get("expense_date") or due_s)[:10],
                    "attributed_date": attr_s,
                    "attributed_month": str(pf.get("attributed_month") or attr_s[:7]),
                    "period_start": ps_s,
                    "period_end": pe_s,
                    "issue_date": str(pf.get("issue_date") or "")[:10] or None,
                    "due_date": due_s,
                    "paid_date": None,
                    "paid_date_source": None,
                    "paid_detected_date": None,
                    "is_paid": False,
                    "is_forecast": True,
                    "prepaid_in_advance": False,
                    "auto_booked": False,
                    "is_interest_note": False,
                    "is_credit_note": False,
                    "is_zero_net_adjustment": False,
                    "billing_role": "forecast",
                    "billing_cycle": str(pf.get("billing_cycle") or ("semi_annual" if pf.get("provider") == "tauron" else "")),
                    "billing_cycle_months": pf.get("billing_cycle_months") or (6 if pf.get("provider") == "tauron" else None),
                    "bundle_number": str(pf.get("bundle_number") or ""),
                    "installment_index": pf.get("installment_index"),
                    "installments_total": pf.get("installments_total"),
                    "kind_label": str(pf.get("kind_label") or "Prognoza"),
                    "wear_m3": m3_f,
                    "wear_kwh": kw_f,
                    "unit_price_pln_m3": round(amt_f / m3_f, 4) if (m3_f and m3_f > 0 and amt_f > 0) else None,
                    "unit_price_pln_kwh": round(amt_f / kw_f, 4) if (kw_f and kw_f > 0 and amt_f > 0) else None,
                    "settlement_actual_kwh": None,
                    "settlement_actual_cost_pln": None,
                    "settlement_energy_cost_pln": None,
                    "settlement_distribution_cost_pln": None,
                    "settlement_prior_forecast_pln": None,
                    "settlement_prior_forecast_kwh": None,
                    "settlement_balance_pln": None,
                    "settlement_balance_type": None,
                    "next_forecast_period_start": None,
                    "next_forecast_period_end": None,
                    "next_forecast_total_pln": None,
                    "next_forecast_total_kwh": None,
                    "reconciled_by_settlement": False,
                    "agreement_number": str(pf.get("agreement_number") or ""),
                    "ppe_number": str(pf.get("ppe_number") or ""),
                    "ppe_address": str(pf.get("ppe_address") or ""),
                    "receipt_asset_uri": None,
                    "source": f"eparagon_{pf.get('provider') or 'tauron'}",
                    "notes": str(pf.get("notes") or ""),
                }
            )

        # Discover distinct meters / agreements BEFORE applying `agreement_number` filter
        meters_acc: dict[str, dict[str, Any]] = {}
        for r in records_unfiltered:
            mk_id = r["agreement_number"] or r["ppe_number"]
            if not mk_id:
                continue
            me = meters_acc.setdefault(
                mk_id,
                {
                    "agreement_number": r["agreement_number"] or mk_id,
                    "ppe_number": r["ppe_number"],
                    "ppe_address": r["ppe_address"],
                    "invoices_count": 0,
                    "settled_kwh": 0.0,
                    "total_pln": 0.0,
                },
            )
            me["invoices_count"] += 1
            if not me["ppe_number"] and r["ppe_number"]:
                me["ppe_number"] = r["ppe_number"]
            if not me["ppe_address"] and r["ppe_address"]:
                me["ppe_address"] = r["ppe_address"]
            if r["billing_role"] == "settlement" and r["settlement_actual_kwh"] is not None:
                me["settled_kwh"] += float(r["settlement_actual_kwh"])
            me["total_pln"] = round(me["total_pln"] + float(r["amount"]), 2)
        available_meters = sorted(
            meters_acc.values(),
            key=lambda m: (m["settled_kwh"], m["total_pln"], m["agreement_number"]),
            reverse=True,
        )
        for m in available_meters:
            ppe_tail = f" (PPE …{m['ppe_number'][-6:]})" if len(m["ppe_number"]) >= 6 else ""
            kwh_hint = f" • {m['settled_kwh']:.0f} kWh" if m["settled_kwh"] > 0 else f" • {format_pln(m['total_pln'])}"
            m["label"] = f"Umowa {m['agreement_number']}{ppe_tail}{kwh_hint}"

        records = [
            r for r in records_unfiltered
            if not agr_filter or r["agreement_number"] == agr_filter or r["ppe_number"] == agr_filter
        ]
        # Sort invoices newest billing period / due date first
        records.sort(key=lambda r: (r["attributed_date"], r.get("due_date") or "", r.get("issue_date") or "", r["expense_id"] or 0), reverse=True)

        # --- Semi-annual reconciliation preprocessing (per utility + meter, preventing cross-fuel collisions) ---
        def _meter_key(r: Mapping[str, Any]) -> str:
            ut_k = str(r.get("utility_type") or "other")
            return f"{ut_k}:{r.get('agreement_number') or r.get('ppe_number') or '_default'}"

        settled_intervals_by_meter: dict[str, list[tuple[dt.date, dt.date]]] = {}
        semi_annual_settlements: list[dict[str, Any]] = []
        has_semi_annual_model = False

        # Group forecasts by (meter, bundle_number) so settlements can report next-cycle forecast totals
        forecasts_by_bundle: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in records:
            if r["billing_role"] == "forecast" and r["bundle_number"]:
                forecasts_by_bundle.setdefault((_meter_key(r), r["bundle_number"]), []).append(r)
            if r["billing_cycle"] == "semi_annual" or (r["source"] == "eparagon_tauron" and r["billing_role"] in ("settlement", "forecast")):
                has_semi_annual_model = True

        # Register every semi-annual settlement's settled period `[period_start, period_end]` per meter
        for r in records:
            if r["billing_role"] != "settlement" or r["is_interest_note"]:
                continue
            is_semi_doc = (
                r["billing_cycle"] == "semi_annual"
                or r["settlement_actual_cost_pln"] is not None
                or (r["source"] == "eparagon_tauron" and r["period_start"] and r["period_end"])
            )
            if not is_semi_doc:
                continue
            has_semi_annual_model = True
            ps_d = dt.date.fromisoformat(r["period_start"]) if r["period_start"] else None
            pe_d = dt.date.fromisoformat(r["period_end"]) if r["period_end"] else None
            mk_m = _meter_key(r)
            if ps_d and pe_d and ps_d <= pe_d:
                settled_intervals_by_meter.setdefault(mk_m, []).append((ps_d, pe_d))

            # Link sibling next-6m forecasts emitted in the same bundle
            sib_fcs = forecasts_by_bundle.get((mk_m, r["bundle_number"]), [])
            nf_cnt = len(sib_fcs) or (r["installments_total"] or 0)
            nf_pln = round(sum(float(f["amount"]) for f in sib_fcs), 2) if sib_fcs else r.get("next_forecast_total_pln")
            nf_kwh_vals = [float(f["wear_kwh"]) for f in sib_fcs if f.get("wear_kwh") is not None]
            nf_kwh = round(sum(nf_kwh_vals), 1) if nf_kwh_vals else r.get("next_forecast_total_kwh")

            act_pln = r.get("settlement_actual_cost_pln")
            act_kwh = r.get("settlement_actual_kwh")
            prior_pln = r.get("settlement_prior_forecast_pln")
            prior_kwh = r.get("settlement_prior_forecast_kwh")
            bal_pln = r["settlement_balance_pln"] if r.get("settlement_balance_pln") is not None else r["amount"]
            if prior_pln is None and act_pln is not None:
                prior_pln = round(max(0.0, act_pln - bal_pln), 2)
            acc_pct = (
                round(((act_pln - prior_pln) / prior_pln) * 100.0, 1)
                if (act_pln is not None and prior_pln and prior_pln > 0)
                else None
            )
            semi_annual_settlements.append(
                {
                    "status": "settled",
                    "expense_id": r["expense_id"],
                    "document_number": r["document_number"],
                    "agreement_number": r["agreement_number"],
                    "ppe_number": r["ppe_number"],
                    "ppe_address": r["ppe_address"],
                    "period_start": r["period_start"],
                    "period_end": r["period_end"],
                    "issue_date": r["issue_date"],
                    "due_date": r["due_date"],
                    "actual_kwh": act_kwh,
                    "actual_cost_pln": act_pln,
                    "energy_cost_pln": r.get("settlement_energy_cost_pln"),
                    "distribution_cost_pln": r.get("settlement_distribution_cost_pln"),
                    "prior_forecast_pln": prior_pln,
                    "prior_forecast_kwh": prior_kwh,
                    "balance_pln": round(float(bal_pln), 2),
                    "balance_type": r.get("settlement_balance_type") or ("overpayment" if bal_pln < -0.005 else ("underpayment" if bal_pln > 0.005 else "balanced")),
                    "forecast_accuracy_pct": acc_pct,
                    "unit_price_pln_kwh": round(act_pln / act_kwh, 3) if (act_pln and act_kwh and act_kwh > 0) else None,
                    "next_forecasts_count": nf_cnt,
                    "next_forecasts_total_pln": nf_pln,
                    "next_forecasts_total_kwh": nf_kwh,
                    "next_forecast_period_start": r.get("next_forecast_period_start") or (min((f["period_start"] for f in sib_fcs if f.get("period_start")), default=None)),
                    "next_forecast_period_end": r.get("next_forecast_period_end") or (max((f["period_end"] for f in sib_fcs if f.get("period_end")), default=None)),
                    "is_paid": r["is_paid"],
                    "receipt_asset_uri": r["receipt_asset_uri"],
                }
            )

        # Mark historical forecasts whose billing period is already reconciled inside a semi-annual settlement
        open_forecasts_by_meter: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            if r["billing_role"] != "forecast" or r["is_interest_note"]:
                continue
            mk_m = _meter_key(r)
            s_ints = settled_intervals_by_meter.get(mk_m) or []
            fp_s = dt.date.fromisoformat(r["period_start"]) if r["period_start"] else None
            fp_e = dt.date.fromisoformat(r["period_end"]) if r["period_end"] else None
            ref_d = dt.date.fromisoformat(r["attributed_date"])
            if s_ints and self._intervals_overlap_majority(fp_s, fp_e, ref_d, s_ints):
                r["reconciled_by_settlement"] = True
            elif r["billing_cycle"] == "semi_annual" or r["source"] == "eparagon_tauron":
                open_forecasts_by_meter.setdefault(mk_m, []).append(r)

        # Prepend currently open (unsettled) forecast half-year cycle(s) to `semi_annual_settlements`
        for mk_m, ofcs in open_forecasts_by_meter.items():
            if not ofcs:
                continue
            ofcs_sorted = sorted(ofcs, key=lambda x: (x.get("due_date") or x["expense_date"], x.get("installment_index") or 0))
            p_s = min((f["period_start"] for f in ofcs_sorted if f.get("period_start")), default=ofcs_sorted[0]["attributed_date"])
            p_e = max((f["period_end"] for f in ofcs_sorted if f.get("period_end")), default=ofcs_sorted[-1]["attributed_date"])
            tot_p = round(sum(float(f["amount"]) for f in ofcs_sorted), 2)
            kwh_vals = [float(f["wear_kwh"]) for f in ofcs_sorted if f.get("wear_kwh") is not None]
            tot_k = round(sum(kwh_vals), 1) if kwh_vals else None
            paid_cnt = sum(1 for f in ofcs_sorted if f["is_paid"])
            prepaid_cnt = sum(1 for f in ofcs_sorted if f["is_paid"] and f.get("prepaid_in_advance"))
            booked_pln = round(sum(float(f["amount"]) for f in ofcs_sorted if f["is_paid"] and not f.get("is_pending_unbooked")), 2)
            unpaid_list = [f for f in ofcs_sorted if not f["is_paid"]]
            pending_pln = round(sum(float(f["amount"]) for f in unpaid_list), 2)
            pe_d = dt.date.fromisoformat(p_e) if p_e else today
            exp_y, exp_m = (pe_d.year + 1, 1) if pe_d.month >= 11 else ((pe_d.year, 7) if pe_d.month <= 7 else (pe_d.year + 1, 1))
            semi_annual_settlements.append(
                {
                    "status": "in_progress",
                    "expense_id": next((f["expense_id"] for f in ofcs_sorted if f.get("expense_id")), None),
                    "document_number": ofcs_sorted[0]["bundle_number"] or ofcs_sorted[0]["document_number"],
                    "agreement_number": ofcs_sorted[0]["agreement_number"],
                    "ppe_number": ofcs_sorted[0]["ppe_number"],
                    "ppe_address": ofcs_sorted[0]["ppe_address"],
                    "period_start": p_s,
                    "period_end": p_e,
                    "issue_date": ofcs_sorted[0]["issue_date"],
                    "due_date": unpaid_list[0]["due_date"] if unpaid_list else ofcs_sorted[-1]["due_date"],
                    "forecasts_count": len(ofcs_sorted),
                    "forecasts_paid_count": paid_cnt,
                    "forecasts_prepaid_count": prepaid_cnt,
                    "forecasts_unpaid_count": len(unpaid_list),
                    "forecasts_booked_pln": booked_pln,
                    "forecasts_pending_pln": pending_pln,
                    "forecasts_total_pln": tot_p,
                    "forecasts_total_kwh": tot_k,
                    "unit_price_pln_kwh": round(tot_p / tot_k, 3) if (tot_k and tot_k > 0 and tot_p > 0) else None,
                    "expected_settlement_month": f"{exp_y:04d}-{exp_m:02d}",
                    "expected_settlement_label": f"{self._PL_MONTH_FULL[exp_m]} {exp_y}",
                    "next_unpaid_due_date": unpaid_list[0]["due_date"] if unpaid_list else None,
                    "next_unpaid_amount_pln": unpaid_list[0]["amount"] if unpaid_list else None,
                    "next_unpaid_account_id": unpaid_list[0].get("account_id") if unpaid_list else None,
                    "next_unpaid_external_key": unpaid_list[0].get("external_key") if unpaid_list else None,
                    "pending_forecasts": [
                        {
                            "account_id": u.get("account_id"),
                            "external_key": u.get("external_key"),
                            "document_number": u.get("document_number"),
                            "due_date": u.get("due_date"),
                            "amount": u.get("amount"),
                            "kind_label": u.get("kind_label"),
                            "is_pending_unbooked": bool(u.get("is_pending_unbooked")),
                        }
                        for u in unpaid_list
                    ],
                    "is_paid": len(unpaid_list) == 0,
                    "receipt_asset_uri": next((f["receipt_asset_uri"] for f in ofcs_sorted if f.get("receipt_asset_uri")), None),
                }
            )

        semi_annual_settlements.sort(
            key=lambda s: (0 if s["status"] == "in_progress" else 1, s.get("period_end") or "", s.get("agreement_number") or ""),
        )
        # Keep in_progress first, then settled newest -> oldest
        in_prog_s = [s for s in semi_annual_settlements if s["status"] == "in_progress"]
        settled_s = sorted(
            [s for s in semi_annual_settlements if s["status"] == "settled"],
            key=lambda s: (s.get("period_end") or "", s.get("actual_cost_pln") or 0.0),
            reverse=True,
        )
        semi_annual_settlements = in_prog_s + settled_s

        # --- Aggregate every month across full history (ZERO double-counting!) ---
        month_buckets: dict[str, dict[str, Any]] = {}
        available_years_set: set[int] = set()
        for r in records:
            if r["is_interest_note"] and not include_interest_notes:
                continue
            if alloc == "period":
                # Skip forecasts already reconciled into a semi-annual settlement (already accounted in actual 6m total!)
                if r["reconciled_by_settlement"]:
                    continue
                if r["is_forecast"] and not include_forecasts:
                    continue
                # For semi-annual settlements with metered totals, allocate the TRUE 6m actual cost & kWh!
                if r["billing_role"] == "settlement" and r["settlement_actual_cost_pln"] is not None:
                    eff_cost = float(r["settlement_actual_cost_pln"])
                    eff_kwh = float(r["settlement_actual_kwh"]) if r["settlement_actual_kwh"] is not None else r["wear_kwh"]
                    eff_m3 = r["wear_m3"]
                else:
                    eff_cost = float(r["amount"])
                    eff_kwh = r["wear_kwh"]
                    eff_m3 = r["wear_m3"]
            else:
                # Cash-flow (`booked`) mode: strictly BOOKED expenses (forecasts + settlement deltas, NEVER unbooked pending!)
                if r.get("is_pending_unbooked"):
                    continue
                if r["is_forecast"] and not include_forecasts:
                    continue
                eff_cost = float(r["amount"])
                eff_kwh = r["wear_kwh"]
                eff_m3 = r["wear_m3"]

            allocs = self._allocate_record_to_months(r, allocation_mode=alloc)
            rec_ut = str(r.get("utility_type") or "other")
            for mk, frac in allocs:
                try:
                    available_years_set.add(int(mk[:4]))
                except ValueError:
                    pass
                b = month_buckets.setdefault(
                    mk,
                    {
                        "wear_m3": 0.0,
                        "wear_kwh": 0.0,
                        "cost_pln": 0.0,
                        "invoices_count": 0,
                        "has_forecast": False,
                        "has_actual": False,
                        "by_utility": {},
                    },
                )
                b["cost_pln"] += eff_cost * frac
                if eff_m3 is not None:
                    b["wear_m3"] += float(eff_m3) * frac
                if eff_kwh is not None:
                    b["wear_kwh"] += float(eff_kwh) * frac
                b["invoices_count"] += 1
                if r["is_forecast"]:
                    b["has_forecast"] = True
                else:
                    b["has_actual"] = True
                ub = b["by_utility"].setdefault(
                    rec_ut,
                    {"wear_m3": 0.0, "wear_kwh": 0.0, "cost_pln": 0.0, "invoices_count": 0},
                )
                ub["cost_pln"] += eff_cost * frac
                if eff_m3 is not None:
                    ub["wear_m3"] += float(eff_m3) * frac
                if eff_kwh is not None:
                    ub["wear_kwh"] += float(eff_kwh) * frac
                ub["invoices_count"] += 1

        available_years = sorted(available_years_set, reverse=True) or [today.year]

        # Determine target month sequence (always chronological oldest -> newest)
        target_months: list[str] = []
        if pmode == "year":
            try:
                eff_year = int(str(year or "").strip()) if year not in (None, "") else available_years[0]
            except ValueError:
                eff_year = available_years[0]
            target_months = [f"{eff_year:04d}-{m:02d}" for m in range(1, 13)]
            period_label = f"Rok {eff_year} vs {eff_year - 1}"
        else:
            span = 24 if pmode == "rolling_24m" else 12
            today_ym = today.strftime("%Y-%m")
            anchor_cands = sorted(
                [
                    mk for mk, b in month_buckets.items()
                    if mk <= today_ym and (b["has_actual"] or (include_forecasts and b["has_forecast"]))
                ]
            )
            if anchor_cands:
                anchor_mk = anchor_cands[-1]
                ay, am = int(anchor_mk[:4]), int(anchor_mk[5:7])
            else:
                ay, am = today.year, today.month
            end_idx = ay * 12 + (am - 1)
            for idx in range(end_idx - (span - 1), end_idx + 1):
                yy, mm0 = divmod(idx, 12)
                target_months.append(f"{yy:04d}-{mm0 + 1:02d}")
            eff_year = ay
            first_m, last_m = target_months[0], target_months[-1]
            f_lbl = f"{self._PL_MONTH_SHORT[int(first_m[5:7])]} {first_m[:4]}"
            l_lbl = f"{self._PL_MONTH_SHORT[int(last_m[5:7])]} {last_m[:4]}"
            period_label = f"Ostatnie {span} mies. ({f_lbl} – {l_lbl}) vs rok wcześniej"

        def _prev_year_month(mk: str) -> str:
            return f"{int(mk[:4]) - 1:04d}-{mk[5:7]}"

        months_out: list[dict[str, Any]] = []
        cur_m3 = cur_kwh = cur_pln = 0.0
        cur_months_with_data = 0
        cmp_cur_m3 = cmp_prev_m3 = 0.0
        cmp_cur_kwh = cmp_prev_kwh = 0.0
        cmp_cur_pln = cmp_prev_pln = 0.0
        cmp_months = 0
        full_prev_m3 = full_prev_kwh = full_prev_pln = 0.0
        prev_months_with_data = 0

        heat_cur_m3 = heat_prev_m3 = heat_cur_kwh = heat_prev_kwh = heat_cur_pln = heat_prev_pln = 0.0
        warm_cur_m3 = warm_prev_m3 = warm_cur_kwh = warm_prev_kwh = warm_cur_pln = warm_prev_pln = 0.0
        warm_cur_months = 0

        def _serialize_by_utility(raw_map: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
            out_u: dict[str, dict[str, Any]] = {}
            if not isinstance(raw_map, Mapping):
                return out_u
            for k_u, v_u in raw_map.items():
                if not isinstance(v_u, Mapping):
                    continue
                cnt_u = int(v_u.get("invoices_count") or 0)
                if cnt_u <= 0:
                    continue
                entry_u: dict[str, Any] = {
                    "cost_pln": round(float(v_u.get("cost_pln") or 0.0), 2),
                    "invoices_count": cnt_u,
                }
                if k_u in ("gas", "water") and float(v_u.get("wear_m3") or 0.0) > 0:
                    entry_u["wear_m3"] = round(float(v_u["wear_m3"]), 2)
                if k_u in ("gas", "electricity") and float(v_u.get("wear_kwh") or 0.0) > 0:
                    entry_u["wear_kwh"] = round(float(v_u["wear_kwh"]), 1)
                out_u[str(k_u)] = entry_u
            # Add combined `energy` (Gaz + Prąd) entry whenever either gas or electricity is present
            g_u = out_u.get("gas")
            e_u = out_u.get("electricity")
            if g_u or e_u:
                en_pln = round(float((g_u or {}).get("cost_pln") or 0.0) + float((e_u or {}).get("cost_pln") or 0.0), 2)
                en_kwh = round(float((g_u or {}).get("wear_kwh") or 0.0) + float((e_u or {}).get("wear_kwh") or 0.0), 1)
                out_u["energy"] = {
                    "cost_pln": en_pln,
                    "wear_kwh": en_kwh if en_kwh > 0 else 0.0,
                    "invoices_count": int((g_u or {}).get("invoices_count") or 0) + int((e_u or {}).get("invoices_count") or 0),
                }
            return out_u

        cur_by_utility_totals: dict[str, dict[str, float]] = {}

        for mk in target_months:
            yy, mm = int(mk[:4]), int(mk[5:7])
            pmk = _prev_year_month(mk)
            py = yy - 1
            cb = month_buckets.get(mk) or {}
            pb = month_buckets.get(pmk) or {}
            cb_by_ut = _serialize_by_utility(cb.get("by_utility"))
            pb_by_ut = _serialize_by_utility(pb.get("by_utility"))
            for ut_k_t, ut_v_t in cb_by_ut.items():
                if ut_k_t == "energy":
                    continue
                acc_u = cur_by_utility_totals.setdefault(ut_k_t, {"cost_pln": 0.0, "wear_kwh": 0.0, "wear_m3": 0.0})
                acc_u["cost_pln"] = round(acc_u["cost_pln"] + float(ut_v_t.get("cost_pln") or 0.0), 2)
                acc_u["wear_kwh"] = round(acc_u["wear_kwh"] + float(ut_v_t.get("wear_kwh") or 0.0), 1)
                acc_u["wear_m3"] = round(acc_u["wear_m3"] + float(ut_v_t.get("wear_m3") or 0.0), 2)

            c_m3 = round(float(cb.get("wear_m3") or 0.0), 2)
            c_kwh = round(float(cb.get("wear_kwh") or 0.0), 1)
            c_pln = round(float(cb.get("cost_pln") or 0.0), 2)
            c_cnt = int(cb.get("invoices_count") or 0)
            c_up = round(c_pln / c_m3, 2) if c_m3 > 0 else None
            c_up_kwh = round(c_pln / c_kwh, 3) if c_kwh > 0 else None

            p_m3 = round(float(pb.get("wear_m3") or 0.0), 2)
            p_kwh = round(float(pb.get("wear_kwh") or 0.0), 1)
            p_pln = round(float(pb.get("cost_pln") or 0.0), 2)
            p_cnt = int(pb.get("invoices_count") or 0)
            p_up = round(p_pln / p_m3, 2) if p_m3 > 0 else None
            p_up_kwh = round(p_pln / p_kwh, 3) if p_kwh > 0 else None

            is_heat = mm in (10, 11, 12, 1, 2, 3, 4)

            if c_cnt > 0:
                cur_months_with_data += 1
                cur_m3 += c_m3
                cur_kwh += c_kwh
                cur_pln += c_pln
                if is_heat:
                    heat_cur_m3 += c_m3
                    heat_cur_kwh += c_kwh
                    heat_cur_pln += c_pln
                else:
                    warm_cur_m3 += c_m3
                    warm_cur_kwh += c_kwh
                    warm_cur_pln += c_pln
                    warm_cur_months += 1
            if p_cnt > 0:
                prev_months_with_data += 1
                full_prev_m3 += p_m3
                full_prev_kwh += p_kwh
                full_prev_pln += p_pln
            if c_cnt > 0 and p_cnt > 0:
                cmp_months += 1
                cmp_cur_m3 += c_m3
                cmp_prev_m3 += p_m3
                cmp_cur_kwh += c_kwh
                cmp_prev_kwh += p_kwh
                cmp_cur_pln += c_pln
                cmp_prev_pln += p_pln
                if is_heat:
                    heat_prev_m3 += p_m3
                    heat_prev_kwh += p_kwh
                    heat_prev_pln += p_pln
                else:
                    warm_prev_m3 += p_m3
                    warm_prev_kwh += p_kwh
                    warm_prev_pln += p_pln

            has_fc_only = bool(cb.get("has_forecast", False)) and not bool(cb.get("has_actual", False))
            has_fc_partial = bool(cb.get("has_forecast", False)) and bool(cb.get("has_actual", False))
            months_out.append(
                {
                    "month": mk,
                    "year": yy,
                    "month_num": mm,
                    "label_short": self._PL_MONTH_SHORT[mm],
                    "label_short_yr": f"{self._PL_MONTH_SHORT[mm]} '{str(yy)[2:]}",
                    "label_full": f"{self._PL_MONTH_FULL[mm]} {yy}",
                    "prev_month": pmk,
                    "prev_label_full": f"{self._PL_MONTH_FULL[mm]} {py}",
                    "wear_m3": c_m3,
                    "wear_kwh": c_kwh,
                    "cost_pln": c_pln,
                    "unit_price_m3": c_up,
                    "unit_price_kwh": c_up_kwh,
                    "has_forecast": has_fc_only,
                    "has_partial_forecast": has_fc_partial,
                    "has_actual": bool(cb.get("has_actual", False)),
                    "invoices_count": c_cnt,
                    "prev_wear_m3": p_m3,
                    "prev_wear_kwh": p_kwh,
                    "prev_cost_pln": p_pln,
                    "prev_unit_price_m3": p_up,
                    "prev_unit_price_kwh": p_up_kwh,
                    "prev_invoices_count": p_cnt,
                    "yoy_m3_pct": self._pct_delta(c_m3, p_m3) if (c_cnt > 0 and p_cnt > 0) else None,
                    "yoy_kwh_pct": self._pct_delta(c_kwh, p_kwh) if (c_cnt > 0 and p_cnt > 0) else None,
                    "yoy_cost_pct": self._pct_delta(c_pln, p_pln) if (c_cnt > 0 and p_cnt > 0) else None,
                    "yoy_unit_price_pct": self._pct_delta(c_up, p_up) if (c_up and p_up) else None,
                    "yoy_unit_price_kwh_pct": self._pct_delta(c_up_kwh, p_up_kwh) if (c_up_kwh and p_up_kwh) else None,
                    "by_utility": cb_by_ut,
                    "prev_by_utility": pb_by_ut,
                    "is_heating_season": is_heat,
                }
            )

        cur_unit_m3 = round(cur_pln / cur_m3, 2) if cur_m3 > 0 else None
        cur_unit_kwh = round(cur_pln / cur_kwh, 3) if cur_kwh > 0 else None
        cmp_cur_up = round(cmp_cur_pln / cmp_cur_m3, 4) if cmp_cur_m3 > 0 else None
        cmp_prev_up = round(cmp_prev_pln / cmp_prev_m3, 4) if cmp_prev_m3 > 0 else None
        prev_unit_m3 = round(full_prev_pln / full_prev_m3, 2) if full_prev_m3 > 0 else None
        cmp_cur_up_kwh = round(cmp_cur_pln / cmp_cur_kwh, 4) if cmp_cur_kwh > 0 else None
        cmp_prev_up_kwh = round(cmp_prev_pln / cmp_prev_kwh, 4) if cmp_prev_kwh > 0 else None
        prev_unit_kwh = round(full_prev_pln / full_prev_kwh, 3) if full_prev_kwh > 0 else None

        m3_delta = self._pct_delta(cmp_cur_m3, cmp_prev_m3) if cmp_months > 0 else None
        kwh_delta = self._pct_delta(cmp_cur_kwh, cmp_prev_kwh) if cmp_months > 0 else None
        cost_delta = self._pct_delta(cmp_cur_pln, cmp_prev_pln) if cmp_months > 0 else None
        up_delta = self._pct_delta(cmp_cur_up, cmp_prev_up) if (cmp_cur_up and cmp_prev_up) else None
        up_kwh_delta = self._pct_delta(cmp_cur_up_kwh, cmp_prev_up_kwh) if (cmp_cur_up_kwh and cmp_prev_up_kwh) else None

        unpaid_invs = [r for r in records if not r["is_paid"] and not r["is_interest_note"]]
        unpaid_invs.sort(key=lambda r: r.get("due_date") or r["attributed_date"])
        main_records = [r for r in records if not r["is_interest_note"]]
        # Prefer newest semi-annual settlement as `latest_invoice` when present so KPI #4 shows real settled period!
        settled_recs = [r for r in main_records if r["billing_role"] == "settlement"]
        latest_inv = settled_recs[0] if settled_recs else (main_records[0] if main_records else (records[0] if records else None))
        interest_notes_in_period = [
            r for r in records if r["is_interest_note"] and r["attributed_month"] in set(target_months)
        ]

        prepaid_ahead_recs = [
            r for r in records
            if r["is_forecast"]
            and r["is_paid"]
            and not r.get("is_pending_unbooked")
            and not r["reconciled_by_settlement"]
            and bool(r.get("prepaid_in_advance"))
        ]
        prepaid_ahead_summary: dict[str, Any] = {
            "count": len(prepaid_ahead_recs),
            "total_pln": round(sum(float(r["amount"]) for r in prepaid_ahead_recs), 2),
            "total_kwh": round(sum(float(r["wear_kwh"]) for r in prepaid_ahead_recs if r.get("wear_kwh") is not None), 1)
            if any(r.get("wear_kwh") is not None for r in prepaid_ahead_recs)
            else None,
            "period_start": min((r["period_start"] or r["due_date"] for r in prepaid_ahead_recs if (r.get("period_start") or r.get("due_date"))), default=None),
            "period_end": max((r["period_end"] or r["due_date"] for r in prepaid_ahead_recs if (r.get("period_end") or r.get("due_date"))), default=None),
        }
        pending_unbooked_recs = [r for r in records if r.get("is_pending_unbooked")]

        # Build concise, data-driven Polish insights tailored to the selected medium!
        is_elec = ut_req == "electricity"
        is_energy = ut_req == "energy"
        is_all_ut = ut_req == "all"
        is_water = ut_req == "water"
        insights: list[dict[str, str]] = []
        if prepaid_ahead_summary["count"] > 0:
            p_cnt = prepaid_ahead_summary["count"]
            p_span = (
                f" ({prepaid_ahead_summary['period_start']} – {prepaid_ahead_summary['period_end']})"
                if prepaid_ahead_summary.get("period_start") and prepaid_ahead_summary.get("period_end")
                else ""
            )
            kwh_part_p = f" / {prepaid_ahead_summary['total_kwh']:.0f} kWh" if prepaid_ahead_summary.get("total_kwh") else ""
            insights.append(
                {
                    "icon": "⚡",
                    "tone": "ok",
                    "title": f"Opłacone prognozy do przodu ({p_cnt} — auto-zaksięgowane)",
                    "text": f"Automatycznie zaksięgowano {p_cnt} opłaconych z góry prognoz{p_span} na łączną kwotę {format_pln(prepaid_ahead_summary['total_pln'])}{kwh_part_p}.",
                }
            )
        if (is_elec or is_energy) and semi_annual_settlements:
            top_settled = next((s for s in semi_annual_settlements if s["status"] == "settled"), None)
            top_open = next((s for s in semi_annual_settlements if s["status"] == "in_progress"), None)
            parts_sa: list[str] = []
            if top_settled:
                bal_v = float(top_settled.get("balance_pln") or 0.0)
                bal_lbl = f"nadpłata {format_pln(abs(bal_v))}" if bal_v < -0.005 else (f"niedopłata {format_pln(bal_v)}" if bal_v > 0.005 else "na zero")
                p_span = f"{top_settled['period_start']} – {top_settled['period_end']}" if (top_settled.get("period_start") and top_settled.get("period_end")) else (top_settled.get("issue_date") or "")
                kwh_s = f"{top_settled['actual_kwh']:.0f} kWh / " if top_settled.get("actual_kwh") else ""
                prior_s = f" wobec prognoz {format_pln(top_settled['prior_forecast_pln'])}" if top_settled.get("prior_forecast_pln") else ""
                parts_sa.append(f"Ostatnie rozliczenie ({p_span}): {kwh_s}{format_pln(top_settled.get('actual_cost_pln') or 0)}{prior_s} → {bal_lbl}.")
            if top_open:
                parts_sa.append(
                    f"Bieżący okres ({top_open.get('period_start') or '?'} – {top_open.get('period_end') or '?'}) "
                    f"pokryty jest {top_open.get('forecasts_count', 0)} prognozami ({format_pln(top_open.get('forecasts_total_pln') or 0)}"
                    + (f" / {top_open['forecasts_total_kwh']:.0f} kWh" if top_open.get("forecasts_total_kwh") else "")
                    + f") — kolejne rozliczenie półroczne: {top_open.get('expected_settlement_label') or 'Styczeń / Lipiec'}."
                )
            if parts_sa:
                insights.append(
                    {
                        "icon": "⚡",
                        "tone": "info",
                        "title": "Rozliczenie półroczne prądu (Styczeń / Lipiec) + prognozy",
                        "text": " ".join(parts_sa),
                    }
                )
        if is_all_ut:
            if cmp_months > 0 and cost_delta is not None:
                cost_pct_pl = f"{abs(cost_delta):.1f}".replace(".", ",")
                cost_phrase = (
                    f"były wyższe o {cost_pct_pl}%"
                    if cost_delta > 0.5
                    else (f"były niższe o {cost_pct_pl}%" if cost_delta < -0.5 else "były zbliżone")
                )
                tone = "ok" if cost_delta <= 0 else ("warn" if cost_delta <= 15 else "err")
                insights.append(
                    {
                        "icon": "⚖️",
                        "tone": tone,
                        "title": f"Porównanie r/r wszystkich mediów ({cmp_months} wspólnych mies.)",
                        "text": f"Łączne koszty mediów {cost_phrase} r/r ({format_pln(cmp_cur_pln)} vs {format_pln(cmp_prev_pln)}).",
                    }
                )
            share_parts = []
            for uk_s, lbl_s in (("gas", "🔥 Gaz"), ("electricity", "⚡ Prąd"), ("water", "💧 Woda"), ("heating", "🌡️ Ciepło")):
                uv_s = cur_by_utility_totals.get(uk_s)
                if uv_s and uv_s["cost_pln"] > 0:
                    pct_s = round((uv_s["cost_pln"] / cur_pln) * 100.0) if cur_pln > 0 else 0
                    share_parts.append(f"{lbl_s}: {format_pln(uv_s['cost_pln'])} ({pct_s}%)")
            if share_parts:
                insights.append(
                    {
                        "icon": "📊",
                        "tone": "info",
                        "title": "Struktura kosztów mediów",
                        "text": " • ".join(share_parts) + ".",
                    }
                )
            months_with_cost = [m for m in months_out if m["cost_pln"] > 0]
            if months_with_cost:
                peak_m = max(months_with_cost, key=lambda m: m["cost_pln"])
                low_m = min(months_with_cost, key=lambda m: m["cost_pln"])
                insights.append(
                    {
                        "icon": "🏔️",
                        "tone": "info",
                        "title": "Najwyższy i najniższy miesiąc (koszt)",
                        "text": f"Najdroższy: {peak_m['label_full']} — {format_pln(peak_m['cost_pln'])}. Najtańszy: {low_m['label_full']} — {format_pln(low_m['cost_pln'])}.",
                    }
                )
        elif is_elec or is_energy:
            noun_k = "energii (Gaz + Prąd)" if is_energy else "prądu"
            if cmp_months > 0 and cost_delta is not None:
                cost_pct_pl = f"{abs(cost_delta):.1f}".replace(".", ",")
                cost_phrase = (
                    f"były wyższe o {cost_pct_pl}%"
                    if cost_delta > 0.5
                    else (f"były niższe o {cost_pct_pl}%" if cost_delta < -0.5 else "były zbliżone")
                )
                tone = "ok" if cost_delta <= 0 else ("warn" if cost_delta <= 15 else "err")
                if kwh_delta is not None and cmp_cur_kwh > 0 and cmp_prev_kwh > 0:
                    kwh_pct_pl = f"{abs(kwh_delta):.1f}".replace(".", ",")
                    kwh_phrase = (
                        f"wzrosło o {kwh_pct_pl}% r/r"
                        if kwh_delta > 0.5
                        else (f"spadło o {kwh_pct_pl}% r/r" if kwh_delta < -0.5 else "utrzymało się na zbliżonym poziomie r/r")
                    )
                    up_part = ""
                    if up_kwh_delta is not None and cmp_prev_up_kwh and cmp_cur_up_kwh:
                        up_sign = "+" if up_kwh_delta > 0 else ""
                        d_s = str(up_kwh_delta).replace(".", ",")
                        p_s = f"{cmp_prev_up_kwh:.2f}".replace(".", ",")
                        c_s = f"{cmp_cur_up_kwh:.2f}".replace(".", ",")
                        up_part = f" Efektywna cena za 1 kWh zmieniła się o {up_sign}{d_s}% ({p_s} → {c_s} zł/kWh)."
                    txt_e = f"Zużycie {noun_k} {kwh_phrase} ({cmp_cur_kwh:.0f} vs {cmp_prev_kwh:.0f} kWh), a koszty {cost_phrase} ({format_pln(cmp_cur_pln)} vs {format_pln(cmp_prev_pln)}).{up_part}"
                else:
                    txt_e = f"Koszty {noun_k} {cost_phrase} r/r ({format_pln(cmp_cur_pln)} vs {format_pln(cmp_prev_pln)})."
                insights.append({"icon": "⚖️", "tone": tone, "title": f"Porównanie r/r ({cmp_months} wspólnych mies.)", "text": txt_e})
            if is_energy:
                g_tot = cur_by_utility_totals.get("gas") or {"cost_pln": 0.0, "wear_kwh": 0.0, "wear_m3": 0.0}
                e_tot = cur_by_utility_totals.get("electricity") or {"cost_pln": 0.0, "wear_kwh": 0.0}
                if g_tot["cost_pln"] > 0 or e_tot["cost_pln"] > 0:
                    g_kpct = round((g_tot["wear_kwh"] / cur_kwh) * 100.0) if cur_kwh > 0 else 0
                    e_kpct = max(0, 100 - g_kpct) if cur_kwh > 0 else 0
                    g_cpct = round((g_tot["cost_pln"] / cur_pln) * 100.0) if cur_pln > 0 else 0
                    e_cpct = max(0, 100 - g_cpct) if cur_pln > 0 else 0
                    insights.append(
                        {
                            "icon": "⚡🔥",
                            "tone": "info",
                            "title": "Udział Gazu i Prądu w energii domu",
                            "text": (
                                f"🔥 Gaz: {g_tot['wear_kwh']:.0f} kWh ({g_kpct}%) / {format_pln(g_tot['cost_pln'])} ({g_cpct}%)"
                                f" • ⚡ Prąd: {e_tot['wear_kwh']:.0f} kWh ({e_kpct}%) / {format_pln(e_tot['cost_pln'])} ({e_cpct}%)."
                            ),
                        }
                    )
            months_with_kwh = [m for m in months_out if m["wear_kwh"] > 0]
            months_with_cost = [m for m in months_out if m["cost_pln"] > 0]
            if months_with_kwh:
                peak_m = max(months_with_kwh, key=lambda m: m["wear_kwh"])
                low_m = min(months_with_kwh, key=lambda m: m["wear_kwh"])
                insights.append(
                    {
                        "icon": "🏔️",
                        "tone": "info",
                        "title": f"Szczyt i minimum zużycia {noun_k}",
                        "text": f"Najwyższe zużycie: {peak_m['label_full']} — {peak_m['wear_kwh']:.0f} kWh ({format_pln(peak_m['cost_pln'])}). Najniższe: {low_m['label_full']} — {low_m['wear_kwh']:.0f} kWh ({format_pln(low_m['cost_pln'])}).",
                    }
                )
            elif months_with_cost:
                peak_m = max(months_with_cost, key=lambda m: m["cost_pln"])
                low_m = min(months_with_cost, key=lambda m: m["cost_pln"])
                insights.append(
                    {
                        "icon": "🏔️",
                        "tone": "info",
                        "title": f"Najwyższy i najniższy rachunek ({noun_k})",
                        "text": f"Najwyższy koszt: {peak_m['label_full']} — {format_pln(peak_m['cost_pln'])}. Najniższy: {low_m['label_full']} — {format_pln(low_m['cost_pln'])}.",
                    }
                )
        else:
            vol_noun = "wody" if is_water else "gazu"
            if cmp_months > 0 and m3_delta is not None and cost_delta is not None:
                m3_pct_pl = f"{abs(m3_delta):.1f}".replace(".", ",")
                cost_pct_pl = f"{abs(cost_delta):.1f}".replace(".", ",")
                m3_phrase = (
                    f"wzrosło o {m3_pct_pl}% r/r"
                    if m3_delta > 0.5
                    else (f"spadło o {m3_pct_pl}% r/r" if m3_delta < -0.5 else "utrzymało się na zbliżonym poziomie r/r")
                )
                cost_phrase = (
                    f"były wyższe o {cost_pct_pl}%"
                    if cost_delta > 0.5
                    else (f"były niższe o {cost_pct_pl}%" if cost_delta < -0.5 else "były zbliżone")
                )
                tone = "ok" if cost_delta <= 0 else ("warn" if cost_delta <= 15 else "err")
                up_part = ""
                if up_delta is not None:
                    up_sign = "+" if up_delta > 0 else ""
                    up_part = f" Efektywna cena za 1 m³ zmieniła się o {up_sign}{str(up_delta).replace('.', ',')}% ({format_pln(cmp_prev_up)} → {format_pln(cmp_cur_up)})."
                insights.append(
                    {
                        "icon": "⚖️",
                        "tone": tone,
                        "title": f"Porównanie r/r ({cmp_months} wspólnych mies.)",
                        "text": f"Zużycie {vol_noun} {m3_phrase} ({cmp_cur_m3:.0f} vs {cmp_prev_m3:.0f} m³), a koszty {cost_phrase} ({format_pln(cmp_cur_pln)} vs {format_pln(cmp_prev_pln)}).{up_part}",
                    }
                )
            months_with_vol = [m for m in months_out if m["wear_m3"] > 0]
            if months_with_vol:
                peak_m = max(months_with_vol, key=lambda m: m["wear_m3"])
                low_m = min(months_with_vol, key=lambda m: m["wear_m3"])
                insights.append(
                    {
                        "icon": "🏔️",
                        "tone": "info",
                        "title": "Szczyt i minimum zużycia",
                        "text": f"Najwyższe zużycie: {peak_m['label_full']} — {peak_m['wear_m3']:.0f} m³ ({format_pln(peak_m['cost_pln'])}). Najniższe: {low_m['label_full']} — {low_m['wear_m3']:.0f} m³ ({format_pln(low_m['cost_pln'])}).",
                    }
                )
            if not is_water and warm_cur_months >= 2 and heat_cur_m3 > 0:
                base_mo = round(warm_cur_m3 / warm_cur_months, 1)
                est_annual_base = round(base_mo * max(1, cur_months_with_data), 1)
                heating_share = max(0.0, min(100.0, round(((cur_m3 - est_annual_base) / cur_m3) * 100.0, 0))) if cur_m3 > 0 else 0.0
                insights.append(
                    {
                        "icon": "🌡️",
                        "tone": "info",
                        "title": "Baza letnia (CWU) vs ogrzewanie",
                        "text": f"Letnia baza (Maj–Wrz) to średnio ~{str(base_mo).replace('.', ',')} m³/mies. Ogrzewanie domu odpowiada za ok. {int(heating_share)}% całego zużycia gazu w okresie.",
                    }
                )
        if interest_notes_in_period:
            in_cnt = len(interest_notes_in_period)
            in_sum = round(sum(float(r["amount"]) for r in interest_notes_in_period), 2)
            if in_cnt == 1:
                in_lbl = "drobną notę odsetkową"
            elif 2 <= (in_cnt % 10) <= 4 and not (12 <= (in_cnt % 100) <= 14):
                in_lbl = "drobne noty odsetkowe"
            else:
                in_lbl = "drobnych not odsetkowych"
            unit_lbl_in = "1 kWh" if (is_elec or is_energy) else ("kosztu" if is_all_ut else "1 m³")
            insights.append(
                {
                    "icon": "⏱️",
                    "tone": "warn",
                    "title": f"Noty odsetkowe w okresie ({in_cnt})",
                    "text": f"Wykryto {in_cnt} {in_lbl} na łączną kwotę {format_pln(in_sum)} (domyślnie wykluczone z ceny za {unit_lbl_in}, widoczne na liście faktur).",
                }
            )

        period_set = set(target_months)
        invoices_in_period = [r for r in records if r["attributed_month"] in period_set]

        return {
            "ok": True,
            "utility_type": ut_req,
            "utility_meta": self._UTILITY_LABELS[ut_req],
            "allowed_metrics": list(self._UTILITY_ALLOWED_METRICS.get(ut_req, ("cost_pln",))),
            "period_mode": pmode,
            "year": eff_year,
            "period_label": period_label,
            "allocation_mode": alloc,
            "agreement_number": agr_filter,
            "available_meters": available_meters,
            "has_semi_annual_billing": has_semi_annual_model,
            "semi_annual_settlements": semi_annual_settlements[:24],
            "prepaid_ahead_summary": prepaid_ahead_summary,
            "pending_forecasts_count": len(pending_unbooked_recs),
            "pending_forecasts_total_pln": round(sum(float(r["amount"]) for r in pending_unbooked_recs), 2),
            "include_forecasts": bool(include_forecasts),
            "include_interest_notes": bool(include_interest_notes),
            "available_years": available_years,
            "available_utilities": [
                {
                    "id": uid,
                    **self._UTILITY_LABELS[uid],
                    "count": (
                        util_counts.get("gas", 0) + util_counts.get("electricity", 0)
                        if uid == "energy"
                        else util_counts.get(uid, 0)
                    ),
                }
                for uid in ("gas", "electricity", "energy", "water", "heating")
            ],
            "current_by_utility": cur_by_utility_totals,
            "kpis": {
                "current": {
                    "wear_m3": round(cur_m3, 1),
                    "wear_kwh": round(cur_kwh, 0),
                    "cost_pln": round(cur_pln, 2),
                    "unit_price_m3": cur_unit_m3,
                    "unit_price_kwh": cur_unit_kwh,
                    "avg_monthly_m3": round(cur_m3 / cur_months_with_data, 1) if cur_months_with_data else 0.0,
                    "avg_monthly_kwh": round(cur_kwh / cur_months_with_data, 1) if cur_months_with_data else 0.0,
                    "avg_monthly_pln": round(cur_pln / cur_months_with_data, 2) if cur_months_with_data else 0.0,
                    "months_with_data": cur_months_with_data,
                    "invoices_count": len([r for r in invoices_in_period if not r["is_interest_note"]]),
                    "unpaid_count": len(unpaid_invs),
                    "unpaid_total_pln": round(sum(float(r["amount"]) for r in unpaid_invs), 2),
                },
                "previous_yoy": {
                    "comparable_months": cmp_months,
                    "wear_m3": round(cmp_prev_m3, 1),
                    "wear_kwh": round(cmp_prev_kwh, 0),
                    "cost_pln": round(cmp_prev_pln, 2),
                    "unit_price_m3": round(cmp_prev_up, 2) if cmp_prev_up else prev_unit_m3,
                    "unit_price_kwh": round(cmp_prev_up_kwh, 3) if cmp_prev_up_kwh else prev_unit_kwh,
                    "full_wear_m3": round(full_prev_m3, 1),
                    "full_wear_kwh": round(full_prev_kwh, 0),
                    "full_cost_pln": round(full_prev_pln, 2),
                    "months_with_data": prev_months_with_data,
                },
                "deltas": {
                    "wear_m3_pct": m3_delta,
                    "wear_kwh_pct": kwh_delta,
                    "cost_pln_pct": cost_delta,
                    "unit_price_m3_pct": up_delta,
                    "unit_price_kwh_pct": up_kwh_delta,
                    "comparable_months": cmp_months,
                },
                "latest_invoice": latest_inv,
                "next_unpaid": unpaid_invs[0] if unpaid_invs else None,
            },
            "months": months_out,
            "seasonality": {
                "heating_cur_m3": round(heat_cur_m3, 1),
                "heating_prev_m3": round(heat_prev_m3, 1),
                "heating_cur_kwh": round(heat_cur_kwh, 0),
                "heating_prev_kwh": round(heat_prev_kwh, 0),
                "heating_cur_pln": round(heat_cur_pln, 2),
                "heating_prev_pln": round(heat_prev_pln, 2),
                "heating_yoy_m3_pct": self._pct_delta(heat_cur_m3, heat_prev_m3) if heat_prev_m3 > 0 else None,
                "heating_yoy_kwh_pct": self._pct_delta(heat_cur_kwh, heat_prev_kwh) if heat_prev_kwh > 0 else None,
                "warm_cur_m3": round(warm_cur_m3, 1),
                "warm_prev_m3": round(warm_prev_m3, 1),
                "warm_cur_kwh": round(warm_cur_kwh, 0),
                "warm_prev_kwh": round(warm_prev_kwh, 0),
                "warm_cur_pln": round(warm_cur_pln, 2),
                "warm_prev_pln": round(warm_prev_pln, 2),
                "warm_yoy_m3_pct": self._pct_delta(warm_cur_m3, warm_prev_m3) if warm_prev_m3 > 0 else None,
                "warm_yoy_kwh_pct": self._pct_delta(warm_cur_kwh, warm_prev_kwh) if warm_prev_kwh > 0 else None,
                "warm_avg_monthly_m3": round(warm_cur_m3 / warm_cur_months, 1) if warm_cur_months else 0.0,
                "warm_avg_monthly_kwh": round(warm_cur_kwh / warm_cur_months, 1) if warm_cur_months else 0.0,
            },
            "insights": insights,
            "invoices": records[:180],
            "invoices_in_period_count": len(invoices_in_period),
        }

    def get_analytics(
        self,
        *,
        month: str = "",
        year: str | int = "",
        date_from: str = "",
        date_to: str = "",
        period_mode: str = "",
        months_back: int = 6,
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        scope: str = "",
        today_override: dt.date | None = None,
    ) -> dict[str, Any]:
        today = today_override or dt.date.today()
        req_mode = (period_mode or "").strip().lower()
        year_s = str(year or "").strip()
        df_s = str(date_from or "").strip()[:10]
        dt_s = str(date_to or "").strip()[:10]
        m_s = str(month or "").strip()

        start_date: dt.date | None = None
        end_date: dt.date | None = None
        prev_start: dt.date | None = None
        prev_end: dt.date | None = None
        prev_label = ""
        eff_month = f"{today.year:04d}-{today.month:02d}"
        eff_year = today.year

        if req_mode == "all":
            eff_mode = "all"
            period_label = "Cała historia"
        elif req_mode == "range" or (not req_mode and (df_s or dt_s)):
            eff_mode = "range"
            end_date = parse_date_safe(dt_s, default=today) if dt_s else today
            start_date = parse_date_safe(df_s, default=(end_date - dt.timedelta(days=89))) if df_s else (end_date - dt.timedelta(days=89))
            if start_date > end_date:
                start_date, end_date = end_date, start_date
            span_days = (end_date - start_date).days + 1
            eff_month = end_date.strftime("%Y-%m")
            eff_year = end_date.year
            period_label = f"{start_date.strftime('%d.%m.%Y')} – {end_date.strftime('%d.%m.%Y')} ({span_days} dn.)"
            if span_days <= 400:
                prev_end = start_date - dt.timedelta(days=1)
                prev_start = prev_end - dt.timedelta(days=span_days - 1)
                prev_label = f"{prev_start.strftime('%d.%m')}–{prev_end.strftime('%d.%m.%Y')}"
        elif req_mode == "year" or (not req_mode and year_s and re.fullmatch(r"\d{4}", year_s) and not m_s):
            eff_mode = "year"
            eff_year = int(year_s) if re.fullmatch(r"\d{4}", year_s) else today.year
            start_date = dt.date(eff_year, 1, 1)
            end_date = dt.date(eff_year, 12, 31)
            eff_month = f"{eff_year:04d}-{today.month:02d}" if eff_year == today.year else f"{eff_year:04d}-12"
            period_label = f"Rok {eff_year}"
            prev_start = dt.date(eff_year - 1, 1, 1)
            prev_end = dt.date(eff_year - 1, 12, 31)
            prev_label = f"Rok {eff_year - 1}"
        else:
            eff_mode = "month"
            if m_s and re.fullmatch(r"\d{4}-\d{2}", m_s):
                y, m = map(int, m_s.split("-"))
            else:
                y, m = today.year, today.month
            eff_month = f"{y:04d}-{m:02d}"
            eff_year = y
            start_date = dt.date(y, m, 1)
            end_date = dt.date(y, m, calendar.monthrange(y, m)[1])
            period_label = eff_month
            py, pm = divmod(y * 12 + (m - 1) - 1, 12)
            pm += 1
            prev_start = dt.date(py, pm, 1)
            prev_end = dt.date(py, pm, calendar.monthrange(py, pm)[1])
            prev_label = f"{py:04d}-{pm:02d}"

        month_items = self.list_expenses(
            date_from=(start_date.isoformat() if start_date else ""),
            date_to=(end_date.isoformat() if end_date else ""),
            scope=scope,
            include_vaults=include_vaults,
            allowed_scopes=allowed_scopes,
            limit=5000,
        )
        total = round(sum(x["amount"] for x in month_items), 2)

        def _is_media_item(x: Mapping[str, Any]) -> bool:
            return self._detect_utility_type(x) in ("electricity", "water", "gas")

        def _is_bill_item(x: Mapping[str, Any]) -> bool:
            return bool(
                x.get("expense_section") == "bills"
                or x.get("recurring_id")
                or str(x.get("source") or "").lower() in ("recurring", "bill", "bill_onetime")
            )

        media_breakdown: dict[str, float] = {"electricity": 0.0, "gas": 0.0, "water": 0.0}
        media_count = 0
        media_total = 0.0
        bills_non_media = 0.0
        for x in month_items:
            amt_x = float(x["amount"])
            ut_x = self._detect_utility_type(x)
            if ut_x in ("electricity", "water", "gas"):
                media_total += amt_x
                media_count += 1
                media_breakdown[ut_x] = round(media_breakdown[ut_x] + amt_x, 2)
            elif _is_bill_item(x):
                bills_non_media += amt_x
        media_total = round(media_total, 2)
        recurring_actual = round(bills_non_media, 2)
        one_off = round(total - media_total - recurring_actual, 2)
        vehicles_total = round(
            sum(x["amount"] for x in month_items if x.get("expense_section") == "vehicles" or x.get("vehicle_id")),
            2,
        )
        receipts_count = sum(
            1
            for x in month_items
            if x.get("receipt_asset_uri")
            or x.get("source") in ("receipt", "invoice", "payment_confirmation")
            or str(x.get("source") or "").startswith("eparagon_")
        )

        by_cat: dict[str, dict[str, Any]] = {}
        by_payer: dict[str, float] = {}
        by_ben: dict[str, dict[str, Any]] = {}
        by_merch: dict[str, dict[str, Any]] = {}

        # Dynamic household settlement across adult residents (shared wspolne/dom/<children> + cross-payments)
        hh = get_household_config()
        adult_ids = list(hh.adult_ids) or ["przemek", "marta"]
        shared_ben_set = {"wspolne", "dom", *hh.child_ids}
        shared_paid: dict[str, float] = {aid: 0.0 for aid in adult_ids}
        cross_paid: dict[tuple[str, str], float] = {}

        for x in month_items:
            amt = float(x["amount"])
            c = x["category"]
            entry = by_cat.setdefault(c, {"category": c, "amount": 0.0, "count": 0})
            entry["amount"] = round(entry["amount"] + amt, 2)
            entry["count"] += 1

            bn = (x.get("beneficiary") or "wspolne").lower()
            be = by_ben.setdefault(bn, {"beneficiary": bn, "label": beneficiary_label(bn), "amount": 0.0, "count": 0})
            be["amount"] = round(be["amount"] + amt, 2)
            be["count"] += 1

            merch = (x.get("merchant") or "").strip()
            if merch:
                mk = merch.lower()
                me = by_merch.setdefault(mk, {"merchant": merch, "amount": 0.0, "count": 0})
                me["amount"] = round(me["amount"] + amt, 2)
                me["count"] += 1

            for pb, share_amt in resolve_expense_payer_shares(x):
                by_payer[pb] = round(by_payer.get(pb, 0.0) + share_amt, 2)
                if x.get("scope") == "HOUSEHOLD" and pb in shared_paid:
                    if bn in shared_ben_set:
                        shared_paid[pb] = round(shared_paid[pb] + share_amt, 2)
                    elif bn in shared_paid and bn != pb:
                        cross_paid[(pb, bn)] = round(cross_paid.get((pb, bn), 0.0) + share_amt, 2)

        cat_list = sorted(by_cat.values(), key=lambda z: z["amount"], reverse=True)
        for c in cat_list:
            c["pct"] = round((c["amount"] / total) * 100.0, 1) if total > 0 else 0.0

        ben_list = sorted(by_ben.values(), key=lambda z: z["amount"], reverse=True)
        for b in ben_list:
            b["pct"] = round((b["amount"] / total) * 100.0, 1) if total > 0 else 0.0

        top_merchants = sorted(by_merch.values(), key=lambda z: z["amount"], reverse=True)[:6]

        # Compute fair equal-split settlement across adult household members
        shared_total = round(sum(shared_paid.values()), 2)
        n_adults = max(1, len(adult_ids))
        equal_share = shared_total / n_adults
        balances: dict[str, float] = {aid: round(shared_paid[aid] - equal_share, 2) for aid in adult_ids}
        for (payer_i, target_i), c_amt in cross_paid.items():
            balances[payer_i] = round(balances[payer_i] + c_amt, 2)
            balances[target_i] = round(balances[target_i] - c_amt, 2)

        creditors = sorted([(aid, b) for aid, b in balances.items() if b >= 0.05], key=lambda kv: kv[1], reverse=True)
        debtors = sorted([(aid, -b) for aid, b in balances.items() if b <= -0.05], key=lambda kv: kv[1], reverse=True)
        transfers: list[dict[str, Any]] = []
        ci = di = 0
        while ci < len(creditors) and di < len(debtors):
            c_id, c_val = creditors[ci]
            d_id, d_val = debtors[di]
            t_v = round(min(c_val, d_val), 2)
            if t_v >= 0.05:
                transfers.append(
                    {
                        "from": d_id,
                        "from_label": hh.display_name(d_id),
                        "to": c_id,
                        "to_label": hh.display_name(c_id),
                        "amount_pln": t_v,
                    }
                )
            creditors[ci] = (c_id, round(c_val - t_v, 2))
            debtors[di] = (d_id, round(d_val - t_v, 2))
            if creditors[ci][1] < 0.05:
                ci += 1
            if debtors[di][1] < 0.05:
                di += 1

        settle_from = transfers[0]["from"] if transfers else None
        settle_to = transfers[0]["to"] if transfers else None
        settle_amt = transfers[0]["amount_pln"] if transfers else 0.0

        shared_ben_labels = ["Wspólne", "Dom", *(hh.display_name(cid) for cid in hh.child_ids)]
        settlement: dict[str, Any] = {
            "shared_total_pln": shared_total,
            "shared_label": " + ".join(shared_ben_labels),
            "shared_paid_by_payer": dict(shared_paid),
            "payers_breakdown": [
                {"id": aid, "payer_id": aid, "label": hh.display_name(aid), "amount_pln": shared_paid[aid], "paid_pln": shared_paid[aid]}
                for aid in adult_ids
            ],
            "transfers": transfers,
            "transfer_from": settle_from,
            "transfer_to": settle_to,
            "transfer_amount_pln": round(settle_amt, 2),
        }
        # Backward-compatible keys for existing tests / consumers when przemek & marta are present
        if "przemek" in shared_paid:
            settlement["shared_paid_przemek_pln"] = shared_paid["przemek"]
            settlement["przemek_for_marta_pln"] = cross_paid.get(("przemek", "marta"), 0.0)
        if "marta" in shared_paid:
            settlement["shared_paid_marta_pln"] = shared_paid["marta"]
            settlement["marta_for_przemek_pln"] = cross_paid.get(("marta", "przemek"), 0.0)

        # Active recurring commitment (normalized monthly equivalent) + variable estimate + upcoming 14 days
        recs = self.list_recurring(
            active_only=True,
            include_vaults=include_vaults,
            allowed_scopes=allowed_scopes,
        )
        if scope and (scope in VALID_SCOPES or is_valid_scope_syntax(scope)):
            recs = [r for r in recs if r["scope"] == scope]
        one_time_recs = [r for r in recs if r.get("cadence") == "once"]
        cyclic_recs = [r for r in recs if r.get("cadence") != "once"]
        fixed_recs = [r for r in cyclic_recs if r["amount"] is not None]
        var_recs = [r for r in cyclic_recs if r["amount"] is None]
        monthly_commitment = round(sum(float(r["monthly_equivalent"] or 0.0) for r in fixed_recs), 2)
        estimated_variable_monthly = round(sum(float(r["estimated_monthly_equivalent"] or 0.0) for r in var_recs), 2)
        upcoming_14d = [
            {
                **r,
                "amount": r["next_due_amount"] if r.get("next_due_amount") is not None else r["amount"],
                "days_until": (parse_date_safe(r["next_due_date"]) - today).days,
            }
            for r in recs
            if -7 <= (parse_date_safe(r["next_due_date"]) - today).days <= 14
        ]

        # Monthly trend chart adapted to the selected period (stacked: Zakupy, Media, Opłaty)
        trend_months: list[str] = []
        if eff_mode == "year":
            trend_months = [f"{eff_year:04d}-{tm:02d}" for tm in range(1, 13)]
            trend_title = f"Trend miesięczny (Zakupy, Media i Opłaty) — Rok {eff_year} (PLN)"
        elif eff_mode == "range" and start_date and end_date:
            s_idx = start_date.year * 12 + (start_date.month - 1)
            e_idx = end_date.year * 12 + (end_date.month - 1)
            span_m = e_idx - s_idx + 1
            if span_m < 6:
                s_idx = e_idx - 5
            elif span_m > 12:
                s_idx = e_idx - 11
            for idx_m in range(s_idx, e_idx + 1):
                ty, tm = divmod(idx_m, 12)
                trend_months.append(f"{ty:04d}-{tm + 1:02d}")
            trend_title = f"Trend miesięczny — Zakupy, Media i Opłaty ({len(trend_months)} mies., PLN)"
        elif eff_mode == "all":
            base_m = today.year * 12 + (today.month - 1)
            for delta in range(11, -1, -1):
                ty, tm = divmod(base_m - delta, 12)
                trend_months.append(f"{ty:04d}-{tm + 1:02d}")
            trend_title = "Trend miesięczny — Zakupy, Media i Opłaty (ostatnie 12 mies., PLN)"
        else:
            y_cur, m_cur = map(int, eff_month.split("-"))
            base_m = y_cur * 12 + (m_cur - 1)
            for delta in range(max(2, min(int(months_back), 12)) - 1, -1, -1):
                ty, tm = divmod(base_m - delta, 12)
                trend_months.append(f"{ty:04d}-{tm + 1:02d}")
            trend_title = f"Trend miesięczny — Zakupy, Media i Opłaty (ostatnie {len(trend_months)} mies., PLN)"

        trend_map: dict[str, dict[str, float]] = {
            mk: {"total_pln": 0.0, "purchases_pln": 0.0, "media_pln": 0.0, "bills_pln": 0.0, "vehicles_pln": 0.0}
            for mk in trend_months
        }
        start_trend = dt.date(int(trend_months[0][:4]), int(trend_months[0][5:7]), 1)
        end_y, end_m = int(trend_months[-1][:4]), int(trend_months[-1][5:7])
        end_trend = dt.date(end_y, end_m, calendar.monthrange(end_y, end_m)[1])

        scope_conds: list[str] = []
        scope_params: list[Any] = []
        if allowed_scopes is not None:
            scope_conds.append("scope = ANY(%s)")
            scope_params.append(list(allowed_scopes))
        elif not include_vaults:
            scope_conds.append("scope = 'HOUSEHOLD'")
        if scope and (scope in VALID_SCOPES or is_valid_scope_syntax(scope)):
            scope_conds.append("scope = %s")
            scope_params.append(scope)

        conds = ["expense_date BETWEEN %s AND %s", *scope_conds]
        params: list[Any] = [start_trend, end_trend, *scope_params]
        prev_total = 0.0
        media_sql = (
            "(COALESCE(utility_meta_json->>'utility_type', '') IN ('gas', 'electricity', 'water') "
            "OR LOWER(source) IN ('eparagon_myorlen', 'eparagon_tauron') "
            "OR (COALESCE(expense_section, '') <> 'vehicles' AND vehicle_id IS NULL "
            "AND LOWER(source) NOT IN ('eparagon_lidl', 'eparagon_biedronka', 'eparagon_rossmann') "
            "AND NOT (COALESCE(expense_section, '') = 'purchases' AND LOWER(COALESCE(category, '')) IN ('spożywcze', 'zdrowie', 'rozrywka')) "
            "AND LOWER(CONCAT_WS(' ', title, merchant, notes)) !~* '\\m(lpg|tankowan|paliw|stacja\\s+paliw)' "
            "AND LOWER(CONCAT_WS(' ', title, merchant, notes)) ~* '\\m(gaz|pgnig|myorlen|psg|prąd|prad|energi|tauron|pge|enea|energa|stoen|innogy|woda|wody|wodę|wodociąg|wodociag|ściek|sciek|mpwik)'))"
        )
        bill_sql = "(expense_section = 'bills' OR recurring_id IS NOT NULL OR LOWER(source) IN ('recurring', 'bill', 'bill_onetime'))"
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT
                    TO_CHAR(expense_date, 'YYYY-MM') AS ym,
                    COALESCE(SUM(amount), 0) AS total_val,
                    COALESCE(SUM(amount) FILTER (WHERE NOT ({media_sql}) AND ({bill_sql})), 0) AS bills_val,
                    COALESCE(SUM(amount) FILTER (WHERE NOT ({media_sql}) AND NOT ({bill_sql})), 0) AS purchases_val,
                    COALESCE(SUM(amount) FILTER (WHERE expense_section = 'vehicles' OR vehicle_id IS NOT NULL), 0) AS vehicles_val,
                    COALESCE(SUM(amount) FILTER (WHERE {media_sql}), 0) AS media_val
                FROM expenses
                WHERE {' AND '.join(conds)}
                GROUP BY ym
                """,
                tuple(params),
            )
            for tr_row in cur.fetchall():
                key = str(tr_row[0])
                if key in trend_map:
                    t_val = round(float(tr_row[1] or 0), 2)
                    b_val = round(float(tr_row[2] or 0), 2) if len(tr_row) > 2 else 0.0
                    p_val = round(float(tr_row[3] or 0), 2) if len(tr_row) > 3 else round(max(0.0, t_val - b_val), 2)
                    v_val = round(float(tr_row[4] or 0), 2) if len(tr_row) > 4 else 0.0
                    m_val = round(float(tr_row[5] or 0), 2) if len(tr_row) > 5 else 0.0
                    trend_map[key] = {
                        "total_pln": t_val,
                        "purchases_pln": p_val,
                        "media_pln": m_val,
                        "bills_pln": b_val,
                        "vehicles_pln": v_val,
                    }

            if eff_mode == "month":
                prev_month = trend_months[-2] if len(trend_months) >= 2 else ""
                prev_total = trend_map[prev_month]["total_pln"] if prev_month in trend_map else 0.0
            else:
                prev_month = prev_label
                if prev_start and prev_end:
                    p_conds = ["expense_date BETWEEN %s AND %s", *scope_conds]
                    p_params: list[Any] = [prev_start, prev_end, *scope_params]
                    cur.execute(
                        f"SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE {' AND '.join(p_conds)}",
                        tuple(p_params),
                    )
                    row_p = cur.fetchone()
                    prev_total = round(float(row_p[0] or 0), 2) if row_p else 0.0

        mom_delta = round(total - prev_total, 2)
        mom_pct = round((mom_delta / prev_total) * 100.0, 1) if prev_total > 0 else None
        days_in_period = ((end_date - start_date).days + 1) if (start_date and end_date) else None
        items_analytics = build_receipt_items_analytics(month_items)

        return {
            "month": eff_month,
            "year": eff_year,
            "period_mode": eff_mode,
            "period_label": period_label,
            "period_from": start_date.isoformat() if start_date else None,
            "period_to": end_date.isoformat() if end_date else None,
            "days_in_period": days_in_period,
            "prev_month": prev_month,
            "prev_period_label": prev_label,
            "prev_month_total_pln": prev_total,
            "mom_delta_pln": mom_delta,
            "mom_delta_pct": mom_pct,
            "total_pln": total,
            "media_pln": media_total,
            "media_count": media_count,
            "media_breakdown": media_breakdown,
            "one_off_pln": one_off,
            "purchases_pln": one_off,
            "recurring_actual_pln": recurring_actual,
            "bills_pln": recurring_actual,
            "vehicles_pln": vehicles_total,
            "recurring_monthly_commitment_pln": monthly_commitment,
            "estimated_variable_monthly_pln": estimated_variable_monthly,
            "expenses_count": len(month_items),
            "receipts_count": receipts_count,
            "recurring_active_count": len(cyclic_recs),
            "one_time_bills_active_count": len(one_time_recs),
            "fixed_recurring_count": len(fixed_recs),
            "variable_recurring_count": len(var_recs),
            "by_category": cat_list,
            "by_payer": [{"paid_by": k, "amount": v} for k, v in sorted(by_payer.items(), key=lambda kv: kv[1], reverse=True)],
            "by_beneficiary": ben_list,
            "top_merchants": top_merchants,
            "settlement": settlement,
            "upcoming_14d": upcoming_14d,
            "trend_title": trend_title,
            "trend": [
                {
                    "month": mk,
                    "total_pln": trend_map[mk]["total_pln"],
                    "purchases_pln": trend_map[mk]["purchases_pln"],
                    "media_pln": trend_map[mk]["media_pln"],
                    "bills_pln": trend_map[mk]["bills_pln"],
                    "vehicles_pln": trend_map[mk]["vehicles_pln"],
                }
                for mk in trend_months
            ],
            "categories": list(EXPENSE_CATEGORIES),
            "beneficiaries": [{"id": b, "label": beneficiary_label(b)} for b in EXPENSE_BENEFICIARIES],
            "items_analytics": items_analytics,
            "purchase_categories": list(PURCHASE_ITEM_CATEGORIES),
        }

    @staticmethod
    def _fold_pl(text: str) -> str:
        s = (text or "").replace("ł", "l").replace("Ł", "L")
        s = unicodedata.normalize("NFKD", s)
        s = "".join(ch for ch in s if not unicodedata.combining(ch))
        return re.sub(r"\s+", " ", s.lower()).strip()

    @staticmethod
    def _pl_stem(token: str) -> str:
        """Lightweight Polish inflection normalizer for receipt item / store matching."""
        t = ExpenseManager._fold_pl(token)
        t = re.sub(r"[^a-z0-9]", "", t)
        if len(t) <= 3:
            return t
        for suf in (
            "iami", "owie", "ami", "ach", "owi", "ego", "emu", "ymi", "imi",
            "ow", "ek", "ki", "ka", "ku", "ke", "ko", "em", "ie", "iu",
            "om", "ch", "yj", "ij", "a", "e", "i", "o", "u", "y",
        ):
            if t.endswith(suf) and len(t) - len(suf) >= 3:
                return t[: -len(suf)]
        return t

    @staticmethod
    def _normalize_spoken_pl_years(folded: str) -> str:
        """Normalize Polish spoken years (incl. STT typos like 'dwa tysiacy dwadzil szostym') into 4-digit years."""
        ones = {
            "pierwsz": 1, "jeden": 1, "drug": 2, "dwa": 2, "trzec": 3, "trzy": 3,
            "czwart": 4, "cztery": 4, "piat": 5, "piec": 5, "szost": 6, "szesc": 6,
            "siodm": 7, "siedem": 7, "osm": 8, "osiem": 8, "dziewiat": 9, "dziewiec": 9,
        }

        def _repl(m: re.Match[str]) -> str:
            u_tok = m.group(1)
            for pref, digit in ones.items():
                if u_tok.startswith(pref):
                    return f"202{digit}"
            return m.group(0)

        return re.sub(
            r"\bdwa\s+tysiac\w*\s+dw(?:udz\w*|adz\w*)\s+([a-z]+)\b",
            _repl,
            folded,
        )

    @staticmethod
    def infer_period_from_query(query: str, *, today_override: dt.date | None = None) -> dict[str, Any]:
        """Parse Polish period expressions ('w 2026 roku', 'w zeszłym miesiącu', 'ostatnie 30 dni', 'w ogóle') into structured bounds."""
        q_raw = (query or "").strip()
        q = ExpenseManager._normalize_spoken_pl_years(ExpenseManager._fold_pl(q_raw))
        today = today_override or dt.date.today()
        default_month = f"{today.year:04d}-{today.month:02d}"
        out: dict[str, Any] = {
            "period_mode": "month",
            "month": default_month,
            "year": today.year,
            "date_from": "",
            "date_to": "",
            "explicit": False,
            "period_label": default_month,
        }
        if not q:
            return out

        # 1. Explicit all-time cues
        if re.search(r"\b(w\s+ogole|od\s+poczatku|calej\s+historii|kiedykolwiek|wszystkich\s+lat\w*|przez\s+caly\s+czas)\b", q):
            return {
                "period_mode": "all",
                "month": "",
                "year": "",
                "date_from": "",
                "date_to": "",
                "explicit": True,
                "period_label": "cała historia",
            }

        # 2. Explicit ISO YYYY-MM
        m_iso_mo = re.search(r"\b(20\d{2})-(0[1-9]|1[0-2])\b", q)
        if m_iso_mo:
            yr, mo = int(m_iso_mo.group(1)), int(m_iso_mo.group(2))
            last_d = calendar.monthrange(yr, mo)[1]
            ym = f"{yr:04d}-{mo:02d}"
            return {
                "period_mode": "month",
                "month": ym,
                "year": yr,
                "date_from": f"{ym}-01",
                "date_to": f"{ym}-{last_d:02d}",
                "explicit": True,
                "period_label": ym,
            }

        # 3. Rolling windows ("ostatnie 30 dni", "w tym tygodniu", "ostatni kwartał", "ostatnie pół roku")
        m_days = re.search(r"\bostatni(?:ch|e|m)?\s+(\d{1,3})\s+dni\w*\b", q)
        if m_days:
            n_days = max(1, min(3650, int(m_days.group(1))))
            d_from = today - dt.timedelta(days=n_days - 1)
            return {
                "period_mode": "range",
                "month": "",
                "year": "",
                "date_from": d_from.isoformat(),
                "date_to": today.isoformat(),
                "explicit": True,
                "period_label": f"ostatnie {n_days} dni ({d_from.strftime('%d.%m.%Y')} – {today.strftime('%d.%m.%Y')})",
            }
        m_mos = re.search(r"\bostatni(?:ch|e)?\s+(\d{1,2})\s+miesi(?:ec|ac)\w*\b", q)
        if m_mos:
            n_mo = max(1, min(60, int(m_mos.group(1))))
            d_from = today - dt.timedelta(days=n_mo * 30)
            return {
                "period_mode": "range",
                "month": "",
                "year": "",
                "date_from": d_from.isoformat(),
                "date_to": today.isoformat(),
                "explicit": True,
                "period_label": f"ostatnie {n_mo} mies.",
            }
        if re.search(r"\b(ostatni(?:m|ego)?\s+tygodni\w*|w\s+tym\s+tygodniu)\b", q):
            d_from = today - dt.timedelta(days=6)
            return {
                "period_mode": "range",
                "month": "",
                "year": "",
                "date_from": d_from.isoformat(),
                "date_to": today.isoformat(),
                "explicit": True,
                "period_label": "ostatnie 7 dni",
            }
        if re.search(r"\bostatni(?:m|ego)?\s+kwartal\w*\b", q):
            d_from = today - dt.timedelta(days=89)
            return {
                "period_mode": "range",
                "month": "",
                "year": "",
                "date_from": d_from.isoformat(),
                "date_to": today.isoformat(),
                "explicit": True,
                "period_label": "ostatni kwartał (90 dni)",
            }
        if re.search(r"\b(?:ostatni(?:m|ego)?\s+polrocz\w*|ostatnie\s+pol\s+roku)\b", q):
            d_from = today - dt.timedelta(days=182)
            return {
                "period_mode": "range",
                "month": "",
                "year": "",
                "date_from": d_from.isoformat(),
                "date_to": today.isoformat(),
                "explicit": True,
                "period_label": "ostatnie pół roku",
            }

        # 4. Relative / named Polish months
        if re.search(r"\b(zeszl\w*|poprzedni\w*|ubiegl\w*)\s+miesi[ae]c\w*\b", q):
            prev_last = today.replace(day=1) - dt.timedelta(days=1)
            ym = prev_last.strftime("%Y-%m")
            return {
                "period_mode": "month",
                "month": ym,
                "year": prev_last.year,
                "date_from": f"{ym}-01",
                "date_to": prev_last.isoformat(),
                "explicit": True,
                "period_label": ym,
            }
        if re.search(r"\b(tym|biezacym|aktualnym)\s+miesi[ae]c\w*\b", q):
            last_d = calendar.monthrange(today.year, today.month)[1]
            return {
                "period_mode": "month",
                "month": default_month,
                "year": today.year,
                "date_from": f"{default_month}-01",
                "date_to": f"{default_month}-{last_d:02d}",
                "explicit": True,
                "period_label": default_month,
            }
        pl_months = [
            (1, r"\bstycz(?:en|nia|niu|niem)\b"),
            (2, r"\blut(?:y|ego|ym)\b"),
            (3, r"\bmar(?:zec|ca|cu|cem)\b"),
            (4, r"\bkwiet(?:zien|nia|niu|niem)\b"),
            (5, r"\bmaj(?:a|u|em)?\b"),
            (6, r"\bczerw(?:iec|ca|cu|cem)\b"),
            (7, r"\blip(?:iec|ca|cu|cem)\b"),
            (8, r"\bsierp(?:ien|nia|niu|niem)\b"),
            (9, r"\bwrzes(?:ien|nia|niu|niem)\b"),
            (10, r"\bpazdziernik(?:a|u|iem)?\b"),
            (11, r"\blistopad(?:a|zie|em)?\b"),
            (12, r"\bgrud(?:zien|nia|niu|niem)\b"),
        ]
        m_yr = re.search(r"\b(20\d{2})\b", q)
        for m_num, pat in pl_months:
            if re.search(pat, q):
                yr = int(m_yr.group(1)) if m_yr else (today.year if m_num <= today.month else today.year - 1)
                ym = f"{yr:04d}-{m_num:02d}"
                last_d = calendar.monthrange(yr, m_num)[1]
                return {
                    "period_mode": "month",
                    "month": ym,
                    "year": yr,
                    "date_from": f"{ym}-01",
                    "date_to": f"{ym}-{last_d:02d}",
                    "explicit": True,
                    "period_label": ym,
                }

        # 5. Relative or explicit calendar year ("w 2026 roku", "w tym roku", "w zeszłym roku")
        if re.search(r"\b(?:zeszl\w*|ubiegl\w*|poprzedni\w*)\s+rok\w*\b", q):
            yr = today.year - 1
            return {
                "period_mode": "year",
                "month": "",
                "year": yr,
                "date_from": f"{yr:04d}-01-01",
                "date_to": f"{yr:04d}-12-31",
                "explicit": True,
                "period_label": f"Rok {yr}",
            }
        if re.search(r"\b(?:tym|biezacym|aktualnym)\s+rok\w*\b", q):
            yr = today.year
            return {
                "period_mode": "year",
                "month": "",
                "year": yr,
                "date_from": f"{yr:04d}-01-01",
                "date_to": f"{yr:04d}-12-31",
                "explicit": True,
                "period_label": f"Rok {yr}",
            }
        if re.search(r"\bostatni(?:m|ego)?\s+rok\w*\b", q):
            d_from = today - dt.timedelta(days=364)
            return {
                "period_mode": "range",
                "month": "",
                "year": "",
                "date_from": d_from.isoformat(),
                "date_to": today.isoformat(),
                "explicit": True,
                "period_label": f"ostatni rok ({d_from.strftime('%d.%m.%Y')} – {today.strftime('%d.%m.%Y')})",
            }
        if m_yr:
            yr = int(m_yr.group(1))
            return {
                "period_mode": "year",
                "month": "",
                "year": yr,
                "date_from": f"{yr:04d}-01-01",
                "date_to": f"{yr:04d}-12-31",
                "explicit": True,
                "period_label": f"Rok {yr}",
            }
        return out

    @staticmethod
    def _infer_month_from_query(query: str) -> str:
        """Resolve Polish month phrases ('zeszły miesiąc', 'w listopadzie', '2026-11') to YYYY-MM or ''."""
        p = ExpenseManager.infer_period_from_query(query)
        return str(p.get("month") or "") if (p.get("explicit") and p.get("period_mode") == "month") else ""

    @staticmethod
    def _effective_receipt_qty(
        qty: Any,
        unit: str,
        amount: Any,
        unit_price: Any,
    ) -> float:
        """Normalize receipt quantity, correcting Lidl coupon-prorated fractional qty on countable items (e.g. 0.901 szt. -> 1)."""
        u_fold = ExpenseManager._fold_pl(unit).strip(".")
        is_countable = (not u_fold) or u_fold.startswith(("szt", "op", "pak", "rol", "but", "pusz", "tab", "kaps"))
        try:
            q_num = float(qty) if qty is not None else 1.0
        except (TypeError, ValueError):
            q_num = 1.0
        if q_num <= 0:
            q_num = 1.0
        if is_countable and abs(q_num - round(q_num)) > 1e-4:
            try:
                amt = float(amount or 0)
                up = float(unit_price or 0)
            except (TypeError, ValueError):
                amt, up = 0.0, 0.0
            # Lidl Plus e-receipts divide discounted line amount by shelf unit_price, yielding 0.63 / 0.901 szt. for 1 pack
            if amt > 0 and up > 0 and abs(q_num - (amt / up)) <= 0.035:
                return float(max(1, math.ceil(q_num - 0.02)))
        return q_num

    @staticmethod
    def _extract_item_pack_count(raw_name: str, *, is_egg: bool = False) -> int | None:
        """Extract explicit piece/roll/capsule pack count from a receipt line name (e.g. '10szt', 'M10szt', 'BIO Jaja 20szt.', 'Jaja wolny wybieg 20')."""
        folded = ExpenseManager._fold_pl(raw_name)
        m_exp = re.search(r"(?:(\d{1,2})\s*[x×]\s*)?(?<!\d)(\d{1,3})\s*(?:szt\.?|pak\b|rol(?:ek|ki|ka)?\b|tab(?:l\w*)?\b|kaps\w*\b)", folded)
        if m_exp:
            mult = int(m_exp.group(1) or 1)
            cnt = int(m_exp.group(2))
            val = mult * cnt
            if 1 <= val <= 500:
                return val
        if is_egg:
            # Lidl egg lines often end with the pack count without 'szt': "Jaja wolny wybieg 20", "Jaja wolny wybieg 10"
            m_tail = re.search(r"(?:^|[\s./-])(4|6|8|10|12|15|18|20|24|30)(?:\s*$|\s*(?:m|l|xl|s)\b)", folded)
            if m_tail:
                return int(m_tail.group(1))
        return None

    @staticmethod
    def _extract_item_measure(raw_name: str) -> tuple[float | None, str]:
        """Extract embedded weight/volume per pack ('1,5L', '6x1,5L', '500g', '250ml') -> (val_in_kg_or_l, 'kg'|'l')."""
        folded = ExpenseManager._fold_pl(raw_name)
        m = re.search(r"(?:(\d{1,2})\s*[x×]\s*)?(\d+(?:[.,]\d+)?)\s*(kg|g|gr|dag|dkg|l|litr\w*|ml)\b", folded)
        if not m:
            return None, ""
        mult = int(m.group(1) or 1)
        num = float(m.group(2).replace(",", "."))
        u = m.group(3)
        if u == "kg":
            return round(mult * num, 4), "kg"
        if u in ("g", "gr"):
            return round(mult * num * 0.001, 4), "kg"
        if u in ("dag", "dkg"):
            return round(mult * num * 0.01, 4), "kg"
        if u == "ml":
            return round(mult * num * 0.001, 4), "l"
        return round(mult * num, 4), "l"

    def query_purchase_items(
        self,
        *,
        query: str = "",
        allowed_scopes: Sequence[str] | None = None,
        include_vaults: bool = False,
        period_mode: str = "",
        month: str = "",
        year: str | int = "",
        date_from: str = "",
        date_to: str = "",
        today_override: dt.date | None = None,
    ) -> dict[str, Any]:
        """Structured, full-history SQL + pack-aware receipt line-item analytics for natural Polish queries.

        Answers questions like:
        - 'Ile sztuk jajek kupiliśmy w 2026 roku?'
        - 'Ile kilogramów bananów kupiliśmy w tym roku?'
        - 'Ile litrów paliwa zatankowaliśmy w 2026?'
        - 'Ile wydaliśmy w Lidlu / w Biedronce w 2026 roku?'
        - 'Kiedy ostatnio kupiliśmy masło / pieluchy?'
        """
        today = today_override or dt.date.today()
        q_clean = (query or "").strip()
        q_fold = self._normalize_spoken_pl_years(self._fold_pl(q_clean))

        # 1. Resolve time bounds
        if period_mode or month or year or date_from or date_to:
            eff_mode = (period_mode or "").strip().lower()
            yr_s = str(year or "").strip()
            if eff_mode == "all":
                p_info = {"period_mode": "all", "month": "", "year": "", "date_from": "", "date_to": "", "explicit": True, "period_label": "cała historia"}
            elif date_from or date_to:
                p_info = {"period_mode": "range", "month": "", "year": "", "date_from": date_from[:10], "date_to": date_to[:10], "explicit": True, "period_label": f"{date_from[:10] or '…'} – {date_to[:10] or 'dziś'}"}
            elif month and re.fullmatch(r"\d{4}-\d{2}", month.strip()):
                y_i, m_i = map(int, month.strip().split("-"))
                ld = calendar.monthrange(y_i, m_i)[1]
                p_info = {"period_mode": "month", "month": month.strip(), "year": y_i, "date_from": f"{month.strip()}-01", "date_to": f"{month.strip()}-{ld:02d}", "explicit": True, "period_label": month.strip()}
            elif yr_s and re.fullmatch(r"\d{4}", yr_s):
                y_i = int(yr_s)
                p_info = {"period_mode": "year", "month": "", "year": y_i, "date_from": f"{y_i:04d}-01-01", "date_to": f"{y_i:04d}-12-31", "explicit": True, "period_label": f"Rok {y_i}"}
            else:
                p_info = self.infer_period_from_query(q_clean, today_override=today)
        else:
            p_info = self.infer_period_from_query(q_clean, today_override=today)
            if not p_info.get("explicit"):
                if re.search(r"\b(kiedy\s+(?:ostatnio\s+)?(?:kup\w*|tank\w*)|ostatni\s+raz)\b", q_fold):
                    p_info = {"period_mode": "all", "month": "", "year": "", "date_from": "", "date_to": "", "explicit": False, "period_label": "cała historia"}
                elif re.search(r"\b(ile\b|kupil\w*|kupow\w*|zatankow\w*)\b", q_fold):
                    yr = today.year
                    p_info = {"period_mode": "year", "month": "", "year": yr, "date_from": f"{yr:04d}-01-01", "date_to": f"{yr:04d}-12-31", "explicit": False, "period_label": f"Rok {yr}"}

        # 2. Check fuel/vehicle query first
        is_fuel_query = bool(re.search(r"\b(paliw\w*|benzyn\w*|diesel\w*|olej\w*\s+naped\w*|zatankow\w*|tankow\w*|lpg)\b", q_fold))
        exps = self.list_expenses(
            date_from=str(p_info.get("date_from") or ""),
            date_to=str(p_info.get("date_to") or ""),
            allowed_scopes=allowed_scopes,
            include_vaults=include_vaults,
            limit=5000,
            lightweight=True,
        )

        if is_fuel_query:
            fuel_exps = [
                e for e in exps
                if (
                    str(e.get("vehicle_expense_type") or "") == "fuel"
                    or e.get("fuel_liters") is not None
                    or str(e.get("category") or "").lower() in ("paliwo", "transport")
                    and re.search(r"\b(paliw|benzyn|diesel|on\b|pb95|pb98|orlen|bp\b|shell|circle|moya|tankow)\b", self._fold_pl(f"{e.get('title') or ''} {e.get('merchant') or ''}"))
                )
            ]
            tot_l = round(sum(float(e.get("fuel_liters") or 0) for e in fuel_exps), 2)
            tot_pln = round(sum(float(e.get("amount") or 0) for e in fuel_exps), 2)
            dates = sorted([str(e.get("expense_date") or "") for e in fuel_exps if e.get("expense_date")])
            return {
                "matched": bool(fuel_exps),
                "mode": "fuel",
                "target_label": "Paliwo / tankowania",
                "period": p_info,
                "period_expenses_count": len(exps),
                "period_expenses_total_pln": round(sum(float(e.get("amount") or 0) for e in exps), 2),
                "purchases_count": len(fuel_exps),
                "receipt_lines_count": len(fuel_exps),
                "total_spent_pln": tot_pln,
                "total_liters": tot_l,
                "avg_price_per_liter": round(tot_pln / tot_l, 2) if tot_l > 0 else None,
                "first_date": dates[0] if dates else "",
                "last_date": dates[-1] if dates else "",
                "recent_samples": [
                    {
                        "date": e.get("expense_date"),
                        "merchant": e.get("merchant") or e.get("title"),
                        "amount": e.get("amount"),
                        "fuel_liters": e.get("fuel_liters"),
                        "vehicle_name": e.get("vehicle_name") or "",
                    }
                    for e in fuel_exps[:8]
                ],
            }

        # 2b. Purchase-category specs (e.g. "owoce i warzywa", "owoce", "warzywa", "nabiał", "mięso", "słodycze", "chemia")
        # Evaluated BEFORE literal substring matching so "owoce i warzywa" aggregates ALL 600+ produce items instead of "Skyr owocowy"!
        category_specs: list[dict[str, Any]] = [
            {
                "key": "cat_warzywa_owoce",
                "cat_id": "warzywa_owoce",
                "subkind": None,
                "label": "Owoce i warzywa",
                "genitive": "owoców i warzyw",
                "q_re": re.compile(r"\b(?:owoc\w*\s+i\s+warzyw\w*|warzyw\w*\s+i\s+owoc\w*)\b"),
            },
            {
                "key": "cat_owoce",
                "cat_id": "warzywa_owoce",
                "subkind": "fruit",
                "label": "Owoce",
                "genitive": "owoców",
                "q_re": re.compile(r"\bowoc(?:e|ow|y|ami|ach)?\b(?!\s+morza)"),
            },
            {
                "key": "cat_warzywa",
                "cat_id": "warzywa_owoce",
                "subkind": "vegetable",
                "label": "Warzywa",
                "genitive": "warzyw",
                "q_re": re.compile(r"\bwarzyw(?:a|o|ach|ami)?\b"),
            },
            {
                "key": "cat_ryby",
                "cat_id": "ryby_owoce_morza",
                "subkind": None,
                "label": "Ryby i owoce morza",
                "genitive": "ryb i owoców morza",
                "q_re": re.compile(r"\b(?:ryb(?:y|a|e|ach|ami)?|owoc\w*\s+morza)\b"),
            },
            {
                "key": "cat_mieso",
                "cat_id": "mieso_wedliny",
                "subkind": None,
                "label": "Mięso i wędliny",
                "genitive": "mięsa i wędlin",
                "q_re": re.compile(r"\b(?:mies(?:o|a|ie|em)?|wedlin\w*|drobi\w*)\b"),
            },
            {
                "key": "cat_nabial",
                "cat_id": "nabial_jaja",
                "subkind": None,
                "label": "Nabiał i jaja",
                "genitive": "nabiału i jaj",
                "q_re": re.compile(r"\bnabial\w*\b"),
            },
            {
                "key": "cat_pieczywo",
                "cat_id": "pieczywo",
                "subkind": None,
                "label": "Pieczywo",
                "genitive": "pieczywa",
                "q_re": re.compile(r"\bpieczyw\w*\b"),
            },
            {
                "key": "cat_slodycze",
                "cat_id": "slodycze_przekaski",
                "subkind": None,
                "label": "Słodycze i przekąski",
                "genitive": "słodyczy i przekąsek",
                "q_re": re.compile(r"\b(?:slodycz\w*|przekask\w*|slodkosc\w*)\b"),
            },
            {
                "key": "cat_napoje",
                "cat_id": "napoje",
                "subkind": None,
                "label": "Napoje",
                "genitive": "napojów",
                "q_re": re.compile(r"\bnapoj\w*\b"),
            },
            {
                "key": "cat_alkohol",
                "cat_id": "alkohol",
                "subkind": None,
                "label": "Alkohol",
                "genitive": "alkoholu",
                "q_re": re.compile(r"\balkohol\w*\b"),
            },
            {
                "key": "cat_chemia",
                "cat_id": "chemia_domowa",
                "subkind": None,
                "label": "Chemia domowa",
                "genitive": "chemii domowej",
                "q_re": re.compile(r"\bchemi\w*(?:\s+domow\w*)?\b"),
            },
            {
                "key": "cat_higiena",
                "cat_id": "higiena_kosmetyki",
                "subkind": None,
                "label": "Higiena i kosmetyki",
                "genitive": "kosmetyków i higieny",
                "q_re": re.compile(r"\b(?:kosmetyk\w*|higien\w*)\b"),
            },
            {
                "key": "cat_zabawki",
                "cat_id": "zabawki_gry",
                "subkind": None,
                "label": "Zabawki i gry",
                "genitive": "zabawek i gier",
                "q_re": re.compile(r"\bzabawk\w*\b"),
            },
            {
                "key": "cat_zwierzeta",
                "cat_id": "zwierzeta",
                "subkind": None,
                "label": "Zwierzęta i karma",
                "genitive": "karmy i rzeczy dla zwierząt",
                "q_re": re.compile(r"\b(?:karm[ayeu]\w*(?:\s+dla)?|zwierz\w*)\b"),
            },
            {
                "key": "cat_dania_gotowe",
                "cat_id": "dania_gotowe",
                "subkind": None,
                "label": "Dania gotowe i mrożonki",
                "genitive": "dań gotowych i mrożonek",
                "q_re": re.compile(r"\b(?:mrozonk\w*|dani\w*\s+gotow\w*)\b"),
            },
            {
                "key": "cat_spizarnia",
                "cat_id": "spizarnia_sypkie",
                "subkind": None,
                "label": "Spiżarnia i sypkie",
                "genitive": "produktów ze spiżarni",
                "q_re": re.compile(r"\b(?:spizarni\w*|sypki\w*)\b"),
            },
            {
                "key": "cat_ubrania",
                "cat_id": "ubrania_obuwie",
                "subkind": None,
                "label": "Ubrania i obuwie",
                "genitive": "ubrań i obuwia",
                "q_re": re.compile(r"\b(?:ubran\w*|odziez\w*|obuwi\w*)\b"),
            },
            {
                "key": "cat_apteka",
                "cat_id": "apteka_zdrowie",
                "subkind": None,
                "label": "Apteka i zdrowie",
                "genitive": "leków i apteki",
                "q_re": re.compile(r"\b(?:aptek\w*|lek(?:i|ow)\b)\b"),
            },
        ]

        matched_category: dict[str, Any] | None = None
        for cspec in category_specs:
            if cspec["q_re"].search(q_fold):
                matched_category = cspec
                break

        # 3. Canonical household product specs (Polish declensions + exclusion guards against false positives!)
        canonical_specs: list[dict[str, Any]] = [
            {
                "key": "jajka",
                "label": "Jajka",
                "genitive": "jajek",
                "is_egg": True,
                "q_re": re.compile(r"\b(?:jajk(?:a|i|o|u|em|ach|ami)?|jajek|jaja|jaj)\b"),
                "item_re": re.compile(r"(?:\b(?:jajk(?:a|i|o|u|em|ach|ami)?|jajek|jaja|jaj)\b|\bjajawol\w*)"),
                "excl_re": re.compile(r"(?:makaron|maka\d*jaj|niteczk|swiderk|klusk|kinder|niesp|czekolad|likier|advocaat|ajerkoniak|majonez|biszkopt|babk[ai]|ciast|zup[ay]|szampon)"),
                "excl_cats": {"spizarnia_sypkie", "slodycze_przekaski", "alkohol", "chemia_domowa", "zabawki_gry", "higiena_kosmetyki"},
            },
            {
                "key": "mleko",
                "label": "Mleko",
                "genitive": "mleka",
                "q_re": re.compile(r"\bmlek(?:o|a|u|iem)?\b"),
                "item_re": re.compile(r"\bmlek(?:o|a|u)?\b"),
                "excl_re": re.compile(r"(?:czekolad|baton|kinder|ciastk|wafel|cukierk|balsam|krem|demakij|mleczk)"),
                "excl_cats": {"slodycze_przekaski", "higiena_kosmetyki", "chemia_domowa"},
            },
            {
                "key": "maslo",
                "label": "Masło",
                "genitive": "masła",
                "q_re": re.compile(r"\bmasl(?:o|a|u|em)?\b"),
                "item_re": re.compile(r"\bmasl(?:o|a)?\b"),
                "excl_re": re.compile(r"(?:orzech|migdal|kokos|shea|kakaow|balsam|krem|ciastk|croissant|rogal|bulka)"),
                "excl_cats": {"higiena_kosmetyki", "chemia_domowa", "spizarnia_sypkie"},
            },
            {
                "key": "banany",
                "label": "Banany",
                "genitive": "bananów",
                "q_re": re.compile(r"\bbanan\w*\b"),
                "item_re": re.compile(r"\bbanan\w*\b"),
                "excl_re": re.compile(r"(?:jogurt|mus\b|sok|nektar|chips|baton|lody|ciast|owsia|kaszk|musli|granola|smoothie)"),
                "excl_cats": {"slodycze_przekaski", "napoje", "spizarnia_sypkie", "dziecko_niemowle", "nabial_jaja"},
            },
            {
                "key": "jablka",
                "label": "Jabłka",
                "genitive": "jabłek",
                "q_re": re.compile(r"\bjabl(?:k\w*|ek)\b"),
                "item_re": re.compile(r"\bjabl(?:k\w*|ek|\b)\b"),
                "excl_re": re.compile(r"(?:sok|nektar|mus\b|cydr|ocet|ciast|szarlot|herbata|owsia|kaszk)"),
                "excl_cats": {"napoje", "alkohol", "slodycze_przekaski", "spizarnia_sypkie", "dziecko_niemowle", "nabial_jaja"},
            },
            {
                "key": "ziemniaki",
                "label": "Ziemniaki",
                "genitive": "ziemniaków",
                "q_re": re.compile(r"\bziemniak\w*\b"),
                "item_re": re.compile(r"\b(?:ziemniak\w*|ziemniacz\w*|ziemn\b)"),
                "excl_re": re.compile(r"(?:skrobia|maka|chips|frytk|plack|klusk|kopytk)"),
                "excl_cats": {"slodycze_przekaski", "spizarnia_sypkie", "dania_gotowe"},
            },
            {
                "key": "cebula",
                "label": "Cebula",
                "genitive": "cebuli",
                "q_re": re.compile(r"\bcebul\w*\b"),
                "item_re": re.compile(r"\bcebul\w*\b"),
                "excl_re": re.compile(r"(?:metk|sokolow|chips|pasztet|sledz|kielbas|szynk|parowk|kabanos|sos\b|bulka|paluszk|krakers|ser\b|serek)"),
                "excl_cats": {"mieso_wedliny", "ryby_owoce_morza", "slodycze_przekaski", "pieczywo", "spizarnia_sypkie", "nabial_jaja", "dania_gotowe"},
            },
            {
                "key": "marchew",
                "label": "Marchew",
                "genitive": "marchwi",
                "q_re": re.compile(r"\bmarchew\w*|marchwi\w*\b"),
                "item_re": re.compile(r"\bmarchew\w*"),
                "excl_re": re.compile(r"(?:sok|kubus|ciast|mus\b)"),
                "excl_cats": {"napoje", "slodycze_przekaski", "dziecko_niemowle"},
            },
            {
                "key": "papryka",
                "label": "Papryka",
                "genitive": "papryki",
                "q_re": re.compile(r"\bpapryk\w*\b"),
                "item_re": re.compile(r"\bpapryk\w*\b"),
                "excl_re": re.compile(r"(?:slodk|ostra|wedzon|przypraw|kamis|prymat|chips|pasztet|kielbas|serek|paprykarz)"),
                "excl_cats": {"spizarnia_sypkie", "mieso_wedliny", "ryby_owoce_morza", "slodycze_przekaski", "nabial_jaja"},
            },
            {
                "key": "borowki",
                "label": "Borówki",
                "genitive": "borówek",
                "q_re": re.compile(r"\bborow(?:k\w*|ek)\b"),
                "item_re": re.compile(r"\bborow\w*\b"),
                "excl_re": re.compile(r"(?:jogurt|skyr|mus\b|dzem|sok|ciast|muffin)"),
                "excl_cats": {"nabial_jaja", "slodycze_przekaski", "napoje", "spizarnia_sypkie"},
            },
            {
                "key": "truskawki",
                "label": "Truskawki",
                "genitive": "truskawek",
                "q_re": re.compile(r"\btruskaw(?:k\w*|ek)\b"),
                "item_re": re.compile(r"\btruskaw\w*\b"),
                "excl_re": re.compile(r"(?:jogurt|skyr|mus\b|dzem|sok|liofiliz|owsia|lody|galaretk|ciast)"),
                "excl_cats": {"nabial_jaja", "slodycze_przekaski", "napoje", "spizarnia_sypkie", "dziecko_niemowle"},
            },
            {
                "key": "pomarancze",
                "label": "Pomarańcze",
                "genitive": "pomarańczy",
                "q_re": re.compile(r"\bpomarancz\w*\b"),
                "item_re": re.compile(r"\bpomarancz\w*\b"),
                "excl_re": re.compile(r"(?:sok|nektar|napoj|czekolad|delicj|herbata|plyn|mydl)"),
                "excl_cats": {"napoje", "slodycze_przekaski", "chemia_domowa", "higiena_kosmetyki", "spizarnia_sypkie"},
            },
            {
                "key": "mandarynki",
                "label": "Mandarynki",
                "genitive": "mandarynek",
                "q_re": re.compile(r"\bmandaryn(?:k\w*|ek)|klementyn(?:k\w*|ek)\b"),
                "item_re": re.compile(r"\b(?:mandaryn\w*|klementyn\w*)\b"),
                "excl_re": re.compile(r"(?:sok|puszk|syrop)"),
                "excl_cats": {"napoje", "slodycze_przekaski", "spizarnia_sypkie"},
            },
            {
                "key": "cytryny",
                "label": "Cytryny",
                "genitive": "cytryn",
                "q_re": re.compile(r"\bcytryn\w*\b"),
                "item_re": re.compile(r"\bcytryn\w*\b"),
                "excl_re": re.compile(r"(?:sok|napoj|woda|plyn|herbata|ciast|lody|cukierk)"),
                "excl_cats": {"napoje", "chemia_domowa", "slodycze_przekaski", "higiena_kosmetyki", "spizarnia_sypkie"},
            },
            {
                "key": "gruszki",
                "label": "Gruszki",
                "genitive": "gruszek",
                "q_re": re.compile(r"\bgrusz(?:k\w*|ek)\b"),
                "item_re": re.compile(r"\bgrusz\w*\b"),
                "excl_re": re.compile(r"(?:sok|mus\b|jogurt|ciast)"),
                "excl_cats": {"napoje", "nabial_jaja", "slodycze_przekaski", "dziecko_niemowle"},
            },
            {
                "key": "winogrona",
                "label": "Winogrona",
                "genitive": "winogron",
                "q_re": re.compile(r"\bwinogron\w*\b"),
                "item_re": re.compile(r"\b(?:winogron\w*|winogr\w*|win\s+bezpestk)"),
                "excl_re": re.compile(r"(?:olej|sok|pestk\w*\s+dyn)"),
                "excl_cats": {"spizarnia_sypkie", "napoje", "alkohol"},
            },
            {
                "key": "awokado",
                "label": "Awokado",
                "genitive": "awokado",
                "q_re": re.compile(r"\bawokad\w*\b"),
                "item_re": re.compile(r"\bawokad\w*\b"),
                "excl_re": re.compile(r"(?:olej|krem|szampon|pasta|guacamole)"),
                "excl_cats": {"higiena_kosmetyki", "spizarnia_sypkie", "dania_gotowe"},
            },
            {
                "key": "pomidory",
                "label": "Pomidory",
                "genitive": "pomidorów",
                "q_re": re.compile(r"\bpomidor\w*\b"),
                "item_re": re.compile(r"\b(?:pomidor\w*|pomid\w*)\b"),
                "excl_re": re.compile(r"(?:ketchup|sos\b|zupa|koncentrat|passat|przecier|sok\b|pelat|puszk|chips)"),
                "excl_cats": {"napoje", "spizarnia_sypkie", "dania_gotowe", "slodycze_przekaski"},
            },
            {
                "key": "ogorki",
                "label": "Ogórki",
                "genitive": "ogórków",
                "q_re": re.compile(r"\bogor(?:ek|k\w*)\b"),
                "item_re": re.compile(r"\bogor(?:ek|k\w*)\b"),
                "excl_re": re.compile(r"(?:zupa|krem)"),
                "excl_cats": {"higiena_kosmetyki", "dania_gotowe"},
            },
            {
                "key": "kurczak",
                "label": "Kurczak",
                "genitive": "kurczaka",
                "q_re": re.compile(r"\bkurczak\w*\b"),
                "item_re": re.compile(r"\bkurczak\w*\b"),
                "excl_re": re.compile(r"(?:karma|dla\s+kot|dla\s+psa|bulion|przypraw|zupk|chips)"),
                "excl_cats": {"zwierzeta", "spizarnia_sypkie", "slodycze_przekaski"},
            },
            {
                "key": "indyk",
                "label": "Indyk",
                "genitive": "indyka",
                "q_re": re.compile(r"\bindyk\w*\b"),
                "item_re": re.compile(r"\bindyk\w*\b"),
                "excl_re": re.compile(r"(?:karma|dla\s+kot|dla\s+psa)"),
                "excl_cats": {"zwierzeta"},
            },
            {
                "key": "losos",
                "label": "Łosoś",
                "genitive": "łososia",
                "q_re": re.compile(r"\blosos\w*\b"),
                "item_re": re.compile(r"\blosos\w*\b"),
                "excl_re": re.compile(r"(?:karma|dla\s+kot|dla\s+psa)"),
                "excl_cats": {"zwierzeta"},
            },
            {
                "key": "chleb",
                "label": "Chleb",
                "genitive": "chleba",
                "q_re": re.compile(r"\bchleb\w*\b"),
                "item_re": re.compile(r"\bchleb\w*\b"),
                "excl_re": re.compile(r"(?:chrupk|tostow\w*\s+ser|przypraw)"),
                "excl_cats": set(),
            },
            {
                "key": "bulki",
                "label": "Bułki",
                "genitive": "bułek",
                "q_re": re.compile(r"\b(?:bulk\w*|bulek|kajzerk\w*|grahamk\w*)\b"),
                "item_re": re.compile(r"\b(?:bulk\w*|kajzerk\w*|grahamk\w*|ciabatt\w*)\b"),
                "excl_re": re.compile(r"(?:tarta|panierk)"),
                "excl_cats": {"spizarnia_sypkie"},
            },
            {
                "key": "kawa",
                "label": "Kawa",
                "genitive": "kawy",
                "q_re": re.compile(r"\bkaw(?:a|y|e|ie|o|u)?\b"),
                "item_re": re.compile(r"\bkaw(?:a|y|e)?\b"),
                "excl_re": re.compile(r"(?:mleczn\w*\s+napoj|lody|cukierk|czekolad|ciast|likier|syrop)"),
                "excl_cats": {"slodycze_przekaski", "alkohol"},
            },
            {
                "key": "piwo",
                "label": "Piwo",
                "genitive": "piwa",
                "q_re": re.compile(r"\bpiw(?:o|a|u|em|ek)?\b"),
                "item_re": re.compile(r"(?:\bpiw(?:o|a)?\b|\bpiwo\w*|tyskie|zywiec|lech\b|okocim|ksiazece|perla|heineken|carlsberg|pilsner|corona|desperados|kormoran|miloslaw)"),
                "excl_re": re.compile(r"(?:kaucj|butelk|puszk|szklank|ksiazeczk|ksiazk|zdroj)"),
                "excl_cats": {"zabawki_gry", "higiena_kosmetyki", "chemia_domowa", "kaucje_opakowania"},
            },
            {
                "key": "wino",
                "label": "Wino",
                "genitive": "wina",
                "q_re": re.compile(r"\bwin(?:o|a|u|em)?\b"),
                "item_re": re.compile(r"(?:\bwin(?:o|a)?\b|\bwinor\w*|prosecco|riesling|chardonnay|merlot|cabernet|primitivo|sauvignon|pinot)"),
                "excl_re": re.compile(r"(?:winogron|ocet\s+winn|kaucj)"),
                "excl_cats": {"warzywa_owoce", "kaucje_opakowania"},
            },
            {
                "key": "woda",
                "label": "Woda",
                "genitive": "wody",
                "q_re": re.compile(r"\bwod(?:a|y|e|zie|o)?\b"),
                "item_re": re.compile(r"\bwod(?:a|y)\b|cisowiank|zywiec\s+zdroj|muszyniank|saguaro|polaris|na[lł]eczowiank"),
                "excl_re": re.compile(r"(?:toalet|perfum|micelar|utlenion|kolo[nń]sk|kaucj|but\s+plastik)"),
                "excl_cats": {"higiena_kosmetyki", "chemia_domowa", "kaucje_opakowania"},
            },
            {
                "key": "pieluchy",
                "label": "Pieluchy",
                "genitive": "pieluch",
                "q_re": re.compile(r"\b(?:pieluch\w*|pampers\w*|dada\b)\b"),
                "item_re": re.compile(r"\b(?:pieluch\w*|pampers\w*|dada\b|lupilu\s+piel)\b"),
                "excl_re": re.compile(r"(?:chusteczk|krem)"),
                "excl_cats": set(),
            },
            {
                "key": "papier_toaletowy",
                "label": "Papier toaletowy",
                "genitive": "papieru toaletowego",
                "q_re": re.compile(r"\bpapier\w*\s+toalet\w*\b"),
                "item_re": re.compile(r"\bpapier\w*\s+toalet\w*\b|pap\.\s*toal|queen\s+toal|floralys\s+toal"),
                "excl_re": re.compile(r"(?:recznik|kuchen|pieczen|sniadani)"),
                "excl_cats": set(),
            },
            {
                "key": "ser",
                "label": "Ser",
                "genitive": "sera",
                "q_re": re.compile(r"\bser(?:a|y|ow|em|ek|ka|ki|kow)?\b"),
                "item_re": re.compile(r"(?:\bser(?:ek)?\b|\bser[a-z]{3,}|\bgouda\b|\bcheddar\b|\bedamsk|\bmozzarell|\bburrat|\bparmezan|\bcamembert|\bbrie\b|\bfeta\b|\bmascarpone|\bricott|\bpodlask|\bradamer)"),
                "excl_re": re.compile(r"(?:serwetk|serwis|serum|serial)"),
                "excl_cats": {"chemia_domowa", "higiena_kosmetyki"},
            },
        ]

        matched_spec: dict[str, Any] | None = None
        if matched_category is None:
            for spec in canonical_specs:
                if spec["q_re"].search(q_fold):
                    matched_spec = spec
                    break

        # 4. Extract clean non-stop query tokens for generic item / merchant search
        stop_words = {
            "ile", "za", "na", "w", "we", "z", "ze", "do", "od", "po", "czy", "kto", "co", "jak", "kiedy", "gdzie",
            "wydalismy", "wydalem", "wydala", "wydal", "zaplacilismy", "zaplacilem", "zaplacila", "poszlo",
            "kupilismy", "kupilem", "kupila", "kupil", "kupowalismy", "kupowalem", "kupowala", "kupic", "kupione",
            "zjedlismy", "wypilismy", "zuzylismy", "kosztuje", "kosztowal", "kosztowalo", "kosztowaly", "wynosi",
            "paragon", "paragony", "paragonie", "paragonu", "paragonow", "wydatek", "wydatki", "wydatkow",
            "rachunek", "rachunki", "rachunkow", "budzet", "budzetu", "miesiac", "miesiacu", "miesiecy",
            "zeszlym", "ubieglym", "poprzednim", "tym", "biezacym", "aktualnym", "ostatnio", "ostatni", "ostatnie",
            "ostatnich", "ostatnim", "roku", "rok", "lat", "lata", "dni", "dniach", "tygodniu", "tydzien",
            "nasz", "nasze", "moje", "moj", "moja", "nam", "nas", "raz", "razy", "ogole", "lacznie", "razem",
            "sumie", "wszystkich", "wszystkie", "wszystko", "cala", "calej", "historii", "poczatku",
            "rozliczenie", "placimy", "stale", "oplaty", "oplata", "zakup", "zakupy", "zakupow", "zakupach",
            "sztuk", "sztuki", "sztuka", "szt", "opakowan", "opakowania", "opakowanie", "opak", "paczek", "paczki",
            "kilogramow", "kilogramy", "kilo", "kg", "gramow", "litrow", "litry", "butelek", "butelki", "puszek", "puszki",
            "styczen", "stycznia", "styczniu", "luty", "lutego", "lutym", "marzec", "marca", "marcu",
            "kwiecien", "kwietnia", "kwietniu", "maj", "maja", "maju", "czerwiec", "czerwca", "czerwcu",
            "lipiec", "lipca", "lipcu", "sierpien", "sierpnia", "sierpniu", "wrzesien", "wrzesnia", "wrzesniu",
            "pazdziernik", "pazdziernika", "pazdzierniku", "listopad", "listopada", "listopadzie",
            "grudzien", "grudnia", "grudniu", "alfred", "alfredzie", "hafret", "alfreta",
            "powiedz", "sprawdz", "policz", "podaj",
            "dwa", "tysiace", "tysiacy", "dwudziestym", "dwadziescia", "dwadzil", "samych", "same", "tylko",
        }
        # Dynamically add household resident names to stop words (so "Przemek"/"Marta"/"Romek" aren't searched as products)
        try:
            hh = get_household_config()
            for m in hh.members:
                stop_words.add(self._fold_pl(m.id))
                stop_words.add(self._fold_pl(m.display_name))
                stop_words.add(self._pl_stem(m.display_name))
        except Exception:
            pass

        raw_toks = [
            t for t in re.findall(r"[a-z0-9]{3,}", q_fold)
            if t not in stop_words and not re.fullmatch(r"\d+", t)
        ]
        stems = list(dict.fromkeys(self._pl_stem(t) for t in raw_toks if len(self._pl_stem(t)) >= 3))[:5]

        # If no category, canonical spec, and no product/store token -> not a targeted item query
        if matched_category is None and matched_spec is None and not stems:
            return {
                "matched": False,
                "mode": "none",
                "target_label": "",
                "period": p_info,
                "purchases_count": 0,
                "receipt_lines_count": 0,
                "total_spent_pln": 0.0,
            }

        # 5. Match against ALL expenses & receipt line items in the resolved period
        from .purchase_categories import (  # noqa: PLC0415
            _fold_pl as _pc_fold_pl,
            classify_produce_subkind,
            classify_purchase_item,
        )

        is_egg = bool(matched_spec and matched_spec.get("is_egg"))
        matched_items: list[dict[str, Any]] = []
        matched_expense_ids: set[int] = set()
        merchant_only_expenses: list[dict[str, Any]] = []

        # Also check if query asks specifically about a store/merchant (e.g. "Ile wydaliśmy w Lidlu / w Biedronce?")
        known_stores = ("lidl", "biedron", "zabk", "auchan", "kaufland", "carrefour", "dino", "rossmann", "hebe", "ikea", "castorama", "leroy", "orlen", "allegro", "empik", "action", "pepco", "decathlon")
        query_store_stems = [s for s in stems if any(s.startswith(ks) or ks.startswith(s) for ks in known_stores)]
        non_store_stems = [s for s in stems if s not in query_store_stems]

        for ex in exps:
            eid = int(ex.get("expense_id") or 0)
            ex_date = str(ex.get("expense_date") or "")
            ex_shop_raw = str(ex.get("merchant") or ex.get("title") or "Sklep")
            ex_shop_fold = self._fold_pl(ex_shop_raw)
            ex_cat_str = str(ex.get("category") or "")
            # Clean short store brand for grouping ("Lidl — ul. Hubska..." -> "Lidl", "Biedronka — ul. ..." -> "Biedronka")
            store_short = re.split(r"\s*[—–-]\s*|\s+sp\.\s*z\s*o", ex_shop_raw, maxsplit=1)[0].strip() or ex_shop_raw
            cur = str(ex.get("currency") or "PLN")

            # If query asks ONLY about a store (e.g. "Ile wydaliśmy w Lidlu w 2026?") with no category/product spec or non-store token
            if matched_category is None and matched_spec is None and query_store_stems and not non_store_stems:
                if any(s in ex_shop_fold or s in self._fold_pl(str(ex.get("title") or "")) for s in query_store_stems):
                    merchant_only_expenses.append(ex)
                continue

            # If query mentions BOTH a product/category AND a store ("Ile jajek kupiliśmy w Lidlu?"), filter by store too
            if query_store_stems and not any(s in ex_shop_fold for s in query_store_stems):
                continue

            ex_items = ex.get("items") or []
            hit_any_item = False
            for it in ex_items:
                if not isinstance(it, dict):
                    continue
                nm = str(it.get("name") or it.get("raw_name") or "").strip()
                if not nm:
                    continue
                nm_fold = self._fold_pl(nm)
                eff_cat = str(it.get("effective_category") or "").strip().lower()
                if not eff_cat:
                    eff_cat = classify_purchase_item(
                        nm,
                        explicit=str(it.get("item_category") or ""),
                        expense_category=ex_cat_str,
                        merchant=ex_shop_raw,
                    )

                is_hit = False
                if matched_category is not None:
                    if eff_cat == matched_category["cat_id"]:
                        req_sub = matched_category.get("subkind")
                        if req_sub is None:
                            is_hit = True
                        else:
                            item_sub = classify_produce_subkind(_pc_fold_pl(nm))
                            is_hit = item_sub == req_sub
                elif matched_spec is not None:
                    if eff_cat in matched_spec["excl_cats"]:
                        is_hit = False
                    elif matched_spec["excl_re"].search(nm_fold):
                        is_hit = False
                    elif matched_spec["item_re"].search(nm_fold):
                        is_hit = True
                else:
                    # Match all non-store stems (or any if 1 stem) against folded item name
                    if non_store_stems and all(s in nm_fold for s in non_store_stems):
                        is_hit = True
                    elif len(non_store_stems) > 1 and any(s in nm_fold for s in non_store_stems):
                        is_hit = True

                if not is_hit:
                    continue

                hit_any_item = True
                matched_expense_ids.add(eid)
                amt_v = it.get("amount") if it.get("amount") is not None else it.get("price")
                amt_f = float(amt_v or 0.0)
                up_f = float(it.get("unit_price") or 0.0)
                unit_raw = str(it.get("unit") or "").strip()
                u_fold = self._fold_pl(unit_raw).strip(".")
                # Detect loose weighed items (e.g. Biedronka/Lidl "Jabłka czerwone luz", "Banany luz") whose unit arrived empty or "szt."
                is_luz_weight = (
                    bool(re.search(r"\bluz(?:em)?\b", nm_fold))
                    and u_fold in ("", "szt", "op", "opa")
                    and not re.search(r"\b(?:szt\.?|sztuk\w*|peczek)\b", nm_fold)
                )
                if is_luz_weight:
                    try:
                        eff_qty = float(it.get("quantity") if it.get("quantity") is not None else 1.0)
                    except (TypeError, ValueError):
                        eff_qty = 1.0
                    if eff_qty <= 0:
                        eff_qty = 1.0
                    unit_eff = "kg"
                    is_weight_line = True
                else:
                    eff_qty = self._effective_receipt_qty(it.get("quantity"), unit_raw, amt_f, up_f)
                    unit_eff = unit_raw or "szt."
                    is_weight_line = u_fold in ("kg", "g", "gr", "dag", "dkg")
                pack_cnt = self._extract_item_pack_count(nm, is_egg=is_egg)
                meas_val, meas_unit = self._extract_item_measure(nm)

                is_vol_line = u_fold in ("l", "litr", "ml")
                eff_weight_kg: float | None = None
                eff_vol_l: float | None = None
                if is_weight_line:
                    scale = 1.0 if (is_luz_weight or u_fold == "kg") else (0.01 if u_fold in ("dag", "dkg") else 0.001)
                    eff_weight_kg = round(eff_qty * scale, 4)
                elif meas_unit == "kg" and meas_val:
                    eff_weight_kg = round(eff_qty * meas_val, 4)
                if is_vol_line:
                    scale = 1.0 if u_fold.startswith("l") else 0.001
                    eff_vol_l = round(eff_qty * scale, 4)
                elif meas_unit == "l" and meas_val:
                    eff_vol_l = round(eff_qty * meas_val, 4)

                # For eggs without pack count printed on short Lidl label, compute transparent price-based estimate
                est_pack_cnt: int | None = None
                if is_egg and pack_cnt is None:
                    ref_price = up_f if up_f > 0 else (amt_f / eff_qty if eff_qty > 0 else amt_f)
                    if ref_price >= 18.0:
                        est_pack_cnt = 20
                    elif 0 < ref_price <= 8.5:
                        est_pack_cnt = 6
                    else:
                        est_pack_cnt = 10

                matched_items.append(
                    {
                        "expense_id": eid,
                        "date": ex_date,
                        "store": store_short,
                        "merchant": ex_shop_raw,
                        "name": nm,
                        "amount": round(amt_f, 2),
                        "currency": cur,
                        "unit_price": round(up_f, 2) if up_f else None,
                        "raw_qty": it.get("quantity"),
                        "unit": unit_eff,
                        "eff_qty": round(eff_qty, 3),
                        "pack_count": pack_cnt,
                        "confirmed_pieces": int(round(eff_qty * pack_cnt)) if pack_cnt is not None else None,
                        "est_pack_count": est_pack_cnt,
                        "est_pieces": int(round(eff_qty * est_pack_cnt)) if est_pack_cnt is not None else None,
                        "weight_kg": eff_weight_kg,
                        "volume_l": eff_vol_l,
                    }
                )

            # Fallback for manual expenses without items_json (e.g. manual entry titled "Jajka ze wsi — 30 zł")
            if not hit_any_item and not ex_items:
                ex_hay = self._fold_pl(f"{ex.get('title') or ''} {ex.get('notes') or ''}")
                manual_hit = False
                if matched_category is not None:
                    m_cat = classify_purchase_item(
                        str(ex.get("title") or ""),
                        expense_category=ex_cat_str,
                        merchant=ex_shop_raw,
                    )
                    if m_cat == matched_category["cat_id"]:
                        req_sub = matched_category.get("subkind")
                        manual_hit = (req_sub is None) or (classify_produce_subkind(_pc_fold_pl(str(ex.get("title") or ""))) == req_sub)
                elif matched_spec is not None:
                    if not matched_spec["excl_re"].search(ex_hay) and matched_spec["item_re"].search(ex_hay):
                        manual_hit = True
                elif non_store_stems and all(s in ex_hay for s in non_store_stems):
                    manual_hit = True
                if manual_hit:
                    matched_expense_ids.add(eid)
                    amt_f = float(ex.get("amount") or 0.0)
                    nm = str(ex.get("title") or "Wydatek")
                    pack_cnt = self._extract_item_pack_count(nm, is_egg=is_egg)
                    matched_items.append(
                        {
                            "expense_id": eid,
                            "date": ex_date,
                            "store": store_short,
                            "merchant": ex_shop_raw,
                            "name": nm,
                            "amount": round(amt_f, 2),
                            "currency": cur,
                            "unit_price": round(amt_f, 2),
                            "raw_qty": 1,
                            "unit": "szt.",
                            "eff_qty": 1.0,
                            "pack_count": pack_cnt,
                            "confirmed_pieces": pack_cnt,
                            "est_pack_count": None,
                            "est_pieces": None,
                            "weight_kg": None,
                            "volume_l": None,
                        }
                    )

        # Store-only summary (e.g., "Ile wydaliśmy w Lidlu w 2026 roku?")
        if merchant_only_expenses:
            tot_pln = round(sum(float(e.get("amount") or 0) for e in merchant_only_expenses), 2)
            dates = sorted([str(e.get("expense_date") or "") for e in merchant_only_expenses if e.get("expense_date")])
            store_lbl = ", ".join(sorted({re.split(r"\s*[—–-]\s*|\s+sp\.\s*z\s*o", str(e.get("merchant") or e.get("title") or ""), maxsplit=1)[0].strip() for e in merchant_only_expenses})[:3])
            return {
                "matched": True,
                "mode": "merchant",
                "target_label": store_lbl or " ".join(raw_toks),
                "period": p_info,
                "period_expenses_count": len(exps),
                "period_expenses_total_pln": round(sum(float(e.get("amount") or 0) for e in exps), 2),
                "purchases_count": len(merchant_only_expenses),
                "receipt_lines_count": len(merchant_only_expenses),
                "total_spent_pln": tot_pln,
                "avg_receipt_pln": round(tot_pln / len(merchant_only_expenses), 2),
                "first_date": dates[0] if dates else "",
                "last_date": dates[-1] if dates else "",
                "recent_samples": [
                    {"date": e.get("expense_date"), "merchant": e.get("merchant") or e.get("title"), "amount": e.get("amount")}
                    for e in merchant_only_expenses[:8]
                ],
            }

        target_label = (
            matched_category["label"]
            if matched_category is not None
            else (matched_spec["label"] if matched_spec is not None else " ".join(raw_toks[:3]))
        )
        target_genitive = (
            matched_category.get("genitive")
            if matched_category is not None
            else (matched_spec.get("genitive") if matched_spec is not None else target_label.lower())
        ) or target_label.lower()
        res_mode = "category" if matched_category is not None else "items"
        if not matched_items:
            return {
                "matched": False,
                "mode": res_mode,
                "target_label": target_label,
                "target_genitive": target_genitive,
                "period": p_info,
                "purchases_count": 0,
                "receipt_lines_count": 0,
                "total_spent_pln": 0.0,
            }

        # 6. Aggregate exact totals, pack-size breakdown, weight/volume (NEVER mixing kg with pieces!), variants & stores
        total_spent = round(sum(x["amount"] for x in matched_items), 2)
        total_packs = round(sum(x["eff_qty"] for x in matched_items), 3)
        confirmed_pieces = 0
        confirmed_packs = 0.0
        unlabeled_packs = 0.0
        est_unlabeled_pieces = 0
        total_kg = 0.0
        total_l = 0.0
        weight_lines_count = 0
        non_weight_lines_count = 0
        non_weight_packs = 0.0
        vol_lines_count = 0
        non_vol_lines_count = 0
        has_pack_sizes = any(x["pack_count"] is not None for x in matched_items)

        by_variant: dict[str, dict[str, Any]] = {}
        by_store: dict[str, dict[str, Any]] = {}
        for x in matched_items:
            if x["confirmed_pieces"] is not None:
                confirmed_pieces += int(x["confirmed_pieces"])
                confirmed_packs += float(x["eff_qty"])
            else:
                unlabeled_packs += float(x["eff_qty"])
                if x["est_pieces"] is not None:
                    est_unlabeled_pieces += int(x["est_pieces"])
            if x["weight_kg"]:
                total_kg += float(x["weight_kg"])
                weight_lines_count += 1
            else:
                non_weight_lines_count += 1
                non_weight_packs += float(x["eff_qty"])
            if x["volume_l"]:
                total_l += float(x["volume_l"])
                vol_lines_count += 1
            else:
                non_vol_lines_count += 1

            vk = x["name"]
            ve = by_variant.setdefault(
                vk,
                {
                    "name": vk,
                    "lines": 0,
                    "packs": 0.0,
                    "pack_count": x["pack_count"],
                    "confirmed_pieces": 0,
                    "est_pieces": 0,
                    "spent_pln": 0.0,
                    "weight_kg": 0.0,
                    "volume_l": 0.0,
                },
            )
            ve["lines"] += 1
            ve["packs"] = round(ve["packs"] + float(x["eff_qty"]), 3)
            ve["spent_pln"] = round(ve["spent_pln"] + float(x["amount"]), 2)
            if x["confirmed_pieces"] is not None:
                ve["confirmed_pieces"] += int(x["confirmed_pieces"])
            if x["est_pieces"] is not None:
                ve["est_pieces"] += int(x["est_pieces"])
            if x["weight_kg"]:
                ve["weight_kg"] = round(ve["weight_kg"] + float(x["weight_kg"]), 3)
            if x["volume_l"]:
                ve["volume_l"] = round(ve["volume_l"] + float(x["volume_l"]), 3)

            sk = x["store"]
            se = by_store.setdefault(sk, {"store": sk, "lines": 0, "packs": 0.0, "weight_kg": 0.0, "volume_l": 0.0, "spent_pln": 0.0})
            se["lines"] += 1
            se["packs"] = round(se["packs"] + float(x["eff_qty"]), 3)
            if x["weight_kg"]:
                se["weight_kg"] = round(se["weight_kg"] + float(x["weight_kg"]), 3)
            if x["volume_l"]:
                se["volume_l"] = round(se["volume_l"] + float(x["volume_l"]), 3)
            se["spent_pln"] = round(se["spent_pln"] + float(x["amount"]), 2)

        all_weight_lines = bool(matched_items) and non_weight_lines_count == 0 and total_kg > 0
        all_volume_lines = bool(matched_items) and non_vol_lines_count == 0 and total_l > 0

        # For category queries (e.g. "owoce i warzywa"), also roll up top canonical products with clean Polish labels
        top_groups: list[dict[str, Any]] = []
        if matched_category is not None:
            _pl_group_labels = {
                "jablka": "jabłka", "ogorki": "ogórki", "borowki": "borówki", "pomarancze": "pomarańcze",
                "losos": "łosoś", "maslo": "masło", "bulki": "bułki", "twarog": "twaróg", "smietana": "śmietana",
                "wedliny": "wędliny", "kielbasa": "kiełbasa", "wedlina": "wędlina", "cwiartka kurczat": "ćwiartki z kurczaka",
                "podudz kurcz xxl": "podudzia z kurczaka", "poledwiczka wieprz": "polędwiczka wieprzowa",
                "salata": "sałata", "brokuly": "brokuły", "kapusta": "kapusta", "cebula": "cebula",
                "banany": "banany", "ziemniaki": "ziemniaki", "pomidory": "pomidory", "marchew": "marchew",
                "cytrusy": "cytrusy", "kurczak": "kurczak", "indyk": "indyk", "wieprzowina": "wieprzowina",
                "wolowina": "wołowina",
            }
            try:
                from .pantry_agent import canonicalize_grocery_item  # noqa: PLC0415
            except Exception:
                canonicalize_grocery_item = None  # type: ignore[assignment]
            grp_map: dict[str, dict[str, Any]] = {}
            for x in matched_items:
                g_name = ""
                if canonicalize_grocery_item is not None:
                    try:
                        cg = canonicalize_grocery_item(x["name"])
                        if isinstance(cg, dict) and cg.get("canonical_name"):
                            g_name = str(cg["canonical_name"])
                    except Exception:
                        g_name = ""
                if not g_name:
                    g_name = re.sub(r"\b(?:luz|szt\.?|bio|eco|pol\w*|ziel\w*|czerw\w*|zolt\w*|\d+(?:[.,]\d+)?\s*(?:g|kg|ml|l))\b", "", self._fold_pl(x["name"])).strip()
                    g_name = " ".join(g_name.split()[:2]) or x["name"].lower()
                g_clean = re.sub(r"[_\s]+", " ", g_name).strip().lower()
                if "kurcz" in g_clean:
                    g_clean = "kurczak"
                elif "indyk" in g_clean:
                    g_clean = "indyk"
                elif "kaczk" in g_clean or "kacz" in g_clean:
                    g_clean = "kaczka"
                elif "ziemn" in g_clean:
                    g_clean = "ziemniaki"
                elif "jabl" in g_clean:
                    g_clean = "jablka"
                g_disp = _pl_group_labels.get(g_clean, g_clean)
                ge = grp_map.setdefault(g_disp, {"name": g_disp, "spent_pln": 0.0, "weight_kg": 0.0, "lines": 0})
                ge["spent_pln"] = round(ge["spent_pln"] + float(x["amount"]), 2)
                ge["lines"] += 1
                if x["weight_kg"]:
                    ge["weight_kg"] = round(ge["weight_kg"] + float(x["weight_kg"]), 3)
            top_groups = sorted(grp_map.values(), key=lambda g: (g["weight_kg"], g["spent_pln"]), reverse=True)[:8]

        dates = sorted([x["date"] for x in matched_items if x["date"]])
        top_variants = sorted(by_variant.values(), key=lambda v: (v["spent_pln"], v["packs"]), reverse=True)
        top_stores = sorted(by_store.values(), key=lambda v: v["spent_pln"], reverse=True)

        return {
            "matched": True,
            "mode": res_mode,
            "category_id": matched_category["cat_id"] if matched_category is not None else None,
            "is_egg": is_egg,
            "all_weight_lines": all_weight_lines,
            "all_volume_lines": all_volume_lines,
            "target_label": target_label,
            "target_genitive": target_genitive,
            "period": p_info,
            "period_expenses_count": len(exps),
            "period_expenses_total_pln": round(sum(float(e.get("amount") or 0) for e in exps), 2),
            "purchases_count": len(matched_expense_ids),
            "receipt_lines_count": len(matched_items),
            "total_spent_pln": total_spent,
            "total_packs": total_packs,
            "weight_lines_count": weight_lines_count,
            "non_weight_lines_count": non_weight_lines_count,
            "non_weight_packs": round(non_weight_packs, 3),
            "has_pack_sizes": has_pack_sizes,
            "confirmed_pieces": confirmed_pieces,
            "confirmed_packs": round(confirmed_packs, 3),
            "unlabeled_packs": round(unlabeled_packs, 3),
            "estimated_unlabeled_pieces": est_unlabeled_pieces if (is_egg and unlabeled_packs > 0) else None,
            "estimated_total_pieces": (confirmed_pieces + est_unlabeled_pieces) if (is_egg and est_unlabeled_pieces > 0) else (confirmed_pieces if has_pack_sizes else None),
            "total_weight_kg": round(total_kg, 3) if total_kg > 0 else None,
            "total_volume_l": round(total_l, 3) if total_l > 0 else None,
            "first_date": dates[0] if dates else "",
            "last_date": dates[-1] if dates else "",
            "top_groups": top_groups,
            "top_variants": top_variants[:10],
            "by_store": top_stores[:6],
            "recent_samples": matched_items[:8],
        }

    @staticmethod
    def _fmt_qty_num(val: float) -> str:
        if abs(val - round(val)) <= 1e-4:
            return str(int(round(val)))
        return f"{val:.3f}".rstrip("0").rstrip(".").replace(".", ",")

    @staticmethod
    def _fmt_spoken_measure(val: float) -> str:
        if abs(val - round(val)) < 0.05:
            return str(int(round(val)))
        return f"{val:.1f}".rstrip("0").rstrip(".").replace(".", ",")

    @staticmethod
    def _pl_plural(n: int, one: str, few: str, many: str) -> str:
        an = abs(int(n))
        if an == 1:
            return one
        if 2 <= (an % 10) <= 4 and not (12 <= (an % 100) <= 14):
            return few
        return many

    @staticmethod
    def _spoken_period_prefix(p_info: Mapping[str, Any]) -> str:
        mode = str(p_info.get("period_mode") or "")
        lbl = str(p_info.get("period_label") or "")
        if mode == "year" and p_info.get("year"):
            return f"W {int(p_info['year'])} roku"
        if mode == "all":
            return "W całej historii"
        if mode == "month" and re.fullmatch(r"\d{4}-\d{2}", str(p_info.get("month") or "")):
            yr, mo = map(int, str(p_info["month"]).split("-"))
            m_loc = {
                1: "styczniu", 2: "lutym", 3: "marcu", 4: "kwietniu", 5: "maju", 6: "czerwcu",
                7: "lipcu", 8: "sierpniu", 9: "wrześniu", 10: "październiku", 11: "listopadzie", 12: "grudniu",
            }.get(mo, str(mo))
            return f"W {m_loc} {yr}"
        if lbl:
            return f"W okresie {lbl}"
        return "W tym okresie"

    @staticmethod
    def is_direct_purchase_query(query: str) -> bool:
        """True when `query` is a clean single-intent factual receipt/purchase lookup eligible for sub-250ms direct response."""
        q = ExpenseManager._normalize_spoken_pl_years(ExpenseManager._fold_pl(query))
        if not q or len(q) > 160:
            return False
        if not re.search(r"\b(ile\b|kiedy\s+(?:ostatnio\s+)?(?:kup\w*|tank\w*)|ostatni\s+raz\s+(?:kup\w*|tank\w*)|czy\s+kup\w*|jak\s+duzo|za\s+ile)\b", q):
            return False
        # Complex / multi-topic / analytical queries go to Bocian LLM
        if re.search(
            r"\b(dlaczego|czemu|porown\w*|polec\w*|przepis\w*|ugotow\w*|rozliczen\w*|budzet\w*|"
            r"oplat\w*|rachun\w*|cykliczn\w*|powtarzaln\w*|kalendarz\w*|spotkan\w*|wiadomosc\w*|"
            r"nastroj\w*|sentyment\w*|spizarn\w*|starczy|skoncz\w*|kto\s+(?:zaplac|wydal)|"
            r"najdrozsz\w*|najtansz\w*|srednio\s+miesieczn|trend\w*|wykres\w*|podziel\w*|udzial\w*|"
            r"lista\s+zakup\w*|liscie\s+zakup\w*)\b",
            q,
        ):
            return False
        if re.search(r"\b(?:i|a|oraz)\s+(?:ile|czy|kiedy|co|gdzie|jak)\b", q):
            return False
        return True

    @classmethod
    def build_direct_voice_answer(cls, query: str, res: Mapping[str, Any]) -> str | None:
        """Render a crisp, grammatically natural Polish voice reply directly from `query_purchase_items` (<1 ms, 0 LLM)."""
        if not res or res.get("mode") not in ("items", "category", "fuel", "merchant"):
            return None
        q_fold = cls._normalize_spoken_pl_years(cls._fold_pl(query))
        p_info = res.get("period") or {}
        per_s = cls._spoken_period_prefix(p_info)
        t_lbl = str(res.get("target_label") or "").strip()
        t_gen = str(res.get("target_genitive") or t_lbl.lower()).strip()
        mode = str(res.get("mode") or "")

        if not res.get("matched"):
            if mode == "merchant":
                return f"{per_s} nie ma zapisanych wydatków w sklepie {t_lbl}."
            if mode == "fuel":
                return f"{per_s} nie ma zapisanych tankowań paliwa."
            return f"{per_s} nie znalazłem na paragonach żadnych zakupów {t_gen}."

        # Recency query: "Kiedy ostatnio kupiliśmy ...?"
        if re.search(r"\b(kiedy\s+(?:ostatnio\s+)?(?:kup\w*|tank\w*)|ostatni\s+raz)\b", q_fold):
            samples = res.get("recent_samples") or []
            if samples:
                last = samples[0]
                d_iso = str(last.get("date") or res.get("last_date") or "")
                d_pl = d_iso
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_iso):
                    y_s, m_s, day_s = d_iso.split("-")
                    d_pl = f"{day_s}.{m_s}.{y_s}"
                shop = str(last.get("store") or last.get("merchant") or "sklepie")
                amt_s = format_pln(last.get("amount", 0))
                if mode == "fuel":
                    lit = last.get("fuel_liters")
                    lit_s = f" ({cls._fmt_spoken_measure(float(lit))} l)" if lit else ""
                    return f"Ostatnie tankowanie było {d_pl} w {shop}{lit_s} za {amt_s}."
                if mode == "merchant":
                    return f"Ostatnie zakupy w {shop} były {d_pl} za {amt_s}."
                nm = str(last.get("name") or t_lbl)
                return f"Ostatni zakup ({t_lbl.lower()}): {d_pl} w sklepie {shop} — {nm} za {amt_s}."

        if mode == "fuel":
            cnt = int(res.get("purchases_count") or 0)
            tot_l = cls._fmt_spoken_measure(float(res.get("total_liters") or 0))
            tot_pln = format_pln(res.get("total_spent_pln", 0))
            avg = res.get("avg_price_per_liter")
            avg_s = f", średnio {format_pln(avg)} za litr" if avg else ""
            t_w = cls._pl_plural(cnt, "tankowaniu", "tankowaniach", "tankowaniach")
            return f"{per_s} zatankowaliśmy {tot_l} litra paliwa w {cnt} {t_w} za {tot_pln}{avg_s}."

        if mode == "merchant":
            cnt = int(res.get("purchases_count") or 0)
            tot_pln = format_pln(res.get("total_spent_pln", 0))
            avg_pln = format_pln(res.get("avg_receipt_pln", 0))
            p_w = cls._pl_plural(cnt, "paragon", "paragony", "paragonów")
            return f"{per_s} wydaliśmy w sklepie {t_lbl} łącznie {tot_pln} ({cnt} {p_w}, średnio {avg_pln} za zakupy)."

        tot_pln = format_pln(res.get("total_spent_pln", 0))
        rec_cnt = int(res.get("purchases_count") or 0)
        p_w = cls._pl_plural(rec_cnt, "paragonie", "paragonach", "paragonach")

        # Eggs special-case (confirmed pieces + estimated unlabeled packs)
        if res.get("is_egg"):
            pks = int(round(float(res.get("total_packs") or 0)))
            pk_w = cls._pl_plural(pks, "opakowanie", "opakowania", "opakowań")
            c_pcs = int(res.get("confirmed_pieces") or 0)
            est_tot = res.get("estimated_total_pieces")
            if est_tot and int(est_tot) > c_pcs:
                return (
                    f"{per_s} kupiliśmy {pks} {pk_w} jajek za {tot_pln}. "
                    f"To dokładnie {c_pcs} potwierdzonych sztuk, a z pozostałymi opakowaniami szacunkowo około {int(est_tot)} sztuk."
                )
            if c_pcs > 0:
                return f"{per_s} kupiliśmy dokładnie {c_pcs} sztuk jajek ({pks} {pk_w}) za {tot_pln}."
            return f"{per_s} kupiliśmy {pks} {pk_w} jajek za {tot_pln}."

        # Category summary (e.g. "owoce i warzywa", "mięso i wędliny", "nabiał")
        if mode == "category":
            tot_kg = res.get("total_weight_kg")
            tot_l = res.get("total_volume_l")
            nw_cnt = int(res.get("non_weight_lines_count") or 0)
            lines_cnt = int(res.get("receipt_lines_count") or 0)
            cat_id = str(res.get("category_id") or "")
            top_g = res.get("top_groups") or []
            top_names = [
                f"{g['name']} ({cls._fmt_spoken_measure(float(g['weight_kg']))} kg)"
                if g.get("weight_kg")
                else f"{g['name']} ({format_pln(g['spent_pln'])})"
                for g in top_g[:3]
                if g.get("name")
            ]
            top_tail = f" Najwięcej było: {', '.join(top_names)}." if top_names else ""
            asks_weight = bool(re.search(r"\b(kilogram\w*|kilo|kg|wagi|wazy\w*)\b", q_fold))
            asks_money = bool(re.search(r"\b(wydali\w*|wydal\w*|zaplac\w*|koszt\w*|za\s+ile)\b", q_fold)) and not asks_weight
            nw_kind = "na sztuki i pęczki" if cat_id == "warzywa_owoce" else "na sztuki i opakowania"
            if asks_money:
                wt_tail = f", w tym {cls._fmt_spoken_measure(float(tot_kg))} kg ważonych produktów" if tot_kg else ""
                return f"{per_s} wydaliśmy na {t_lbl.lower()} łącznie {tot_pln} ({lines_cnt} pozycji na {rec_cnt} {p_w}{wt_tail}).{top_tail}"
            if tot_kg and (asks_weight or cat_id in ("warzywa_owoce", "mieso_wedliny", "ryby_owoce_morza")):
                kg_s = cls._fmt_spoken_measure(float(tot_kg))
                extra_s = ""
                if nw_cnt > 0:
                    nw_w = cls._pl_plural(nw_cnt, "pozycję", "pozycje", "pozycji")
                    extra_s = f" oraz {nw_cnt} {nw_w} {nw_kind}"
                return f"{per_s} kupiliśmy {kg_s} kg {t_gen}{extra_s} — łącznie {lines_cnt} pozycji za {tot_pln}.{top_tail}"
            if tot_l and cat_id in ("napoje", "alkohol"):
                l_s = cls._fmt_spoken_measure(float(tot_l))
                return f"{per_s} kupiliśmy {l_s} l {t_gen} ({lines_cnt} pozycji na {rec_cnt} {p_w}) za {tot_pln}.{top_tail}"
            return f"{per_s} wydaliśmy na {t_lbl.lower()} łącznie {tot_pln} ({lines_cnt} pozycji na {rec_cnt} {p_w}).{top_tail}"

        # Individual product summary
        tot_kg = res.get("total_weight_kg")
        tot_l = res.get("total_volume_l")
        nw_cnt = int(res.get("non_weight_lines_count") or 0)
        nw_pks = float(res.get("non_weight_packs") or 0.0)
        if res.get("all_weight_lines") and tot_kg:
            kg_s = cls._fmt_spoken_measure(float(tot_kg))
            return f"{per_s} kupiliśmy {kg_s} kg {t_gen} (na {rec_cnt} {p_w}) za {tot_pln}."
        if res.get("all_volume_lines") and tot_l:
            l_s = cls._fmt_spoken_measure(float(tot_l))
            return f"{per_s} kupiliśmy {l_s} l {t_gen} (na {rec_cnt} {p_w}) za {tot_pln}."
        if tot_kg and nw_cnt > 0:
            kg_s = cls._fmt_spoken_measure(float(tot_kg))
            nw_i = max(1, int(round(nw_pks)))
            nw_w = cls._pl_plural(nw_i, "sztukę", "sztuki", "sztuk")
            return f"{per_s} kupiliśmy {kg_s} kg {t_gen} oraz dodatkowo {nw_i} {nw_w} bez podanej wagi (na {rec_cnt} {p_w}, łącznie {tot_pln})."
        if tot_kg:
            kg_s = cls._fmt_spoken_measure(float(tot_kg))
            return f"{per_s} kupiliśmy {kg_s} kg {t_gen} (na {rec_cnt} {p_w}) za {tot_pln}."
        if tot_l:
            l_s = cls._fmt_spoken_measure(float(tot_l))
            return f"{per_s} kupiliśmy {l_s} l {t_gen} (na {rec_cnt} {p_w}) za {tot_pln}."
        pks_f = float(res.get("total_packs") or 0)
        pks_i = int(round(pks_f))
        if abs(pks_f - pks_i) < 0.05:
            pk_w = cls._pl_plural(pks_i, "sztukę", "sztuki", "sztuk")
            return f"{per_s} kupiliśmy {pks_i} {pk_w} {t_gen} (na {rec_cnt} {p_w}) za {tot_pln}."
        return f"{per_s} kupiliśmy {cls._fmt_qty_num(pks_f)} opakowań {t_gen} (na {rec_cnt} {p_w}) za {tot_pln}."

    def format_targeted_result_for_llm(self, targeted_result: Mapping[str, Any], *, fallback_label: str = "", fallback_period: str = "") -> str:
        """Render a `query_purchase_items` result into a compact, unambiguous context block for LLM prompts."""
        lines: list[str] = []
        t_lbl = str(targeted_result.get("target_label") or fallback_label)
        t_per = str((targeted_result.get("period") or {}).get("period_label") or fallback_period)
        t_df = str((targeted_result.get("period") or {}).get("date_from") or "")
        t_dt = str((targeted_result.get("period") or {}).get("date_to") or "")
        span_s = f", {t_df} – {t_dt}" if (t_df and t_dt) else ""
        if not targeted_result.get("matched"):
            lines.append(
                f"Wynik zapytania w bazie paragonów i wydatków dla „{t_lbl}” ({t_per}{span_s}): "
                "brak dopasowanych zakupów w wybranym okresie."
            )
        elif targeted_result["mode"] == "fuel":
            avg_s = f", średnio {format_pln(targeted_result['avg_price_per_liter'])}/L" if targeted_result.get("avg_price_per_liter") else ""
            lines.append(
                f"Tankowania i paliwo ({t_per}{span_s}): {targeted_result['purchases_count']} tankowań, "
                f"łącznie {self._fmt_qty_num(float(targeted_result.get('total_liters') or 0))} L za "
                f"{format_pln(targeted_result['total_spent_pln'])}{avg_s} "
                f"(od {targeted_result.get('first_date') or '?'} do {targeted_result.get('last_date') or '?'})."
            )
        elif targeted_result["mode"] == "merchant":
            lines.append(
                f"Zakupy w sklepie {t_lbl} ({t_per}{span_s}): {targeted_result['purchases_count']} paragonów/wydatków, "
                f"łącznie {format_pln(targeted_result['total_spent_pln'])} "
                f"(średnio {format_pln(targeted_result.get('avg_receipt_pln', 0))}/paragon, "
                f"od {targeted_result.get('first_date') or '?'} do {targeted_result.get('last_date') or '?'})."
            )
        else:
            is_all_wt = bool(targeted_result.get("all_weight_lines"))
            is_all_vol = bool(targeted_result.get("all_volume_lines"))
            nw_cnt = int(targeted_result.get("non_weight_lines_count") or 0)
            nw_pks = float(targeted_result.get("non_weight_packs") or 0)
            lines.append(f"DOKŁADNE ZESTAWIENIE Z PARAGONÓW — {t_lbl} ({t_per}{span_s}):")
            if is_all_wt and targeted_result.get("total_weight_kg"):
                primary_qty_s = f"{self._fmt_qty_num(float(targeted_result['total_weight_kg']))} kg"
            elif is_all_vol and targeted_result.get("total_volume_l"):
                primary_qty_s = f"{self._fmt_qty_num(float(targeted_result['total_volume_l']))} L"
            elif targeted_result.get("total_weight_kg") and nw_cnt > 0:
                primary_qty_s = (
                    f"{self._fmt_qty_num(float(targeted_result['total_weight_kg']))} kg "
                    f"(+ {self._fmt_qty_num(nw_pks)} szt./opak. z {nw_cnt} pozycji bez podanej wagi)"
                )
            elif targeted_result.get("total_weight_kg"):
                primary_qty_s = f"{self._fmt_qty_num(float(targeted_result['total_weight_kg']))} kg"
            else:
                packs_s = self._fmt_qty_num(float(targeted_result.get("total_packs") or 0))
                extra_meas: list[str] = []
                if targeted_result.get("total_volume_l"):
                    extra_meas.append(f"objętość: {self._fmt_qty_num(float(targeted_result['total_volume_l']))} L")
                meas_tail = f" ({', '.join(extra_meas)})" if extra_meas else ""
                primary_qty_s = f"{packs_s} szt./opakowań{meas_tail}"
            lines.append(
                f"- Łącznie kupiono: {primary_qty_s} ({targeted_result['receipt_lines_count']} pozycji na "
                f"{targeted_result['purchases_count']} paragonach) za {format_pln(targeted_result['total_spent_pln'])} "
                f"(od {targeted_result.get('first_date') or '?'} do {targeted_result.get('last_date') or '?'})."
            )
            if targeted_result.get("recent_samples"):
                last_s = targeted_result["recent_samples"][0]
                lines.append(
                    f"- Ostatni zakup: {last_s.get('date') or '?'} w {last_s.get('store') or '?'} — "
                    f"{last_s.get('name')} ({format_pln(last_s.get('amount', 0))})."
                )
            if targeted_result.get("has_pack_sizes"):
                c_pcs = int(targeted_result.get("confirmed_pieces") or 0)
                c_pks = self._fmt_qty_num(float(targeted_result.get("confirmed_packs") or 0))
                u_pks_f = float(targeted_result.get("unlabeled_packs") or 0)
                if u_pks_f > 0:
                    u_pks = self._fmt_qty_num(u_pks_f)
                    est_u = targeted_result.get("estimated_unlabeled_pieces")
                    est_tot = targeted_result.get("estimated_total_pieces")
                    est_part = (
                        f" (szacunkowo wg ceny ~{est_u} szt., czyli łącznie ok. {est_tot} sztuk)"
                        if (est_u and est_tot)
                        else ""
                    )
                    lines.append(
                        f"- Liczba pojedynczych sztuk: dokładnie {c_pcs} sztuk potwierdzonych z {c_pks} opakowań z podaną wielkością na paragonie "
                        f"+ {u_pks} opakowań bez liczby sztuk w nazwie paragonu{est_part}."
                    )
                else:
                    lines.append(f"- Dokładna liczba pojedynczych sztuk: {c_pcs} sztuk (z {c_pks} opakowań).")
            if targeted_result.get("top_groups"):
                g_bits = [
                    f"{g['name']} ({self._fmt_qty_num(float(g['weight_kg']))} kg, {format_pln(g['spent_pln'])})"
                    if g.get("weight_kg")
                    else f"{g['name']} ({g['lines']} poz., {format_pln(g['spent_pln'])})"
                    for g in targeted_result["top_groups"][:6]
                ]
                lines.append("- Najczęstsze produkty w kategorii: " + "; ".join(g_bits) + ".")
            elif targeted_result.get("top_variants"):
                v_bits: list[str] = []
                for v in targeted_result["top_variants"][:6]:
                    vp = self._fmt_qty_num(float(v["packs"]))
                    if v.get("confirmed_pieces"):
                        det = f"{vp} op. = {v['confirmed_pieces']} szt."
                    elif v.get("weight_kg"):
                        det = f"{self._fmt_qty_num(float(v['weight_kg']))} kg"
                    elif v.get("volume_l"):
                        det = f"{self._fmt_qty_num(float(v['volume_l']))} L"
                    else:
                        det = f"{vp} op. (brak liczby szt. w nazwie)" if targeted_result.get("is_egg") else f"{vp} szt."
                    v_bits.append(f"{v['name']} ({det}, {format_pln(v['spent_pln'])})")
                lines.append("- Warianty z paragonów: " + "; ".join(v_bits) + ".")
            if targeted_result.get("by_store"):
                st_bits: list[str] = []
                for s in targeted_result["by_store"][:4]:
                    if is_all_wt and s.get("weight_kg"):
                        sq = f"{self._fmt_qty_num(float(s['weight_kg']))} kg"
                    elif is_all_vol and s.get("volume_l"):
                        sq = f"{self._fmt_qty_num(float(s['volume_l']))} L"
                    elif s.get("weight_kg"):
                        sq = f"{self._fmt_qty_num(float(s['weight_kg']))} kg"
                    else:
                        sq = f"{s['lines']} poz."
                    st_bits.append(f"{s['store']}: {sq} / {format_pln(s['spent_pln'])}")
                lines.append("- Sklepy: " + ", ".join(st_bits) + ".")
        if targeted_result.get("period_expenses_count") is not None:
            lines.append(
                f"(Kontekst okresu {t_per}: wszystkie wydatki łącznie "
                f"{format_pln(targeted_result.get('period_expenses_total_pln', 0))}, "
                f"wpisów: {targeted_result.get('period_expenses_count', 0)}.)"
            )
        return "\n".join(lines)

    def format_for_llm_context(self, *, allowed_scopes: Sequence[str], month: str = "", query: str = "") -> str:
        p_info = self.infer_period_from_query(query) if not month else {
            "period_mode": "month",
            "month": month,
            "year": int(month[:4]) if re.fullmatch(r"\d{4}-\d{2}", month) else dt.date.today().year,
            "date_from": "",
            "date_to": "",
            "explicit": True,
            "period_label": month,
        }

        lines: list[str] = []

        # 1. PRIORITY-FIRST: Targeted product / category / fuel / store analytics
        targeted_result: dict[str, Any] | None = None
        q_clean = (query or "").strip()
        q_fold = self._fold_pl(q_clean)
        wants_budget_extras = bool(
            re.search(r"\b(rozliczen\w*|czynsz\w*|rachun\w*|oplat\w*|powtarzaln\w*|cykliczn\w*|budzet\w*)\b", q_fold)
        )
        if q_clean:
            try:
                targeted_result = self.query_purchase_items(
                    query=q_clean,
                    allowed_scopes=allowed_scopes,
                    month=month,
                )
            except Exception as exc:
                log.debug("query_purchase_items failed: %s", exc)
                targeted_result = None

        if targeted_result and targeted_result.get("mode") in ("items", "category", "fuel", "merchant"):
            lines.append(
                self.format_targeted_result_for_llm(
                    targeted_result,
                    fallback_label=q_clean,
                    fallback_period=str(p_info.get("period_label") or ""),
                )
            )
            if not wants_budget_extras:
                return "\n".join(lines)

        # 2. General budget / spending / bills / vehicles overview (period-aware: month / year / range / all!)
        an = self.get_analytics(
            period_mode=str(p_info["period_mode"]),
            month=str(p_info.get("month") or ""),
            year=p_info.get("year") or "",
            date_from=str(p_info.get("date_from") or ""),
            date_to=str(p_info.get("date_to") or ""),
            allowed_scopes=allowed_scopes,
        )
        per_lbl = an.get("period_label") or an["month"]
        var_note = (
            f" + {an['variable_recurring_count']} ze zmienną kwotą (~{format_pln(an['estimated_variable_monthly_pln'])}/mies.)"
            if an.get("variable_recurring_count")
            else ""
        )
        mom = ""
        if an.get("prev_period_label") and an.get("prev_month_total_pln"):
            delta = float(an.get("mom_delta_pln") or 0)
            sign = "+" if delta > 0 else ""
            mom = f" (vs {an['prev_period_label']}: {sign}{format_pln(delta)})"
        veh_note = f", w tym pojazdy: {format_pln(an['vehicles_pln'])}" if float(an.get("vehicles_pln") or 0) > 0 else ""
        lines.extend(
            [
                f"Wydatki za {per_lbl}: łącznie {format_pln(an['total_pln'])}{mom} "
                f"(Zakupy i wydatki: {format_pln(an['one_off_pln'])}, Opłaty zaksięgowane: {format_pln(an['recurring_actual_pln'])}{veh_note}, "
                f"liczba wpisów: {an['expenses_count']}).",
                f"Stałe miesięczne opłaty (aktywnych reguł: {an['recurring_active_count']}): ok. {format_pln(an['recurring_monthly_commitment_pln'])}/mies.{var_note}.",
            ]
        )
        try:
            vehs = VehicleManager(self.pg).list_vehicles(active_only=True, allowed_scopes=allowed_scopes)
            if vehs:
                v_parts: list[str] = []
                for v in vehs[:6]:
                    bits = [f"{v['name']}" + (f" ({v['license_plate']})" if v.get("license_plate") else "")]
                    if v.get("current_odometer_km"):
                        bits.append(f"{v['current_odometer_km']} km")
                    if v.get("insurance_valid_until"):
                        bits.append(f"OC/AC do {v['insurance_valid_until']}")
                    if v.get("inspection_valid_until"):
                        bits.append(f"przegląd do {v['inspection_valid_until']}")
                    if float(v.get("total_spent_pln") or 0) > 0:
                        bits.append(f"łącznie {format_pln(v['total_spent_pln'])}")
                    v_parts.append(", ".join(bits))
                lines.append("Pojazdy w garażu: " + "; ".join(v_parts) + ".")
        except Exception:
            pass
        if an["by_category"]:
            top = ", ".join(f"{c['category']}: {format_pln(c['amount'])} ({c['pct']}%)" for c in an["by_category"][:6])
            lines.append(f"Kategorie: {top}.")
        ia = an.get("items_analytics") or {}
        ia_sum = ia.get("summary") or {}
        ia_cats = ia.get("by_category") or []
        if ia_cats and float(ia_sum.get("grand_items_pln") or 0) > 0:
            top_ic = ", ".join(
                f"{c['label']}: {format_pln(c['amount_pln'])} ({c['pct']}%)"
                for c in ia_cats[:8]
            )
            lines.append(
                f"Struktura koszyka z paragonów ({ia_sum.get('receipts_with_items', 0)} par., {ia_sum.get('items_count', 0)} poz.): "
                f"Spożywcze {format_pln(ia_sum.get('food_pln', 0))} ({ia_sum.get('food_pct', 0)}%), "
                f"Pozaspożywcze {format_pln(ia_sum.get('non_food_pln', 0))} ({ia_sum.get('non_food_pct', 0)}%) — {top_ic}."
            )
        if an.get("by_payer"):
            payers = ", ".join(f"{p['paid_by']}: {format_pln(p['amount'])}" for p in an["by_payer"][:4])
            lines.append(f"Płatnicy (kto zapłacił): {payers}.")
        if an.get("by_beneficiary"):
            bens = ", ".join(f"{b['label']}: {format_pln(b['amount'])}" for b in an["by_beneficiary"][:5])
            lines.append(f"Podział (dotyczy): {bens}.")
        st = an.get("settlement") or {}
        if float(st.get("shared_total_pln") or 0) > 0:
            t_amt = float(st.get("transfer_amount_pln") or 0)
            if t_amt > 0 and st.get("transfer_from") and st.get("transfer_to"):
                lines.append(
                    f"Rozliczenie wspólne 50/50 ({format_pln(st['shared_total_pln'])}): "
                    f"Przemek zapłacił {format_pln(st.get('shared_paid_przemek_pln', 0))}, "
                    f"Marta {format_pln(st.get('shared_paid_marta_pln', 0))} → wyrównanie: {st['transfer_from']} → {st['transfer_to']} {format_pln(t_amt)}."
                )
            else:
                lines.append(f"Rozliczenie wspólne 50/50 ({format_pln(st['shared_total_pln'])}): rozliczone po równo.")

        # Full active recurring schedule (so Alfred knows rent/electricity/preschool/etc. even if due >14d away)
        try:
            recs = self.list_recurring(active_only=True, allowed_scopes=allowed_scopes)
            if recs:
                rec_parts: list[str] = []
                for r in recs[:12]:
                    if r.get("is_variable_amount"):
                        amt_s = (
                            f"zmienna (ost. {format_pln(r['last_actual_amount'], r['currency'])})"
                            if r.get("last_actual_amount") is not None
                            else "zmienna"
                        )
                    else:
                        amt_s = format_pln(r["amount"], r["currency"])
                    paid_tag = " [opłacone]" if r.get("paid_this_month") else ""
                    rec_parts.append(f"{r['title']}: {amt_s}, termin {r.get('next_due_date') or '?'}{paid_tag}")
                lines.append("Wydatki powtarzalne i rachunki: " + "; ".join(rec_parts) + ".")
        except Exception:
            pass

        # Recent individual expenses for general period overview
        try:
            rec_exps = self.list_expenses(
                date_from=str(p_info.get("date_from") or ""),
                date_to=str(p_info.get("date_to") or ""),
                month=str(an["month"]) if p_info["period_mode"] == "month" else "",
                allowed_scopes=allowed_scopes,
                limit=8,
            )
            if rec_exps:
                exp_s = "; ".join(
                    f"{e.get('expense_date', '')[5:]} {e['title']} {format_pln(e['amount'], e['currency'])} ({e.get('payer_display') or e['paid_by']}→{e['beneficiary_label']}"
                    + (f", {len(e['items'])} poz." if e.get("items") else "")
                    + ")"
                    for e in rec_exps[:6]
                )
                lines.append(f"Ostatnie wydatki ({per_lbl}): {exp_s}.")
        except Exception:
            pass

        return "\n".join(lines)

    def format_signal_board(self, *, month: str = "", scope: str = "HOUSEHOLD") -> str:
        an = self.get_analytics(month=month, allowed_scopes=[scope])
        recent = self.list_expenses(month=an["month"], allowed_scopes=[scope], limit=5)
        now_lbl = dt.datetime.now().astimezone().strftime("%d.%m %H:%M")
        lines = [
            f"💰 Wydatki domu ({an['month']}) • łącznie: {format_pln(an['total_pln'])}",
            f"Jednorazowe: {format_pln(an['one_off_pln'])} | Stałe: {format_pln(an['recurring_actual_pln'])} (plan/mies.: ~{format_pln(an['recurring_monthly_commitment_pln'])})",
        ]
        if an["by_category"]:
            lines.append("")
            lines.append("Kategorie:")
            for c in an["by_category"][:5]:
                lines.append(f"  • {c['category'].capitalize()}: {format_pln(c['amount'])} ({c['pct']}%)")
        if an.get("by_beneficiary"):
            lines.append("")
            lines.append("Dotyczy:")
            for b in an["by_beneficiary"][:5]:
                lines.append(f"  • {b['label']}: {format_pln(b['amount'])} ({b['pct']}%)")
        if recent:
            lines.append("")
            lines.append("Ostatnie wydatki:")
            for r in recent[:4]:
                merch = f" ({r['merchant']})" if r["merchant"] else ""
                lines.append(
                    f"  • {r['expense_date'][5:]} {r['title']}{merch} — {format_pln(r['amount'], r['currency'])} [{r.get('payer_display') or r['paid_by']}→{r['beneficiary_label']}]"
                )
        if an["upcoming_14d"]:
            lines.append("")
            lines.append("Nadchodzące rachunki:")
            for u in an["upcoming_14d"][:3]:
                lines.append(f"  ⏳ {u['next_due_date'][5:]} {u['title']} — {format_pln(u['amount'], u['currency'])}")
        lines.append("")
        lines.append(f"Aktualizacja: {now_lbl} (edytowane w miejscu)")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 3. SignalHouseholdBoard (In-Place Editing via `edit_timestamp` — Zero Spam!)
# ---------------------------------------------------------------------------


class SignalHouseholdBoard:
    """Sends & edits persistent in-place messages on the household Signal group to prevent message noise.

    Follows Signal Protocol edit rules strictly:
    - Always targets `original_timestamp` (root message anchor), never a subsequent edit timestamp.
    - Rotates cleanly to a fresh message once `edit_count >= 9` or `age >= 22h` (or if Signal rejects edit).
    - Records every outbound text + timestamp in Redis anti-loop cache so SignalChatWorker ignores sync echoes.
    """

    def __init__(
        self,
        *,
        signal_connector: Any,
        pg: Any = None,
        redis_client: Any = None,
        echo_recorder: Callable[[Any, str, str, int | None], None] | None = None,
    ) -> None:
        self.signal = signal_connector
        self.pg = pg
        self.redis = redis_client
        self._echo_recorder = echo_recorder
        self._mem_boards: dict[str, dict[str, Any]] = {}

    def _record_echo(self, target: str, text: str, ts: int | None) -> None:
        if self._echo_recorder is not None:
            try:
                self._echo_recorder(self.redis, target, text, ts)
                return
            except Exception:
                pass
        try:
            from .signal_worker import record_signal_outbound_echo  # noqa: PLC0415

            record_signal_outbound_echo(self.redis, target, text, timestamp=ts)
        except Exception:
            pass

    def _load_board(self, board_key: str) -> dict[str, Any] | None:
        if self.pg is not None and hasattr(self.pg, "_tx"):
            try:
                with self.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT board_key, target_chat, is_group, original_timestamp, last_timestamp,
                               edit_count, content_text, entries_json, created_at, updated_at
                        FROM signal_editable_messages
                        WHERE board_key = %s
                        """,
                        (board_key,),
                    )
                    r = cur.fetchone()
                if r is not None:
                    return {
                        "board_key": str(r[0]),
                        "target_chat": str(r[1]),
                        "is_group": bool(r[2]),
                        "original_timestamp": int(r[3]),
                        "last_timestamp": int(r[4]),
                        "edit_count": int(r[5] or 0),
                        "content_text": str(r[6] or ""),
                        "entries": list(r[7]) if isinstance(r[7], list) else [],
                        "created_at": r[8],
                        "updated_at": r[9],
                    }
            except Exception as exc:
                log.debug("Could not load signal_editable_messages(%s): %s", board_key, exc)
        return self._mem_boards.get(board_key)

    def _save_board(
        self,
        *,
        board_key: str,
        target_chat: str,
        is_group: bool,
        original_timestamp: int,
        last_timestamp: int,
        edit_count: int,
        content_text: str,
        entries: list[dict[str, Any]],
        created_at: dt.datetime | None = None,
    ) -> None:
        now_utc = dt.datetime.now(dt.timezone.utc)
        rec = {
            "board_key": board_key,
            "target_chat": target_chat,
            "is_group": bool(is_group),
            "original_timestamp": int(original_timestamp),
            "last_timestamp": int(last_timestamp),
            "edit_count": int(edit_count),
            "content_text": content_text,
            "entries": list(entries),
            "created_at": created_at or now_utc,
            "updated_at": now_utc,
        }
        self._mem_boards[board_key] = rec
        if self.pg is not None and hasattr(self.pg, "_tx"):
            try:
                with self.pg._tx() as cur:
                    cur.execute(
                        """
                        INSERT INTO signal_editable_messages (
                            board_key, target_chat, is_group, original_timestamp, last_timestamp,
                            edit_count, content_text, entries_json, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, NOW())
                        ON CONFLICT (board_key) DO UPDATE SET
                            target_chat = EXCLUDED.target_chat,
                            is_group = EXCLUDED.is_group,
                            original_timestamp = EXCLUDED.original_timestamp,
                            last_timestamp = EXCLUDED.last_timestamp,
                            edit_count = EXCLUDED.edit_count,
                            content_text = EXCLUDED.content_text,
                            entries_json = EXCLUDED.entries_json,
                            created_at = EXCLUDED.created_at,
                            updated_at = NOW()
                        """,
                        (
                            board_key, target_chat, bool(is_group), int(original_timestamp), int(last_timestamp),
                            int(edit_count), content_text, json.dumps(entries, ensure_ascii=False),
                            rec["created_at"],
                        ),
                    )
            except Exception as exc:
                log.debug("Could not persist signal_editable_messages(%s): %s", board_key, exc)

    def list_boards(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.pg is not None and hasattr(self.pg, "_tx"):
            try:
                with self.pg._tx() as cur:
                    cur.execute(
                        """
                        SELECT board_key, target_chat, is_group, original_timestamp, last_timestamp,
                               edit_count, content_text, created_at, updated_at
                        FROM signal_editable_messages
                        ORDER BY updated_at DESC
                        LIMIT 30
                        """
                    )
                    for r in cur.fetchall():
                        out.append(
                            {
                                "board_key": str(r[0]),
                                "target_chat": str(r[1]),
                                "is_group": bool(r[2]),
                                "original_timestamp": int(r[3]),
                                "last_timestamp": int(r[4]),
                                "edit_count": int(r[5] or 0),
                                "preview": str(r[6] or "")[:180],
                                "created_at": r[7].isoformat() if r[7] else None,
                                "updated_at": r[8].isoformat() if r[8] else None,
                            }
                        )
                    return out
            except Exception:
                pass
        return out

    def upsert_board_message(
        self,
        *,
        board_key: str,
        target_chat: str,
        text: str,
        is_group: bool = True,
        entries: list[dict[str, Any]] | None = None,
        force_new: bool = False,
        now: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """Edit an active Signal board message in-place via `edit_timestamp`, or post a fresh anchor if needed."""
        if self.signal is None:
            return {"status": "no_connector", "edited": False}
        now_utc = now or dt.datetime.now(dt.timezone.utc)
        canonical_target = (
            self.signal.resolve_send_group_id(target_chat)
            if is_group and hasattr(self.signal, "resolve_send_group_id")
            else target_chat
        )
        prev = None if force_new else self._load_board(board_key)
        can_edit = False
        if prev is not None and prev.get("target_chat") == canonical_target and int(prev.get("original_timestamp") or 0) > 0:
            created = prev.get("created_at")
            if isinstance(created, dt.datetime):
                age_s = (now_utc - (created if created.tzinfo else created.replace(tzinfo=dt.timezone.utc))).total_seconds()
            else:
                age_s = max(0.0, now_utc.timestamp() - (int(prev["original_timestamp"]) / 1000.0))
            if age_s < SIGNAL_MAX_EDIT_AGE_S and int(prev.get("edit_count") or 0) < SIGNAL_MAX_EDITS_PER_ANCHOR:
                can_edit = True

        # Pre-record anti-loop echo BEFORE sending so ultra-fast syncMessage echo is always ignored
        self._record_echo(canonical_target, text, None)

        if can_edit and prev is not None:
            anchor_ts = int(prev["original_timestamp"])
            try:
                res = self.signal.send_message(
                    canonical_target,
                    text,
                    is_group=is_group,
                    edit_timestamp=anchor_ts,
                )
                new_ts = int(res.get("timestamp") or int(now_utc.timestamp() * 1000)) if isinstance(res, dict) else int(now_utc.timestamp() * 1000)
                self._record_echo(canonical_target, text, new_ts)
                if isinstance(res, dict) and res.get("status") != "dry_run":
                    self._save_board(
                        board_key=board_key,
                        target_chat=canonical_target,
                        is_group=is_group,
                        original_timestamp=anchor_ts,
                        last_timestamp=new_ts,
                        edit_count=int(prev.get("edit_count") or 0) + 1,
                        content_text=text,
                        entries=entries if entries is not None else list(prev.get("entries") or []),
                        created_at=prev.get("created_at") if isinstance(prev.get("created_at"), dt.datetime) else now_utc,
                    )
                return {**(res if isinstance(res, dict) else {"status": "ok"}), "edited": True, "anchor_timestamp": anchor_ts}
            except TypeError:
                # Mock/legacy connector without `edit_timestamp` kwarg -> fall through cleanly
                pass
            except Exception as exc:
                log.info("Signal in-place edit for %s (anchor=%s) failed (%s); falling back to new message", board_key, anchor_ts, exc)

        # Fresh anchor message
        try:
            res = self.signal.send_message(canonical_target, text, is_group=is_group)
        except TypeError:
            res = self.signal.send_message(canonical_target, text)
        sent_ts = int(res.get("timestamp") or int(now_utc.timestamp() * 1000)) if isinstance(res, dict) else int(now_utc.timestamp() * 1000)
        self._record_echo(canonical_target, text, sent_ts)
        if isinstance(res, dict) and res.get("status") != "dry_run":
            self._save_board(
                board_key=board_key,
                target_chat=canonical_target,
                is_group=is_group,
                original_timestamp=sent_ts,
                last_timestamp=sent_ts,
                edit_count=0,
                content_text=text,
                entries=entries if entries is not None else [],
                created_at=now_utc,
            )
        return {**(res if isinstance(res, dict) else {"status": "ok"}), "edited": False, "anchor_timestamp": sent_ts}

    def post_or_update_household_feed(
        self,
        *,
        target_chat: str,
        text: str,
        entry_key: str = "",
        title: str = "",
        icon: str = "🔔",
        is_group: bool = True,
        board_prefix: str = "household:feed",
        max_entries: int = 10,
        now: dt.datetime | None = None,
    ) -> dict[str, Any]:
        """Update ONE rolling daily household message in-place instead of posting separate messages one after another."""
        now_loc = (now or dt.datetime.now().astimezone()).astimezone()
        day_iso = now_loc.strftime("%Y-%m-%d")
        day_pl = now_loc.strftime("%d.%m.%Y")
        hm = now_loc.strftime("%H:%M")
        board_key = f"{board_prefix}:{day_iso}"

        prev = self._load_board(board_key)
        entries: list[dict[str, Any]] = []
        if prev is not None:
            entries = [e for e in (prev.get("entries") or []) if isinstance(e, dict)]

        clean_body = (text or "").strip()
        # Strip redundant leading "🔔 " if already prepended by caller
        if icon and clean_body.startswith(icon):
            clean_body = clean_body[len(icon) :].strip()
        ekey = (entry_key or f"e:{hm}:{clean_body[:40]}").strip()
        new_entry = {"key": ekey, "time": hm, "icon": icon, "title": title.strip(), "body": clean_body}

        replaced = False
        for idx, existing in enumerate(entries):
            if existing.get("key") == ekey:
                entries[idx] = new_entry
                replaced = True
                break
        if not replaced:
            entries.append(new_entry)
        entries = entries[-max(1, int(max_entries)) :]

        # Render compact single household message
        if len(entries) == 1:
            e0 = entries[0]
            rendered = f"{e0['icon']} {e0['body']}".strip() if e0.get("icon") else e0["body"]
        else:
            lines = [f"🏠 Alfred — Aktualności dnia ({day_pl})", ""]
            for e in entries:
                prefix = f"{e.get('icon') or '•'} [{e.get('time') or ''}]"
                lines.append(f"{prefix} {e.get('body') or ''}".strip())
            lines.append("")
            lines.append(f"Ostatnia aktualizacja: {hm} (edytowane w miejscu)")
            rendered = "\n".join(lines)

        return self.upsert_board_message(
            board_key=board_key,
            target_chat=target_chat,
            text=rendered,
            is_group=is_group,
            entries=entries,
            now=now_loc.astimezone(dt.timezone.utc),
        )
