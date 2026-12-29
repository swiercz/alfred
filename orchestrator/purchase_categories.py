"""Deterministic 0-ms Polish receipt & shopping item categorizer and basket analytics.

Breaks down supermarket & store receipts (`expenses.items_json`) into granular food and non-food
product categories (e.g. Warzywa i owoce, Mięso i wędliny, Ryby i owoce morza, Nabiał i jaja,
Pieczywo, Spiżarnia i przetwory, Słodycze i przekąski, Napoje, Chemia domowa, Higiena i kosmetyki,
Zabawki i gry, Dziecko, Dom / narzędzia / AGD, Ubrania, Apteka, Opakowania i kaucje, Inne).

Handles real Polish POS abbreviations without spaces (Lidl, Biedronka, Selgros, Auchan, Rossmann,
Castorama, etc.) and always honors manual per-item category overrides stored in `item_category`.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any, Mapping, Sequence


PURCHASE_ITEM_CATEGORIES: tuple[dict[str, str], ...] = (
    # --- Food (Spożywcze) ---
    {
        "id": "warzywa_owoce",
        "label": "Warzywa i owoce",
        "icon": "🥬",
        "group": "food",
        "color": "#22c55e",
    },
    {
        "id": "mieso_wedliny",
        "label": "Mięso i wędliny",
        "icon": "🥩",
        "group": "food",
        "color": "#ef4444",
    },
    {
        "id": "ryby_owoce_morza",
        "label": "Ryby i owoce morza",
        "icon": "🐟",
        "group": "food",
        "color": "#06b6d4",
    },
    {
        "id": "nabial_jaja",
        "label": "Nabiał i jaja",
        "icon": "🥛",
        "group": "food",
        "color": "#38bdf8",
    },
    {
        "id": "pieczywo",
        "label": "Pieczywo",
        "icon": "🥖",
        "group": "food",
        "color": "#f59e0b",
    },
    {
        "id": "spizarnia_sypkie",
        "label": "Spiżarnia, sypkie i przetwory",
        "icon": "🍝",
        "group": "food",
        "color": "#eab308",
    },
    {
        "id": "slodycze_przekaski",
        "label": "Słodycze i przekąski",
        "icon": "🍫",
        "group": "food",
        "color": "#ec4899",
    },
    {
        "id": "napoje",
        "label": "Napoje",
        "icon": "🥤",
        "group": "food",
        "color": "#3b82f6",
    },
    {
        "id": "dania_gotowe",
        "label": "Dania gotowe i mrożonki",
        "icon": "🍱",
        "group": "food",
        "color": "#fb923c",
    },
    {
        "id": "alkohol",
        "label": "Alkohol",
        "icon": "🍷",
        "group": "food",
        "color": "#a855f7",
    },
    # --- Non-food (Pozaspożywcze) ---
    {
        "id": "chemia_domowa",
        "label": "Chemia domowa",
        "icon": "🧹",
        "group": "non_food",
        "color": "#14b8a6",
    },
    {
        "id": "higiena_kosmetyki",
        "label": "Higiena i kosmetyki",
        "icon": "🧴",
        "group": "non_food",
        "color": "#2dd4bf",
    },
    {
        "id": "zabawki_gry",
        "label": "Zabawki i gry",
        "icon": "🧸",
        "group": "non_food",
        "color": "#f472b6",
    },
    {
        "id": "dziecko_niemowle",
        "label": "Dziecko i szkoła",
        "icon": "👶",
        "group": "non_food",
        "color": "#c084fc",
    },
    {
        "id": "dom_narzedzia_agd",
        "label": "Dom, narzędzia i AGD",
        "icon": "🔧",
        "group": "non_food",
        "color": "#f97316",
    },
    {
        "id": "ubrania_obuwie",
        "label": "Ubrania i obuwie",
        "icon": "👕",
        "group": "non_food",
        "color": "#6366f1",
    },
    {
        "id": "apteka_zdrowie",
        "label": "Apteka i zdrowie",
        "icon": "💊",
        "group": "non_food",
        "color": "#10b981",
    },
    {
        "id": "zwierzeta",
        "label": "Zwierzęta i karma",
        "icon": "🐾",
        "group": "non_food",
        "color": "#a3e635",
    },
    {
        "id": "kaucje_opakowania",
        "label": "Opakowania, torby i kaucje",
        "icon": "♻️",
        "group": "non_food",
        "color": "#64748b",
    },
    {
        "id": "inne",
        "label": "Inne",
        "icon": "📦",
        "group": "non_food",
        "color": "#94a3b8",
    },
)

PURCHASE_CATEGORY_MAP: dict[str, dict[str, str]] = {c["id"]: c for c in PURCHASE_ITEM_CATEGORIES}
VALID_PURCHASE_CATEGORY_IDS: frozenset[str] = frozenset(PURCHASE_CATEGORY_MAP.keys())


def _fold_pl(text: str) -> str:
    s = (text or "").replace("ł", "l").replace("Ł", "L")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    # Insert word breaks between CamelCase POS tokens like "MleTwójKubek", "MasłExtra", "KapKiszona", "RogalWedel", "Worki60LFlex"
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([a-zA-Z])(\d)", r"\1 \2", s)
    s = re.sub(r"(\d)([a-zA-Z])", r"\1 \2", s)
    return re.sub(r"\s+", " ", s.lower()).strip()


_PAREN_NUM_RE = re.compile(r"\(\s*\d{2,}\s*\)")
_LONG_SKU_RE = re.compile(r"\b\d{4,}\b")
_MULTIPACK_RE = re.compile(r"\b\d+\s*[x×]\s*\d+(?:[.,]\d+)?\s*(?:g|kg|dag|mg|ml|l|cl|szt|op|opa|opak|pr|mb|cm|mm|m)?\b", re.IGNORECASE)
_QTY_UNIT_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|dag|mg|ml|cl|szt|opa|opak|pr|mb|cm|mm|g|l|%)\b",
    re.IGNORECASE,
)
_TRAILING_NUM_RE = re.compile(r"(?:\s+\d+(?:[.,]\d+)?)+$")
_PUNCT_SPACE_RE = re.compile(r"[^a-z0-9]+")


def canonicalize_product_name(text: str) -> str:
    """Normalize a Polish POS receipt product string to a canonical dedup key.

    Strips packaging weights, volumes, SKU codes, and trailing variant indices so e.g.
    `KarmMaxiNatMix400g` and `KarmMaxiNatMix 800g` or `Kaucja PET(8774)` map to one key.
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    cleaned = _PAREN_NUM_RE.sub(" ", raw)
    folded = _fold_pl(cleaned)
    if not folded:
        return ""
    s = _MULTIPACK_RE.sub(" ", folded)
    s = _QTY_UNIT_RE.sub(" ", s)
    s = _LONG_SKU_RE.sub(" ", s)
    s = _PUNCT_SPACE_RE.sub(" ", s).strip()
    # Strip trailing standalone pack/line numbers (e.g. "lubella owsianka 1" -> "lubella owsianka"),
    # while keeping brand tokens like "w 5" or "7 up" intact when short.
    candidate = _TRAILING_NUM_RE.sub("", s).strip()
    if len(candidate) >= 4:
        s = candidate
    return s or _PUNCT_SPACE_RE.sub(" ", folded).strip()


def _rx(pat: str) -> re.Pattern[str]:
    return re.compile(pat, re.IGNORECASE)


_ACTIVE_PRODUCT_CLASSIFIER: Any = None


def set_active_product_classifier(classifier: Any) -> None:
    """Attach (or clear with None) the process-wide trained ReceiptProductClassifier."""
    global _ACTIVE_PRODUCT_CLASSIFIER
    _ACTIVE_PRODUCT_CLASSIFIER = classifier


def get_active_product_classifier() -> Any:
    """Return the active trained ReceiptProductClassifier if attached, else None."""
    return _ACTIVE_PRODUCT_CLASSIFIER


# Ordered classification rules: most specific / disambiguating rules FIRST!
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 1. Packaging, deposits, bags (before bottles/drinks or plastic!)
    (
        "kaucje_opakowania",
        _rx(
            r"\b(?:kaucj\w*|reklamowk\w*|torb[aey]\s*(?:foli|papier|ekolog|zakup|t-shirt|na\s+zakup)?|"
            r"siatk[ai]\s*(?:zakup|foli)?|but(?:elk\w*)?\s*(?:plastik\w*|szklan\w*|zwrot\w*)\s*kaucj|"
            r"but\s+plastik\w*\s+kaucj|kaucja\s+pet|oplat\w*\s+recykl\w*|opakowani\w*\s+zwrot\w*)\b"
        ),
    ),
    # 1b. Pet food & pet supplies (before food/meat/snacks so "karma", "snacki dla kota", "żwirek" match pets!)
    (
        "zwierzeta",
        _rx(
            r"\b(?:karm[ay]?\s*(?:dla|such|mokr|kot|ps|maxi|mini|junior|adult|kitty|bello|orlando|coshida)|"
            r"zwirek\w*|dla\s+(?:kota|kotow|psa|psow)|koci\w*\s+przysmak|snack\w*\s+dla\s+(?:kota|psa)|"
            r"whiskas|felix\b|sheba\b|purina|pedigree|chappi|friskies|gourmet\s+gold|cosma\b|"
            r"coshida|orlando\b|kitty\s+karm|drapak\w*|kuwet[ay]\b)\b"
        ),
    ),
    # 2. Toys & games (before stationery/sweets/sets)
    (
        "zabawki_gry",
        _rx(
            r"\b(?:zabawk\w*|lotti\s+karotti|planszow\w*|gra\s+(?:plansz|towarzys|karcian|rodzinn|edukac|lotti|\w+)|"
            r"clementoni|fabryka\s+dlugopis\w*|kosmomobil\w*|zestaw\s+(?:sw\w*\s+kosmo|kosmo\w*|kreatyw\w*|zabaw\w*|malarsk\w*|klock\w*)|"
            r"lego\b|duplo\b|klock\w*|puzzl\w*|lalk[ai]\b|barbie\b|pluszak\w*|maskotk\w*|samochodzik\w*|hot\s*wheels|"
            r"nerf\b|playmobil|kolorowank\w*|ciastolin\w*|play[\s-]*doh|figurk\w*|model\s+do\s+sklej|hulajnog\w*|rowerek)\b"
        ),
    ),
    # 3. Tools, DIY, appliances, homeware (before food words like "kuchni", "krajalnica" etc.)
    # Note: exclude dairy brand "Twój Kubek" ("MleTwójKubek") from kitchenware "kubek"
    (
        "dom_narzedzia_agd",
        _rx(
            r"\b(?:wyrzynark\w*|elektronarzed\w*|narzedz\w*|wiertark\w*|wkretark\w*|szlifierk\w*|srubokret\w*|"
            r"mlotek|kombinerk\w*|pilark\w*|parkside|silvercrest|livarno|ernesto|castorama|leroy|"
            r"zarowk\w*|led\s+\d+|bateri[ae]\b|przedluzacz\w*|kabel\w*|ladowark\w*|latark\w*|"
            r"patelni\w*|garnek|garnk\w*|rondel\w*|(?<!twoj )kubek|kubk\w*|szklank\w*|talerz\w*|misk[ai]\b|sztucce|"
            r"pojemnik\w*\s+(?:na|do|zywn)|termos\w*|bidon\w*|deska\s+do\s+kroj|sitko|trzepaczk\w*|obieraczk\w*|"
            r"doniczk\w*|ziemia\s+(?:do|kwiat)|kwiat\w*\s+(?:don|ciet)|bukiet\w*|znicz\w*|swieczk\w*|swiec[ae]\s+zapach\w*|"
            r"bombk\w*|ozdob\w*|dekorac\w*|lampk\w*\s+choink|posciel\w*|przescieradl\w*|koc\b|poduszk\w*|recznik\s+(?:kapiel|plaz)|"
            r"wieszak\w*|mop\b|wiadro|szczotk\w*\s+do\s+zamiat|parasol\w*|walizk\w*)\b"
        ),
    ),
    # 4. Household cleaning & laundry chemicals (before kitchen/lemon/fruits!)
    (
        "chemia_domowa",
        _rx(
            r"\b(?:sidolux|fairy\b|ludwik\b|perwoll|persil|ariel|vizir|lenor|coccolino|silan|finish\b|somat|domestos|"
            r"cif\b|ajax\b|vanish|bref\b|duck\b|mr\s*muscle|pronto|clin\b|w5\b|frosch|lovela|"
            r"spray\s+do\s+(?:kuchni|lazienk|szyb|mebli|piekarn)|plyn\s+(?:uniwer|do\s+(?:naczyn|pran|pluk|podlog|szyb|wc|toalet|kuchni|lazienk)|cytrynow\w*)|"
            r"kapsulk\w*\s+do\s+(?:pran|zmywark)|proszek\s+do\s+pran\w*|zel\s+do\s+(?:pran|wc|toalet)|"
            r"tabletk\w*\s+do\s+zmywark|sol\s+do\s+zmywark|nablyszczacz|odkamieniacz\w*|odswiezacz\w*|wybielacz\w*|"
            r"worki\s*(?:\d+\s*l)?\s*(?:na\s+smiec|flex|strong|hd\b|ld\b|jan\s+niezb|do\s+smiec)|worki\s+z\s+tasm\w*|"
            r"papier\w*\s+toalet\w*|pap\.?\s*toal\w*|recznik\w*\s+papier\w*|reczn\w*\s*(?:queen|mega|turbo|kuchen)|velvet\s+turbo|folia\s+(?:alum|spozyw)|papier\s+do\s+piecz|"
            r"gabk\w*\s*(?:kuchen|do\s+nacz)|zmywak\w*|sciereczk\w*|rekawic\w*\s+gumow|zapalk\w*|zapalniczk\w*)\b"
        ),
    ),
    # 5. Personal hygiene & cosmetics
    (
        "higiena_kosmetyki",
        _rx(
            r"\b(?:mydl\w*|zel\s+pod\s+prysznic|plyn\s+do\s+kapiel|szampon\w*|odzywk\w*\s+do\s+wlos|"
            r"past[ay]\s+do\s+zeb\w*|szczoteczk\w*\s+do\s+zeb|plyn\s+do\s+plukan\w*\s+ust|nic\s+dent|"
            r"dezodorant\w*|antyperspir\w*|perfum\w*|woda\s+toalet|krem\s+(?:do\s+rak|do\s+twarz|nawilz|nivea)|"
            r"balsam\s+do\s+cial|pomadk\w*|blyszyk|tusz\s+do\s+rzes|cien\w*\s+do\s+powiek|lakier\s+do\s+pazn|"
            r"chusteczk\w*\s+(?:higien|w\s+pudel|do\s+nosa)|platk\w*\s+kosmet|patyczk\w*\s+higien|"
            r"maszynk\w*\s+do\s+gol|piank\w*\s+do\s+gol|podpask\w*|tampon\w*|wkladk\w*\s+higien|"
            r"nivea|dove\b|colgate|oral[\s-]*b|sensodyne|elmex|head\s*&\s*shoulders|pantene|garnier|l[\s']*oreal|rossmann|cien\s+zel)\b"
        ),
    ),
    # 6. Baby / kids care & school supplies
    (
        "dziecko_niemowle",
        _rx(
            r"\b(?:pieluch\w*|pampers\w*|dada\b|lupilu|huggies|chusteczk\w*\s+nawilz\w*|krem\s+na\s+odparz|"
            r"smoczek|butelk\w*\s+dla\s+niemowl|bobovita|gerber|hipp\b|bebiko|nan\s+optipro|mleko\s+modyfik|"
            r"mus\s+owoc\w*\s*(?:kubus|tubk)?|tubk\w*\s+owoc|zeszyt\w*|dlugopis\w*|o[l]owek|olowk\w*|kredk\w*|"
            r"flamastr\w*|mazak\w*|plastelin\w*|farb\w*\s+(?:plakat|akwarel)|klej\s+w\s+sztyf|nozyczk\w*\s+szkol|plecak\w*)\b"
        ),
    ),
    # 7. Clothing & footwear
    (
        "ubrania_obuwie",
        _rx(
            r"\b(?:skarpet\w*|stopk\w*|rajstop\w*|koszulk\w*|t[\s-]*shirt\w*|polo\b|spodni\w*|jeans\w*|dres\w*|"
            r"bluz[ae]\w*|sweter\w*|kurtk\w*|plaszcz\w*|kamizelk\w*|czapk\w*|rekawiczk\w*|szalik\w*|komin\b|"
            r"buty|obuwi\w*|kapci\w*|klapk\w*|sandal\w*|trampk\w*|adidasy|bielizn\w*|majtk\w*|bokserk\w*|biustonosz\w*|"
            r"pizam\w*|szlafrok\w*|esmara|livergy|crivit)\b"
        ),
    ),
    # 8. Pharmacy & health
    (
        "apteka_zdrowie",
        _rx(
            r"\b(?:aptek\w*|ibuprom|ibuprofen|paracetamol|apap\b|nurofen|aspiryna|polopiryna|rutinoscorbin|"
            r"witamin\w*|magnez\b|omega\s*3|elektrolit\w*|probiotyk\w*|suplement\w*|syrop\s+na\s+kaszel|"
            r"spray\s+do\s+nosa|otrivin|nasivin|plastr\w*\s+(?:z\s+opat|na\s+ran)?|bandaz\w*|gaza\s+jalow|"
            r"octenisept|termometr\w*|test\s+antygen|masc\s+(?:na|z)|krople\s+do\s+(?:oczu|nosa|uszu)|tabletki\s+na\s+gardlo)\b"
        ),
    ),
    # 8b. Explicit spice/seasoning brands & processed pantry items that mention fruit/veg words
    # (BEFORE dairy/veg so "Kamis posypka", "Koncentrat pomidor.", "OwsiaLubBananTru100g" stay in spizarnia!)
    (
        "spizarnia_sypkie",
        _rx(
            r"\b(?:kamis\b|prymat\b|kotanyi\b|przypraw\w*|posypk\w*|vegeta\b|kucharek\b|maggi\b|"
            r"koncentrat\w*\s+pomidor\w*|przecier\w*\s+pomidor\w*|pulpa\s+pomidor\w*|passat\w*|"
            r"pom\s+mut\s*pelat|sos\s*pizz|sos\s+pomidor\w*|ketchup\w*|ocet\w*|"
            r"owsiank\w*|owsia\s+lub\w*|musli|granola|kasza\b|zurawin\w*\s+susz\w*)\b"
        ),
    ),
    # 9. Fish & seafood (BEFORE meat so "filet z łososia/halibuta" doesn't match meat!)
    (
        "ryby_owoce_morza",
        _rx(
            r"\b(?:losos\w*|halibut\w*|dorsz\w*|pstrag\w*|tunczyk\w*|sledz\w*|makrel\w*|mintaj\w*|morszczuk\w*|"
            r"mirun\w*|sandacz\w*|karp\w*|szprot\w*|sardynk\w*|krewetk\w*|kalmar\w*|mul[ae]|osmicornic\w*|"
            r"frutti\s+di\s+mare|paluszk\w*\s+krab|surimi|ryb[ay]\b|rybn\w*|filet\w*\s+ryb|marinero|lisner)\b"
        ),
    ),
    # 10. Meat & cold cuts
    (
        "mieso_wedliny",
        _rx(
            r"\b(?:kurcz\w*|indyk\w*|kacz\w*|ges\w*|drob(?:iu|iow\w*)?\b|wolow\w*|wieprz\w*|cielec\w*|jagniec\w*|"
            r"tatar\w*|schab\w*|karkowk\w*|polendwic\w*|poledwic\w*|szynk\w*|szyn\s+pie\w*|boczek|boczku|bekon\w*|slonin\w*|zeberk\w*|"
            r"golonk\w*|watrobk\w*|mies\w*\s+(?:miel\w*|gulasz|roso|z\s+nogi)|filet\s+z\s+(?:piersi|kurcz|indyk|kacz)|fil\s+kur\w*|"
            r"zielone\s+fermy\s+filet|piers\w*\s+z\s+(?:kurcz|indyk|kacz)|udk[oa]\b|podudz\w*|cwiartk\w*|skrzydelk\w*|"
            r"wedlin\w*|kielbas\w*|kabanos\w*|kaban\s+gryz\w*|kab\s+pie\w*|spianat\w*|pancett\w*|"
            r"parowk\w*|frankfurterk\w*|salami|mortadel\w*|pasztet\w*|kaszank\w*|metk\w*|met\s+cebul\w*|kindziuk|krakowsk\w*|"
            r"sokolow|sokol\b|tarczynski|morliny|berlinki|pikok|kraina\s+wedlin|krajana\s+kabanos)\b"
        ),
    ),
    # 11. Dairy & eggs (BEFORE sweets/bakery so "masło", "skyr owocowy", "ser", "high protein kaszka" match dairy!)
    (
        "nabial_jaja",
        _rx(
            r"\b(?:mlek[oa]\w*|mle\s+twoj|twoj\s+kubek|masl[oa]\w*|masl\b|oselk\w*|margaryn\w*|rama\b|delma\b|"
            r"jajk\w*|jaja\b|zielononozk\w*|ser\b|serek\w*|sery\b|twarog\w*|twarozek\w*|"
            r"radamer|edam\w*|gouda|cheddar|maasdam|emental\w*|parmezan|grana\s+padano|mozzarell\w*|feta\b|"
            r"ricotta|mascarpone|camembert|brie\b|halloumi|oscypek|burrata|gorgonzol\w*|bieluch|piatnica|serenada|"
            r"hochland|almette|philadelphia|wielun\s+twaroz|pilos|milbona|mlekovita|mlekpol|laciate|"
            r"jogurt\w*|jog\b|skyr\w*|bakoma|danone|activia|fantasia|monte\b|kefir\w*|maslank\w*|zsiadl\w*|"
            r"smietan\w*|smiet\b|kremowk\w*|deser\s+mlecz|kaszk\w*\s*(?:mlecz|protein|manna)?|high\s+protein\s+kaszk)\b"
        ),
    ),
    # 12. Sweets & snacks (BEFORE bakery/fruits so "św. Mikołaj", "śliwka nałęczowska", "rogal Wedel", "praliny" match sweets!)
    (
        "slodycze_przekaski",
        _rx(
            r"\b(?:czekolad\w*|milka\b|wedel\b|lindt\b|lin\s+pral|pralin\w*|bombonierk\w*|ptasie\s+mlecz|"
            r"sliwka\s+naleczowsk\w*|mikolaj\b|sw\s*\.?\s*mikolaj|kinder\b|ferrero|raffaello|nutella|"
            r"ciastk\w*|herbatnik\w*|biszkopt\w*|wafelk\w*|wafel\b|prince\s+polo|knoppers|oreo|delicje|jezyki|"
            r"rogal\s*wedel|rogalik\w*\s*(?:7\s*days|czekol|krem)|paczek|paczki|donut\w*|muffin\w*|brownie|sernik\w*|szarlotk\w*|"
            r"baton\w*|snickers|mars\b|twix|bounty|kit\s*kat|zelk\w*|haribo|cukierk\w*|cuk\s+michal\w*|cukier\s+michal\w*|michalk\w*|lizak\w*|kr[o]wk\w*|cha[l]w\w*|"
            r"chips\w*|lays|pringles|chrupk\w*|paluszk\w*|precelk\w*|talark\w*|krakers\w*|nachos|popcorn|orzeszk\w*\s+sol|"
            r"przekask\w*\s+owoc\w*|rolk\w*\s+owoc\w*|galaretk\w*\s+owoc\w*|liofiliz\w*|"
            r"lody\b|lod\s+na\s+patyk|magnum\b|koral\b|grycan|haagen)\b"
        ),
    ),
    # 13. Bakery
    (
        "pieczywo",
        _rx(
            r"\b(?:chleb\w*|bochen\w*|bulk\w*|kajzerk\w*|grahamk\w*|bagietk\w*|polbagietk\w*|ciabatt\w*|"
            r"chalk\w*|rogal\b|rogalik\w*|croissant\w*|drozdzowk\w*|jagodziank\w*|precel\b|obwarzanek|"
            r"tortill\w*|pita\b|piad[ay]\b|bajgiel|bajgl\w*|lawasz|pieczyw\w*|tostow\w*|grzank\w*|suchar\w*|wafl\w*\s+ryz)\b"
        ),
    ),
    # 14. Vegetables, fruits & mushrooms
    (
        "warzywa_owoce",
        _rx(
            r"\b(?:warzyw\w*|owoc\w*|jablk\w*|jabl\b|gruszk\w*|gru\s+kon|banan\w*|pomarancz\w*|mandarynk\w*|klementynk\w*|"
            r"cytryn\w*|limonk\w*|limetk\w*|grejpfrut\w*|kiwi\b|mango\b|ananas\w*|awokad\w*|granat\b|winogron\w*|winogr\w*|win\s+bezpestk|"
            r"truskawk\w*|trus\s+polsk|malin\w*|borowk\w*|jagod\w*|jezyn\w*|pol\s*jez|porzeczk\w*|agrest\w*|wisni\w*|czeresni\w*|"
            r"sliwk\w*|brzoskwin\w*|nektarynk\w*|morel\w*|arbuz\w*|melon\w*|fig[ai]\b|daktyl\w*|kaki\b|zurawin\w*|rabarbar\w*|"
            r"pomidor\w*|ogor[ek]\w*|papryk\w*|papryczk\w*|cebul\w*|czosn[ek]\w*|ziemniak\w*|ziemniaczk\w*|ziemn\b|batat\w*|marchew\w*|pietruszk\w*|"
            r"seler\w*|por\b|pory\b|burak\w*|bur\s+got\w*|kapust\w*|kap\s+kiszon|kiszon\w*|kalafior\w*|brokul\w*|brukselk\w*|"
            r"cukini\w*|baklazan\w*|dyni\w*|rzodkiew\w*|kalarep\w*|szparag\w*|fasolk\w*\s+szparag|groszek\w*|bob\b|"
            r"kukurydz\w*|salat[ay]\w*|rukol\w*|roszponk\w*|szpinak\w*|jarmuz\w*|szczypior\w*|koper\w*|natk\w*|wloszczyzn\w*|zielenin\w*|"
            r"surowk\w*|coleslaw|pieczark\w*|grzyb\w*|boczniak\w*|kurk[ai]\b|imbir\w*|bazyli\w*\s+donicz)\b"
        ),
    ),
    # 15. Alcohol
    (
        "alkohol",
        _rx(
            r"\b(?:piw[oa]\b|tyskie|zywiec\s+(?:jasne|porter|apa|ipa)|lech\b|okocim|perla\b|heineken|carlsberg|"
            r"pilsner|ipa\b|apa\b|lager\b|radler|win[oa]\b|prosecco|cava\b|szampan\w*|cydr\w*|"
            r"wodk\w*|whisky|whiskey|bourbon|gin\b|rum\b|tequila|brandy|koniak|likier\w*|jagermeister|aperol|martini)\b"
        ),
    ),
    # 16. Beverages (non-alcoholic)
    (
        "napoje",
        _rx(
            r"\b(?:wod[ay]\s*(?:miner|zrodl|gaz|niegaz|cisowian|zywiec|muszyn|saguaro|polaris|naleczow)?|"
            r"sok\b|soki\b|soku\b|nektar\w*|napoj\w*|schwepp\w*|ora\s*hell|oranzad\w*|hellena|cola\b|pepsi\b|"
            r"fanta\b|sprite\b|7\s*up|mirinda|tonik|tonic|lemoniad\w*|ice\s*tea|lipton\s+ice|fuze\s*tea|"
            r"izotonik|oshee|powerade|red\s*bull|monster\s+energy|kompot\w*|syrop\s+(?:malin|owoc|herbapol))\b"
        ),
    ),
    # 17. Ready meals & frozen foods
    (
        "dania_gotowe",
        _rx(
            r"\b(?:pierog\w*|uszka\b|kopytk\w*|kluski|pyzy|knedl\w*|krokiety|nalesnik\w*|golabk\w*|bigos\b|"
            r"pizza\b|zapiekank\w*|lasagne|lasagna|burger\w*|nuggets|frytk\w*|mrozon\w*|warzywa\s+na\s+patelni|"
            r"hummus\w*|guacamole|pasta\s+(?:kanapk|jajeczn|rybn|warzyw)|salatk\w*\s+(?:jarzyn|greck|cezar|gotow)|"
            r"sushi\b|zupa\s+(?:krem|pomidor|ogork|gotow)|danie\s+gotow|kanapk\w*\s+gotow|wrap\b)\b"
        ),
    ),
    # 18. Pantry, dry goods, oils, sauces, spices, coffee/tea
    (
        "spizarnia_sypkie",
        _rx(
            r"\b(?:mak[ai]\b|cukier\w*|cukru\b|sol\b|soli\b|drozdze|proszek\s+do\s+piecz|soda\s+oczyszcz|"
            r"ryz\w*|makaron\w*|spaghetti|penne|fusilli|tagliatelle|kasz[ae]\w*|jaglan\w*|gryczan\w*|kuskus|quinoa|"
            r"platk\w*\s*(?:owsian|kukurydz|sniad|ryz)?|musli|granola|otr[ae]b\w*|siemie\s+lnian|chia\b|"
            r"oliw[ay]\w*|olej\w*|ocet\b|octu\b|majonez\w*|kielecki|winiary|ketchup\w*|musztard\w*|chrzan\w*|"
            r"sos\b|sosy\b|pesto|passat\w*|koncentrat\s+pomidor|przecier\s+pomidor|pulpa\s+pomidor|pomidor\w*\s+puszk|"
            r"fasol\w*\s+(?:bial|czerw|puszk)|ciecierzyc\w*|soczewic\w*|groszek\s+konserw|kukurydz\w*\s+konserw|"
            r"kaw[ay]\w*|espresso|tchibo|lavazza|jacobs|nescafe|herbat\w*|lipton|dilmah|saga\b|yerba|"
            r"kakao|miod\w*|dzem\w*|konfitur\w*|powidl\w*|maslo\s+orzech\w*|tahini|"
            r"przypraw\w*|posypk\w*|kamis\b|prymat\b|kotanyi|pieprz\w*|oregano|bazyli\w*|tymianek|rozmaryn|"
            r"cynamon\w*|kurkum\w*|curry|papryka\s+slodk|vegeta|bulion\w*|kostk\w*\s+rosol|zurek\s+zakwas|"
            r"orzech\w*\s*(?:wlosk|laskow|nerkow|migdal|pekan|ziem)|migdal\w*|rodzynk\w*|zurawin\w*\s+susz|pestk\w*\s+dyni|slonecznik\w*)\b"
        ),
    ),
)


def normalize_purchase_category(raw: str | None) -> str:
    """Return a valid category ID or empty string if unrecognized."""
    s = (raw or "").strip().lower()
    if s in VALID_PURCHASE_CATEGORY_IDS:
        return s
    # Friendly aliases (e.g. from ShoppingListManager categories)
    alias_map = {
        "warzywa i owoce": "warzywa_owoce",
        "mięso i ryby": "mieso_wedliny",
        "mięso i wędliny": "mieso_wedliny",
        "ryby": "ryby_owoce_morza",
        "nabiał": "nabial_jaja",
        "nabiał i jaja": "nabial_jaja",
        "pieczywo": "pieczywo",
        "spiżarnia": "spizarnia_sypkie",
        "słodycze": "slodycze_przekaski",
        "napoje": "napoje",
        "alkohol": "alkohol",
        "chemia i dom": "chemia_domowa",
        "chemia domowa": "chemia_domowa",
        "higiena": "higiena_kosmetyki",
        "kosmetyki": "higiena_kosmetyki",
        "zabawki": "zabawki_gry",
        "zabawki i gry": "zabawki_gry",
        "dziecko": "dziecko_niemowle",
        "dom i narzędzia": "dom_narzedzia_agd",
        "ubrania": "ubrania_obuwie",
        "apteka": "apteka_zdrowie",
        "zwierzęta": "zwierzeta",
        "zwierzeta": "zwierzeta",
        "zwierzęta i karma": "zwierzeta",
        "karma": "zwierzeta",
        "kaucje": "kaucje_opakowania",
        "inne": "inne",
    }
    return alias_map.get(s, "")


@functools.lru_cache(maxsize=4096)
def _classify_by_rules_only(folded: str) -> str:
    for cat_id, pat in _RULES:
        if pat.search(folded):
            return cat_id
    return ""


_FRUIT_PRODUCE_RE = _rx(
    r"\b(?:owoc\w*|jablk\w*|jabl\b|gruszk\w*|gru\s+kon|banan\w*|pomarancz\w*|mandarynk\w*|klementynk\w*|"
    r"cytryn\w*|limonk\w*|limetk\w*|grejpfrut\w*|kiwi\b|mango\b|ananas\w*|granat\b|winogron\w*|winogr\w*|win\s+bezpestk|"
    r"truskawk\w*|trus\s+polsk|malin\w*|borowk\w*|jagod\w*|jezyn\w*|pol\s*jez|porzeczk\w*|agrest\w*|wisni\w*|czeresni\w*|"
    r"sliwk\w*|brzoskwin\w*|nektarynk\w*|morel\w*|arbuz\w*|melon\w*|fig[ai]\b|daktyl\w*|kaki\b|awokad\w*|"
    r"zurawin\w*|rabarbar\w*|liczi|marakuj\w*|papaj\w*)\b"
)
_VEG_PRODUCE_RE = _rx(
    r"\b(?:warzyw\w*|pomidor\w*|pomid\w*|ogor[ek]\w*|papryk\w*|papryczk\w*|cebul\w*|czosn[ek]\w*|"
    r"ziemniak\w*|ziemniacz\w*|ziemn\b|batat\w*|"
    r"marchew\w*|pietruszk\w*|seler\w*|por\b|pory\b|burak\w*|bur\s+got|kapust\w*|kap\s+kiszon|kiszon\w*|"
    r"kalafior\w*|brokul\w*|brukselk\w*|cukini\w*|baklazan\w*|dyni\w*|rzodkiew\w*|kalarep\w*|"
    r"szparag\w*|fasolk\w*|groszek\w*|bob\b|kukurydz\w*|salat[ay]\w*|salatk\w*\s+szwedz|rukol\w*|roszponk\w*|"
    r"szpinak\w*|jarmuz\w*|szczypior\w*|koper\w*|natk\w*|zielenin\w*|wloszczyzn\w*|surowk\w*|sur\s+smak|coleslaw|"
    r"pieczark\w*|grzyb\w*|boczniak\w*|kurk[ai]\b|imbir\w*|bazyli\w*)\b"
)
_TOMATO_PRIMARY_RE = _rx(r"\b(?:pomidor\w*|pomid\w*)\b")


@functools.lru_cache(maxsize=4096)
def classify_produce_subkind(folded: str) -> str:
    """Split `warzywa_owoce` items cleanly into `'fruit'`, `'vegetable'`, or `'mixed'`."""
    # Tomatoes ("pomidory malinowe", "pomidor śliwkowy") are always vegetables despite fruit-named cultivars!
    if _TOMATO_PRIMARY_RE.search(folded):
        return "vegetable"
    has_f = bool(_FRUIT_PRODUCE_RE.search(folded))
    has_v = bool(_VEG_PRODUCE_RE.search(folded))
    if has_f and has_v:
        return "mixed"
    if has_f:
        return "fruit"
    if has_v:
        return "vegetable"
    return "mixed"


def _classify_by_merchant_fallback(*, merchant: str = "", expense_category: str = "") -> str:
    m_fold = _fold_pl(merchant)
    ec_fold = _fold_pl(expense_category)
    if any(k in m_fold for k in ("aptek", "doz", "gemini aptek", "ziaja")) or ec_fold == "zdrowie":
        return "apteka_zdrowie"
    if any(k in m_fold for k in ("rossmann", "hebe", "sephora", "douglas", "super-pharm")):
        return "higiena_kosmetyki"
    if any(k in m_fold for k in ("smyk", "empik zabaw", "lego")):
        return "zabawki_gry"
    if any(k in m_fold for k in ("castorama", "leroy", "obi", "ikea", "action", "pepco")):
        return "dom_narzedzia_agd"
    if any(k in m_fold for k in ("zara", "h&m", "reserved", "ccc", "decathlon", "sinsay", "tk maxx")) or ec_fold == "ubrania":
        return "ubrania_obuwie"
    if any(k in m_fold for k in ("piekarni", "cukierni", "hert", "putka")):
        return "pieczywo"
    if any(k in m_fold for k in ("warzywniak", "ryneczek")):
        return "warzywa_owoce"
    if any(k in m_fold for k in ("miesny", "masarni", "wedlin")):
        return "mieso_wedliny"
    if any(k in m_fold for k in ("maxi zoo", "zooplus", "kakadu", "zoolog")):
        return "zwierzeta"
    return ""


def classify_purchase_item_detailed(
    name: str,
    *,
    explicit: str = "",
    expense_category: str = "",
    merchant: str = "",
    use_classifier: bool = True,
    classifier: Any = None,
    allow_embed: bool = False,
) -> dict[str, Any]:
    """Classify a single receipt/shopping item and return category + provenance + confidence.

    Precedence:
    1. Explicit per-item manual override (`item_category`)
    2. Trained classifier exact canonical match (`manual` > `gemini`)
    3. Deterministic Polish POS regex rules (`_RULES`)
    4. Trained local ML classifier generalization (char/word TF-IDF Ridge+kNN + cached E5)
    5. Contextual merchant / expense-category fallback
    6. `inne`
    """
    norm_name = canonicalize_product_name(name)
    exp_norm = normalize_purchase_category(explicit)
    if exp_norm:
        return {
            "category": exp_norm,
            "source": "manual_item",
            "confidence": 1.0,
            "norm_name": norm_name,
        }

    folded = _fold_pl(name)
    if not folded:
        return {
            "category": "inne",
            "source": "fallback",
            "confidence": 0.0,
            "norm_name": norm_name,
        }

    clf = classifier if classifier is not None else (_ACTIVE_PRODUCT_CLASSIFIER if use_classifier else None)

    # Tier 1: Exact canonical learned dictionary (manual overrides & Gemini-taught catalog)
    if clf is not None:
        try:
            exact = clf.lookup_exact(name, norm_name=norm_name)
        except Exception:
            exact = None
        if exact is not None:
            cat_e, conf_e, src_e = exact
            cat_n = normalize_purchase_category(cat_e)
            if cat_n:
                return {
                    "category": cat_n,
                    "source": src_e,
                    "confidence": float(conf_e),
                    "norm_name": norm_name,
                }

    # Tier 2: High-precision deterministic Polish supermarket POS regex rules
    rule_cat = _classify_by_rules_only(folded)
    if rule_cat:
        return {
            "category": rule_cat,
            "source": "rule",
            "confidence": 0.92,
            "norm_name": norm_name,
        }

    # Tier 3: Trained local ML classifier (char n-gram + word Ridge/kNN + E5 embeddings)
    if clf is not None:
        try:
            ml_pred = clf.predict_ml(
                name,
                norm_name=norm_name,
                merchant=merchant,
                allow_embed=allow_embed,
            )
        except Exception:
            ml_pred = None
        if ml_pred is not None:
            cat_m, conf_m, src_m = ml_pred
            cat_n = normalize_purchase_category(cat_m)
            if cat_n and cat_n != "inne":
                return {
                    "category": cat_n,
                    "source": src_m,
                    "confidence": float(conf_m),
                    "norm_name": norm_name,
                }

    # Tier 4: Contextual merchant / expense-category fallback
    merch_cat = _classify_by_merchant_fallback(merchant=merchant, expense_category=expense_category)
    if merch_cat:
        return {
            "category": merch_cat,
            "source": "merchant",
            "confidence": 0.65,
            "norm_name": norm_name,
        }

    return {
        "category": "inne",
        "source": "fallback",
        "confidence": 0.0,
        "norm_name": norm_name,
    }


def classify_purchase_item(
    name: str,
    *,
    explicit: str = "",
    expense_category: str = "",
    merchant: str = "",
    use_classifier: bool = True,
    classifier: Any = None,
) -> str:
    """Classify a single receipt/shopping item into one of `PURCHASE_ITEM_CATEGORIES`."""
    res = classify_purchase_item_detailed(
        name,
        explicit=explicit,
        expense_category=expense_category,
        merchant=merchant,
        use_classifier=use_classifier,
        classifier=classifier,
    )
    return str(res["category"])


def get_purchase_category_meta(cat_id: str) -> dict[str, str]:
    cid = normalize_purchase_category(cat_id) or "inne"
    return PURCHASE_CATEGORY_MAP[cid]


def _item_effective_amount(it: Mapping[str, Any]) -> float:
    raw = it.get("amount") if it.get("amount") is not None else it.get("price")
    if raw is None:
        return 0.0
    try:
        v = float(raw)
        return round(v, 2) if v > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def summarize_single_receipt_categories(
    items: Sequence[Mapping[str, Any]],
    *,
    expense_category: str = "",
    merchant: str = "",
) -> list[dict[str, Any]]:
    """Compute a sorted per-category breakdown for a single receipt's line items."""
    buckets: dict[str, dict[str, Any]] = {}
    total_amt = 0.0
    for it in items:
        if not isinstance(it, Mapping):
            continue
        nm = str(it.get("name") or it.get("raw_name") or "").strip()
        if not nm:
            continue
        explicit = str(it.get("item_category") or it.get("category") or "").strip()
        cid = classify_purchase_item(nm, explicit=explicit, expense_category=expense_category, merchant=merchant)
        meta = PURCHASE_CATEGORY_MAP[cid]
        amt = _item_effective_amount(it)
        total_amt = round(total_amt + amt, 2)
        b = buckets.setdefault(
            cid,
            {
                "id": cid,
                "label": meta["label"],
                "icon": meta["icon"],
                "group": meta["group"],
                "color": meta["color"],
                "amount_pln": 0.0,
                "items_count": 0,
            },
        )
        b["amount_pln"] = round(b["amount_pln"] + amt, 2)
        b["items_count"] += 1
    out = sorted(buckets.values(), key=lambda x: (x["amount_pln"], x["items_count"]), reverse=True)
    for row in out:
        row["pct"] = round((row["amount_pln"] / total_amt) * 100.0, 1) if total_amt > 0 else 0.0
    return out


def build_receipt_items_analytics(
    expenses: Sequence[Mapping[str, Any]],
    *,
    group_filter: str = "all",
    merchant_filter: str = "",
) -> dict[str, Any]:
    """Aggregate line-item spend across receipts into food & non-food product categories."""
    gf_tokens = [
        t for t in ((x.strip().lower() for x in (group_filter or "").split(",")))
        if t in ("food", "non_food")
    ]
    gf_set = set(gf_tokens) if len(set(gf_tokens)) == 1 else set()
    mf_tokens = [
        t for t in ((x.strip().lower() for x in (merchant_filter or "").split(",")))
        if t and t != "all"
    ]

    merchants_seen: dict[str, dict[str, Any]] = {}
    cat_buckets: dict[str, dict[str, Any]] = {}
    cat_receipt_sets: dict[str, set[int]] = {}

    receipts_total = 0
    receipts_with_items = 0
    receipts_matched = 0
    items_total_count = 0
    total_items_pln = 0.0
    food_pln = 0.0
    non_food_pln = 0.0
    packaging_pln = 0.0
    food_items_count = 0
    non_food_items_count = 0
    expenses_without_items_pln = 0.0

    for exp in expenses:
        if not isinstance(exp, Mapping):
            continue
        eid = int(exp.get("expense_id") or 0)
        merch = str(exp.get("merchant") or exp.get("title") or "").strip()
        exp_cat = str(exp.get("category") or "").strip()
        exp_date = str(exp.get("expense_date") or "").strip()
        items = exp.get("items")
        has_items = isinstance(items, list) and len(items) > 0
        if has_items:
            receipts_with_items += 1
            if merch:
                mk = merch.lower()
                ms = merchants_seen.setdefault(mk, {"merchant": merch, "receipts": 0, "amount_pln": 0.0})
                ms["receipts"] += 1
                ms["amount_pln"] = round(ms["amount_pln"] + float(exp.get("amount") or 0.0), 2)
        else:
            expenses_without_items_pln = round(expenses_without_items_pln + float(exp.get("amount") or 0.0), 2)

        if exp.get("receipt_asset_uri") or exp.get("source") == "receipt" or str(exp.get("source") or "").startswith("eparagon_") or has_items:
            receipts_total += 1

        if not has_items:
            continue
        if mf_tokens and not any(tok in merch.lower() for tok in mf_tokens):
            continue

        matched_any_in_receipt = False
        for idx_it, it in enumerate(items):
            if not isinstance(it, Mapping):
                continue
            nm = str(it.get("name") or it.get("raw_name") or "").strip()
            if not nm:
                continue
            explicit = str(it.get("item_category") or it.get("category") or "").strip()
            det = classify_purchase_item_detailed(nm, explicit=explicit, expense_category=exp_cat, merchant=merch)
            cid = str(det["category"])
            meta = PURCHASE_CATEGORY_MAP[cid]
            amt = _item_effective_amount(it)

            if meta["group"] == "food":
                food_pln = round(food_pln + amt, 2)
                food_items_count += 1
            else:
                non_food_pln = round(non_food_pln + amt, 2)
                non_food_items_count += 1
                if cid == "kaucje_opakowania":
                    packaging_pln = round(packaging_pln + amt, 2)

            if gf_set and meta["group"] not in gf_set:
                continue

            matched_any_in_receipt = True
            items_total_count += 1
            total_items_pln = round(total_items_pln + amt, 2)
            b = cat_buckets.setdefault(
                cid,
                {
                    "id": cid,
                    "label": meta["label"],
                    "icon": meta["icon"],
                    "group": meta["group"],
                    "color": meta["color"],
                    "amount_pln": 0.0,
                    "items_count": 0,
                    "receipts_count": 0,
                    "items": [],
                },
            )
            b["amount_pln"] = round(b["amount_pln"] + amt, 2)
            b["items_count"] += 1
            cat_receipt_sets.setdefault(cid, set()).add(eid)
            b["items"].append(
                {
                    "name": nm,
                    "amount_pln": amt,
                    "quantity_display": str(it.get("quantity_display") or ""),
                    "quantity": it.get("quantity"),
                    "unit": it.get("unit"),
                    "merchant": merch,
                    "expense_date": exp_date,
                    "expense_id": eid,
                    "item_index": idx_it,
                    "category_id": cid,
                    "manual_category": bool(normalize_purchase_category(explicit)),
                    "classification_source": str(det.get("source") or ""),
                    "classification_confidence": round(float(det.get("confidence") or 0.0), 3),
                    "norm_name": str(det.get("norm_name") or ""),
                }
            )
        if matched_any_in_receipt:
            receipts_matched += 1

    grand_items_pln = round(food_pln + non_food_pln, 2)
    by_category: list[dict[str, Any]] = []
    for cid, b in sorted(cat_buckets.items(), key=lambda kv: (kv[1]["amount_pln"], kv[1]["items_count"]), reverse=True):
        grp_base = food_pln if b["group"] == "food" else non_food_pln
        sorted_items = sorted(b["items"], key=lambda x: (x["amount_pln"], x["expense_date"]), reverse=True)
        by_category.append(
            {
                "id": b["id"],
                "label": b["label"],
                "icon": b["icon"],
                "group": b["group"],
                "color": b["color"],
                "amount_pln": b["amount_pln"],
                "pct": round((b["amount_pln"] / total_items_pln) * 100.0, 1) if total_items_pln > 0 else 0.0,
                "group_pct": round((b["amount_pln"] / grp_base) * 100.0, 1) if grp_base > 0 else 0.0,
                "items_count": b["items_count"],
                "receipts_count": len(cat_receipt_sets.get(cid) or ()),
                "avg_item_pln": round(b["amount_pln"] / b["items_count"], 2) if b["items_count"] > 0 else 0.0,
                "top_items": sorted_items[:150],
            }
        )

    food_pct = round((food_pln / grand_items_pln) * 100.0, 1) if grand_items_pln > 0 else 0.0
    non_food_pct = round((non_food_pln / grand_items_pln) * 100.0, 1) if grand_items_pln > 0 else 0.0
    packaging_pct = round((packaging_pln / grand_items_pln) * 100.0, 1) if grand_items_pln > 0 else 0.0

    by_group = [
        {
            "id": "food",
            "label": "Spożywcze",
            "icon": "🍎",
            "color": "#22c55e",
            "amount_pln": food_pln,
            "pct": food_pct,
            "items_count": food_items_count,
        },
        {
            "id": "non_food",
            "label": "Pozaspożywcze",
            "icon": "🧴",
            "color": "#f472b6",
            "amount_pln": non_food_pln,
            "pct": non_food_pct,
            "items_count": non_food_items_count,
        },
    ]

    merchants_list = sorted(merchants_seen.values(), key=lambda x: x["amount_pln"], reverse=True)

    return {
        "summary": {
            "total_items_pln": total_items_pln,
            "grand_items_pln": grand_items_pln,
            "items_count": items_total_count,
            "receipts_total": receipts_total,
            "receipts_with_items": receipts_with_items,
            "receipts_matched": receipts_matched,
            "food_pln": food_pln,
            "food_pct": food_pct,
            "food_items_count": food_items_count,
            "non_food_pln": non_food_pln,
            "non_food_pct": non_food_pct,
            "non_food_items_count": non_food_items_count,
            "packaging_pln": packaging_pln,
            "packaging_pct": packaging_pct,
            "expenses_without_items_pln": expenses_without_items_pln,
        },
        "by_group": by_group,
        "by_category": by_category,
        "merchants": merchants_list,
        "categories_catalog": list(PURCHASE_ITEM_CATEGORIES),
    }
