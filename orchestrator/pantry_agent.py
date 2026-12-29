"""Pantry & Shopping Consumption Forecasting Engine (0 ms LLM deterministic core + cached alias learning).

Powers Alfred's `PantryShoppingAgent`:
- Canonicalizes messy Polish supermarket receipt lines (Lidl Plus, Moja Biedronka, Signal OCR)
  into stable pantry staples with normalized quantity/weight (`l`, `kg`, `szt`).
- Reuses learned aliases from `pantry_aliases` with zero LLM overhead (optional low-priority
  Gemma fallback only for unseen recurring abbreviations, cached permanently after 1 lookup).
- Models consumption rate using quantity-weighted EMA + household headcount at purchase time.
- Integrates `CalendarAgent`'s 30-day household presence/trip forecast day-by-day:
  * Solo trip (e.g. Przemek in Warsaw 3 days -> 2/3 residents -> 0.67x daily consumption)
  * Family trip (0/3 residents -> consumption pauses -> pushes runout date out AND warns
    before buying perishables right before departure!).
- Generates crisp Polish explanations (`reasoning`) and ultra-fast LLM context (`< 5 ms`).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .household_ledger import guess_shopping_category, normalize_scope

log = logging.getLogger("alfred.pantry")

# Non-consumable receipt lines that must never pollute pantry tracking
_NON_CONSUMABLE_RE = re.compile(
    r"\b(?:torb[aey]|reklamowk[ai]|siatk[ai]|kaucj[ae]|rabat\w*|upust\w*|znizk[ai]|"
    r"promocj[ae]|opakowani[ae]|butelk[ai]\s+zwrot|oplat[ay]\s+recyk|dostaw[ay]|"
    r"kurier|napiwek|paragon|bon\s+rabat|kupon|lidl\s+plus|moja\s+biedronk|suma|razem|"
    r"karta\s+plat|gotowk|reszta|vat|ptu)\b",
    re.IGNORECASE,
)

# Clearly one-off / durable / toy / apparel / hardware / kitchenware / gift / seasonal items sold in supermarkets
_ONE_OFF_ITEM_RE = re.compile(
    r"\b(?:gra\s+\w+|lotti\s+karotti|planszow\w*|zabawk\w*|klock\w*|lego|puzzl\w*|"
    r"clementoni|kosmomobil\w*|fabryka\s+dlugopis\w*|zestaw\s+(?:kosmo\w*|kreatyw\w*|dlugopis\w*|malarsk\w*|zabaw\w*|narzedz\w*)|"
    r"lalk[ai]|pluszak\w*|maskotk\w*|samochodzik\w*|kolorowank\w*|ksiazk\w*|ksiazeczk\w*|"
    r"skarpet\w*|koszulk\w*|t-shirt\w*|spodni\w*|bluz[ae]\w*|kurtk\w*|czapk\w*|rekawicz\w*|szalik\w*|"
    r"kapci\w*|buty|klapk\w*|rajstop\w*|bielizn\w*|pizam\w*|posciel\w*|koc\b|poduszk\w*|recznik\s+(?:kapiel|plaz)\w*|"
    r"patelni\w*|garnek|garnk\w*|kubek|kubk\w*|szklank\w*|talerz\w*|pojemnik\w*|termos\w*|bidon\w*|"
    r"kabel\w*|ladowark\w*|zarowk\w*|latark\w*|elektronarzed\w*|narzedz\w*|srubokret\w*|wiert\w*|wkretark\w*|szlifierk\w*|"
    r"parkside|silvercrest|crivit|esmara|livergy|ernesto|livarno|"
    r"doniczk\w*|kwiat\w*|bukiet\w*|znicz\w*|swieczk\w*|swiec[ae]\s+zapach\w*|"
    r"bombk\w*|ozdob\w*|dekorac\w*|lampk\w*\s+choink\w*|prezent\w*|kalendarz\s+adwent\w*|"
    r"plecak\w*|parasol\w*|dlugopis\w*|zeszyt\w*|flamastr\w*|kredk\w*|"
    r"pral\w*\b|pralin\w*|bombonierk\w*|sliwka\s+naleczowsk\w*|mikolaj\s+czekolad\w*)\b",
    re.IGNORECASE,
)

VALID_PURCHASE_PATTERNS: frozenset[str] = frozenset({"auto", "recurring", "rare", "one_off"})
RARE_INTERVAL_THRESHOLD_DAYS = 45.0

# Noise words stripped when falling back to generic canonicalization
_GENERIC_NOISE_RE = re.compile(
    r"\b(?:lidl|biedronka|pilos|k-classic|kraina\s+wedlin|pikok|marinero|milbona|"
    r"piatnica|mlekovita|mlekpol|wypasione|laciate|ekstra|extra|classic|klasyczn\w*|"
    r"bio|eko|eco|fit|light|zero|premium|lux|polsk[aie]|swiez[aey]|naturaln\w*|"
    r"bez\s+laktozy|uht|pasteryzow\w*|krojon\w*|pakowan\w*|luz|szt\.?|op\.?|opak\.?|"
    r"kl\.?\s*[sml]|kat\.?\s*[12i])\b",
    re.IGNORECASE,
)

_PACK_SIZE_RE = re.compile(
    r"(?:(?P<mult>\d+)\s*[x×]\s*)?(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|g|gr|dag|dkg|l|litr\w*|ml|szt\.?|rol\w*|tab\w*|kaps\w*|pak\w*)\b",
    re.IGNORECASE,
)

_PERISHABLE_CATEGORIES: frozenset[str] = frozenset(
    {"nabiał", "pieczywo", "warzywa i owoce", "mięso i ryby"}
)

_CATEGORY_DEFAULT_CADENCE: dict[str, float] = {
    "nabiał": 4.0,
    "pieczywo": 3.0,
    "warzywa i owoce": 4.0,
    "mięso i ryby": 5.0,
    "napoje": 7.0,
    "dziecko": 10.0,
    "spiżarnia": 21.0,
    "chemia i dom": 21.0,
    "apteka": 30.0,
    "inne": 14.0,
}


@dataclass(frozen=True)
class StapleSpec:
    canonical: str
    display: str
    category: str
    perishable: bool
    unit: str  # canonical unit: 'l' | 'kg' | 'szt'
    default_cadence_days: float
    pattern: re.Pattern[str]
    typical_qty: float = 1.0  # typical single-cycle household quantity (e.g. 2.0 l milk / 3.5d -> 12l lasts ~21d!)
    recurring_default: bool = True  # False for slow/occasional staples (spices, honey, flour, specialty fish) until 2nd buy


def _fold_pl(text: str) -> str:
    s = (text or "").replace("ł", "l").replace("Ł", "L")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s.lower()).strip()


def _cp(pat: str) -> re.Pattern[str]:
    return re.compile(pat, re.IGNORECASE)


# Everyday Polish household staples (canonicalized on folded ASCII text)
POLISH_STAPLES: tuple[StapleSpec, ...] = (
    # Nabiał
    StapleSpec("mleko_roslinne", "Mleko roślinne", "nabiał", True, "l", 5.0, _cp(r"\b(?:mleko|napoj)\s+(?:owsian\w*|sojow\w*|migdalow\w*|kokosow\w*|roslinn\w*)\b"), 2.0),
    StapleSpec("mleko", "Mleko", "nabiał", True, "l", 3.5, _cp(r"\bmlek[oa]\b"), 2.0),
    StapleSpec("maslo", "Masło", "nabiał", True, "kg", 7.0, _cp(r"\bmasl[oa]\b"), 0.2),
    StapleSpec("jajka", "Jajka", "nabiał", True, "szt", 7.0, _cp(r"^(?!.*(?:makaron|maka\d*jaj|niteczk|kinder|niesp|likier|majonez|biszkopt|babk[ai]|ciast)).*(?:\b(?:jajk(?:a|i|o|u|em|ach|ami)?|jajek|jaja|jaj)\b|\bjajawol\w*)"), 10.0),
    StapleSpec("ser_zolty", "Ser żółty", "nabiał", True, "kg", 7.0, _cp(r"\bser(?:ek)?\s+(?:zolt\w*|gouda|edamsk\w*|cheddar|radamer|maasdam|emental\w*|krolewsk\w*|podlask\w*|morski|tylzyck\w*|w\s+plastr)\b|\bgouda\b|\bcheddar\b|\bradamer\b"), 0.25),
    StapleSpec("twarog", "Twaróg / Serek", "nabiał", True, "szt", 6.0, _cp(r"\b(?:twarog\w*|twarozek|bieluch\w*|serek(?:\s+\w+)?|ser\s+top\w*|hochland|almette|philadelphia)\b"), 2.0),
    StapleSpec("jogurt", "Jogurt", "nabiał", True, "szt", 5.0, _cp(r"\b(?:jogurt\w*|skyr\w*)\b"), 3.0),
    StapleSpec("smietana", "Śmietana", "nabiał", True, "szt", 7.0, _cp(r"\bsmietan\w*\b"), 1.0),
    StapleSpec("kefir", "Kefir / Maślanka", "nabiał", True, "l", 6.0, _cp(r"\b(?:kefir\w*|maslank\w*)\b"), 1.0),
    StapleSpec("mozzarella", "Mozzarella", "nabiał", True, "szt", 7.0, _cp(r"\bmozzarell\w*\b"), 1.0),
    # Pieczywo
    StapleSpec("chleb", "Chleb", "pieczywo", True, "szt", 3.0, _cp(r"\b(?:chleb\w*|bochen\w*)\b")),
    StapleSpec("bulki", "Bułki", "pieczywo", True, "szt", 3.0, _cp(r"\b(?:bulk[ai]|bulki|kajzerk\w*|grahamk\w*|bagietk\w*)\b")),
    StapleSpec("tortilla", "Tortille", "pieczywo", True, "szt", 14.0, _cp(r"\btortill\w*\b"), 1.0, False),
    # Warzywa i owoce
    StapleSpec("banany", "Banany", "warzywa i owoce", True, "kg", 4.0, _cp(r"\bbanan\w*\b")),
    StapleSpec("jablka", "Jabłka", "warzywa i owoce", True, "kg", 6.0, _cp(r"\bjablk\w*\b")),
    StapleSpec("pomidory", "Pomidory", "warzywa i owoce", True, "kg", 5.0, _cp(r"\bpomidor\w*\b")),
    StapleSpec("ogorki", "Ogórki", "warzywa i owoce", True, "kg", 5.0, _cp(r"\bogor[ek]\w*\b")),
    StapleSpec("ziemniaki", "Ziemniaki", "warzywa i owoce", True, "kg", 10.0, _cp(r"\bziemniak\w*\b")),
    StapleSpec("marchew", "Marchew", "warzywa i owoce", True, "kg", 10.0, _cp(r"\bmarchew\w*\b")),
    StapleSpec("cebula", "Cebula", "warzywa i owoce", True, "kg", 14.0, _cp(r"\bcebul\w*\b")),
    StapleSpec("papryka", "Papryka", "warzywa i owoce", True, "kg", 6.0, _cp(r"\bpapryk\w*\b")),
    StapleSpec("salata", "Sałata / Rukola", "warzywa i owoce", True, "szt", 4.0, _cp(r"\b(?:salat[ay]|rukol\w*|roszponk\w*|szpinak\w*)\b")),
    StapleSpec("awokado", "Awokado", "warzywa i owoce", True, "szt", 6.0, _cp(r"\bawokad\w*\b")),
    StapleSpec("cytryny", "Cytryny", "warzywa i owoce", True, "kg", 10.0, _cp(r"\bcytryn\w*\b"), 0.5),
    StapleSpec("cytrusy", "Mandarynki / Pomarańcze", "warzywa i owoce", True, "kg", 6.0, _cp(r"\b(?:mandarynk\w*|pomarancz\w*|grejpfrut\w*|klementynk\w*)\b"), 1.0),
    StapleSpec("borowki", "Owoce jagodowe", "warzywa i owoce", True, "szt", 4.0, _cp(r"\b(?:borowk\w*|malin\w*|truskawk\w*|jagod\w*)\b"), 1.0),
    # Mięso i ryby
    StapleSpec("kurczak", "Kurczak / Indyk", "mięso i ryby", True, "kg", 5.0, _cp(r"\b(?:kurczak\w*|filet\s+z\s+kurcz|piers\s+z\s+kurcz|indyk\w*)\b")),
    StapleSpec("wedlina", "Wędlina / Szynka", "mięso i ryby", True, "kg", 5.0, _cp(r"\b(?:szynk\w*|wedlin\w*|poledwic\w*|kielbas\w*|kabanos\w*|salami)\b")),
    StapleSpec("parowki", "Parówki", "mięso i ryby", True, "szt", 7.0, _cp(r"\bparowk\w*\b")),
    StapleSpec("mieso_mielone", "Mięso mielone", "mięso i ryby", True, "kg", 7.0, _cp(r"\bmies\w*\s+mielon\w*\b")),
    StapleSpec("ryba", "Łosoś / Ryba", "mięso i ryby", True, "kg", 10.0, _cp(r"\b(?:losos\w*|dorsz\w*|pstrag\w*|tunczyk\w*|ryb[ay])\b"), 1.0, False),
    # Spiżarnia
    StapleSpec("kawa", "Kawa", "spiżarnia", False, "kg", 21.0, _cp(r"\bkaw[ay]\b"), 0.5),
    StapleSpec("przyprawy", "Przyprawy / Posypki", "spiżarnia", False, "szt", 60.0, _cp(r"\b(?:kamis|prymat|przypraw\w*|posypk\w*|pieprz\w*|oregano|bazyli\w*|cynamon\w*|kurkum\w*)\b"), 1.0, False),
    StapleSpec("herbata", "Herbata", "spiżarnia", False, "szt", 28.0, _cp(r"\bherbat\w*\b"), 1.0, False),
    StapleSpec("oliwa", "Oliwa / Olej", "spiżarnia", False, "l", 35.0, _cp(r"\b(?:oliw[ay]|olej\w*)\b"), 1.0, False),
    StapleSpec("makaron", "Makaron", "spiżarnia", False, "kg", 14.0, _cp(r"\bmakaron\w*\b|\bspaghetti\b|\bpenne\b")),
    StapleSpec("ryz", "Ryż", "spiżarnia", False, "kg", 21.0, _cp(r"\bryz\w*\b")),
    StapleSpec("maka", "Mąka", "spiżarnia", False, "kg", 30.0, _cp(r"\bmak[ai]\b"), 1.0, False),
    StapleSpec("cukier", "Cukier", "spiżarnia", False, "kg", 35.0, _cp(r"\bcukier\w*\b"), 1.0, False),
    StapleSpec("platki_owsiane", "Płatki owsiane / Śniadaniowe", "spiżarnia", False, "kg", 14.0, _cp(r"\bplatk\w*\b|\bmusli\b|\bgranola\b")),
    StapleSpec("passata", "Passata / Pomidory w puszce", "spiżarnia", False, "szt", 14.0, _cp(r"\b(?:passat\w*|przecier\s+pomidor|pomidor\w*\s+kroj|pulpa\s+pomidor)\b")),
    StapleSpec("miod", "Miód", "spiżarnia", False, "szt", 45.0, _cp(r"\bmiod\w*\b"), 1.0, False),
    StapleSpec("dzem", "Dżem / Masło orzechowe", "spiżarnia", False, "szt", 28.0, _cp(r"\b(?:dzem\w*|konfitur\w*|maslo\s+orzech\w*)\b"), 1.0, False),
    # Napoje
    StapleSpec("woda", "Woda mineralna", "napoje", False, "l", 7.0, _cp(r"\bwod[ay]\s*(?:miner|zrodl|gaz|niegaz|cisowian|zywiec|muszyn|saguaro|polaris)?\b")),
    StapleSpec("sok", "Sok", "napoje", False, "l", 7.0, _cp(r"\bsok\w*\b"), 1.0, False),
    # Chemia i dom
    StapleSpec("papier_toaletowy", "Papier toaletowy", "chemia i dom", False, "szt", 14.0, _cp(r"\bpapier\w*\s+toalet\w*\b")),
    StapleSpec("recznik_papierowy", "Ręcznik papierowy", "chemia i dom", False, "szt", 14.0, _cp(r"\brecznik\w*\s+papier\w*\b")),
    StapleSpec("pranie", "Kapsułki / Płyn do prania", "chemia i dom", False, "szt", 30.0, _cp(r"\b(?:kapsulk\w*\s+do\s+pran|proszek\s+do\s+pran|plyn\s+do\s+pran|zel\s+do\s+pran|persil|ariel|vizir|perwoll)\b")),
    StapleSpec("zmywarka", "Tabletki do zmywarki", "chemia i dom", False, "szt", 30.0, _cp(r"\b(?:tabletk\w*|kapsulk\w*|sol|nablyszczacz)\s+do\s+zmywark|\bfinish\b|\bfairy\s+plat\b")),
    StapleSpec("plyn_do_naczyn", "Płyn do naczyń", "chemia i dom", False, "szt", 30.0, _cp(r"\bplyn\s+do\s+naczyn\w*\b|\bludwik\b|\bfairy\b")),
    StapleSpec("mydlo", "Mydło / Żel pod prysznic", "chemia i dom", False, "szt", 21.0, _cp(r"\b(?:mydl\w*|zel\s+pod\s+prysznic)\b")),
    StapleSpec("pasta_do_zebow", "Pasta do zębów", "chemia i dom", False, "szt", 30.0, _cp(r"\bpast[ay]\s+do\s+zeb\w*\b")),
    StapleSpec("szampon", "Szampon", "chemia i dom", False, "szt", 30.0, _cp(r"\bszampon\w*\b")),
    StapleSpec("worki_na_smieci", "Worki na śmieci", "chemia i dom", False, "szt", 28.0, _cp(r"\bwork\w*(?:\s*\d+\s*l)?\s*(?:na\s+smiec\w*|flex|strong|hd\b|ld\b|jan\s+niezbedny)|\bworki\d+l")),
    StapleSpec("chusteczki", "Chusteczki higieniczne", "chemia i dom", False, "szt", 14.0, _cp(r"\bchusteczk\w*\s+(?:higien|w\s+pudel)\b")),
    # Dziecko
    StapleSpec("pieluchy", "Pieluchy", "dziecko", False, "szt", 10.0, _cp(r"\b(?:pieluch\w*|pampers\w*|dada\b|lupilu\s+piel)\b")),
    StapleSpec("chusteczki_nawilzane", "Chusteczki nawilżane", "dziecko", False, "szt", 10.0, _cp(r"\bchusteczk\w*\s+nawilz\w*\b")),
    StapleSpec("mus_owocowy", "Mus owocowy / Tubki", "dziecko", False, "szt", 5.0, _cp(r"\b(?:mus\s+owoc|tubk\w*|kubus\s+mus|bobovita|gerber)\b")),
)


def _norm_unit_and_factor(raw_unit: str) -> tuple[str, float]:
    u = _fold_pl(raw_unit).strip(".")
    if u in ("l", "litr", "litry", "litrow"):
        return "l", 1.0
    if u == "ml":
        return "l", 0.001
    if u == "kg":
        return "kg", 1.0
    if u in ("g", "gr"):
        return "kg", 0.001
    if u in ("dag", "dkg"):
        return "kg", 0.01
    if u.startswith(("szt", "rol", "tab", "kaps", "pak", "op")):
        return "szt", 1.0
    return "szt", 1.0


def _extract_pack_info(raw_name: str) -> tuple[float | None, str]:
    """Extract embedded pack volume/weight/count like `1L`, `500G`, `6x1,5L`, `10SZT`, or Lidl `Jaja wolny wybieg 20`."""
    folded = _fold_pl(raw_name)
    m = _PACK_SIZE_RE.search(folded)
    if m:
        mult = int(m.group("mult") or 1)
        num = float(m.group("num").replace(",", "."))
        base_unit, scale = _norm_unit_and_factor(m.group("unit"))
        val = round(mult * num * scale, 4)
        return (val if val > 0 else None), base_unit
    # Lidl egg labels often encode carton size as a trailing count: "Jaja wolny wybieg 20", "Jaja wolny wybieg 10"
    if re.search(r"\b(?:jaja|jajk\w*|jajawol\w*)\b", folded) and not re.search(
        r"(?:makaron|maka\d*jaj|niteczk|kinder|niesp|likier|majonez)", folded
    ):
        m_egg = re.search(r"(?:^|[\s./-])(4|6|8|10|12|15|18|20|24|30)(?:\s*$|\s*(?:m|l|xl|s)\b)", folded)
        if m_egg:
            return float(int(m_egg.group(1))), "szt"
    return None, ""


def canonicalize_grocery_item(
    raw_name: str,
    *,
    quantity: float | None = None,
    unit: str = "",
    alias_lookup: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Normalize a receipt line item into a canonical pantry staple + normalized quantity/unit.

    Returns `None` for non-consumable receipt lines (bags, discounts, deposits).
    """
    clean_raw = re.sub(r"\s+", " ", str(raw_name or "")).strip()
    if not clean_raw or len(clean_raw) < 2:
        return None
    folded = _fold_pl(clean_raw)
    if _NON_CONSUMABLE_RE.search(folded):
        return None

    pack_val, pack_unit = _extract_pack_info(clean_raw)
    q_raw = float(quantity) if (quantity is not None and float(quantity) > 0) else 1.0
    u_norm, u_scale = _norm_unit_and_factor(unit) if unit else ("", 1.0)

    def _compute_norm_qty(target_unit: str) -> tuple[float, str]:
        u_fold = _fold_pl(unit).strip(".")
        is_container_unit = (not u_fold) or u_fold.startswith(("szt", "op", "pak"))
        # 1. Receipt counts packages/pieces (`3 szt` of `1L` OR `1 op` of `52SZT`) and name carries pack size
        if is_container_unit and pack_val is not None and pack_unit == target_unit:
            return round(max(0.01, q_raw * pack_val), 3), target_unit
        # 2. Explicit receipt unit already convertible to target unit (e.g. 1.25 kg bananas or 500 g butter)
        if unit and u_norm == target_unit:
            return round(max(0.01, q_raw * u_scale), 3), target_unit
        # 3. Fallback: keep receipt quantity in its normalized unit or target unit
        if unit and u_norm:
            return round(max(0.01, q_raw * u_scale), 3), u_norm
        if pack_val is not None and pack_unit:
            return round(max(0.01, q_raw * pack_val), 3), pack_unit
        return round(max(0.01, q_raw), 3), target_unit

    # 1. Check learned / manual alias cache FIRST (0 ms LLM)
    alias_norm = re.sub(r"[^a-z0-9 ]+", " ", folded)
    alias_norm = re.sub(r"\s+", " ", alias_norm).strip()[:120]
    if alias_lookup and alias_norm in alias_lookup:
        hit = alias_lookup[alias_norm]
        t_unit = str(hit.get("default_unit") or "szt")
        nq, nu = _compute_norm_qty(t_unit)
        return {
            "canonical_name": str(hit["canonical_name"]),
            "display_name": str(hit["display_name"]),
            "category": str(hit.get("category") or "spiżarnia"),
            "perishable": bool(hit.get("perishable", False)),
            "default_unit": t_unit,
            "default_cadence_days": float(hit.get("manual_cadence_days") or hit.get("avg_interval_days") or 14.0),
            "norm_quantity": nq,
            "norm_unit": nu,
            "alias_norm": alias_norm,
            "matched_by": "alias",
        }

    # 2. Match against deterministic Polish household staples dictionary
    for spec in POLISH_STAPLES:
        if spec.pattern.search(folded):
            nq, nu = _compute_norm_qty(spec.unit)
            return {
                "canonical_name": spec.canonical,
                "display_name": spec.display,
                "category": spec.category,
                "perishable": spec.perishable,
                "default_unit": spec.unit,
                "default_cadence_days": spec.default_cadence_days,
                "norm_quantity": nq,
                "norm_unit": nu,
                "alias_norm": alias_norm,
                "matched_by": "rule",
            }

    # 3. Clean generic fallback (strip pack sizes, fat %, store brands, numeric SKUs)
    stripped = _PACK_SIZE_RE.sub(" ", folded)
    stripped = re.sub(r"\b\d+(?:[.,]\d+)?\s*%", " ", stripped)
    stripped = _GENERIC_NOISE_RE.sub(" ", stripped)
    stripped = re.sub(r"\b\d+\b", " ", stripped)
    stripped = re.sub(r"[^a-z ]+", " ", stripped)
    tokens = [t for t in stripped.split() if len(t) >= 3][:3]
    if not tokens:
        return None
    canon = "_".join(tokens)[:64]
    disp = " ".join(tokens).capitalize()[:80]
    cat = guess_shopping_category(clean_raw)
    perishable = cat in _PERISHABLE_CATEGORIES
    t_unit = pack_unit or u_norm or "szt"
    nq, nu = _compute_norm_qty(t_unit)
    return {
        "canonical_name": canon,
        "display_name": disp,
        "category": cat,
        "perishable": perishable,
        "default_unit": t_unit,
        "default_cadence_days": _CATEGORY_DEFAULT_CADENCE.get(cat, 14.0),
        "norm_quantity": nq,
        "norm_unit": nu,
        "alias_norm": alias_norm,
        "matched_by": "generic",
    }


def is_likely_one_off_item(name: str, *, category: str = "") -> bool:
    """Detect toys, games, apparel, hardware, kitchenware, holiday gifts, etc. that are NOT recurring groceries."""
    folded = _fold_pl(name).replace("_", " ")
    if not folded:
        return False
    return bool(_ONE_OFF_ITEM_RE.search(folded))


def classify_purchase_pattern(
    *,
    display_name: str,
    canonical_name: str = "",
    category: str = "spiżarnia",
    purchases: Sequence[Mapping[str, Any]] = (),
    manual_cadence_days: float | None = None,
    override_pattern: str = "auto",
    is_core_staple: bool = False,
    default_cadence_days: float = 14.0,
    avg_interval_days: float | None = None,
    today: dt.date | None = None,
) -> tuple[str, str]:
    """Classify a pantry item into `('recurring' | 'rare' | 'one_off', explanation)`.

    Prevents toys, gifts, holiday meats, rare spices, and unconfirmed 1-time supermarket purchases
    from polluting active runout forecasts and shopping-list suggestions!
    """
    ref_day = today or dt.date.today()
    ov = (override_pattern or "auto").strip().lower()
    if ov in ("recurring", "rare", "one_off"):
        labels = {
            "recurring": "oznaczony ręcznie jako cykliczny",
            "rare": "oznaczony ręcznie jako rzadki / okazjonalny",
            "one_off": "oznaczony ręcznie jako zakup jednorazowy",
        }
        return ov, labels[ov]

    if manual_cadence_days is not None and float(manual_cadence_days) > 0:
        cad_v = float(manual_cadence_days)
        if cad_v > RARE_INTERVAL_THRESHOLD_DAYS:
            return "rare", f"ręczny długi cykl co {cad_v:.0f} dni"
        return "recurring", f"ręczny cykl co {cad_v:.0f} dni"

    # Extract distinct purchase dates
    dates: list[dt.date] = []
    sample_names: list[str] = [display_name, canonical_name.replace("_", " ")]
    for p in purchases:
        raw_d = p.get("purchased_at")
        if isinstance(raw_d, dt.datetime):
            dates.append(raw_d.date())
        elif isinstance(raw_d, dt.date):
            dates.append(raw_d)
        elif raw_d:
            try:
                dates.append(dt.date.fromisoformat(str(raw_d)[:10]))
            except ValueError:
                pass
        if p.get("raw_item_name"):
            sample_names.append(str(p["raw_item_name"]))
    distinct_days = sorted(set(dates))

    # Non-grocery / durable / toy / gift / holiday treat detector (unless bought on 3+ separate days!)
    if len(distinct_days) < 3 and any(is_likely_one_off_item(nm, category=category) for nm in sample_names):
        return "one_off", "wykryto towar jednorazowy / okazjonalny (np. zabawka, prezent, dom, odzież)"

    if not distinct_days:
        return ("recurring", "podstawowy produkt domowy") if is_core_staple else ("rare", "brak historii zakupów")

    last_date = distinct_days[-1]
    days_since = max(0, (ref_day - last_date).days)

    if len(distinct_days) == 1:
        if is_core_staple:
            stale_limit = max(21, int(round(max(default_cadence_days, 5.0) * 3.5)))
            if days_since > stale_limit:
                return "rare", f"1 zakup sprzed {days_since} dn. bez powtórzeń"
            return "recurring", "podstawowy produkt cykliczny (śledzony po 1. zakupie)"
        return "rare", "kupiono dotąd 1 raz — czeka na 2. zakup, by potwierdzić cykliczność"

    # >= 2 distinct shopping days -> inspect actual interval & recency!
    if avg_interval_days is not None and avg_interval_days > 0:
        eff_interval = float(avg_interval_days)
    elif is_core_staple:
        # When all historical intervals were skipped as multi-store gaps on a core perishable staple
        # (e.g. bread bought at Lidl 88 days apart because other loaves came from bakery/Biedronka),
        # keep it recurring if recently purchased!
        stale_limit = max(21, int(round(max(default_cadence_days, 5.0) * 3.5)))
        if days_since > stale_limit:
            return "rare", f"nie kupowano od {days_since} dn."
        return "recurring", f"podstawowy produkt cykliczny ({len(distinct_days)} zakupy z lukami między sklepami)"
    else:
        gaps = [(distinct_days[i + 1] - distinct_days[i]).days for i in range(len(distinct_days) - 1)]
        eff_interval = sum(gaps) / max(1, len(gaps))

    if eff_interval > RARE_INTERVAL_THRESHOLD_DAYS:
        return "rare", f"kupowane rzadko (średnio co {eff_interval:.0f} dn. > {int(RARE_INTERVAL_THRESHOLD_DAYS)} dn.)"

    # Dormancy check: if user stopped buying an item for > 3.5x its typical cadence (min 21d), demote to rare!
    dormant_limit = max(21, int(round(eff_interval * 3.5)))
    if days_since > dormant_limit:
        return "rare", f"nie kupowano od {days_since} dn. (ponad 3.5× cykl {eff_interval:.0f} dn.)"

    return "recurring", f"potwierdzony zakup cykliczny ({len(distinct_days)} dni zakupowe, śr. co {eff_interval:.1f} dn.)"


def forecast_product_runout(
    *,
    purchases: Sequence[Mapping[str, Any]],
    manual_cadence_days: float | None = None,
    default_cadence_days: float = 14.0,
    typical_purchase_qty: float | None = None,
    perishable: bool = False,
    presence_forecast: Mapping[str, Any] | None = None,
    today: dt.date | None = None,
    display_name: str = "",
    canonical_name: str = "",
    category: str = "spiżarnia",
    override_pattern: str = "auto",
    is_core_staple: bool = True,
) -> dict[str, Any]:
    """Pure deterministic consumption & trip-aware runout forecast for a single pantry product.

    Simulates day-by-day consumption from the most recent purchase forward, scaling daily burn
    rate by `presence_forecast["daily_factors"][YYYY-MM-DD]` (0.0 when whole family is away,
    0.67 when 1 of 3 residents is on a solo trip, 1.0 when everyone is home).
    """
    ref_day = today or dt.date.today()
    pf = presence_forecast or {}
    daily_factors: dict[str, float] = {
        str(k)[:10]: max(0.0, min(2.0, float(v)))
        for k, v in (pf.get("daily_factors") or {}).items()
    }
    trips: list[dict[str, Any]] = list(pf.get("trips") or [])
    baseline_res = max(1.0, float(pf.get("baseline_residents") or 3.0))

    # Aggregate multiple lines of the same product on the same day into one shopping trip
    by_day: dict[dt.date, dict[str, Any]] = {}
    for p in purchases:
        raw_d = p.get("purchased_at")
        if isinstance(raw_d, dt.datetime):
            d = raw_d.date()
        elif isinstance(raw_d, dt.date):
            d = raw_d
        elif raw_d:
            try:
                d = dt.date.fromisoformat(str(raw_d)[:10])
            except ValueError:
                continue
        else:
            continue
        qty = max(0.01, float(p.get("quantity") or 1.0))
        hh_sz = max(0.5, float(p.get("household_size_at_purchase") or baseline_res))
        cur = by_day.get(d)
        if cur is None:
            by_day[d] = {"date": d, "quantity": qty, "household_size": hh_sz}
        else:
            cur["quantity"] += qty

    ordered = sorted(by_day.values(), key=lambda x: x["date"])
    if not ordered:
        pat, pat_reason = classify_purchase_pattern(
            display_name=display_name,
            canonical_name=canonical_name,
            category=category,
            purchases=purchases,
            manual_cadence_days=manual_cadence_days,
            override_pattern=override_pattern,
            is_core_staple=is_core_staple,
            default_cadence_days=default_cadence_days,
            today=ref_day,
        )
        if manual_cadence_days and float(manual_cadence_days) > 0 and pat != "one_off":
            cad = float(manual_cadence_days)
            return {
                "avg_interval_days": round(cad, 1),
                "daily_consumption_rate": round(1.0 / cad, 4),
                "estimated_runout_date": None,
                "days_until_runout": None,
                "trip_adjustment_days": 0.0,
                "trip_adjustment_note": "",
                "reasoning": f"Ustawiony ręcznie cykl co {cad:.0f} dni (brak jeszcze zakupów na paragonach).",
                "confidence": 0.5,
                "detected_pattern": pat,
                "pattern_reason": pat_reason,
            }
        return {
            "avg_interval_days": None,
            "daily_consumption_rate": None,
            "estimated_runout_date": None,
            "days_until_runout": None,
            "trip_adjustment_days": 0.0,
            "trip_adjustment_note": "",
            "reasoning": f"Brak historii zakupów ({pat_reason}).",
            "confidence": 0.0,
            "detected_pattern": pat,
            "pattern_reason": pat_reason,
        }

    last = ordered[-1]
    last_date: dt.date = last["date"]
    last_qty: float = max(0.01, float(last["quantity"]))

    # Estimate normal full-household daily consumption rate (units / full-household day)
    has_plausible_rates = False
    if manual_cadence_days and float(manual_cadence_days) > 0:
        avg_interval = float(manual_cadence_days)
        # Scale by typical purchase size if multiple purchases exist, else last_qty
        median_qty = sorted(x["quantity"] for x in ordered)[len(ordered) // 2]
        daily_rate = max(1e-4, median_qty / avg_interval)
        confidence = 0.95
        source_note = f"ręczny cykl co {avg_interval:.0f} dni"
        has_plausible_rates = True
    elif len(ordered) >= 2:
        rates: list[float] = []
        gaps: list[float] = []
        skipped_untracked_gaps = 0
        for i in range(len(ordered) - 1):
            d0 = ordered[i]["date"]
            d1 = ordered[i + 1]["date"]
            raw_gap = (d1 - d0).days
            if raw_gap <= 0:
                continue
            # Perishable fresh foods physically cannot last 60-90 days from one single loaf/bunch!
            # Huge gaps on perishable items mean missing receipts from other stores (bakery/Biedronka/market).
            if perishable:
                qty_i = float(ordered[i]["quantity"])
                qty_mult = (qty_i / float(typical_purchase_qty)) if (typical_purchase_qty and float(typical_purchase_qty) > 0) else 1.0
                max_plausible_gap = max(18.0, float(default_cadence_days) * 3.5 * max(1.0, min(4.0, qty_mult)))
                if raw_gap > max_plausible_gap:
                    skipped_untracked_gaps += 1
                    continue
            # Adjust historical gap by any known presence factors during that period
            eff_gap = 0.0
            for off in range(raw_gap):
                dk = (d0 + dt.timedelta(days=off)).isoformat()
                eff_gap += daily_factors.get(dk, 1.0)
            eff_gap = max(0.5, eff_gap)
            rates.append(float(ordered[i]["quantity"]) / eff_gap)
            gaps.append(float(raw_gap))

        if rates:
            has_plausible_rates = True
            # Clamp extreme outliers vs median so one party/bulk stockup doesn't skew the forecast
            med_rate = sorted(rates)[len(rates) // 2]
            clamped = [max(med_rate * 0.25, min(med_rate * 4.0, r)) for r in rates]
            # Recency-weighted EMA (alpha=0.45)
            ema_rate = clamped[0]
            for r in clamped[1:]:
                ema_rate = 0.45 * r + 0.55 * ema_rate
            daily_rate = max(1e-4, ema_rate)
            ema_gap = gaps[0]
            for g in gaps[1:]:
                ema_gap = 0.45 * g + 0.55 * ema_gap
            avg_interval = max(1.0, ema_gap)
            confidence = round(min(0.95, 0.48 + 0.14 * len(rates)), 2)
            source_note = f"średnio co {avg_interval:.1f} dni ({len(ordered)} zakupów)"
        else:
            avg_interval = max(1.0, float(default_cadence_days))
            if typical_purchase_qty and float(typical_purchase_qty) > 0 and last_qty > float(typical_purchase_qty) * 1.35:
                daily_rate = max(1e-4, float(typical_purchase_qty) / avg_interval)
            else:
                daily_rate = max(1e-4, last_qty / avg_interval)
            confidence = 0.4
            source_note = (
                f"luki między paragonami (zakupy w innych sklepach) → tempo bazowe ~{avg_interval:.0f} dn."
                if skipped_untracked_gaps
                else f"szacunek bazowy (~{avg_interval:.0f} dni)"
            )
    else:
        avg_interval = max(1.0, float(default_cadence_days))
        # When user buys a bulk stockup on their first tracked receipt (e.g. 12L milk vs typical 2L/3.5d),
        # scale duration realistically instead of assuming 12L will be consumed in 3.5 days!
        if typical_purchase_qty and float(typical_purchase_qty) > 0 and last_qty > float(typical_purchase_qty) * 1.35:
            daily_rate = max(1e-4, float(typical_purchase_qty) / avg_interval)
            est_span = int(round(last_qty / daily_rate))
            source_note = f"zapas wielopak (~{typical_purchase_qty:g} co {avg_interval:.0f} dn., kupiono {last_qty:g} → ~{est_span} dn.)"
        else:
            daily_rate = max(1e-4, last_qty / avg_interval)
            source_note = f"szacunek bazowy (~{avg_interval:.0f} dni, 1 zakup)"
        confidence = 0.35

    # Classify purchase pattern (recurring vs rare vs one_off) BEFORE emitting runout urgency!
    detected_pat, pat_reason = classify_purchase_pattern(
        display_name=display_name,
        canonical_name=canonical_name,
        category=category,
        purchases=purchases,
        manual_cadence_days=manual_cadence_days,
        override_pattern=override_pattern,
        is_core_staple=is_core_staple,
        default_cadence_days=default_cadence_days,
        avg_interval_days=avg_interval if has_plausible_rates else None,
        today=ref_day,
    )
    days_since = (ref_day - last_date).days
    if detected_pat == "one_off":
        return {
            "avg_interval_days": None,
            "daily_consumption_rate": None,
            "estimated_runout_date": None,
            "days_until_runout": None,
            "trip_adjustment_days": 0.0,
            "trip_adjustment_note": "",
            "reasoning": f"Zakup jednorazowy ({pat_reason}). Ostatnio: {last_date.strftime('%d.%m.%Y')} (ilość: {last_qty:g}) — nie generuje prognozy zużycia ani sugestii zakupów.",
            "confidence": 0.0,
            "detected_pattern": "one_off",
            "pattern_reason": pat_reason,
        }
    if detected_pat == "rare" and len(ordered) < 2 and not (manual_cadence_days and float(manual_cadence_days) > 0):
        return {
            "avg_interval_days": None,
            "daily_consumption_rate": None,
            "estimated_runout_date": None,
            "days_until_runout": None,
            "trip_adjustment_days": 0.0,
            "trip_adjustment_note": "",
            "reasoning": f"Zakup rzadki/okazjonalny ({pat_reason}). Kupiono {days_since} dn. temu ({last_date.strftime('%d.%m.%Y')}, ilość: {last_qty:g}) — bez sugestii dopóki nie powtórzy się na kolejnym paragonie.",
            "confidence": 0.2,
            "detected_pattern": "rare",
            "pattern_reason": pat_reason,
        }

    # 1. Baseline runout date without any trips (constant factor = 1.0)
    base_days_span = max(1, int(round(last_qty / daily_rate)))
    base_runout = last_date + dt.timedelta(days=base_days_span)

    # 2. Trip-aware day-by-day consumption simulation from last_date forward
    remaining = last_qty
    adj_runout = base_runout
    impacted_trips: list[str] = []
    seen_trip_titles: set[str] = set()
    max_sim_days = min(240, max(base_days_span + 60, 90))

    for off in range(1, max_sim_days + 1):
        day = last_date + dt.timedelta(days=off - 1)
        dk = day.isoformat()
        factor = daily_factors.get(dk, 1.0)
        if factor < 0.99:
            for tr in trips:
                ts = str(tr.get("start_date") or "")[:10]
                te = str(tr.get("end_date") or "")[:10]
                if ts <= dk <= te:
                    ttl = str(tr.get("title") or "Wyjazd")
                    if ttl not in seen_trip_titles:
                        seen_trip_titles.add(ttl)
                        impacted_trips.append(ttl)
        remaining -= daily_rate * factor
        if remaining <= 1e-6:
            adj_runout = last_date + dt.timedelta(days=off)
            break
    else:
        adj_runout = last_date + dt.timedelta(days=max_sim_days)

    trip_adj_days = float((adj_runout - base_runout).days)
    days_left = float((adj_runout - ref_day).days)

    # 3. Check perishable pre-trip warning (family leaves within 2 days of predicted runout!)
    trip_notes: list[str] = []
    if impacted_trips and abs(trip_adj_days) >= 1:
        sign = "+" if trip_adj_days > 0 else ""
        trip_notes.append(
            f"✈️ Wyjazd ({', '.join(impacted_trips[:2])}) przesuwa wyczerpanie o {sign}{int(trip_adj_days)} dn."
        )
    elif impacted_trips:
        trip_notes.append(f"✈️ Uwzględniono mniejsze zużycie podczas: {', '.join(impacted_trips[:2])}.")

    if perishable:
        for tr in trips:
            if float(tr.get("factor", 1.0)) <= 0.15:
                try:
                    t_start = dt.date.fromisoformat(str(tr["start_date"])[:10])
                except Exception:
                    continue
                gap_to_trip = (t_start - adj_runout).days
                if t_start >= ref_day and -1 <= gap_to_trip <= 2:
                    trip_notes.append(
                        f"⚠️ Świeży produkt przed wyjazdem „{tr.get('title')}” ({t_start.strftime('%d.%m')}) — kup mniejszą porcję lub wstrzymaj zakup!"
                    )
                    break

    trip_note_str = " ".join(trip_notes).strip()
    prefix_note = f"Zakup rzadki ({pat_reason}) • " if detected_pat == "rare" else ""
    reasoning = (
        f"{prefix_note}Ostatni zakup {days_since} dn. temu ({last_date.strftime('%d.%m')}, ilość: {last_qty:g}); "
        f"{source_note}; prognoza wyczerpania: {adj_runout.strftime('%d.%m.%Y')}."
    )
    if trip_note_str:
        reasoning = f"{reasoning} {trip_note_str}"

    return {
        "avg_interval_days": round(avg_interval, 1),
        "daily_consumption_rate": round(daily_rate, 4),
        "estimated_runout_date": adj_runout,
        "days_until_runout": round(days_left, 1),
        "trip_adjustment_days": round(trip_adj_days, 1),
        "trip_adjustment_note": trip_note_str,
        "reasoning": reasoning,
        "confidence": confidence,
        "detected_pattern": detected_pat,
        "pattern_reason": pat_reason,
    }


class PantryForecaster:
    """PostgreSQL-backed pantry consumption tracker and trip-aware runout predictor."""

    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def _load_alias_map(self, cur: Any) -> dict[str, dict[str, Any]]:
        cur.execute(
            """
            SELECT a.alias_norm, p.product_id, p.canonical_name, p.display_name,
                   p.category, p.perishable, p.default_unit, p.manual_cadence_days, p.avg_interval_days
            FROM pantry_aliases a
            JOIN pantry_products p ON p.product_id = a.product_id
            """
        )
        out: dict[str, dict[str, Any]] = {}
        for r in cur.fetchall():
            out[str(r[0])] = {
                "product_id": int(r[1]),
                "canonical_name": str(r[2]),
                "display_name": str(r[3]),
                "category": str(r[4]),
                "perishable": bool(r[5]),
                "default_unit": str(r[6]),
                "manual_cadence_days": float(r[7]) if r[7] is not None else None,
                "avg_interval_days": float(r[8]) if r[8] is not None else None,
            }
        return out

    def _upsert_product_and_alias(
        self,
        cur: Any,
        canon: Mapping[str, Any],
        *,
        raw_sample: str,
        scope: str = "HOUSEHOLD",
        learned_by: str = "rule",
    ) -> int:
        cur.execute(
            """
            INSERT INTO pantry_products (
                canonical_name, display_name, category, perishable, default_unit, scope
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (canonical_name) DO UPDATE
                SET updated_at = NOW()
            RETURNING product_id
            """,
            (
                str(canon["canonical_name"]),
                str(canon["display_name"]),
                str(canon["category"]),
                bool(canon["perishable"]),
                str(canon["default_unit"]),
                normalize_scope(scope),
            ),
        )
        pid = int(cur.fetchone()[0])
        alias_norm = str(canon.get("alias_norm") or "").strip()
        if alias_norm:
            cur.execute(
                """
                INSERT INTO pantry_aliases (alias_norm, raw_sample, product_id, unit_hint, learned_by)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (alias_norm) DO NOTHING
                """,
                (alias_norm, raw_sample[:140], pid, str(canon.get("norm_unit") or ""), learned_by),
            )
        return pid

    def ingest_from_expenses(
        self,
        *,
        include_vaults: bool = True,
        limit: int = 500,
        presence_forecast: Mapping[str, Any] | None = None,
    ) -> dict[str, int]:
        """Idempotently ingest all receipt items from `expenses.items_json` into pantry history."""
        pf = presence_forecast or {}
        baseline_res = max(1.0, float(pf.get("baseline_residents") or 3.0))
        daily_factors = pf.get("daily_factors") or {}
        ingested_purchases = 0
        expenses_scanned = 0
        products_touched: set[int] = set()

        with self.pg._tx() as cur:
            alias_map = self._load_alias_map(cur)
            scope_sql = "" if include_vaults else "AND scope = 'HOUSEHOLD'"
            cur.execute(
                f"""
                SELECT expense_id, expense_date, merchant, scope, items_json
                FROM expenses
                WHERE jsonb_typeof(items_json) = 'array'
                  AND jsonb_array_length(items_json) > 0
                  {scope_sql}
                ORDER BY expense_date ASC, expense_id ASC
                LIMIT %s
                """,
                (max(1, min(2000, int(limit))),),
            )
            rows = cur.fetchall()

            for exp_id, exp_date, merchant, scope, items_raw in rows:
                expenses_scanned += 1
                items = items_raw if isinstance(items_raw, list) else []
                eff_date = exp_date if isinstance(exp_date, dt.date) else dt.date.today()
                hh_sz = round(baseline_res * float(daily_factors.get(eff_date.isoformat(), 1.0)), 2)
                if hh_sz <= 0:
                    hh_sz = baseline_res

                for it in items:
                    if not isinstance(it, Mapping):
                        continue
                    raw_name = str(it.get("name") or "").strip()
                    if not raw_name:
                        continue
                    qty_v = it.get("quantity")
                    try:
                        qty_f = float(qty_v) if qty_v not in (None, "") else None
                    except (TypeError, ValueError):
                        qty_f = None
                    unit_s = str(it.get("unit") or "").strip()
                    price_v = it.get("price")
                    try:
                        price_f = float(price_v) if price_v not in (None, "") else None
                    except (TypeError, ValueError):
                        price_f = None

                    canon = canonicalize_grocery_item(
                        raw_name,
                        quantity=qty_f,
                        unit=unit_s,
                        alias_lookup=alias_map,
                    )
                    if canon is None:
                        continue
                    pid = self._upsert_product_and_alias(
                        cur,
                        canon,
                        raw_sample=raw_name,
                        scope=str(scope or "HOUSEHOLD"),
                        learned_by="alias" if canon["matched_by"] == "alias" else "rule",
                    )
                    # Keep in-memory alias_map warm during batch ingest
                    if canon["alias_norm"] and canon["alias_norm"] not in alias_map:
                        alias_map[canon["alias_norm"]] = {
                            "product_id": pid,
                            "canonical_name": canon["canonical_name"],
                            "display_name": canon["display_name"],
                            "category": canon["category"],
                            "perishable": canon["perishable"],
                            "default_unit": canon["default_unit"],
                        }

                    cur.execute(
                        """
                        INSERT INTO pantry_purchases (
                            product_id, expense_id, purchased_at, quantity, unit, price, store,
                            raw_item_name, household_size_at_purchase, scope
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (expense_id, product_id, raw_item_name)
                            WHERE expense_id IS NOT NULL
                            DO NOTHING
                        """,
                        (
                            pid,
                            int(exp_id),
                            eff_date,
                            float(canon["norm_quantity"]),
                            str(canon["norm_unit"]),
                            price_f,
                            str(merchant or "")[:120],
                            raw_name[:140],
                            hh_sz,
                            str(scope or "HOUSEHOLD"),
                        ),
                    )
                    if cur.rowcount > 0:
                        ingested_purchases += 1
                        products_touched.add(pid)

        return {
            "expenses_scanned": expenses_scanned,
            "ingested_purchases": ingested_purchases,
            "products_touched": len(products_touched),
        }

    def record_shopping_bought(
        self,
        *,
        item_name: str,
        quantity_text: str = "",
        store: str = "",
        scope: str = "HOUSEHOLD",
        purchased_at: dt.date | None = None,
        price: float | None = None,
    ) -> dict[str, Any] | None:
        """Record a bought shopping-list item as a pantry purchase so forecasts stay fresh even without a receipt."""
        qty_f: float | None = None
        unit_s = ""
        if quantity_text:
            m = re.search(r"(\d+(?:[.,]\d+)?)\s*([a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ.]*)", quantity_text)
            if m:
                qty_f = float(m.group(1).replace(",", "."))
                unit_s = m.group(2).strip()
        with self.pg._tx() as cur:
            alias_map = self._load_alias_map(cur)
            canon = canonicalize_grocery_item(item_name, quantity=qty_f, unit=unit_s, alias_lookup=alias_map)
            if canon is None:
                return None
            pid = self._upsert_product_and_alias(cur, canon, raw_sample=item_name, scope=scope, learned_by="rule")
            day = purchased_at or dt.date.today()
            # Avoid duplicate purchase on same day for same product from shopping checkoff
            cur.execute(
                """
                SELECT purchase_id FROM pantry_purchases
                WHERE product_id = %s AND purchased_at = %s AND expense_id IS NULL
                LIMIT 1
                """,
                (pid, day),
            )
            if cur.fetchone() is None:
                cur.execute(
                    """
                    INSERT INTO pantry_purchases (
                        product_id, expense_id, purchased_at, quantity, unit, price, store,
                        raw_item_name, household_size_at_purchase, scope
                    )
                    VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, 3.0, %s)
                    """,
                    (
                        pid,
                        day,
                        float(canon["norm_quantity"]),
                        str(canon["norm_unit"]),
                        price,
                        str(store or "")[:120],
                        item_name[:140],
                        normalize_scope(scope),
                    ),
                )
        return {"product_id": pid, "canonical_name": canon["canonical_name"], "display_name": canon["display_name"]}

    def recompute_forecasts(
        self,
        *,
        presence_forecast: Mapping[str, Any] | None = None,
        today: dt.date | None = None,
    ) -> dict[str, Any]:
        """Recompute runout dates for all tracked pantry products using purchase history + Calendar presence."""
        ref_day = today or dt.date.today()
        staple_defaults = {s.canonical: s.default_cadence_days for s in POLISH_STAPLES}
        staple_typical_qty = {s.canonical: s.typical_qty for s in POLISH_STAPLES}
        core_recurring_staples = {s.canonical for s in POLISH_STAPLES if s.recurring_default}
        updated = 0
        running_out_soon: list[dict[str, Any]] = []

        with self.pg._tx() as cur:
            cur.execute(
                """
                SELECT product_id, canonical_name, display_name, category, perishable, default_unit,
                       track_consumption, auto_suggest_shopping, manual_cadence_days, scope,
                       COALESCE(purchase_pattern, 'auto')
                FROM pantry_products
                ORDER BY product_id ASC
                """
            )
            prods = cur.fetchall()
            for r in prods:
                pid = int(r[0])
                cname = str(r[1])
                dname = str(r[2])
                cat = str(r[3])
                perish = bool(r[4])
                dunit = str(r[5])
                track = bool(r[6])
                auto_sug = bool(r[7])
                man_cad = float(r[8]) if r[8] is not None else None
                scope = str(r[9] or "HOUSEHOLD")
                pat_ov = str(r[10] or "auto")

                cur.execute(
                    """
                    SELECT purchased_at, quantity, unit, price, store, household_size_at_purchase, raw_item_name
                    FROM pantry_purchases
                    WHERE product_id = %s
                    ORDER BY purchased_at ASC, purchase_id ASC
                    """,
                    (pid,),
                )
                p_rows = cur.fetchall()
                p_dicts = [
                    {
                        "purchased_at": pr[0],
                        "quantity": float(pr[1] or 1.0),
                        "unit": str(pr[2] or dunit),
                        "price": float(pr[3]) if pr[3] is not None else None,
                        "store": str(pr[4] or ""),
                        "household_size_at_purchase": float(pr[5] or 3.0),
                        "raw_item_name": str(pr[6] or ""),
                    }
                    for pr in p_rows
                ]
                default_cad = staple_defaults.get(cname, _CATEGORY_DEFAULT_CADENCE.get(cat, 14.0))
                typ_qty = staple_typical_qty.get(cname)
                fc = forecast_product_runout(
                    purchases=p_dicts,
                    manual_cadence_days=man_cad,
                    default_cadence_days=default_cad,
                    typical_purchase_qty=typ_qty,
                    perishable=perish,
                    presence_forecast=presence_forecast,
                    today=ref_day,
                    display_name=dname,
                    canonical_name=cname,
                    category=cat,
                    override_pattern=pat_ov,
                    is_core_staple=(cname in core_recurring_staples),
                )
                det_pat = str(fc.get("detected_pattern") or "recurring")
                last_p = p_dicts[-1] if p_dicts else None
                cur.execute(
                    """
                    UPDATE pantry_products
                    SET avg_interval_days = %s,
                        daily_consumption_rate = %s,
                        last_purchased_at = %s,
                        last_quantity = %s,
                        last_unit = %s,
                        last_store = %s,
                        last_price = %s,
                        purchase_count = %s,
                        estimated_runout_date = %s,
                        days_until_runout = %s,
                        trip_adjustment_days = %s,
                        trip_adjustment_note = %s,
                        reasoning = %s,
                        confidence = %s,
                        detected_pattern = %s,
                        updated_at = NOW()
                    WHERE product_id = %s
                    """,
                    (
                        fc["avg_interval_days"],
                        fc["daily_consumption_rate"],
                        last_p["purchased_at"] if last_p else None,
                        last_p["quantity"] if last_p else 1.0,
                        last_p["unit"] if last_p else dunit,
                        last_p["store"] if last_p else "",
                        last_p["price"] if last_p else None,
                        len(p_dicts),
                        fc["estimated_runout_date"],
                        fc["days_until_runout"],
                        fc["trip_adjustment_days"],
                        fc["trip_adjustment_note"][:300],
                        fc["reasoning"][:500],
                        fc["confidence"],
                        det_pat,
                        pid,
                    ),
                )
                updated += 1
                if (
                    track
                    and auto_sug
                    and det_pat == "recurring"
                    and fc["days_until_runout"] is not None
                    and fc["days_until_runout"] <= 2.0
                ):
                    # Only auto-suggest confirmed recurring staples (never one-off or rare items!)
                    if len(p_dicts) >= 2 or man_cad is not None or cname in core_recurring_staples:
                        running_out_soon.append(
                            {
                                "product_id": pid,
                                "canonical_name": cname,
                                "display_name": dname,
                                "category": cat,
                                "perishable": perish,
                                "default_unit": dunit,
                                "last_quantity": last_p["quantity"] if last_p else 1.0,
                                "last_unit": last_p["unit"] if last_p else dunit,
                                "last_store": last_p["store"] if last_p else "",
                                "days_until_runout": fc["days_until_runout"],
                                "estimated_runout_date": fc["estimated_runout_date"].isoformat() if fc["estimated_runout_date"] else None,
                                "trip_adjustment_days": fc["trip_adjustment_days"],
                                "trip_adjustment_note": fc["trip_adjustment_note"],
                                "reasoning": fc["reasoning"],
                                "confidence": fc["confidence"],
                                "scope": scope,
                            }
                        )

        return {"updated": updated, "running_out_soon": running_out_soon}

    def list_products(
        self,
        *,
        include_vaults: bool = False,
        only_tracked: bool = False,
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if not include_vaults:
            where.append("scope = 'HOUSEHOLD'")
        if only_tracked:
            where.append("track_consumption = TRUE")
        w_sql = ("WHERE " + " AND ".join(where)) if where else ""
        params.append(max(1, min(500, int(limit))))
        with self.pg._tx() as cur:
            cur.execute(
                f"""
                SELECT product_id, canonical_name, display_name, category, perishable, default_unit,
                       track_consumption, auto_suggest_shopping, manual_cadence_days, avg_interval_days,
                       daily_consumption_rate, last_purchased_at, last_quantity, last_unit, last_store,
                       last_price, purchase_count, estimated_runout_date, days_until_runout,
                       trip_adjustment_days, trip_adjustment_note, reasoning, confidence, scope, notes, updated_at,
                       COALESCE(purchase_pattern, 'auto'), COALESCE(detected_pattern, 'recurring')
                FROM pantry_products
                {w_sql}
                ORDER BY
                    CASE COALESCE(detected_pattern, 'recurring')
                        WHEN 'recurring' THEN 0
                        WHEN 'rare' THEN 1
                        ELSE 2
                    END ASC,
                    track_consumption DESC,
                    days_until_runout ASC NULLS LAST,
                    purchase_count DESC,
                    display_name ASC
                LIMIT %s
                """,
                tuple(params),
            )
            out: list[dict[str, Any]] = []
            for r in cur.fetchall():
                d_left = float(r[18]) if r[18] is not None else None
                pat_ov = str(r[26] or "auto")
                det_pat = str(r[27] or "recurring")
                if det_pat == "one_off":
                    urgency = "one_off"
                elif not bool(r[6]):
                    urgency = "paused"
                elif det_pat == "rare":
                    urgency = "rare"
                elif d_left is None:
                    urgency = "unknown"
                elif d_left <= 0:
                    urgency = "overdue"
                elif d_left <= 2:
                    urgency = "soon"
                elif d_left <= 7:
                    urgency = "this_week"
                else:
                    urgency = "ok"
                out.append(
                    {
                        "product_id": int(r[0]),
                        "canonical_name": str(r[1]),
                        "display_name": str(r[2]),
                        "category": str(r[3]),
                        "perishable": bool(r[4]),
                        "default_unit": str(r[5]),
                        "track_consumption": bool(r[6]),
                        "auto_suggest_shopping": bool(r[7]),
                        "manual_cadence_days": float(r[8]) if r[8] is not None else None,
                        "avg_interval_days": float(r[9]) if r[9] is not None else None,
                        "daily_consumption_rate": float(r[10]) if r[10] is not None else None,
                        "last_purchased_at": r[11].isoformat() if r[11] else None,
                        "last_quantity": float(r[12] or 1.0),
                        "last_unit": str(r[13] or r[5]),
                        "last_store": str(r[14] or ""),
                        "last_price": float(r[15]) if r[15] is not None else None,
                        "purchase_count": int(r[16] or 0),
                        "estimated_runout_date": r[17].isoformat() if r[17] else None,
                        "days_until_runout": d_left,
                        "trip_adjustment_days": float(r[19] or 0.0),
                        "trip_adjustment_note": str(r[20] or ""),
                        "reasoning": str(r[21] or ""),
                        "confidence": float(r[22] or 0.0),
                        "scope": str(r[23] or "HOUSEHOLD"),
                        "notes": str(r[24] or ""),
                        "updated_at": r[25].isoformat() if r[25] else None,
                        "purchase_pattern": pat_ov,
                        "detected_pattern": det_pat,
                        "urgency": urgency,
                    }
                )
            return out

    def save_product(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create or update a tracked pantry product (e.g. set manual cadence, purchase_pattern, toggle tracking)."""
        pid = body.get("product_id")
        display = str(body.get("display_name") or "").strip()
        if not pid and not display:
            raise ValueError("Podaj nazwę produktu spiżarni")
        raw_cad = body.get("manual_cadence_days")
        man_cad: float | None = None
        if raw_cad not in (None, "", 0, "0"):
            man_cad = max(1.0, min(365.0, float(raw_cad)))
        raw_pat = str(body.get("purchase_pattern") or "").strip().lower()
        if raw_pat and raw_pat not in VALID_PURCHASE_PATTERNS:
            raise ValueError(f"Nieprawidłowy typ zakupu: {raw_pat}")

        with self.pg._tx() as cur:
            if pid:
                cur.execute(
                    """
                    SELECT product_id, display_name, category, perishable, default_unit,
                           track_consumption, auto_suggest_shopping, manual_cadence_days, notes,
                           COALESCE(purchase_pattern, 'auto')
                    FROM pantry_products WHERE product_id = %s
                    """,
                    (int(pid),),
                )
                ex = cur.fetchone()
                if ex is None:
                    raise ValueError(f"Nie znaleziono produktu spiżarni #{pid}")
                eff_disp = display or str(ex[1])
                eff_cat = str(body.get("category") or ex[2])
                eff_perish = bool(body["perishable"]) if "perishable" in body else bool(ex[3])
                eff_unit = str(body.get("default_unit") or ex[4])
                eff_pat = raw_pat if raw_pat else str(ex[9] or "auto")
                eff_track = bool(body["track_consumption"]) if "track_consumption" in body else bool(ex[5])
                eff_auto = bool(body["auto_suggest_shopping"]) if "auto_suggest_shopping" in body else bool(ex[6])
                if raw_pat == "one_off" and "auto_suggest_shopping" not in body:
                    eff_auto = False
                elif raw_pat == "recurring" and "track_consumption" not in body:
                    eff_track = True
                eff_cad = man_cad if "manual_cadence_days" in body else ex[7]
                eff_notes = str(body["notes"])[:300] if "notes" in body else str(ex[8] or "")
                cur.execute(
                    """
                    UPDATE pantry_products
                    SET display_name = %s, category = %s, perishable = %s, default_unit = %s,
                        track_consumption = %s, auto_suggest_shopping = %s, manual_cadence_days = %s,
                        purchase_pattern = %s, notes = %s, updated_at = NOW()
                    WHERE product_id = %s
                    RETURNING product_id
                    """,
                    (eff_disp, eff_cat, eff_perish, eff_unit, eff_track, eff_auto, eff_cad, eff_pat, eff_notes, int(pid)),
                )
                saved_id = int(cur.fetchone()[0])
            else:
                folded = re.sub(r"[^a-z0-9]+", "_", _fold_pl(display)).strip("_")[:64] or "produkt"
                eff_cat = str(body.get("category") or guess_shopping_category(display))
                eff_perish = bool(body["perishable"]) if "perishable" in body else (eff_cat in _PERISHABLE_CATEGORIES)
                eff_unit = str(body.get("default_unit") or "szt")[:16]
                eff_pat = raw_pat or "auto"
                eff_track = bool(body.get("track_consumption", eff_pat != "one_off"))
                eff_auto = bool(body.get("auto_suggest_shopping", eff_pat not in ("one_off", "rare")))
                eff_scope = normalize_scope(str(body.get("scope") or "HOUSEHOLD"))
                eff_notes = str(body.get("notes") or "")[:300]
                cur.execute(
                    """
                    INSERT INTO pantry_products (
                        canonical_name, display_name, category, perishable, default_unit,
                        track_consumption, auto_suggest_shopping, manual_cadence_days, purchase_pattern, scope, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (canonical_name) DO UPDATE
                        SET display_name = EXCLUDED.display_name,
                            category = EXCLUDED.category,
                            perishable = EXCLUDED.perishable,
                            default_unit = EXCLUDED.default_unit,
                            track_consumption = EXCLUDED.track_consumption,
                            auto_suggest_shopping = EXCLUDED.auto_suggest_shopping,
                            manual_cadence_days = COALESCE(EXCLUDED.manual_cadence_days, pantry_products.manual_cadence_days),
                            purchase_pattern = EXCLUDED.purchase_pattern,
                            notes = EXCLUDED.notes,
                            updated_at = NOW()
                    RETURNING product_id
                    """,
                    (folded, display, eff_cat, eff_perish, eff_unit, eff_track, eff_auto, man_cad, eff_pat, eff_scope, eff_notes),
                )
                saved_id = int(cur.fetchone()[0])
                # Optionally record initial last_purchased_at if provided
                if body.get("last_purchased_at"):
                    try:
                        lp_d = dt.date.fromisoformat(str(body["last_purchased_at"])[:10])
                        lp_q = max(0.01, float(body.get("last_quantity") or 1.0))
                        cur.execute(
                            """
                            INSERT INTO pantry_purchases (
                                product_id, expense_id, purchased_at, quantity, unit, store, raw_item_name, scope
                            )
                            VALUES (%s, NULL, %s, %s, %s, %s, %s, %s)
                            """,
                            (saved_id, lp_d, lp_q, eff_unit, str(body.get("last_store") or "")[:120], display[:140], eff_scope),
                        )
                    except ValueError:
                        pass
        return {"ok": True, "product_id": saved_id}

    def save_alias(self, *, raw_text: str, product_id: int) -> dict[str, Any]:
        """Teach a receipt text alias -> canonical pantry product (0 ms LLM forever after)."""
        norm = re.sub(r"[^a-z0-9 ]+", " ", _fold_pl(raw_text))
        norm = re.sub(r"\s+", " ", norm).strip()[:120]
        if not norm:
            raise ValueError("Podaj tekst z paragonu do zmapowania")
        with self.pg._tx() as cur:
            cur.execute("SELECT product_id, display_name FROM pantry_products WHERE product_id = %s", (int(product_id),))
            p = cur.fetchone()
            if p is None:
                raise ValueError(f"Nie znaleziono produktu #{product_id}")
            cur.execute(
                """
                INSERT INTO pantry_aliases (alias_norm, raw_sample, product_id, learned_by)
                VALUES (%s, %s, %s, 'manual')
                ON CONFLICT (alias_norm) DO UPDATE
                    SET product_id = EXCLUDED.product_id,
                        raw_sample = EXCLUDED.raw_sample,
                        learned_by = 'manual'
                """,
                (norm, str(raw_text).strip()[:140], int(product_id)),
            )
        return {"ok": True, "alias_norm": norm, "product_id": int(product_id), "display_name": str(p[1])}

    def format_for_llm_context(
        self,
        *,
        allowed_scopes: Sequence[str] = ("HOUSEHOLD",),
        query: str = "",
        presence_forecast: Mapping[str, Any] | None = None,
    ) -> str:
        """Ultra-fast (<5ms SQL) materialized pantry & trip forecast summary for live TurnHandler."""
        include_vaults = any(str(s).startswith("PRIVATE:") for s in allowed_scopes)
        prods = self.list_products(include_vaults=include_vaults, only_tracked=True, limit=60)
        q_fold = _fold_pl(query)
        lines: list[str] = []

        pf = presence_forecast or {}
        trips = list(pf.get("trips") or [])
        if trips:
            t_strs = [
                f"{t.get('title')} ({t.get('start_date')}–{t.get('end_date')}, poza domem: {', '.join(t.get('away_residents') or ['domownicy'])})"
                for t in trips[:4]
            ]
            lines.append("Wykryte nadchodzące wyjazdy (wpływające na zużycie w domu): " + "; ".join(t_strs) + ".")

        if not prods:
            if not lines:
                return ""
            return "\n".join(lines)

        recurring = [p for p in prods if p.get("detected_pattern", "recurring") == "recurring"]
        urgent = [p for p in recurring if p["days_until_runout"] is not None and p["days_until_runout"] <= 4]
        matched = [
            p for p in prods
            if q_fold and (_fold_pl(p["display_name"]) in q_fold or p["canonical_name"].replace("_", " ") in q_fold)
        ]
        chosen: list[dict[str, Any]] = []
        seen: set[int] = set()
        for p in (*matched, *urgent, *recurring[:6]):
            if p["product_id"] not in seen:
                seen.add(p["product_id"])
                chosen.append(p)
            if len(chosen) >= 10:
                break

        if not chosen:
            return "\n".join(lines)

        lines.append("Prognoza spiżarni i zużycia produktów cyklicznych (na podstawie paragonów + kalendarza wyjazdów):")
        for p in chosen:
            dp = p.get("detected_pattern", "recurring")
            dl = p["days_until_runout"]
            if dp == "one_off":
                when_s = "zakup jednorazowy (niecykliczny)"
            elif dp == "rare":
                when_s = "zakup rzadki / okazjonalny"
            elif dl is None:
                when_s = "brak daty"
            elif dl <= 0:
                when_s = f"prawdopodobnie skończyło się ({abs(int(dl))} dn. temu)" if dl < 0 else "kończy się dzisiaj"
            elif dl == 1:
                when_s = "kończy się jutro"
            else:
                when_s = f"za ok. {int(round(dl))} dni ({p['estimated_runout_date']})"
            trip_s = f" [{p['trip_adjustment_note']}]" if p.get("trip_adjustment_note") else ""
            lines.append(
                f"- {p['display_name']} ({p['category']}): {when_s}; "
                f"ostatnio kupione {p['last_purchased_at'] or '?'} ({p['last_quantity']:g} {p['last_unit']})"
                + (f", średnio co {p['avg_interval_days']} dn." if p.get("avg_interval_days") else "")
                + trip_s
            )
        return "\n".join(lines)
