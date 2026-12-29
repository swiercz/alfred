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

RECURRING_CADENCES: tuple[str, ...] = ("daily", "weekly", "monthly", "quarterly", "yearly")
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
        "czynsz", "prad", "prąd", "energi", "gaz", "woda", "internet", "swiatlowod", "światłowód",
        "media", "castorama", "leroy", "ikea", "obi", "remont", "kredyt", "hipotek", "ubezpieczen", "rachun", "opłat", "oplat",
    ),
    "przedszkole i dziecko": ("przedszkol", "maple bear", "czeszne", "czesne", "romek", "romk", "dzieck", "zajęci", "zajeci", "zabawk", "smyk"),
    "zdrowie": ("aptek", "lekarz", "dentyst", "stomatolog", "badani", "alablaborat", "diagnostyk", "leki", "fizjo", "okulist", "recept"),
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


def parse_decimal_amount(raw: Any) -> Decimal:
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
    if val <= Decimal("0.00"):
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
    """Compute the next due date for a recurring expense (handles 29-31 day months cleanly)."""
    n = max(1, int(interval_count or 1))
    cad = (cadence or "monthly").strip().lower()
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


def monthly_equivalent(amount: float | None, cadence: str, interval_count: int = 1) -> float | None:
    """Normalize a recurring expense amount to its approximate monthly equivalent (None when variable)."""
    if amount is None:
        return None
    n = max(1, int(interval_count or 1))
    cad = (cadence or "monthly").strip().lower()
    if cad == "daily":
        return (amount * 30.4375) / n
    if cad == "weekly":
        return (amount * 4.345) / n
    if cad == "quarterly":
        return amount / (3.0 * n)
    if cad == "yearly":
        return amount / (12.0 * n)
    return amount / n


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
# 2. ExpenseManager (Single + Recurring + Receipt OCR Link + Analytics)
# ---------------------------------------------------------------------------


class ExpenseManager:
    """Manages one-off & recurring household/private expenses + `memory_l3` category='finance'."""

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
        content = (
            f"Wydatek ({expense_date.isoformat()}): {title}{merch_s} — {format_pln(amount, currency)} "
            f"[{category}, płatnik: {paid_by}, dotyczy: {ben_lbl}]{items_suffix}"
        )
        owner_id = scope.split(":", 1)[1] if scope.startswith("PRIVATE:") else (paid_by if paid_by in ("przemek", "marta") else "przemek")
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
    def _expense_row(r: tuple[Any, ...]) -> dict[str, Any]:
        ben = str(r[18] or "wspolne") if len(r) > 18 else "wspolne"
        merch_s = str(r[5] or "")
        cat_s = str(r[4] or "inne")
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
            "currency": str(r[3] or "PLN"),
            "category": cat_s,
            "merchant": merch_s,
            "scope": str(r[6] or "HOUSEHOLD"),
            "paid_by": str(r[7] or "przemek"),
            "beneficiary": ben,
            "beneficiary_label": beneficiary_label(ben),
            "expense_date": r[8].isoformat() if r[8] else None,
            "source": str(r[9] or "manual"),
            "receipt_asset_uri": str(r[10] or "") or None,
            "recurring_id": int(r[11]) if r[11] is not None else None,
            "recurring_period_key": str(r[12] or "") or None,
            "items": norm_items,
            "items_category_breakdown": item_breakdown,
            "l3_fact_id": int(r[14]) if r[14] is not None else None,
            "notes": str(r[15] or ""),
            "created_at": r[16].isoformat() if r[16] else None,
            "updated_at": r[17].isoformat() if r[17] else None,
        }

    @staticmethod
    def _recurring_row(r: tuple[Any, ...], *, stats: Mapping[str, Any] | None = None) -> dict[str, Any]:
        amt = float(r[2]) if r[2] is not None else None
        cad = str(r[8] or "monthly")
        ic = int(r[9] or 1)
        ben = str(r[21] or "dom") if len(r) > 21 else "dom"
        meq = monthly_equivalent(amt, cad, ic)
        st = dict(stats or {})
        last_act = st.get("last_actual_amount")
        avg_act = st.get("avg_actual_amount")
        est_meq = meq
        if est_meq is None and avg_act is not None:
            est_meq = monthly_equivalent(float(avg_act), cad, ic)
        return {
            "recurring_id": int(r[0]),
            "title": str(r[1]),
            "amount": amt,
            "is_variable_amount": amt is None,
            "monthly_equivalent": round(meq, 2) if meq is not None else None,
            "estimated_monthly_equivalent": round(est_meq, 2) if est_meq is not None else None,
            "last_actual_amount": round(float(last_act), 2) if last_act is not None else None,
            "avg_actual_amount": round(float(avg_act), 2) if avg_act is not None else None,
            "paid_this_month": bool(st.get("paid_this_month", False)),
            "logged_count": int(st.get("logged_count") or 0),
            "currency": str(r[3] or "PLN"),
            "category": str(r[4] or "dom i rachunki"),
            "merchant": str(r[5] or ""),
            "scope": str(r[6] or "HOUSEHOLD"),
            "paid_by": str(r[7] or "przemek"),
            "beneficiary": ben,
            "beneficiary_label": beneficiary_label(ben),
            "cadence": cad,
            "interval_count": ic,
            "day_of_month": int(r[10]) if r[10] is not None else None,
            "start_date": r[11].isoformat() if r[11] else None,
            "end_date": r[12].isoformat() if r[12] else None,
            "next_due_date": r[13].isoformat() if r[13] else None,
            "auto_log": bool(r[14]) if amt is not None else False,
            "remind_days_before": int(r[15] or 0),
            "active": bool(r[16]),
            "notes": str(r[17] or ""),
            "last_generated_at": r[18].isoformat() if r[18] else None,
            "created_at": r[19].isoformat() if r[19] else None,
            "updated_at": r[20].isoformat() if r[20] else None,
        }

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
        beneficiary: str = "",
        expense_date: Any = None,
        source: str = "manual",
        receipt_asset_uri: str | None = None,
        external_receipt_key: str | None = None,
        recurring_id: int | None = None,
        recurring_period_key: str | None = None,
        items: Sequence[Any] | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        clean_title = re.sub(r"\s+", " ", str(title or "").strip())
        clean_merch = str(merchant or "").strip()[:120]
        if not clean_title:
            clean_title = f"Zakupy: {clean_merch}" if clean_merch else "Wydatek"
        dec_amount = parse_decimal_amount(amount)
        eff_cur = (str(currency or "PLN").strip().upper() or "PLN")[:8]
        eff_cat = guess_expense_category(clean_title, clean_merch, category)
        eff_payer = normalize_payer(paid_by, fallback="przemek")
        eff_scope = normalize_scope(scope, private=private, requester_id=eff_payer)
        eff_ben = normalize_beneficiary(
            beneficiary, scope=eff_scope, category=eff_cat, title=clean_title, merchant=clean_merch
        )
        eff_date = parse_date_safe(expense_date)
        eff_items = self._normalize_expense_items(items)
        eff_notes = str(notes or "").strip()[:500]
        eff_ext_key = str(external_receipt_key or "").strip()[:160] or None

        with self.pg._tx() as cur:
            if recurring_period_key:
                cur.execute(
                    """
                    SELECT expense_id, title, amount, currency, category, merchant, scope, paid_by,
                           expense_date, source, receipt_asset_uri, recurring_id, recurring_period_key,
                           items_json, l3_fact_id, notes, created_at, updated_at, beneficiary
                    FROM expenses WHERE recurring_period_key = %s
                    """,
                    (recurring_period_key,),
                )
                ex = cur.fetchone()
                if ex is not None:
                    return {**self._expense_row(ex), "duplicate": True}

            if eff_ext_key:
                cur.execute(
                    """
                    SELECT expense_id, title, amount, currency, category, merchant, scope, paid_by,
                           expense_date, source, receipt_asset_uri, recurring_id, recurring_period_key,
                           items_json, l3_fact_id, notes, created_at, updated_at, beneficiary
                    FROM expenses WHERE external_receipt_key = %s
                    """,
                    (eff_ext_key,),
                )
                ex_r = cur.fetchone()
                if ex_r is not None:
                    return {**self._expense_row(ex_r), "duplicate": True}

            cur.execute(
                """
                INSERT INTO expenses (
                    title, amount, currency, category, merchant, scope, paid_by, beneficiary,
                    expense_date, source, receipt_asset_uri, external_receipt_key, recurring_id,
                    recurring_period_key, items_json, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                RETURNING expense_id, title, amount, currency, category, merchant, scope, paid_by,
                          expense_date, source, receipt_asset_uri, recurring_id, recurring_period_key,
                          items_json, l3_fact_id, notes, created_at, updated_at, beneficiary
                """,
                (
                    clean_title, dec_amount, eff_cur, eff_cat, clean_merch, eff_scope, eff_payer, eff_ben,
                    eff_date, source, receipt_asset_uri, eff_ext_key, recurring_id, recurring_period_key,
                    json.dumps(eff_items, ensure_ascii=False), eff_notes,
                ),
            )
            exp = self._expense_row(cur.fetchone())
            l3_id = self._sync_l3_finance_fact(
                cur,
                title=clean_title,
                amount=dec_amount,
                currency=eff_cur,
                category=eff_cat,
                merchant=clean_merch,
                scope=eff_scope,
                paid_by=eff_payer,
                beneficiary=eff_ben,
                expense_date=eff_date,
                source=source,
                l3_fact_id=None,
                items=eff_items,
            )
            if l3_id is not None:
                cur.execute("UPDATE expenses SET l3_fact_id = %s WHERE expense_id = %s", (l3_id, exp["expense_id"]))
                exp["l3_fact_id"] = l3_id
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
        beneficiary: str | None = None,
        expense_date: Any = None,
        notes: str | None = None,
        receipt_asset_uri: Any = _UNSET,
        items: Any = _UNSET,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT expense_id, title, amount, currency, category, merchant, scope, paid_by,
                       expense_date, source, receipt_asset_uri, recurring_id, recurring_period_key,
                       items_json, l3_fact_id, notes, created_at, updated_at, beneficiary
                FROM expenses WHERE expense_id = %s
                """,
                (int(expense_id),),
            )
            row = cur.fetchone()
            if row is None:
                raise FileNotFoundError(f"Nie znaleziono wydatku #{expense_id}")
            cur_exp = self._expense_row(row)
            if not include_vaults and cur_exp["scope"].startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do wydatku w sejfie (wymagany tryb DEBUG)")

            n_title = re.sub(r"\s+", " ", title.strip()) if title is not None and title.strip() else cur_exp["title"]
            n_amt = (
                parse_decimal_amount(amount)
                if (amount is not _UNSET and amount is not None and str(amount).strip() != "")
                else Decimal(str(cur_exp["amount"])).quantize(Decimal("0.01"))
            )
            n_cur = (currency.strip().upper()[:8] if currency else cur_exp["currency"])
            n_merch = merchant.strip()[:120] if merchant is not None else cur_exp["merchant"]
            n_cat = guess_expense_category(n_title, n_merch, category) if category is not None else cur_exp["category"]
            n_scope = scope if scope in VALID_SCOPES else cur_exp["scope"]
            n_payer = normalize_payer(paid_by, fallback=cur_exp["paid_by"]) if paid_by else cur_exp["paid_by"]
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
                    scope = %s, paid_by = %s, beneficiary = %s, expense_date = %s, notes = %s,
                    receipt_asset_uri = %s, items_json = %s::jsonb, l3_fact_id = %s, updated_at = NOW()
                WHERE expense_id = %s
                RETURNING expense_id, title, amount, currency, category, merchant, scope, paid_by,
                          expense_date, source, receipt_asset_uri, recurring_id, recurring_period_key,
                          items_json, l3_fact_id, notes, created_at, updated_at, beneficiary
                """,
                (
                    n_title, n_amt, n_cur, n_cat, n_merch, n_scope, n_payer, n_ben,
                    n_date, n_notes, n_rec_uri, json.dumps(n_items, ensure_ascii=False),
                    l3_id, int(expense_id),
                ),
            )
            out = self._expense_row(cur.fetchone())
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
        q: str = "",
        include_vaults: bool = False,
        allowed_scopes: Sequence[str] | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if allowed_scopes is not None:
            conds.append("scope = ANY(%s)")
            params.append(list(allowed_scopes))
        elif not include_vaults:
            conds.append("scope = 'HOUSEHOLD'")
        scope_vals = [s for s in ShoppingListManager._csv_tokens(scope) if s in VALID_SCOPES]
        if scope_vals:
            conds.append("scope = ANY(%s)")
            params.append(scope_vals)
        year_s = str(year or "").strip()
        if date_from and date_from.strip() or date_to and date_to.strip():
            if date_from and date_from.strip():
                conds.append("expense_date >= %s::date")
                params.append(date_from.strip()[:10])
            if date_to and date_to.strip():
                conds.append("expense_date <= %s::date")
                params.append(date_to.strip()[:10])
        elif month and re.fullmatch(r"\d{4}-\d{2}", month.strip()):
            y, m = map(int, month.strip().split("-"))
            d0 = dt.date(y, m, 1)
            d1 = dt.date(y, m, calendar.monthrange(y, m)[1])
            conds.append("expense_date BETWEEN %s AND %s")
            params.extend([d0, d1])
        elif year_s and re.fullmatch(r"\d{4}", year_s):
            yr = int(year_s)
            conds.append("expense_date BETWEEN %s AND %s")
            params.extend([dt.date(yr, 1, 1), dt.date(yr, 12, 31)])
        cat_vals = ShoppingListManager._csv_tokens(category, lower=True)
        if cat_vals:
            conds.append("LOWER(category) = ANY(%s)")
            params.append(cat_vals)
        payer_vals = ShoppingListManager._csv_tokens(paid_by, lower=True)
        if payer_vals:
            conds.append("LOWER(paid_by) = ANY(%s)")
            params.append(payer_vals)
        ben_vals = ShoppingListManager._csv_tokens(beneficiary, lower=True)
        if ben_vals:
            conds.append("LOWER(beneficiary) = ANY(%s)")
            params.append(ben_vals)
        src_vals = ShoppingListManager._csv_tokens(source, lower=True)
        if src_vals:
            conds.append("LOWER(source) = ANY(%s)")
            params.append(src_vals)
        if q and q.strip():
            like = f"%{q.strip()}%"
            conds.append("(title ILIKE %s OR merchant ILIKE %s OR category ILIKE %s OR notes ILIKE %s OR beneficiary ILIKE %s OR items_json::text ILIKE %s)")
            params.extend([like, like, like, like, like, like])
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        lim = max(1, min(int(limit or 300), 5000))
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT expense_id, title, amount, currency, category, merchant, scope, paid_by,
                       expense_date, source, receipt_asset_uri, recurring_id, recurring_period_key,
                       items_json, l3_fact_id, notes, created_at, updated_at, beneficiary
                FROM expenses
                {where}
                ORDER BY expense_date DESC, expense_id DESC
                LIMIT %s
                """,
                (*params, lim),
            )
            return [self._expense_row(r) for r in cur.fetchall()]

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
        beneficiary: str = "",
        cadence: str = "monthly",
        interval_count: int = 1,
        day_of_month: int | None = None,
        start_date: Any = None,
        end_date: Any = None,
        next_due_date: Any = None,
        auto_log: bool = True,
        remind_days_before: int = 3,
        notes: str = "",
    ) -> dict[str, Any]:
        clean_title = re.sub(r"\s+", " ", str(title or "").strip())
        if not clean_title:
            raise ValueError("Podaj nazwę wydatku powtarzalnego")
        dec_amt = parse_optional_decimal_amount(amount)
        cad = (cadence or "monthly").strip().lower()
        if cad not in RECURRING_CADENCES:
            raise ValueError(f"Nieobsługiwana częstotliwość: {cadence!r}")
        ic = max(1, min(int(interval_count or 1), 24))
        eff_merch = str(merchant or "").strip()[:120]
        eff_cat = guess_expense_category(clean_title, eff_merch, category or "dom i rachunki")
        eff_payer = normalize_payer(paid_by, fallback="przemek")
        eff_scope = normalize_scope(scope, private=private, requester_id=eff_payer if eff_payer in ("przemek", "marta") else "przemek")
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
        # Variable-amount bills cannot auto-log without a known amount -> force auto_log=False
        eff_auto_log = bool(auto_log) if dec_amt is not None else False

        with self.pg._tx() as cur:
            cur.execute(
                """
                INSERT INTO recurring_expenses (
                    title, amount, currency, category, merchant, scope, paid_by, beneficiary,
                    cadence, interval_count, day_of_month, start_date, end_date,
                    next_due_date, auto_log, remind_days_before, active, notes
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s)
                RETURNING recurring_id, title, amount, currency, category, merchant, scope, paid_by,
                          cadence, interval_count, day_of_month, start_date, end_date, next_due_date,
                          auto_log, remind_days_before, active, notes, last_generated_at, created_at, updated_at, beneficiary
                """,
                (
                    clean_title, dec_amt, (currency or "PLN").strip().upper()[:8], eff_cat, eff_merch,
                    eff_scope, eff_payer, eff_ben, cad, ic, dom, sd, ed, nd, eff_auto_log, rem_days,
                    str(notes or "").strip()[:500],
                ),
            )
            rec = self._recurring_row(cur.fetchone())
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
        notes: str | None = None,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT recurring_id, title, amount, currency, category, merchant, scope, paid_by,
                       cadence, interval_count, day_of_month, start_date, end_date, next_due_date,
                       auto_log, remind_days_before, active, notes, last_generated_at, created_at, updated_at, beneficiary
                FROM recurring_expenses WHERE recurring_id = %s
                """,
                (int(recurring_id),),
            )
            row = cur.fetchone()
            if row is None:
                raise FileNotFoundError(f"Nie znaleziono wydatku powtarzalnego #{recurring_id}")
            cur_r = self._recurring_row(row)
            if not include_vaults and cur_r["scope"].startswith("PRIVATE:"):
                raise PermissionError("Brak dostępu do wydatku w sejfie (wymagany tryb DEBUG)")

            n_title = re.sub(r"\s+", " ", title.strip()) if title is not None and title.strip() else cur_r["title"]
            if amount is _UNSET:
                n_amt = Decimal(str(cur_r["amount"])).quantize(Decimal("0.01")) if cur_r["amount"] is not None else None
            else:
                n_amt = parse_optional_decimal_amount(amount)
            n_cur = currency.strip().upper()[:8] if currency else cur_r["currency"]
            n_merch = merchant.strip()[:120] if merchant is not None else cur_r["merchant"]
            n_cat = guess_expense_category(n_title, n_merch, category) if category is not None else cur_r["category"]
            n_scope = scope if scope in VALID_SCOPES else cur_r["scope"]
            n_payer = normalize_payer(paid_by, fallback=cur_r["paid_by"]) if paid_by else cur_r["paid_by"]
            n_ben = (
                normalize_beneficiary(beneficiary, scope=n_scope, category=n_cat, title=n_title, merchant=n_merch)
                if beneficiary is not None
                else cur_r["beneficiary"]
            )
            n_cad = cadence.strip().lower() if (cadence and cadence.strip().lower() in RECURRING_CADENCES) else cur_r["cadence"]
            n_ic = max(1, min(24, int(interval_count))) if interval_count is not None else cur_r["interval_count"]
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
            n_auto = (bool(auto_log) if auto_log is not None else cur_r["auto_log"]) if n_amt is not None else False
            n_rem = max(0, min(30, int(remind_days_before))) if remind_days_before is not None else cur_r["remind_days_before"]
            n_act = bool(active) if active is not None else cur_r["active"]
            n_notes = notes.strip()[:500] if notes is not None else cur_r["notes"]

            cur.execute(
                """
                UPDATE recurring_expenses
                SET title = %s, amount = %s, currency = %s, category = %s, merchant = %s,
                    scope = %s, paid_by = %s, beneficiary = %s, cadence = %s, interval_count = %s,
                    day_of_month = %s, start_date = %s, end_date = %s, next_due_date = %s,
                    auto_log = %s, remind_days_before = %s, active = %s, notes = %s,
                    updated_at = NOW()
                WHERE recurring_id = %s
                RETURNING recurring_id, title, amount, currency, category, merchant, scope, paid_by,
                          cadence, interval_count, day_of_month, start_date, end_date, next_due_date,
                          auto_log, remind_days_before, active, notes, last_generated_at, created_at, updated_at, beneficiary
                """,
                (
                    n_title, n_amt, n_cur, n_cat, n_merch, n_scope, n_payer, n_ben, n_cad, n_ic,
                    n_dom, n_start, n_end, n_due, n_auto, n_rem, n_act, n_notes, int(recurring_id),
                ),
            )
            out = self._recurring_row(cur.fetchone())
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
        payer_vals = ShoppingListManager._csv_tokens(paid_by, lower=True)
        if payer_vals:
            conds.append("LOWER(paid_by) = ANY(%s)")
            params.append(payer_vals)
        ben_vals = ShoppingListManager._csv_tokens(beneficiary, lower=True)
        if ben_vals:
            conds.append("LOWER(beneficiary) = ANY(%s)")
            params.append(ben_vals)
        cat_vals = ShoppingListManager._csv_tokens(category, lower=True)
        if cat_vals:
            conds.append("LOWER(category) = ANY(%s)")
            params.append(cat_vals)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        today = dt.date.today()
        month_start = dt.date(today.year, today.month, 1)
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT recurring_id, title, amount, currency, category, merchant, scope, paid_by,
                       cadence, interval_count, day_of_month, start_date, end_date, next_due_date,
                       auto_log, remind_days_before, active, notes, last_generated_at, created_at, updated_at, beneficiary
                FROM recurring_expenses
                {where}
                ORDER BY active DESC, next_due_date ASC, recurring_id ASC
                """,
                tuple(params),
            )
            rows = cur.fetchall()
            rids = [int(r[0]) for r in rows]
            stats_map: dict[int, dict[str, Any]] = {}
            if rids:
                cur.execute(
                    """
                    SELECT
                        recurring_id,
                        COUNT(*) AS cnt,
                        AVG(amount) AS avg_amt,
                        BOOL_OR(expense_date >= %s) AS paid_this_month,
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
            return [self._recurring_row(r, stats=stats_map.get(int(r[0]))) for r in rows]

    def log_recurring_now(
        self,
        recurring_id: int,
        *,
        as_of: dt.date | None = None,
        amount: Any = None,
        paid_by: str | None = None,
        beneficiary: str | None = None,
        notes: str | None = None,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Materialize one occurrence of a recurring expense immediately and advance `next_due_date`.

        For variable-amount recurring rules (`amount is None`), caller MUST pass an explicit `amount`.
        """
        recs = self.list_recurring(include_vaults=include_vaults)
        rec = next((r for r in recs if r["recurring_id"] == int(recurring_id)), None)
        if rec is None:
            raise FileNotFoundError(f"Nie znaleziono wydatku powtarzalnego #{recurring_id}")
        eff_amt = parse_optional_decimal_amount(amount) if amount not in (None, "") else (
            Decimal(str(rec["amount"])).quantize(Decimal("0.01")) if rec["amount"] is not None else None
        )
        if eff_amt is None:
            raise ValueError(
                f"Wydatek powtarzalny „{rec['title']}” ma zmienną kwotę — podaj rzeczywistą kwotę do zaksięgowania"
            )
        due_d = parse_date_safe(as_of, default=parse_date_safe(rec["next_due_date"])) if as_of is not None else parse_date_safe(rec["next_due_date"])
        pkey = f"rec:{rec['recurring_id']}:{due_d.isoformat()}"
        created = self.add_expense(
            title=rec["title"],
            amount=eff_amt,
            currency=rec["currency"],
            category=rec["category"],
            merchant=rec["merchant"],
            scope=rec["scope"],
            paid_by=paid_by or rec["paid_by"],
            beneficiary=beneficiary or rec["beneficiary"],
            expense_date=due_d,
            source="recurring",
            recurring_id=rec["recurring_id"],
            recurring_period_key=pkey,
            notes=notes if notes is not None else rec["notes"],
        )
        base_due = parse_date_safe(rec["next_due_date"])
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
        self._notify_changed()
        return {"expense": created, "next_due_date": next_d.isoformat(), "active": still_active}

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
            # Catch up at most 3 missed periods safely (ONLY for fixed-amount rules; variable bills require manual amount)
            loops = 0
            while rec["auto_log"] and rec["amount"] is not None and due <= ref_today and loops < 3:
                if end_d and due > end_d:
                    break
                r = self.log_recurring_now(rec["recurring_id"], as_of=due, include_vaults=True)
                generated.append(r["expense"])
                due = parse_date_safe(r["next_due_date"])
                loops += 1
            rem_days = int(rec.get("remind_days_before") or 0)
            days_until = (due - ref_today).days
            # Notify on: (a) overdue unpaid/variable bills up to 14d past due, (b) due today, (c) within remind window
            should_remind = (-14 <= days_until < 0) or (days_until == 0) or (rem_days > 0 and 0 < days_until <= rem_days)
            if should_remind:
                upcoming_reminders.append(
                    {
                        "recurring_id": rec["recurring_id"],
                        "title": rec["title"],
                        "amount": rec["amount"],
                        "is_variable_amount": rec["is_variable_amount"],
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
        recurring_actual = round(sum(x["amount"] for x in month_items if x.get("recurring_id") or x.get("source") == "recurring"), 2)
        one_off = round(total - recurring_actual, 2)
        receipts_count = sum(
            1
            for x in month_items
            if x.get("receipt_asset_uri")
            or x.get("source") == "receipt"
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

            pb = (x["paid_by"] or hh.primary_adult_id).lower()
            by_payer[pb] = round(by_payer.get(pb, 0.0) + amt, 2)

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

            if x.get("scope") == "HOUSEHOLD" and pb in shared_paid:
                if bn in shared_ben_set:
                    shared_paid[pb] = round(shared_paid[pb] + amt, 2)
                elif bn in shared_paid and bn != pb:
                    cross_paid[(pb, bn)] = round(cross_paid.get((pb, bn), 0.0) + amt, 2)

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
                {"id": aid, "label": hh.display_name(aid), "amount_pln": shared_paid[aid]}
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
        if scope and scope in VALID_SCOPES:
            recs = [r for r in recs if r["scope"] == scope]
        fixed_recs = [r for r in recs if r["amount"] is not None]
        var_recs = [r for r in recs if r["amount"] is None]
        monthly_commitment = round(sum(float(r["monthly_equivalent"] or 0.0) for r in fixed_recs), 2)
        estimated_variable_monthly = round(sum(float(r["estimated_monthly_equivalent"] or 0.0) for r in var_recs), 2)
        upcoming_14d = [
            {**r, "days_until": (parse_date_safe(r["next_due_date"]) - today).days}
            for r in recs
            if -7 <= (parse_date_safe(r["next_due_date"]) - today).days <= 14
        ]

        # Monthly trend chart adapted to the selected period (6m / full 12m year / range span / last 12m)
        trend_months: list[str] = []
        if eff_mode == "year":
            trend_months = [f"{eff_year:04d}-{tm:02d}" for tm in range(1, 13)]
            trend_title = f"Trend miesięczny — Rok {eff_year} (PLN)"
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
            trend_title = f"Trend miesięczny ({len(trend_months)} mies., PLN)"
        elif eff_mode == "all":
            base_m = today.year * 12 + (today.month - 1)
            for delta in range(11, -1, -1):
                ty, tm = divmod(base_m - delta, 12)
                trend_months.append(f"{ty:04d}-{tm + 1:02d}")
            trend_title = "Trend miesięczny (ostatnie 12 mies., PLN)"
        else:
            y_cur, m_cur = map(int, eff_month.split("-"))
            base_m = y_cur * 12 + (m_cur - 1)
            for delta in range(max(2, min(int(months_back), 12)) - 1, -1, -1):
                ty, tm = divmod(base_m - delta, 12)
                trend_months.append(f"{ty:04d}-{tm + 1:02d}")
            trend_title = f"Trend miesięczny (ostatnie {len(trend_months)} mies., PLN)"

        trend_map = {mk: 0.0 for mk in trend_months}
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
        if scope and scope in VALID_SCOPES:
            scope_conds.append("scope = %s")
            scope_params.append(scope)

        conds = ["expense_date BETWEEN %s AND %s", *scope_conds]
        params: list[Any] = [start_trend, end_trend, *scope_params]
        prev_total = 0.0
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT TO_CHAR(expense_date, 'YYYY-MM') AS ym, COALESCE(SUM(amount), 0)
                FROM expenses
                WHERE {' AND '.join(conds)}
                GROUP BY ym
                """,
                tuple(params),
            )
            for ym, val in cur.fetchall():
                if str(ym) in trend_map:
                    trend_map[str(ym)] = round(float(val or 0), 2)

            if eff_mode == "month":
                prev_month = trend_months[-2] if len(trend_months) >= 2 else ""
                prev_total = trend_map.get(prev_month, 0.0) if prev_month else 0.0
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
            "one_off_pln": one_off,
            "recurring_actual_pln": recurring_actual,
            "recurring_monthly_commitment_pln": monthly_commitment,
            "estimated_variable_monthly_pln": estimated_variable_monthly,
            "expenses_count": len(month_items),
            "receipts_count": receipts_count,
            "recurring_active_count": len(recs),
            "fixed_recurring_count": len(fixed_recs),
            "variable_recurring_count": len(var_recs),
            "by_category": cat_list,
            "by_payer": [{"paid_by": k, "amount": v} for k, v in sorted(by_payer.items(), key=lambda kv: kv[1], reverse=True)],
            "by_beneficiary": ben_list,
            "top_merchants": top_merchants,
            "settlement": settlement,
            "upcoming_14d": upcoming_14d,
            "trend_title": trend_title,
            "trend": [{"month": mk, "total_pln": trend_map[mk]} for mk in trend_months],
            "categories": list(EXPENSE_CATEGORIES),
            "beneficiaries": [{"id": b, "label": beneficiary_label(b)} for b in EXPENSE_BENEFICIARIES],
            "items_analytics": items_analytics,
            "purchase_categories": list(PURCHASE_ITEM_CATEGORIES),
        }

    @staticmethod
    def _infer_month_from_query(query: str) -> str:
        """Resolve Polish month phrases ('zeszły miesiąc', 'w listopadzie', '2026-11') to YYYY-MM or ''."""
        q = (query or "").strip().lower()
        if not q:
            return ""
        m_iso = re.search(r"\b(20\d{2})-(0[1-9]|1[0-2])\b", q)
        if m_iso:
            return f"{m_iso.group(1)}-{m_iso.group(2)}"
        today = dt.date.today()
        if re.search(r"\b(zeszł\w*|poprzedni\w*|ubiegł\w*)\s+miesi[aąę]c\w*\b", q):
            first = today.replace(day=1) - dt.timedelta(days=1)
            return first.strftime("%Y-%m")
        pl_months = [
            (1, r"\bstycz(?:eń|nia|niu|niem)\b"),
            (2, r"\blut(?:y|ego|ym)\b"),
            (3, r"\bmar(?:zec|ca|cu|cem)\b"),
            (4, r"\bkwiet(?:zień|nia|niu|niem)\b"),
            (5, r"\bmaj(?:a|u|em)?\b"),
            (6, r"\bczerw(?:iec|ca|cu|cem)\b"),
            (7, r"\blip(?:iec|ca|cu|cem)\b"),
            (8, r"\bsierp(?:ień|nia|niu|niem)\b"),
            (9, r"\bwrześ(?:ień|nia|niu|niem)\b"),
            (10, r"\bpaździernik(?:a|u|iem)?\b"),
            (11, r"\blistopad(?:a|zie|em)?\b"),
            (12, r"\bgrud(?:zień|nia|niu|niem)\b"),
        ]
        m_yr = re.search(r"\b(20\d{2})\b", q)
        for m_num, pat in pl_months:
            if re.search(pat, q):
                yr = int(m_yr.group(1)) if m_yr else (today.year if m_num <= today.month else today.year - 1)
                return f"{yr:04d}-{m_num:02d}"
        return ""

    def format_for_llm_context(self, *, allowed_scopes: Sequence[str], month: str = "", query: str = "") -> str:
        eff_month = month or self._infer_month_from_query(query)
        an = self.get_analytics(month=eff_month, allowed_scopes=allowed_scopes)
        var_note = (
            f" + {an['variable_recurring_count']} ze zmienną kwotą (~{format_pln(an['estimated_variable_monthly_pln'])}/mies.)"
            if an.get("variable_recurring_count")
            else ""
        )
        mom = ""
        if an.get("prev_month") and an.get("prev_month_total_pln"):
            delta = float(an.get("mom_delta_pln") or 0)
            sign = "+" if delta > 0 else ""
            mom = f" (vs {an['prev_month']}: {sign}{format_pln(delta)})"
        lines = [
            f"Wydatki za {an['month']}: łącznie {format_pln(an['total_pln'])}{mom} "
            f"(jednorazowe: {format_pln(an['one_off_pln'])}, powtarzalne zaksięgowane: {format_pln(an['recurring_actual_pln'])}, "
            f"liczba wpisów: {an['expenses_count']}).",
            f"Stałe miesięczne zobowiązania (aktywnych reguł: {an['recurring_active_count']}): ok. {format_pln(an['recurring_monthly_commitment_pln'])}/mies.{var_note}.",
        ]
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

        # Targeted receipt line-item / merchant search using query tokens ("mleko", "banany", "Lidl", "prąd")
        q_clean = (query or "").strip()
        if q_clean:
            stop = {
                "ile", "za", "na", "w", "we", "z", "ze", "do", "od", "po", "czy", "kto", "co", "jak", "kiedy",
                "wydaliśmy", "wydalismy", "wydałem", "wydalem", "wydała", "wydala", "zapłaciliśmy", "zaplacilismy",
                "kupiliśmy", "kupilismy", "kupiłem", "kupilem", "kupiła", "kupila", "kosztuje", "kosztował", "kosztowało",
                "paragon", "paragony", "paragonie", "paragonu", "paragonów", "wydatek", "wydatki", "wydatków",
                "rachunek", "rachunki", "rachunków", "budżet", "miesiąc", "miesiącu", "zeszłym", "tym", "ostatnio",
                "ostatni", "ostatnie", "nasz", "nasze", "moje", "marta", "martą", "przemek", "przemkiem", "romek",
                "rozliczenie", "płacimy", "placimy", "stałe", "opłaty", "sztuk", "kilogramów", "kilo",
            }
            tokens = [t for t in re.findall(r"[0-9a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ]{3,}", q_clean.lower()) if t not in stop]
            stems = []
            for tok in tokens[:5]:
                stems.append(tok[:5] if len(tok) >= 6 else tok)
            if stems:
                try:
                    recent_all = self.list_expenses(allowed_scopes=allowed_scopes, limit=120)
                    matched_lines: list[str] = []
                    matched_total = 0.0
                    matched_qty_by_unit: dict[str, float] = {}
                    for ex in recent_all:
                        ex_date = ex.get("expense_date") or "?"
                        ex_shop = ex.get("merchant") or ex.get("title") or "Wydatek"
                        cur = ex.get("currency") or "PLN"
                        ex_items = ex.get("items") or []
                        item_hit = False
                        for it in ex_items:
                            if not isinstance(it, dict):
                                continue
                            nm = str(it.get("name") or it.get("raw_name") or "")
                            hay_it = f"{nm} {ex_shop}".lower()
                            if any(s in hay_it for s in stems):
                                item_hit = True
                                q_disp = it.get("quantity_display") or ""
                                amt_v = it.get("amount") if it.get("amount") is not None else it.get("price")
                                amt_s = format_pln(amt_v, cur) if amt_v is not None else "?"
                                matched_lines.append(f"- [{ex_date} | {ex_shop}] {nm}: {q_disp or '1 szt.'} — {amt_s}")
                                if amt_v is not None:
                                    matched_total += float(amt_v)
                                q_num = it.get("quantity")
                                u_lbl = str(it.get("unit") or "szt.")
                                if isinstance(q_num, (int, float)):
                                    matched_qty_by_unit[u_lbl] = matched_qty_by_unit.get(u_lbl, 0.0) + float(q_num)
                        if not item_hit:
                            hay_ex = f"{ex.get('title') or ''} {ex.get('merchant') or ''} {ex.get('category') or ''} {ex.get('notes') or ''}".lower()
                            if any(s in hay_ex for s in stems):
                                matched_lines.append(
                                    f"- [{ex_date} | {ex_shop}] {ex.get('title')} — {format_pln(ex.get('amount'), cur)} ({ex.get('paid_by')}→{ex.get('beneficiary_label')})"
                                )
                                matched_total += float(ex.get("amount") or 0)
                        if len(matched_lines) >= 12:
                            break
                    if matched_lines:
                        qty_sum_parts = []
                        for u_lbl, q_tot in matched_qty_by_unit.items():
                            q_s = str(int(round(q_tot))) if abs(q_tot - round(q_tot)) <= 1e-6 else f"{q_tot:.3f}".rstrip("0").rstrip(".").replace(".", ",")
                            qty_sum_parts.append(f"{q_s} {u_lbl}")
                        qty_sum_s = f", łącznie ilość: {', '.join(qty_sum_parts)}" if qty_sum_parts else ""
                        lines.append(
                            f"Dopasowane pozycje z paragonów i wydatków (suma: {format_pln(matched_total)}{qty_sum_s}):"
                        )
                        lines.extend(matched_lines[:10])
                except Exception:
                    pass

        # Recent individual expenses for general month/spending overview
        try:
            rec_exps = self.list_expenses(month=an["month"], allowed_scopes=allowed_scopes, limit=8)
            if rec_exps:
                exp_s = "; ".join(
                    f"{e.get('expense_date', '')[5:]} {e['title']} {format_pln(e['amount'], e['currency'])} ({e['paid_by']}→{e['beneficiary_label']}"
                    + (f", {len(e['items'])} poz." if e.get("items") else "")
                    + ")"
                    for e in rec_exps[:6]
                )
                lines.append(f"Ostatnie wydatki w {an['month']}: {exp_s}.")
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
                    f"  • {r['expense_date'][5:]} {r['title']}{merch} — {format_pln(r['amount'], r['currency'])} [{r['paid_by']}→{r['beneficiary_label']}]"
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
