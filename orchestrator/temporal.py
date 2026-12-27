"""Bi-temporal date resolution for Alfred's memory (L1, L2, L3, and chat archives).

Separates two orthogonal timelines across all layers:
1. Event / Source time (`fact_date`, `source_occurred_at`, `sent_at`, `started_at`/`updated_at`):
   When the information actually originated (spoken in L1, sent in a messenger, or implied
   semantically relative to the utterance date, e.g. "W zeszłe święta Romek dostał sanki"
   spoken in Feb 2026 -> 2025-12-24). Used for LLM reasoning, agenda filtering, sorting,
   timeline, and primary display.
2. Ingestion / Audit time (`created_at`):
   When the record was persisted or extracted into PostgreSQL. Kept for audit & diagnostics.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
import unicodedata
from typing import Any

_MIN_YEAR = 1950
_MAX_YEAR = 2099


def _fold_pl(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def coerce_utc_datetime(val: Any) -> dt.datetime | None:
    """Convert a datetime, date, Unix timestamp, or ISO string into a timezone-aware UTC datetime."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, dt.datetime):
        return val.astimezone(dt.timezone.utc) if val.tzinfo else val.replace(tzinfo=dt.timezone.utc)
    if isinstance(val, dt.date):
        return dt.datetime(val.year, val.month, val.day, tzinfo=dt.timezone.utc)
    if isinstance(val, (int, float)):
        ts_val = float(val)
        if ts_val > 1e11:
            ts_val /= 1000.0
        try:
            d = dt.datetime.fromtimestamp(ts_val, tz=dt.timezone.utc)
            if _MIN_YEAR <= d.year <= _MAX_YEAR:
                return d
        except (OSError, OverflowError, ValueError):
            return None
        return None
    s = str(val).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        d = parse_iso_date(s)
        if d is not None:
            return dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc)
        return None


def parse_iso_date(raw: Any) -> dt.date | None:
    """Safely parse `YYYY-MM-DD`, `DD.MM.YYYY`, `DD/MM/YYYY`, or ISO timestamp into `dt.date`."""
    if raw is None:
        return None
    if isinstance(raw, dt.datetime):
        return raw.date()
    if isinstance(raw, dt.date):
        return raw
    s = str(raw).strip()
    if not s or s.lower() in ("null", "none", "brak", "-"):
        return None
    m_iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s].*)?$", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if _MIN_YEAR <= y <= _MAX_YEAR:
            try:
                return dt.date(y, mo, d)
            except ValueError:
                return None
    m_dmy = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", s)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if _MIN_YEAR <= y <= _MAX_YEAR:
            try:
                return dt.date(y, mo, d)
            except ValueError:
                return None
    return None


def _shift_months(base: dt.date, delta_months: int) -> dt.date:
    total = base.year * 12 + (base.month - 1) + delta_months
    y, m0 = divmod(total, 12)
    m = m0 + 1
    last_day = calendar.monthrange(y, m)[1]
    return dt.date(y, m, min(base.day, last_day))


def _easter_sunday(year: int) -> dt.date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher) for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return dt.date(year, month, day)


# Folded Polish month stems (all grammatical cases: nominative, genitive, locative, instrumental)
_PL_MONTH_PATTERNS: tuple[tuple[str, int], ...] = (
    (r"stycz(?:en|nia|niowi|niem|niu)", 1),
    (r"lut(?:y|ego|emu|ym)", 2),
    (r"mar(?:zec|ca|cowi|cem|cu)", 3),
    (r"kwie(?:cien|tnia|tniowi|tniem|tniu)", 4),
    (r"maj(?:a|owi|em|u)?", 5),
    (r"czerw(?:iec|ca|cowi|cem|cu)", 6),
    (r"lip(?:iec|ca|cowi|cem|cu)", 7),
    (r"sierp(?:ien|nia|niowi|niem|niu)", 8),
    (r"wrzes(?:ien|nia|niowi|niem|niu)", 9),
    (r"pazdziernik(?:a|owi|iem|u)?", 10),
    (r"listopad(?:a|owi|em|zie)?", 11),
    (r"grud(?:zien|nia|niowi|niem|niu)", 12),
)

_PL_MONTH_PATTERN = "|".join(pat for pat, _ in _PL_MONTH_PATTERNS)


def _month_from_word(word: str) -> int | None:
    w = _fold_pl(word)
    for pat, num in _PL_MONTH_PATTERNS:
        if re.fullmatch(pat, w):
            return num
    return None


_PL_SMALL_NUMS: dict[str, int] = {
    "jeden": 1,
    "jednego": 1,
    "jednym": 1,
    "dwa": 2,
    "dwoch": 2,
    "dwoma": 2,
    "trzy": 3,
    "trzech": 3,
    "cztery": 4,
    "czterech": 4,
    "piec": 5,
    "pieciu": 5,
    "szesc": 6,
    "szesciu": 6,
    "siedem": 7,
    "osiem": 8,
    "dziewiec": 9,
    "dziesiec": 10,
}

_ISO_IN_TEXT_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DMY_IN_TEXT_RE = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](\d{4})(?!\d)")
_PL_DAY_MONTH_YEAR_RE = re.compile(
    rf"(?<!\d)(\d{{1,2}})\s+({_PL_MONTH_PATTERN})(?:\s+(\d{{4}}))?(?!\d)",
    re.IGNORECASE,
)
_PL_MONTH_YEAR_RE = re.compile(
    rf"\b(?:w|od|do|na|z|pod\s+koniec|na\s+poczatku)?\s*({_PL_MONTH_PATTERN})\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_YEAR_UNIT_EXCLUDE = (
    r"(?!\s*(?:zl|zlot[a-z]*|pln|eur|euro|usd|gbp|chf|km|m2|m3|mb|gb|tb|kg|g|ml|l|cm|mm|hz|khz|mhz|"
    r"w|kw|v|a|mah|szt|osob|lat|mies|dni|min|sek|godz|h|%|x|razy)\b)"
)
_YEAR_CONTEXT_RE = re.compile(
    rf"\b(?:w\s+roku|od\s+roku|roku)\s+((?:19|20)\d{{2}})\b|"
    rf"\b(?:w|od)\s+((?:19|20)\d{{2}})\s*(?:roku|r\.?)\b|"
    rf"\b((?:19|20)\d{{2}})\s+roku\b|"
    rf"\bw\s+((?:19|20)\d{{2}}){_YEAR_UNIT_EXCLUDE}\b",
    re.IGNORECASE,
)

# Relative Polish holiday / seasonal / calendar expressions anchored to utterance date
_LAST_XMAS_RE = re.compile(
    r"\b(?:w\s+|na\s+)?(?:zeszle|zeszlych|poprzednie|poprzednich|ostatnie|ostatnich|tamte|tamtych)\s+"
    r"(?:swiet[a-z]*|boze\s+narodzen[a-z]*|wigili[a-z]*)\b|"
    r"\b(?:w\s+zeszlym\s+roku\s+(?:na\s+|w\s+)?(?:swiet[a-z]*|wigili[a-z]*|boze\s+narodzen[a-z]*))\b|"
    r"\b(?:w\s+|na\s+)?zeszla\s+wigili[a-z]*\b",
    re.IGNORECASE,
)
_THIS_XMAS_RE = re.compile(
    r"\b(?:w\s+|na\s+)?(?:te|tegoro[a-z]*|najblizsze)\s+(?:swiet[a-z]*|boze\s+narodzen[a-z]*|wigili[a-z]*)\b",
    re.IGNORECASE,
)
_LAST_EASTER_RE = re.compile(
    r"\b(?:w\s+|na\s+)?(?:zeszla|zeszlej|poprzednia|ostatnia)\s+wielkanoc[a-z]*\b",
    re.IGNORECASE,
)
_LAST_SUMMER_RE = re.compile(
    r"\b(?:w\s+|na\s+)?(?:zeszle|poprzednie|ostatnie)\s+wakacj[a-z]*\b|"
    r"\b(?:zeszlego|ubieglego|poprzedniego)\s+lata\b|\bw\s+zeszle\s+lato\b",
    re.IGNORECASE,
)
_LAST_YEAR_RE = re.compile(
    r"\b(?:w\s+zeszlym\s+roku|w\s+ubieglym\s+roku|w\s+poprzednim\s+roku|zeszlego\s+roku|ubieglego\s+roku|rok\s+temu)\b",
    re.IGNORECASE,
)
_NEXT_YEAR_RE = re.compile(r"\b(?:w\s+przyszlym\s+roku|za\s+rok)\b", re.IGNORECASE)
_N_YEARS_AGO_RE = re.compile(
    r"\b(\d{1,2}|dwa|dwoch|trzy|trzech|cztery|czterech|piec|pieciu|szesc|siedem|osiem|dziewiec|dziesiec)\s+lat[a]?\s+temu\b",
    re.IGNORECASE,
)
_LAST_MONTH_RE = re.compile(
    r"\b(?:w\s+zeszlym\s+miesiacu|w\s+ubieglym\s+miesiacu|w\s+poprzednim\s+miesiacu|miesiac\s+temu)\b",
    re.IGNORECASE,
)
_N_MONTHS_AGO_RE = re.compile(
    r"\b(\d{1,2}|dwa|trzy|cztery|piec|szesc)\s+miesiac(?:e|y)\s+temu\b",
    re.IGNORECASE,
)
_LAST_WEEK_RE = re.compile(r"\b(?:w\s+zeszlym\s+tygodniu|w\s+ubieglym\s+tygodniu|tydzien\s+temu)\b", re.IGNORECASE)
_N_WEEKS_AGO_RE = re.compile(r"\b(\d{1,2}|dwa|trzy|cztery)\s+tygodni(?:e|)\s+temu\b", re.IGNORECASE)
_DAY_BEFORE_YESTERDAY_RE = re.compile(r"\bprzedwczoraj\b", re.IGNORECASE)
_YESTERDAY_RE = re.compile(r"\bwczoraj\b", re.IGNORECASE)
_DAY_AFTER_TOMORROW_RE = re.compile(r"\bpojutrze\b", re.IGNORECASE)
_TOMORROW_RE = re.compile(r"\bjutro\b", re.IGNORECASE)


def _parse_small_int(tok: str) -> int | None:
    t = _fold_pl(tok)
    if t.isdigit():
        return int(t)
    return _PL_SMALL_NUMS.get(t)


def extract_semantic_fact_date(
    text: str,
    *,
    anchor_date: dt.date,
) -> tuple[dt.date, str] | None:
    """Extract an event/fact date implied semantically by `text`, anchored to `anchor_date`.

    Returns `(resolved_date, precision)` where `precision` is `'day'`, `'month'`, or `'year'`,
    or `None` when the text does not express a distinct semantic date (in which case the caller
    should use the original utterance/message source date directly).

    Examples (with `anchor_date = 2026-02-10`):
    - "W zeszłe święta Romek dostał sanki" -> (2025-12-24, "month")
    - "Termin wyjazdu zimowego: 06.01.2027 - 10.01.2027" -> (2027-01-06, "day")
    - "Dwa lata temu wymieniliśmy dach" -> (2024-02-10, "year")
    - "Koszt klimatyzacji wynosi 3700" -> None (use anchor_date = 2026-07-21)
    """
    folded = _fold_pl(text or "")
    if not folded:
        return None

    # 1. Explicit ISO YYYY-MM-DD in content
    m_iso = _ISO_IN_TEXT_RE.search(folded)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if _MIN_YEAR <= y <= _MAX_YEAR:
            try:
                return (dt.date(y, mo, d), "day")
            except ValueError:
                pass

    # 2. Explicit DD.MM.YYYY or DD/MM/YYYY in content (e.g. "06.01.2027 - 10.01.2027")
    m_dmy = _DMY_IN_TEXT_RE.search(folded)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if _MIN_YEAR <= y <= _MAX_YEAR:
            try:
                return (dt.date(y, mo, d), "day")
            except ValueError:
                pass

    # 3. Explicit Polish "15 marca 2025" (or "15 marca" -> anchor year)
    m_pl_dmy = _PL_DAY_MONTH_YEAR_RE.search(folded)
    if m_pl_dmy:
        d = int(m_pl_dmy.group(1))
        mo = _month_from_word(m_pl_dmy.group(2))
        y = int(m_pl_dmy.group(3)) if m_pl_dmy.group(3) else anchor_date.year
        if mo is not None and _MIN_YEAR <= y <= _MAX_YEAR:
            try:
                return (dt.date(y, mo, d), "day")
            except ValueError:
                pass

    # 4. Relative holiday / seasonal references anchored to `anchor_date`
    if _LAST_EASTER_RE.search(folded):
        easter_this = _easter_sunday(anchor_date.year)
        target_year = anchor_date.year if anchor_date > easter_this + dt.timedelta(days=14) else (anchor_date.year - 1)
        return (_easter_sunday(target_year), "month")

    if _LAST_XMAS_RE.search(folded):
        # Always previous Christmas relative to anchor_date (Dec 24)
        return (dt.date(anchor_date.year - 1, 12, 24), "month")

    if _THIS_XMAS_RE.search(folded):
        y = anchor_date.year - 1 if anchor_date.month == 1 and anchor_date.day <= 10 else anchor_date.year
        return (dt.date(y, 12, 24), "month")

    if _LAST_SUMMER_RE.search(folded):
        y = anchor_date.year if anchor_date.month >= 9 else (anchor_date.year - 1)
        return (dt.date(y, 7, 15), "month")

    # 5. Explicit Polish "w grudniu 2025" / "styczeń 2027"
    m_my = _PL_MONTH_YEAR_RE.search(folded)
    if m_my:
        mo = _month_from_word(m_my.group(1))
        y = int(m_my.group(2))
        if mo is not None and _MIN_YEAR <= y <= _MAX_YEAR:
            return (dt.date(y, mo, 1), "month")

    # 6. Relative year / month / week / day expressions anchored to `anchor_date`
    m_nya = _N_YEARS_AGO_RE.search(folded)
    if m_nya:
        n = _parse_small_int(m_nya.group(1))
        if n and 1 <= n <= 50:
            return (_shift_months(anchor_date, -12 * n), "year")

    if _LAST_YEAR_RE.search(folded):
        return (_shift_months(anchor_date, -12), "year")

    if _NEXT_YEAR_RE.search(folded):
        return (_shift_months(anchor_date, 12), "year")

    m_nma = _N_MONTHS_AGO_RE.search(folded)
    if m_nma:
        n = _parse_small_int(m_nma.group(1))
        if n and 1 <= n <= 36:
            return (_shift_months(anchor_date, -n), "month")

    if _LAST_MONTH_RE.search(folded):
        return (_shift_months(anchor_date, -1), "month")

    m_nwa = _N_WEEKS_AGO_RE.search(folded)
    if m_nwa:
        n = _parse_small_int(m_nwa.group(1))
        if n and 1 <= n <= 52:
            return (anchor_date - dt.timedelta(days=7 * n), "day")

    if _LAST_WEEK_RE.search(folded):
        return (anchor_date - dt.timedelta(days=7), "day")

    if _DAY_BEFORE_YESTERDAY_RE.search(folded):
        return (anchor_date - dt.timedelta(days=2), "day")
    if _YESTERDAY_RE.search(folded):
        return (anchor_date - dt.timedelta(days=1), "day")
    if _DAY_AFTER_TOMORROW_RE.search(folded):
        return (anchor_date + dt.timedelta(days=2), "day")
    if _TOMORROW_RE.search(folded):
        return (anchor_date + dt.timedelta(days=1), "day")

    # 7. Explicit year in context ("w 2023 roku", "od 2022 roku", "w 2024")
    m_yc = _YEAR_CONTEXT_RE.search(folded)
    if m_yc:
        y = int(m_yc.group(1) or m_yc.group(2) or m_yc.group(3) or m_yc.group(4))
        if _MIN_YEAR <= y <= _MAX_YEAR:
            return (dt.date(y, 1, 1), "year")

    return None


def resolve_l3_fact_dates(
    *,
    content: str,
    source_occurred_at: Any = None,
    llm_fact_date: Any = None,
    manual_fact_date: Any = None,
    created_at: Any = None,
    today: dt.date | None = None,
) -> tuple[dt.date, str, dt.datetime | None]:
    """Compute canonical `(fact_date, fact_date_source, source_occurred_at_utc)` for an L3 fact.

    Precedence:
    1. `manual_fact_date` (admin explicitly edited/entered a date) -> `'manual'`
    2. Valid `llm_fact_date` (when distinct from a spurious "today" copy on historical chats) -> `'semantic'` or `'source'`
    3. Deterministic Polish semantic extraction anchored to `source_occurred_at` -> `'semantic'`
    4. Original source timestamp (`source_occurred_at::date`, i.e. when spoken/sent) -> `'source'`
    5. Ingestion fallback (`created_at::date` / `today`) -> `'created'`
    """
    src_dt = coerce_utc_datetime(source_occurred_at)
    crt_dt = coerce_utc_datetime(created_at)
    ref_today = today or dt.date.today()
    anchor_date = src_dt.date() if src_dt is not None else (crt_dt.date() if crt_dt is not None else ref_today)

    man_d = parse_iso_date(manual_fact_date)
    if man_d is not None:
        return (man_d, "manual", src_dt)

    sem_hit = extract_semantic_fact_date(content, anchor_date=anchor_date)
    llm_d = parse_iso_date(llm_fact_date)

    if llm_d is not None:
        # Guard against LLM copying `today` blindly onto an old historical L2 batch!
        copied_today_blindly = (
            src_dt is not None
            and src_dt.date() != ref_today
            and llm_d == ref_today
            and (sem_hit is None or sem_hit[0] != ref_today)
        )
        if not copied_today_blindly:
            if src_dt is not None and llm_d == src_dt.date():
                # If deterministic semantic parser found a more specific non-anchor date (e.g. '06.01.2027'), prefer it!
                if sem_hit is not None and sem_hit[0] != src_dt.date():
                    return (sem_hit[0], "semantic", src_dt)
                return (llm_d, "source", src_dt)
            return (llm_d, "semantic", src_dt)

    if sem_hit is not None:
        sem_d, _prec = sem_hit
        src_lbl = "source" if (src_dt is not None and sem_d == src_dt.date()) else "semantic"
        return (sem_d, src_lbl, src_dt)

    if src_dt is not None:
        return (src_dt.date(), "source", src_dt)

    return (anchor_date, "created", None)
