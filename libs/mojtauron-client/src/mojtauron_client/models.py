"""Typed data models, date attribution, bundle reconciliation, and stdlib PDF extraction for Mój TAURON."""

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
    """Parse ISO, Polish DD.MM.YYYY / DD/MM/YYYY, or /Date(ms)/ timestamps into `datetime.date`."""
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
    """Parse PLN/kWh values like `'312,45 zł'`, `'-2 453,57'`, or floats into `Decimal`."""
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
    s = s.replace("\xa0", "").replace(" ", "").replace("–", "-").replace("—", "-")
    s = re.sub(r"(?i)(?:pln|z[łlø]|kwh|mwh)$", "", s).strip()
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
    `2026-01-02..2026-02-01` -> `2026-01-31`). For multi-month semi-annual periods (>45 days),
    returns `period_end` cleanly instead of picking an arbitrary middle 31-day month.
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
    if (p_end - p_start).days > 45:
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


def _decompress_pdf_stream(payload: bytes) -> bytes | None:
    if not payload or len(payload) > 4_000_000:
        return None
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            dec = zlib.decompressobj(wbits).decompress(payload)
            if dec:
                return dec
        except Exception:
            pass
    return None


def _parse_tounicode_cmap(data: bytes) -> dict[str, str]:
    if not data or (b"beginbfchar" not in data and b"beginbfrange" not in data):
        return {}
    cm: dict[str, str] = {}
    txt = data.decode("latin1", errors="ignore")
    for blk in re.findall(r"beginbfchar(.*?)endbfchar", txt, re.S):
        for src_h, dst_h in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
            try:
                ch = bytes.fromhex(dst_h).decode("utf-16-be", errors="ignore")
                if ch and ch != "\uffff":
                    cm[src_h.upper().zfill(4)] = ch
            except Exception:
                pass
    for blk in re.findall(r"beginbfrange(.*?)endbfrange", txt, re.S):
        for a_h, b_h, dst_h in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
            try:
                lo, hi, base = int(a_h, 16), int(b_h, 16), int(dst_h, 16)
                for idx in range(min(512, hi - lo + 1)):
                    cm[f"{lo + idx:04X}"] = chr(base + idx)
            except Exception:
                pass
    return cm


def _decode_pdf_literal(raw: bytes) -> str:
    s_unesc = (
        raw.replace(rb"\(", b"(")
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
    return re.sub(r"[\x00-\x1f]+", " ", txt)


def _decode_pdf_hex(hex_bytes: bytes, cmap: Mapping[str, str]) -> str:
    hx = hex_bytes.decode("ascii", errors="ignore").upper()
    if not hx:
        return ""
    if cmap:
        if len(hx) % 4 == 0:
            return "".join(cmap.get(hx[i : i + 4], "") for i in range(0, len(hx), 4))
        if len(hx) % 2 == 0:
            return "".join(cmap.get(hx[i : i + 2].zfill(4), "") for i in range(0, len(hx), 2))
    try:
        return bytes.fromhex(hx).decode("cp1250", errors="ignore")
    except Exception:
        return ""


def _extract_pdf_text_stdlib(pdf_bytes: bytes) -> str:
    """Stdlib-only text extractor for TAURON PDFs (supports both literal strings and CID ToUnicode CMaps)."""
    if not pdf_bytes or not pdf_bytes.lstrip().startswith(b"%PDF"):
        return ""

    # 1. Index PDF objects so we can bind `/Fxx` fonts -> `/ToUnicode` CMap streams
    obj_bodies: dict[int, bytes] = {}
    for om in re.finditer(rb"(\d+)\s+0\s+obj\b(.*?)endobj", pdf_bytes, re.S):
        try:
            obj_bodies[int(om.group(1))] = om.group(2)
        except Exception:
            pass

    cmap_cache: dict[int, dict[str, str]] = {}

    def _get_cmap(oid: int) -> dict[str, str]:
        if oid in cmap_cache:
            return cmap_cache[oid]
        body = obj_bodies.get(oid, b"")
        sm = re.search(rb"stream\r?\n(.*?)endstream", body, re.S)
        cm: dict[str, str] = {}
        if sm:
            dec = _decompress_pdf_stream(sm.group(1)) or sm.group(1)
            cm = _parse_tounicode_cmap(dec)
        cmap_cache[oid] = cm
        return cm

    font_to_cmap: dict[str, dict[str, str]] = {}
    for body in obj_bodies.values():
        if b"/Font" not in body and b" 0 R" not in body:
            continue
        for fm in re.finditer(rb"/(F[A-Za-z0-9_]*)\s+(\d+)\s+0\s+R", body):
            fname = fm.group(1).decode("latin1", errors="ignore")
            fobj = obj_bodies.get(int(fm.group(2)), b"")
            tu = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", fobj)
            if tu:
                cm = _get_cmap(int(tu.group(1)))
                if cm:
                    font_to_cmap[fname] = cm

    # 2. Collect content streams (decompressed FlateDecode + raw uncompressed text streams)
    content_streams: list[bytes] = []
    fallback_cmaps: list[dict[str, str]] = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.S):
        payload = m.group(1)
        dec = _decompress_pdf_stream(payload)
        buf = dec if dec is not None else payload
        if b"beginbfchar" in buf or b"beginbfrange" in buf:
            cm = _parse_tounicode_cmap(buf)
            if cm:
                fallback_cmaps.append(cm)
            continue
        # Skip binary image / TrueType font / ICC profile payloads
        head = buf[:96]
        if b"\xff\xd8\xff" in head or b"OS/2" in head or b"lcms" in head or b"IHDR" in head:
            continue
        if b"BT" in buf and b"ET" in buf:
            content_streams.append(buf)
        elif dec is not None and b"Tj" in buf:
            content_streams.append(buf)

    # Support minimal synthetic unit-test PDFs that place plain `(...)` inside a stream without BT/ET
    if not content_streams:
        for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.S):
            dec = _decompress_pdf_stream(m.group(1))
            if dec and b"(" in dec and b")" in dec:
                content_streams.append(dec)

    default_cmap = fallback_cmaps[0] if fallback_cmaps else (next(iter(font_to_cmap.values())) if font_to_cmap else {})
    lines_out: list[str] = []
    op_re = re.compile(
        rb"/(F[A-Za-z0-9_]*)\s+[\d.]+\s+Tf"
        rb"|\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj"
        rb"|<([0-9A-Fa-f]+)>\s*Tj"
        rb"|\[([^\]]+)\]\s*TJ"
    )
    arr_re = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)|<([0-9A-Fa-f]+)>")

    for stream_buf in content_streams:
        blocks = [bm.group(1) for bm in re.finditer(rb"BT(.*?)ET", stream_buf, re.S)]
        if not blocks:
            # Minimal fallback for synthetic PDFs without BT..ET wrappers
            toks = [_decode_pdf_literal(sm.group(1)).strip() for sm in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", stream_buf)]
            joined = " ".join(t for t in toks if t).strip()
            if joined:
                lines_out.append(joined)
            continue
        for blk in blocks:
            cur_font = ""
            toks: list[str] = []
            for om in op_re.finditer(blk):
                if om.group(1) is not None:
                    cur_font = om.group(1).decode("latin1", errors="ignore")
                elif om.group(2) is not None:
                    t = _decode_pdf_literal(om.group(2)).strip()
                    if t:
                        toks.append(t)
                elif om.group(3) is not None:
                    cm = font_to_cmap.get(cur_font, default_cmap)
                    t = _decode_pdf_hex(om.group(3), cm).strip()
                    if t:
                        toks.append(t)
                elif om.group(4) is not None:
                    cm = font_to_cmap.get(cur_font, default_cmap)
                    parts: list[str] = []
                    for pm in arr_re.finditer(om.group(4)):
                        if pm.group(1) is not None:
                            parts.append(_decode_pdf_literal(pm.group(1)))
                        elif pm.group(2) is not None:
                            parts.append(_decode_pdf_hex(pm.group(2), cm))
                    t = "".join(parts).strip()
                    if t:
                        toks.append(t)
            line = " ".join(toks).strip()
            if line:
                lines_out.append(line)

    return "\n".join(lines_out)


_DATE_TOK = r"(\d{2}[.\-/]\d{2}[.\-/]\d{4}|\d{4}-\d{2}-\d{2})"
_AMT_TOK = r"((?:0|[1-9]\d{0,2}(?:[\s\xa0]\d{3})+|[1-9]\d*),\d{2})"
# Strict Polish grouped integer/decimal for kWh (NEVER greedily merges adjacent table numbers or years!)
_KWH_INT_TOK = r"((?:0|[1-9]\d{0,2}(?:[\s\xa0]\d{3})+|[1-9]\d*)(?![\d.,]))"
_KWH_NUM_TOK = r"((?:0|[1-9]\d{0,2}(?:[\s\xa0]\d{3})+|[1-9]\d*)(?:[.,]\d{1,3})?)"

_PDF_PERIOD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"(?:okres\s+rozliczeniow\w*|rozliczenie\s+za\s+okres|za\s+okres|okres\s+fakturowan\w*|"
        rf"podsumowanie\s+zu.{{0,6}}ycia[^\n]{{0,40}}?)\s*(?:od|:)?\s*{_DATE_TOK}\s*(?:do|[-–—])\s*{_DATE_TOK}",
        re.IGNORECASE,
    ),
    re.compile(r"\bod\s+(\d{2}[.\-/]\d{2}[.\-/]\d{4})\s+do\s+(\d{2}[.\-/]\d{2}[.\-/]\d{4})\b", re.IGNORECASE),
)

_PDF_NEXT_FORECAST_PERIOD_RE = re.compile(
    rf"(?:prognozy\s+na\s+okres|przewidywane\s+nale.{{1,6}}no.{{1,6}}ci\s+na\s+okres)\s*(?:od|:)?\s*"
    rf"{_DATE_TOK}\s*(?:do|[-–—])\s*{_DATE_TOK}",
    re.IGNORECASE,
)

_PDF_CYCLE_MONTHS_RE = re.compile(r"co\s+(\d{1,2})\s+miesi", re.IGNORECASE)

_PDF_ACTUAL_KWH_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 2026 summary page: "Twoje zużycie Odczyt Zdalny z dnia 14.07.2026 2 371 kWh" (anchor after date if present)
    re.compile(rf"twoje\s+zu.{{0,8}}ycie[^\n]{{0,70}}?(?:z\s+dnia\s+\d{{2}}[.\-/]\d{{2}}[.\-/]\d{{4}}\s+|:\s*){_KWH_NUM_TOK}\s*kWh\b", re.IGNORECASE),
    re.compile(rf"twoje\s+zu.{{0,8}}ycie[^\n]{{0,45}}?(?<!\d){_KWH_NUM_TOK}\s*kWh\b", re.IGNORECASE),
    # 2026 page 2 breakdown: "1. Sprzedaż energii elektrycznej 2 371 1 169,98 23 269,10 1 439,08"
    re.compile(rf"1\.\s*sprzeda.{{0,8}}\s+energii\s+elektrycznej\s+{_KWH_INT_TOK}\s+{_AMT_TOK}\s+23\b", re.IGNORECASE),
    # 2024/2025 page 1 table: "1. Sprzedaży energii elektrycznej 1 029,20 23 236,71 1 265,91 2038"
    re.compile(
        rf"1\.\s*sprzeda.{{0,8}}\s+energii\s+elektrycznej\s+{_AMT_TOK}\s+23\s+{_AMT_TOK}\s+{_AMT_TOK}\s+{_KWH_INT_TOK}",
        re.IGNORECASE,
    ),
    # 2024/2025 PPE totals table: "Ogółem: 1 698,43 390,64 2 089,07 2038"
    re.compile(
        rf"og.{{1,4}}em\s*:?\s+{_AMT_TOK}\s+{_AMT_TOK}\s+{_AMT_TOK}\s+{_KWH_INT_TOK}",
        re.IGNORECASE,
    ),
    # Generic fallback (synthetic / non-standard PDFs)
    re.compile(
        rf"(?:razem\s+zu[zż]ycie|zu[zż]ycie\s+(?:energii|całkowite|w\s+okresie)|energia\s+czynna\s+pobrana)[^0-9]{{0,40}}{_KWH_NUM_TOK}\s*kWh\b",
        re.IGNORECASE,
    ),
    re.compile(rf"(?<!\d){_KWH_NUM_TOK}\s*kWh\b", re.IGNORECASE),
)

_PDF_RESULT_COST_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Page 1 summary: "3. Wynik rozliczenia (1+2) 2 450,20 zł"
    re.compile(rf"3\.\s*wynik\s+rozliczenia\s*\(\s*1\s*\+\s*2\s*\)\s*{_AMT_TOK}\s*z[łlø]", re.IGNORECASE),
    # Page 2 / 2025 breakdown table: "3. Wynik rozliczenia ( 1 + 2 ) 1 992,05 23 458,15 2 450,20"
    re.compile(
        rf"3\.\s*wynik\s+rozliczenia\s*\(\s*1\s*\+\s*2\s*\)\s+{_AMT_TOK}\s+(?:23\s+)?{_AMT_TOK}\s+{_AMT_TOK}",
        re.IGNORECASE,
    ),
)

_PDF_ENERGY_COST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"1\.\s*sprzeda.{{0,8}}\s+energii\s+elektrycznej\s+{_AMT_TOK}\s*z[łlø]", re.IGNORECASE),
    re.compile(
        rf"1\.\s*sprzeda.{{0,8}}\s+energii\s+elektrycznej\s+(?:{_KWH_INT_TOK}\s+)?{_AMT_TOK}\s+23\s+{_AMT_TOK}\s+{_AMT_TOK}",
        re.IGNORECASE,
    ),
)

_PDF_DIST_COST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"2\.\s*(?:dystrybucja\s+energii\s+elektrycznej|.{{0,4}}wiadczonych\s+us.{{1,4}}ug\s+dystrybucji)\s+{_AMT_TOK}\s*z[łlø]",
        re.IGNORECASE,
    ),
    re.compile(
        rf"2\.\s*(?:dystrybucja\s+energii\s+elektrycznej|.{{0,4}}wiadczonych\s+us.{{1,4}}ug\s+dystrybucji)\s+(?:{_KWH_INT_TOK}\s+)?{_AMT_TOK}\s+23\s+{_AMT_TOK}\s+{_AMT_TOK}",
        re.IGNORECASE,
    ),
)

_PDF_PRIOR_FORECAST_PLN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"4\.\s*(?:warto\S*\s+)?prognoz\w*\s+z\s+poprzedniej\s+faktury\s*[-–—]?\s*{_AMT_TOK}\s*z[łlø]", re.IGNORECASE),
    re.compile(
        rf"4\.\s*(?:warto\S*\s+)?prognoz\w*\s+z\s+poprzedniej\s+faktury\s+(?:-{_KWH_INT_TOK}\s+)?-?{_AMT_TOK}\s+x\s+-?{_AMT_TOK}\s+-?{_AMT_TOK}",
        re.IGNORECASE,
    ),
)

_PDF_PRIOR_FORECAST_KWH_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 2026 table: "4. Prognoza z poprzedniej faktury -2 294 -1 994,77 x -458,80 -2 453,57"
    re.compile(
        rf"4\.\s*(?:warto\S*\s+)?prognoz\w*\s+z\s+poprzedniej\s+faktury\s+-{_KWH_INT_TOK}\s+-{_AMT_TOK}",
        re.IGNORECASE,
    ),
    # 2025 table: "4. Wartość prognozy z poprzedniej faktury -1 448,15 x -333,11 -1 781,26 -1739"
    re.compile(
        rf"4\.\s*(?:warto\S*\s+)?prognoz\w*\s+z\s+poprzedniej\s+faktury\s+-{_AMT_TOK}\s+x\s+-{_AMT_TOK}\s+-{_AMT_TOK}\s+-{_KWH_INT_TOK}",
        re.IGNORECASE,
    ),
)

_PDF_OVERPAYMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"nadp.{{1,4}}ata\s*\(\s*3\s*\+\s*4\s*\)\s*-?{_AMT_TOK}\s*z[łlø]", re.IGNORECASE),
    re.compile(rf"nadp.{{1,4}}ata\s*\(\s*3\s*\+\s*4\s*\)\s*-?{_AMT_TOK}\s+(?:23\s+)?-?{_AMT_TOK}\s+-?{_AMT_TOK}", re.IGNORECASE),
    re.compile(rf"nadp.{{1,4}}ata\s*\(\s*3\s*\+\s*4\s*\)\s*-?{_AMT_TOK}(?!\s+\d)", re.IGNORECASE),
)
_PDF_UNDERPAYMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"(?:niedop.{{1,4}}ata|do\s+zap.{{1,4}}aty)\s*\(\s*3\s*\+\s*4\s*\)\s*{_AMT_TOK}\s*z[łlø]", re.IGNORECASE),
    re.compile(rf"(?:niedop.{{1,4}}ata|do\s+zap.{{1,4}}aty)\s*\(\s*3\s*\+\s*4\s*\)\s+{_AMT_TOK}\s+(?:23\s+)?{_AMT_TOK}\s+{_AMT_TOK}", re.IGNORECASE),
    re.compile(rf"do\s+zap.{{1,4}}aty\s*:\s*{_AMT_TOK}\s*z[łlø]", re.IGNORECASE),
)

# Exact per-installment schedule row in 2024/2025/2026 TAURON PDFs:
#   "E/TM2/5728878/25/1 15/07/2025 - 31/08/2025 529 449,43 x 103,38 552,81 ..."
_PDF_SCHEDULE_ROW_RE = re.compile(
    rf"\b([A-Z]/[A-Z0-9]+/[A-Z0-9]+(?:/\d{{2,4}})?/\d{{2}}/\d{{1,2}})\s+{_DATE_TOK}\s*[-–—]\s*{_DATE_TOK}\s+{_KWH_INT_TOK}\s+{_AMT_TOK}"
)

_PDF_PPE_RE = re.compile(r"\b(590\d{15}|PL[A-Z0-9]{14,28})\b")
_PDF_PPE_ADDR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"adres\s+punktu\s+poboru\s*:\s*([^\n]{5,95}?)(?=\s+(?:rozliczenie|grupa|moc|nazwa|nr\s+punktu)|$)", re.IGNORECASE),
    re.compile(r"punkt\s+poboru\s+energii\s*:\s*590\d{15}\s*\|\s*([^\n]{5,95})", re.IGNORECASE),
)
_PDF_SALE_DATE_RE = re.compile(
    rf"data\s+sprzeda.{{1,4}}y\s*:?\s*{_DATE_TOK}",
    re.IGNORECASE,
)
_PDF_NO_PAYMENT_RE = re.compile(
    r"nie\s+wymaga\s+p.{1,4}atno|dokumenty\s+rozliczone\s+w\s+ca.{1,4}o",
    re.IGNORECASE,
)


def _clean_tauron_pdf_text(val: str) -> str:
    # Fix TAURON custom font glyphs for Ł/ł when WinAnsi/cp1250 decoded
    s = val.replace("č", "Ł").replace("è", "Ł").replace("ø", "ł").replace("ř", "ł")
    return re.sub(r"\s+", " ", s).strip(" |,-")


def extract_invoice_details_from_pdf_bytes(pdf_bytes: bytes) -> dict[str, Any]:
    """Extract structured billing period, reconciled actual 6m kWh & PLN, PPE, and forecast schedule from a TAURON PDF."""
    txt = _extract_pdf_text_stdlib(pdf_bytes)
    if not txt:
        return {}
    # Flatten repeated spaces inside lines while keeping line boundaries
    norm_txt = re.sub(r"[ \t\xa0]+", " ", txt)
    out: dict[str, Any] = {}

    if _PDF_NO_PAYMENT_RE.search(norm_txt):
        out["no_payment_required"] = True

    for pat in _PDF_PERIOD_PATTERNS:
        m = pat.search(norm_txt)
        if m:
            d1 = parse_tauron_date(m.group(1))
            d2 = parse_tauron_date(m.group(2))
            if d1 and d2 and abs((d2 - d1).days) <= 400:
                out["period_start"], out["period_end"] = (d1, d2) if d1 <= d2 else (d2, d1)
                break

    m_nf = _PDF_NEXT_FORECAST_PERIOD_RE.search(norm_txt)
    if m_nf:
        nf1 = parse_tauron_date(m_nf.group(1))
        nf2 = parse_tauron_date(m_nf.group(2))
        if nf1 and nf2 and abs((nf2 - nf1).days) <= 400:
            out["next_forecast_period_start"], out["next_forecast_period_end"] = (nf1, nf2) if nf1 <= nf2 else (nf2, nf1)

    m_cyc = _PDF_CYCLE_MONTHS_RE.search(norm_txt)
    if m_cyc:
        try:
            cm = int(m_cyc.group(1))
            if 1 <= cm <= 12:
                out["billing_cycle_months"] = cm
        except ValueError:
            pass
    elif out.get("period_start") and out.get("period_end"):
        span_d = (out["period_end"] - out["period_start"]).days + 1
        if 150 <= span_d <= 215:
            out["billing_cycle_months"] = 6
        elif 50 <= span_d <= 70:
            out["billing_cycle_months"] = 2
        elif 330 <= span_d <= 380:
            out["billing_cycle_months"] = 12
        elif 25 <= span_d <= 40:
            out["billing_cycle_months"] = 1

    # Actual metered consumption (strictly prefers summary/totals over partial sub-period lines!)
    for idx, pat in enumerate(_PDF_ACTUAL_KWH_PATTERNS):
        matches = list(pat.finditer(norm_txt))
        if not matches:
            continue
        vals: list[Decimal] = []
        for m in matches:
            # Patterns 3 & 4 place the kWh group LAST (after 3 amount groups); patterns 0,1,2,5,6 place it in group 1
            raw_g = m.group(m.lastindex or 1) if idx in (3, 4) else m.group(1)
            v = parse_tauron_decimal(raw_g)
            if v is not None and Decimal("0") <= v <= Decimal("100000"):
                if v > Decimal("0") or idx <= 4:
                    vals.append(v)
        if vals:
            chosen = vals[0] if idx <= 5 else max(vals)
            out["settlement_actual_kwh"] = chosen
            out["wear_kwh"] = chosen
            break

    for pat in _PDF_ENERGY_COST_PATTERNS:
        m = pat.search(norm_txt)
        if m:
            v = parse_tauron_decimal(m.group(m.lastindex or 1))
            if v is not None and v >= Decimal("0"):
                out["settlement_energy_cost_pln"] = v.quantize(Decimal("0.01"))
                break

    for pat in _PDF_DIST_COST_PATTERNS:
        m = pat.search(norm_txt)
        if m:
            v = parse_tauron_decimal(m.group(m.lastindex or 1))
            if v is not None and v >= Decimal("0"):
                out["settlement_distribution_cost_pln"] = v.quantize(Decimal("0.01"))
                break

    for pat in _PDF_RESULT_COST_PATTERNS:
        m = pat.search(norm_txt)
        if m:
            v = parse_tauron_decimal(m.group(m.lastindex or 1))
            if v is not None and v >= Decimal("0"):
                out["settlement_actual_cost_pln"] = v.quantize(Decimal("0.01"))
                break
    if "settlement_actual_cost_pln" not in out and "settlement_energy_cost_pln" in out and "settlement_distribution_cost_pln" in out:
        out["settlement_actual_cost_pln"] = (out["settlement_energy_cost_pln"] + out["settlement_distribution_cost_pln"]).quantize(Decimal("0.01"))

    for pat in _PDF_PRIOR_FORECAST_PLN_PATTERNS:
        m = pat.search(norm_txt)
        if m:
            v = parse_tauron_decimal(m.group(m.lastindex or 1))
            if v is not None and v >= Decimal("0"):
                out["settlement_prior_forecast_pln"] = abs(v).quantize(Decimal("0.01"))
                break

    for idx_pk, pat in enumerate(_PDF_PRIOR_FORECAST_KWH_PATTERNS):
        m = pat.search(norm_txt)
        if m:
            raw_pk = m.group(1) if idx_pk == 0 else m.group(m.lastindex or 1)
            v = parse_tauron_decimal(raw_pk)
            if v is not None and v >= Decimal("0"):
                out["settlement_prior_forecast_kwh"] = abs(v)
                break

    for pat in _PDF_OVERPAYMENT_PATTERNS:
        m_ov = pat.search(norm_txt)
        if m_ov:
            v = parse_tauron_decimal(m_ov.group(m_ov.lastindex or 1))
            if v is not None:
                out["settlement_balance_pln"] = (-abs(v)).quantize(Decimal("0.01"))
                break
    if "settlement_balance_pln" not in out:
        for pat in _PDF_UNDERPAYMENT_PATTERNS:
            m_un = pat.search(norm_txt)
            if m_un:
                v = parse_tauron_decimal(m_un.group(m_un.lastindex or 1))
                if v is not None:
                    out["settlement_balance_pln"] = abs(v).quantize(Decimal("0.01"))
                    break

    # Per-installment forecast schedule periods (e.g. E/TM2/5728878/25/1 -> 2025-07-15..2025-08-31)
    sched: dict[str, dict[str, Any]] = {}
    for sm in _PDF_SCHEDULE_ROW_RE.finditer(norm_txt):
        sig_k = sm.group(1).strip()
        fd1 = parse_tauron_date(sm.group(2))
        fd2 = parse_tauron_date(sm.group(3))
        fkwh = parse_tauron_decimal(sm.group(4))
        if sig_k and fd1 and fd2 and sig_k not in sched:
            p1, p2 = (fd1, fd2) if fd1 <= fd2 else (fd2, fd1)
            sched[sig_k] = {
                "period_start": p1,
                "period_end": p2,
                "wear_kwh": fkwh,
            }
    if sched:
        out["forecast_schedule"] = sched

    m_ppe = _PDF_PPE_RE.search(norm_txt)
    if m_ppe:
        out["ppe_number"] = m_ppe.group(1)

    for apat in _PDF_PPE_ADDR_PATTERNS:
        ma = apat.search(norm_txt)
        if ma:
            addr = _clean_tauron_pdf_text(ma.group(1))
            if len(addr) >= 5:
                out["ppe_address"] = addr[:120]
                break

    m_sale = _PDF_SALE_DATE_RE.search(norm_txt)
    if m_sale:
        sd = parse_tauron_date(m_sale.group(1))
        if sd:
            out["sell_date"] = sd
    return out


def split_tauron_bundle_signature(signature: str) -> tuple[str, int | None]:
    """Split a TAURON document signature into `(bundle_number, installment_index_or_None)`.

    Examples:
      - `'E/TM2/UG214823/0003/26/2'` -> `('E/TM2/UG214823/0003/26', 2)`
      - `'E/TM2/5728878/25/1'`       -> `('E/TM2/5728878/25', 1)`
      - `'E/TM2/UG214823/0003/26'`   -> `('E/TM2/UG214823/0003/26', None)`
      - `'TM2NUG214823/001'`         -> `('TM2NUG214823/001', None)`
    """
    sig = (signature or "").strip()
    if not sig:
        return "", None
    # TAURON forecast installments append `/<1..12>` after the `/YY` year token on `E/...` invoice numbers
    m = re.match(r"^([A-Za-z]/[^/\s]+(?:/[^/\s]+)+/\d{2})/(\d{1,2})$", sig)
    if m:
        idx = int(m.group(2))
        if 1 <= idx <= 12:
            return m.group(1), idx
    return sig, None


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
    """Normalized Mój TAURON electricity invoice / settlement / forecast installment."""

    doc_id: str
    number: str
    doc_type: str
    doc_kind: str = ""
    customer_number: str = ""
    system: str = ""
    sod_id: str = ""
    ppe_number: str = ""
    ppe_address: str = ""
    gross_amount: Decimal | None = None
    net_amount: Decimal | None = None
    amount_to_pay: Decimal | None = None
    status: str = ""
    is_paid: bool = False
    is_correction: bool = False
    is_forecast: bool = False
    is_interest_note: bool = False
    is_credit_note: bool = False
    is_zero_net_adjustment: bool = False
    billing_role: str = "settlement"  # 'settlement' | 'forecast' | 'correction' | 'interest_note' | 'zero_net_adjustment'
    billing_cycle_months: int | None = None
    bundle_number: str = ""
    installment_index: int | None = None
    installments_total: int | None = None
    issue_date: dt.date | None = None
    sell_date: dt.date | None = None
    due_date: dt.date | None = None
    paid_date: dt.date | None = None
    period_start: dt.date | None = None
    period_end: dt.date | None = None
    wear_kwh: Decimal | None = None
    # Semi-annual reconciliation metadata (populated on `billing_role == 'settlement'`)
    settlement_actual_kwh: Decimal | None = None
    settlement_actual_cost_pln: Decimal | None = None
    settlement_energy_cost_pln: Decimal | None = None
    settlement_distribution_cost_pln: Decimal | None = None
    settlement_prior_forecast_pln: Decimal | None = None
    settlement_prior_forecast_kwh: Decimal | None = None
    settlement_balance_pln: Decimal | None = None
    next_forecast_period_start: dt.date | None = None
    next_forecast_period_end: dt.date | None = None
    next_forecast_total_pln: Decimal | None = None
    next_forecast_total_kwh: Decimal | None = None
    download_url: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def signed_amount(self) -> Decimal:
        """Signed gross amount (negative for overpayment / credit note, positive for payable invoices)."""
        if self.gross_amount is not None and self.gross_amount != Decimal("0.00"):
            return self.gross_amount.quantize(Decimal("0.01"))
        if self.amount_to_pay is not None and self.amount_to_pay != Decimal("0.00"):
            return self.amount_to_pay.quantize(Decimal("0.01"))
        if self.net_amount is not None and self.net_amount != Decimal("0.00"):
            return self.net_amount.quantize(Decimal("0.01"))
        return Decimal("0.00")

    @property
    def effective_amount(self) -> Decimal:
        """Signed payable/credited amount (backwards-compatible positive for bills, negative for overpayments)."""
        return self.signed_amount

    @property
    def settlement_balance_type(self) -> str | None:
        if self.billing_role != "settlement":
            return None
        bal = self.settlement_balance_pln if self.settlement_balance_pln is not None else self.signed_amount
        if bal < Decimal("0.00"):
            return "overpayment"
        if bal > Decimal("0.00"):
            return "underpayment"
        return "balanced"

    @property
    def attributed_period_date(self) -> dt.date | None:
        """Dominant consumption month date for period-based analytics."""
        if self.is_forecast:
            if self.period_start and self.period_end:
                return compute_attributed_period_date(self.period_start, self.period_end, fallback_date=self.due_date or self.issue_date)
            return self.due_date or self.issue_date
        fb = self.sell_date or self.issue_date or self.due_date
        return compute_attributed_period_date(self.period_start, self.period_end, fallback_date=fb)

    @property
    def cashflow_date(self) -> dt.date | None:
        """Cash-flow date for Opłaty / Budget.

        - Semi-annual settlements & forecast installments use `due_date` (exact payment schedule date).
        - Regular single-month invoices (span <= 45d, non-forecast) keep `attributed_period_date`.
        """
        if self.is_forecast:
            return self.due_date or self.period_end or self.issue_date
        if self.billing_role == "settlement":
            is_multi_month = bool(
                (self.billing_cycle_months or 0) >= 2
                or self.settlement_actual_cost_pln is not None
                or self.installments_total
                or (self.period_start and self.period_end and (self.period_end - self.period_start).days > 45)
            )
            if is_multi_month:
                return self.due_date or self.issue_date or self.period_end
            return self.attributed_period_date or self.due_date or self.issue_date
        return self.due_date or self.issue_date or self.attributed_period_date

    @property
    def effective_date(self) -> dt.date | None:
        return self.attributed_period_date

    @property
    def kind_label(self) -> str:
        if self.is_zero_net_adjustment or self.billing_role == "zero_net_adjustment":
            return "Nota techniczna (0 zł)"
        if self.is_interest_note:
            return "Nota odsetkowa"
        if self.billing_role == "forecast" or self.is_forecast:
            if self.installment_index and self.installments_total:
                return f"Prognoza {self.installment_index}/{self.installments_total}"
            if self.installment_index:
                return f"Prognoza #{self.installment_index}"
            return "Prognoza"
        if self.billing_role == "settlement":
            bt = self.settlement_balance_type
            if bt == "overpayment":
                return "Rozliczenie (nadpłata)"
            if bt == "underpayment":
                return "Rozliczenie (niedopłata)"
            return "Rozliczenie półroczne" if (self.billing_cycle_months or 0) == 6 else "Rozliczenie"
        if self.is_credit_note:
            return "Korekta / nadpłata"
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
        ppe_address: str = "",
        sell_date: dt.date | None = None,
        paid_date: dt.date | None = None,
        billing_role: str | None = None,
        billing_cycle_months: int | None = None,
        installments_total: int | None = None,
        is_zero_net_adjustment: bool | None = None,
        settlement_actual_kwh: Decimal | None = None,
        settlement_actual_cost_pln: Decimal | None = None,
        settlement_energy_cost_pln: Decimal | None = None,
        settlement_distribution_cost_pln: Decimal | None = None,
        settlement_prior_forecast_pln: Decimal | None = None,
        settlement_prior_forecast_kwh: Decimal | None = None,
        settlement_balance_pln: Decimal | None = None,
        next_forecast_period_start: dt.date | None = None,
        next_forecast_period_end: dt.date | None = None,
        next_forecast_total_pln: Decimal | None = None,
        next_forecast_total_kwh: Decimal | None = None,
        force_period: bool = False,
        force_kwh: bool = False,
    ) -> "MojTauronInvoice":
        eff_role = billing_role if billing_role is not None else self.billing_role
        eff_zero = is_zero_net_adjustment if is_zero_net_adjustment is not None else self.is_zero_net_adjustment
        eff_p_start = period_start if (force_period and period_start is not None) else (self.period_start or period_start)
        eff_p_end = period_end if (force_period and period_end is not None) else (self.period_end or period_end)
        eff_kwh = (
            wear_kwh
            if (force_kwh and wear_kwh is not None)
            else (self.wear_kwh if (self.wear_kwh is not None and self.wear_kwh > 0) else wear_kwh)
        )
        return replace(
            self,
            period_start=eff_p_start,
            period_end=eff_p_end,
            wear_kwh=eff_kwh,
            ppe_number=self.ppe_number or ppe_number,
            ppe_address=self.ppe_address or ppe_address,
            sell_date=self.sell_date or sell_date,
            paid_date=self.paid_date or paid_date,
            billing_role=eff_role,
            is_forecast=(eff_role == "forecast"),
            is_zero_net_adjustment=eff_zero,
            billing_cycle_months=self.billing_cycle_months or billing_cycle_months,
            installments_total=installments_total if installments_total is not None else self.installments_total,
            settlement_actual_kwh=settlement_actual_kwh if settlement_actual_kwh is not None else self.settlement_actual_kwh,
            settlement_actual_cost_pln=settlement_actual_cost_pln if settlement_actual_cost_pln is not None else self.settlement_actual_cost_pln,
            settlement_energy_cost_pln=settlement_energy_cost_pln if settlement_energy_cost_pln is not None else self.settlement_energy_cost_pln,
            settlement_distribution_cost_pln=settlement_distribution_cost_pln if settlement_distribution_cost_pln is not None else self.settlement_distribution_cost_pln,
            settlement_prior_forecast_pln=settlement_prior_forecast_pln if settlement_prior_forecast_pln is not None else self.settlement_prior_forecast_pln,
            settlement_prior_forecast_kwh=settlement_prior_forecast_kwh if settlement_prior_forecast_kwh is not None else self.settlement_prior_forecast_kwh,
            settlement_balance_pln=settlement_balance_pln if settlement_balance_pln is not None else self.settlement_balance_pln,
            next_forecast_period_start=next_forecast_period_start if next_forecast_period_start is not None else self.next_forecast_period_start,
            next_forecast_period_end=next_forecast_period_end if next_forecast_period_end is not None else self.next_forecast_period_end,
            next_forecast_total_pln=next_forecast_total_pln if next_forecast_total_pln is not None else self.next_forecast_total_pln,
            next_forecast_total_kwh=next_forecast_total_kwh if next_forecast_total_kwh is not None else self.next_forecast_total_kwh,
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
        doc_kind = str(raw.get("DocKindValue") or raw.get("DocKind") or raw.get("Kind") or "").strip()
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
        dt_up = doc_type.upper()

        bundle_no, inst_idx = split_tauron_bundle_signature(doc_sig)

        is_correction = bool(raw.get("IsDocumentCorrection")) or dt_up in ("FK", "NB") or ("korekt" in dt_fold)
        is_interest = ("odsetk" in dt_fold) or ("nota" in dt_fold and dt_up != "NB" and (gross is not None and abs(gross) < Decimal("20.00"))) or doc_sig.upper().startswith("NO/")
        is_forecast = (
            (inst_idx is not None and not is_correction and not is_interest and dt_up in ("FV", "FP", "PROGNOZA", ""))
            or any(tok in dt_fold for tok in ("prognoz", "szacunk", "zalicz"))
        )
        is_credit = (gross is not None and gross < Decimal("0")) or ("nadplat" in st_fold)

        if is_interest:
            billing_role = "interest_note"
        elif is_correction:
            billing_role = "correction"
        elif is_forecast:
            billing_role = "forecast"
        else:
            billing_role = "settlement"

        if any(tok in st_fold for tok in ("nieoplac", "niezaplac", "do zaplat", "po terminie", "zalegl", "unpaid", "oczekuj", "czesc")):
            is_paid = False
        elif any(tok in st_fold for tok in ("oplacon", "zaplac", "rozliczon", "uregulow", "paid", "nadplat")):
            is_paid = True
        elif to_pay is not None and gross is not None and gross > Decimal("0") and to_pay == Decimal("0"):
            is_paid = True
        else:
            is_paid = False

        issue_d = parse_tauron_date(raw.get("IssueDate") or raw.get("IssueDateFormatted") or raw.get("DateOfIssue") or raw.get("CreateDate"))
        sell_d = parse_tauron_date(raw.get("SaleDate") or raw.get("SellDate") or raw.get("DateOfSale"))
        due_d = parse_tauron_date(raw.get("PaymentDate") or raw.get("PaymentDateFormatted") or raw.get("DueDate") or raw.get("PayingDeadlineDate"))
        paid_d = parse_tauron_date(raw.get("PaidDate") or raw.get("DateOfPayment") or raw.get("PaymentRealizationDate"))
        p_start = parse_tauron_date(raw.get("PeriodFrom") or raw.get("DateFrom") or raw.get("StartDate") or raw.get("BillingPeriodFrom"))
        p_end = parse_tauron_date(raw.get("PeriodTo") or raw.get("DateTo") or raw.get("EndDate") or raw.get("BillingPeriodTo"))

        # TAURON live GetDocuments JSON uses `ConsumeEnergy`!
        raw_kwh = None
        for kk in ("ConsumeEnergy", "WearKwh", "ConsumptionKwh", "Consumption"):
            if raw.get(kk) is not None and raw.get(kk) != "":
                raw_kwh = raw.get(kk)
                break
        wear_kwh = parse_tauron_decimal(raw_kwh)
        if wear_kwh is not None and wear_kwh == Decimal("0") and billing_role in ("correction", "interest_note"):
            wear_kwh = None

        # Discover PDF download URL from template key or known URL keys
        dl_url = ""
        cand_keys = ([download_key] if download_key else []) + [
            "Url",
            "DownloadUrl",
            "DocumentUrl",
            "PdfUrl",
            "FileUrl",
            "DownloadLink",
            "Link",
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
            billing_role=billing_role,
            bundle_number=bundle_no,
            installment_index=inst_idx,
            issue_date=issue_d,
            sell_date=sell_d,
            due_date=due_d,
            paid_date=paid_d,
            period_start=p_start,
            period_end=p_end,
            wear_kwh=wear_kwh,
            settlement_balance_pln=gross.quantize(Decimal("0.01")) if (billing_role == "settlement" and gross is not None) else None,
            download_url=dl_url,
            raw=dict(raw),
        )


def _month_end(d: dt.date) -> dt.date:
    return dt.date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def _infer_semi_annual_settled_period(issue_date: dt.date | None) -> tuple[dt.date | None, dt.date | None]:
    """Fallback 6-month settled period for Jan/Jul TAURON settlements when PDF dates are unavailable."""
    if issue_date is None:
        return None, None
    if issue_date.month in (1, 2):
        return dt.date(issue_date.year - 1, 7, 15), dt.date(issue_date.year, 1, 14)
    if issue_date.month in (7, 8):
        return dt.date(issue_date.year, 1, 15), dt.date(issue_date.year, 7, 14)
    return None, None


def _infer_forecast_installment_period(
    inv: MojTauronInvoice,
    *,
    is_first: bool,
    bundle_forecast_start: dt.date | None,
    bundle_forecast_end: dt.date | None,
    is_last: bool,
) -> tuple[dt.date | None, dt.date | None]:
    """Compute exact billing period for an individual TAURON forecast installment `/1..N`."""
    ref = inv.due_date
    if ref is None:
        return bundle_forecast_start, bundle_forecast_end
    m_first = dt.date(ref.year, ref.month, 1)
    m_last = _month_end(ref)
    if is_first:
        f_start = bundle_forecast_start if (bundle_forecast_start and bundle_forecast_start <= m_last) else m_first
        return f_start, m_last
    f_end = min(m_last, bundle_forecast_end) if (is_last and bundle_forecast_end and bundle_forecast_end >= m_first) else m_last
    return m_first, f_end


def reconcile_tauron_bundles(
    invoices: Sequence[MojTauronInvoice],
    *,
    pdf_details_by_bundle: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> list[MojTauronInvoice]:
    """Reconcile TAURON semi-annual settlement bundles + forecast installments + zero-net NB/FK pairs.

    For each `(customer_number, bundle_number)` bundle emitted twice a year (Jan & Jul):
    - Marks offsetting `NB` + `FK` pairs (same customer, same `issue_date`, sum == 0.00 or PDF `no_payment_required`)
      as `billing_role='zero_net_adjustment'`.
    - Attaches PDF-extracted 6-month metered `settlement_actual_kwh` & `settlement_actual_cost_pln` to the root
      settlement document (`billing_role='settlement'`) — and if the PDF wasn't parsed, reconstructs the exact
      6-month actuals from the previous bundle's forecasts + settlement delta (`prior_forecasts + delta`).
    - Assigns each forecast installment `/1..N` its OWN monthly/1.5-month forecast period (never the settled past
      6-month period!) and preserves its individual `ConsumeEnergy` forecast kWh.
    """
    pdf_map = pdf_details_by_bundle or {}
    invs = list(invoices)
    if not invs:
        return []

    # 1. Detect zero-net offsetting correction pairs (e.g. NB +125.34 & FK -125.34 on same customer & issue_date)
    zero_net_ids: set[str] = set()
    corr_buckets: dict[tuple[str, dt.date | None], list[MojTauronInvoice]] = {}
    for inv in invs:
        pdf_d = (
            pdf_map.get((inv.customer_number, inv.bundle_number))
            or pdf_map.get((inv.customer_number, inv.number))
            or pdf_map.get(inv.bundle_number)  # type: ignore[arg-type]
            or pdf_map.get(inv.number)  # type: ignore[arg-type]
            or {}
        )
        if pdf_d.get("no_payment_required"):
            zero_net_ids.add(inv.number)
        if inv.billing_role == "correction" or inv.doc_type.upper() in ("NB", "FK"):
            corr_buckets.setdefault((inv.customer_number, inv.issue_date), []).append(inv)

    for bucket in corr_buckets.values():
        if len(bucket) < 2:
            continue
        used: set[int] = set()
        for i in range(len(bucket)):
            if i in used:
                continue
            a = bucket[i]
            ga = a.signed_amount
            if ga == Decimal("0.00"):
                continue
            for j in range(i + 1, len(bucket)):
                if j in used:
                    continue
                b = bucket[j]
                gb = b.signed_amount
                if abs(ga + gb) <= Decimal("0.01") and (
                    {a.doc_type.upper(), b.doc_type.upper()} >= {"NB", "FK"}
                    or a.is_correction
                    or b.is_correction
                ):
                    zero_net_ids.add(a.number)
                    zero_net_ids.add(b.number)
                    used.add(i)
                    used.add(j)
                    break

    # 2. Group semi-annual bundles by `(customer_number, bundle_number)`
    bundles_by_customer: dict[str, dict[str, list[MojTauronInvoice]]] = {}
    passthrough: list[MojTauronInvoice] = []
    for inv in invs:
        if inv.number in zero_net_ids:
            passthrough.append(inv.with_enrichment(billing_role="zero_net_adjustment", is_zero_net_adjustment=True))
            continue
        if inv.billing_role in ("settlement", "forecast") and inv.bundle_number:
            bundles_by_customer.setdefault(inv.customer_number, {}).setdefault(inv.bundle_number, []).append(inv)
        else:
            passthrough.append(inv)

    reconciled: list[MojTauronInvoice] = list(passthrough)

    # 3. Process each customer's bundles chronologically so settlement N can reconstruct from bundle N-1 forecasts
    for cust, bmap in bundles_by_customer.items():
        def _bundle_sort_key(item: tuple[str, list[MojTauronInvoice]]) -> tuple[dt.date, str]:
            bno, docs = item
            dates = [d.issue_date or d.due_date or dt.date(1970, 1, 1) for d in docs]
            return (min(dates), bno)

        prev_bundle_forecast_pln: Decimal | None = None
        prev_bundle_forecast_kwh: Decimal | None = None
        prev_bundle_forecast_start: dt.date | None = None
        prev_bundle_forecast_end: dt.date | None = None

        for bno, docs in sorted(bmap.items(), key=_bundle_sort_key):
            pdf_d = pdf_map.get((cust, bno)) or pdf_map.get(bno) or {}  # type: ignore[arg-type]
            settlements = [d for d in docs if d.billing_role == "settlement"]
            forecasts = sorted(
                [d for d in docs if d.billing_role == "forecast"],
                key=lambda d: (d.installment_index or 99, d.due_date or dt.date.max, d.number),
            )
            fc_count = len(forecasts)
            fc_total_pln = sum((f.signed_amount for f in forecasts), Decimal("0.00")).quantize(Decimal("0.01")) if forecasts else None
            fc_kwh_vals = [f.wear_kwh for f in forecasts if f.wear_kwh is not None]
            fc_total_kwh = sum(fc_kwh_vals, Decimal("0")) if fc_kwh_vals else None

            pdf_ppe = str(pdf_d.get("ppe_number") or "").strip()
            pdf_addr = str(pdf_d.get("ppe_address") or "").strip()
            pdf_p_start = pdf_d.get("period_start")
            pdf_p_end = pdf_d.get("period_end")
            pdf_nf_start = pdf_d.get("next_forecast_period_start")
            pdf_nf_end = pdf_d.get("next_forecast_period_end")
            pdf_sched = pdf_d.get("forecast_schedule") if isinstance(pdf_d.get("forecast_schedule"), Mapping) else {}
            pdf_cycle = pdf_d.get("billing_cycle_months")

            # Infer settled 6-month period if PDF didn't supply it
            ref_issue = next((d.issue_date for d in docs if d.issue_date), None)
            if not (pdf_p_start and pdf_p_end) and (fc_count >= 2 or (settlements and settlements[0].issue_date)):
                if prev_bundle_forecast_start and ref_issue:
                    pdf_p_start = prev_bundle_forecast_start
                    pdf_p_end = dt.date(ref_issue.year, ref_issue.month, 14) if ref_issue.day >= 15 else (prev_bundle_forecast_end or ref_issue)
                else:
                    inf_s, inf_e = _infer_semi_annual_settled_period(ref_issue)
                    pdf_p_start = pdf_p_start or inf_s
                    pdf_p_end = pdf_p_end or inf_e

            # Infer next forecast window start/end if PDF didn't supply it
            if pdf_nf_start is None and pdf_p_end is not None and fc_count > 0:
                pdf_nf_start = pdf_p_end + dt.timedelta(days=1)
            elif pdf_nf_start is None and ref_issue is not None and fc_count > 0:
                pdf_nf_start = dt.date(ref_issue.year, ref_issue.month, 15) if ref_issue.month in (1, 7) else dt.date(ref_issue.year, ref_issue.month, 1)
            if pdf_nf_end is None and forecasts and forecasts[-1].due_date is not None:
                pdf_nf_end = _month_end(forecasts[-1].due_date)

            eff_cycle = pdf_cycle or (6 if (fc_count >= 4 or (pdf_p_start and pdf_p_end and 150 <= (pdf_p_end - pdf_p_start).days <= 215)) else None)

            # Enrich root settlement document(s)
            for sdoc in settlements:
                bal_pln = pdf_d.get("settlement_balance_pln")
                if bal_pln is None:
                    bal_pln = sdoc.signed_amount
                act_pln = pdf_d.get("settlement_actual_cost_pln")
                prior_pln = pdf_d.get("settlement_prior_forecast_pln")
                if prior_pln is None and act_pln is not None and bal_pln is not None:
                    cand_prior = (act_pln - bal_pln).quantize(Decimal("0.01"))
                    if cand_prior >= Decimal("0.00"):
                        prior_pln = cand_prior
                if prior_pln is None and prev_bundle_forecast_pln is not None:
                    prior_pln = prev_bundle_forecast_pln
                prior_kwh = pdf_d.get("settlement_prior_forecast_kwh")
                if prior_kwh is None and prev_bundle_forecast_kwh is not None:
                    prior_kwh = prev_bundle_forecast_kwh

                if act_pln is None and prior_pln is not None:
                    cand_act = (prior_pln + bal_pln).quantize(Decimal("0.01"))
                    if cand_act >= Decimal("0.00"):
                        act_pln = cand_act

                act_kwh = pdf_d.get("settlement_actual_kwh")
                if act_kwh is None and prior_kwh is not None and sdoc.wear_kwh is not None:
                    cand_kwh = prior_kwh + sdoc.wear_kwh
                    if cand_kwh >= Decimal("0"):
                        act_kwh = cand_kwh

                # If PDF had actual_kwh and API had delta kWh, keep `wear_kwh` as delta (or actual if API omitted it)
                # while storing full 6m actual in `settlement_actual_kwh`!
                eff_wear_kwh = sdoc.wear_kwh if sdoc.wear_kwh is not None else act_kwh
                reconciled.append(
                    sdoc.with_enrichment(
                        period_start=pdf_p_start,
                        period_end=pdf_p_end,
                        wear_kwh=eff_wear_kwh,
                        ppe_number=pdf_ppe,
                        ppe_address=pdf_addr,
                        sell_date=pdf_d.get("sell_date"),
                        billing_role="settlement",
                        billing_cycle_months=eff_cycle,
                        installments_total=fc_count or None,
                        settlement_actual_kwh=act_kwh,
                        settlement_actual_cost_pln=act_pln,
                        settlement_energy_cost_pln=pdf_d.get("settlement_energy_cost_pln"),
                        settlement_distribution_cost_pln=pdf_d.get("settlement_distribution_cost_pln"),
                        settlement_prior_forecast_pln=prior_pln,
                        settlement_prior_forecast_kwh=prior_kwh,
                        settlement_balance_pln=bal_pln,
                        next_forecast_period_start=pdf_nf_start,
                        next_forecast_period_end=pdf_nf_end,
                        next_forecast_total_pln=fc_total_pln,
                        next_forecast_total_kwh=fc_total_kwh,
                        force_period=bool(pdf_p_start and pdf_p_end),
                    )
                )

            # Enrich forecast installments `/1..N` with THEIR OWN individual forecast periods (NEVER the settled 6m period!)
            for f_idx, fdoc in enumerate(forecasts):
                sched_row = pdf_sched.get(fdoc.number) if isinstance(pdf_sched, Mapping) else None
                if isinstance(sched_row, Mapping) and sched_row.get("period_start") and sched_row.get("period_end"):
                    fp_s, fp_e = sched_row["period_start"], sched_row["period_end"]
                    f_kwh = fdoc.wear_kwh if (fdoc.wear_kwh is not None and fdoc.wear_kwh > 0) else sched_row.get("wear_kwh")
                else:
                    fp_s, fp_e = _infer_forecast_installment_period(
                        fdoc,
                        is_first=(f_idx == 0),
                        bundle_forecast_start=pdf_nf_start,
                        bundle_forecast_end=pdf_nf_end,
                        is_last=(f_idx == fc_count - 1),
                    )
                    f_kwh = fdoc.wear_kwh

                reconciled.append(
                    fdoc.with_enrichment(
                        period_start=fp_s,
                        period_end=fp_e,
                        wear_kwh=f_kwh,
                        ppe_number=pdf_ppe,
                        ppe_address=pdf_addr,
                        billing_role="forecast",
                        billing_cycle_months=eff_cycle,
                        installments_total=fc_count,
                        force_period=bool(fp_s and fp_e),
                        force_kwh=(f_kwh is not None),
                    )
                )

            # Carry forward this bundle's forecasts so the NEXT semi-annual settlement can reconcile against them
            if forecasts:
                prev_bundle_forecast_pln = fc_total_pln
                prev_bundle_forecast_kwh = fc_total_kwh
                prev_bundle_forecast_start = pdf_nf_start
                prev_bundle_forecast_end = pdf_nf_end

    return reconciled


def match_consumption_to_invoices(
    invoices: Sequence[MojTauronInvoice],
    readings: Sequence[TauronEnergyReading],
) -> list[MojTauronInvoice]:
    """Attach `wear_kwh` from `EnergyConsumption/ByPoint` readings to electricity invoices that lack kWh.

    Strictly matches by PPE when known (never copies PPE1 consumption onto PPE2) and skips
    forecasts/settlements that already have `ConsumeEnergy` or PDF consumption.
    """
    valid_readings = [r for r in readings if r.kwh is not None and r.kwh > Decimal("0")]
    if not valid_readings:
        return list(invoices)

    out: list[MojTauronInvoice] = []
    for inv in invoices:
        if (
            inv.is_interest_note
            or inv.is_credit_note
            or inv.is_zero_net_adjustment
            or (inv.wear_kwh is not None and inv.wear_kwh > Decimal("0"))
            or (inv.settlement_actual_kwh is not None and inv.settlement_actual_kwh > Decimal("0"))
        ):
            out.append(inv)
            continue
        # Only use readings matching this invoice's PPE (if PPE is known on both sides)
        scoped = [
            r for r in valid_readings
            if not (inv.ppe_number and r.ppe_number and inv.ppe_number != r.ppe_number)
        ]
        if not scoped:
            out.append(inv)
            continue
        matched_kwh: Decimal | None = None
        if inv.period_start and inv.period_end:
            in_range = [r for r in scoped if inv.period_start <= r.reading_date <= inv.period_end]
            if in_range:
                matched_kwh = sum((r.kwh or Decimal("0") for r in in_range), Decimal("0"))
        if matched_kwh is None:
            ref_d = inv.attributed_period_date or inv.issue_date
            if ref_d:
                ym = ref_d.strftime("%Y-%m")
                ym_rows = [r for r in scoped if r.reading_date.strftime("%Y-%m") == ym]
                if ym_rows:
                    matched_kwh = sum((r.kwh or Decimal("0") for r in ym_rows), Decimal("0"))
        if matched_kwh is not None and matched_kwh > Decimal("0"):
            out.append(inv.with_enrichment(wear_kwh=matched_kwh.quantize(Decimal("0.01"))))
        else:
            out.append(inv)
    return out
