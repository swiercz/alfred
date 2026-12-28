"""Semantic & prefix-based subject (participant) estimation for Alfred calendar events.

Especially designed for shared household calendars (`HOUSEHOLD` / "Wspólny"), where events
may carry an explicit prefix (e.g. `"Marta: Rada Rodziców"`, `"Przemek: Warszawa"`,
`"Marta: CCAR-F: Claude..."`) OR no prefix at all (e.g. `"Manicure hybrydowy — NSN studio"`,
`"Zebranie w przedszkolu"`, `"Databricks Certified Data Analyst Associate"`).

4-tier local inference pipeline (0 cloud / 0 LLM latency):
1. Explicit prefix / bracket tag (`Marta:`, `[Przemek]`, `Przemek i Marta:`, `Wszyscy:`, `Dom:`)
2. Explicit Polish inflected name mention in summary/description/location OR ICS/Google attendee match
3. Semantic estimation:
   a) High-precision Polish household domain cues (preschool/child, personal care, couple, home service)
   b) Local E5-Large (`OnnxE5Embedder`) cosine similarity against curated prototypes +
      dynamic household context (same-calendar prefixed events + resident L3 facts)
4. Safe fallback (`calendar_owner` for private/work calendars, `shared_default` for ambiguous shared events)
"""

from __future__ import annotations

import dataclasses
import logging
import math
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

log = logging.getLogger("alfred.calendar_subjects")

CORE_RESIDENTS: tuple[str, ...] = ("przemek", "marta", "romek")
RESIDENT_DISPLAY: dict[str, str] = {
    "przemek": "Przemek",
    "marta": "Marta",
    "romek": "Romek",
    "household": "Wspólne / Dom",
}

# Explicit prefix token normalization (folded lowercase)
_PREFIX_TOKEN_MAP: dict[str, tuple[str, ...]] = {
    "przemek": ("przemek",),
    "przemyslaw": ("przemek",),
    "przemo": ("przemek",),
    "tata": ("przemek",),
    "tatus": ("przemek",),
    "marta": ("marta",),
    "martusia": ("marta",),
    "mama": ("marta",),
    "mamusia": ("marta",),
    "romek": ("romek",),
    "roman": ("romek",),
    "romus": ("romek",),
    "synek": ("romek",),
    "junior": ("romek",),
    "dziecko": ("romek",),
    "wszyscy": ("przemek", "marta", "romek"),
    "rodzina": ("przemek", "marta", "romek"),
    "rodzinne": ("przemek", "marta", "romek"),
    "rodzinny": ("przemek", "marta", "romek"),
    "razem": ("przemek", "marta", "romek"),
    "rodzice": ("przemek", "marta"),
    "oboje": ("przemek", "marta"),
    "dom": ("household",),
    "domowe": ("household",),
    "wspolne": ("household",),
    "mieszkanie": ("household",),
    "p+m": ("przemek", "marta"),
    "m+p": ("przemek", "marta"),
    "p+r": ("przemek", "romek"),
    "r+p": ("przemek", "romek"),
    "m+r": ("marta", "romek"),
    "r+m": ("marta", "romek"),
    "p+m+r": ("przemek", "marta", "romek"),
}

# Explicit prefix regex: allows leading spaces, optional [brackets]/(parens), splits on FIRST delimiter (: / — / – / " - ")
_PREFIX_RE = re.compile(
    r"^\s*(?:[\[\(]\s*(?P<br_who>[^\]\)\r\n]{1,40})\s*[\]\)]\s*(?:[:\-–—]\s*)?(?P<br_rest>.+?)|"
    r"(?P<who>[^:\[\]\(\)\r\n]{1,36}?)\s*(?::|—|–|\s-\s)\s*(?P<rest>.+?))\s*$"
)

# Polish inflected mention patterns (applied on folded lowercase text)
_MENTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "przemek": re.compile(r"\b(przemek|przemka|przemkowi|przemkiem|przemku|przemyslaw\w*|przemo|tata|taty|tacie|tate)\b"),
    "marta": re.compile(r"\b(marta|marty|marcie|marte|marto|martusi\w*|mama|mamy|mamie|mame)\b"),
    "romek": re.compile(r"\b(romek|romka|romkowi|romkiem|romku|romus\w*|synek|synka|synkowi|synkiem)\b"),
}

_FAMILY_MENTION_RE = re.compile(r"\b(cala\s+rodzin\w*|rodzinn\w*|wszyscy\s+razem|we\s+trojke)\b")
_ADULTS_MENTION_RE = re.compile(r"\b(we\s+dwoje|randk\w*|rocznic\w*)\b")

# Curated high-precision Polish household domain semantic rules (applied on folded text)
_DOMAIN_RULES: tuple[tuple[tuple[str, ...], float, str, re.Pattern[str]], ...] = (
    (
        ("romek",),
        0.88,
        "semantyka (przedszkole / dziecko)",
        re.compile(
            r"\b("
            r"przedszkol\w*|maple\s*bear|zlobk\w*|pediatr\w*|bilans\s+\d|"
            r"szczepien\w*\s+(dziec|maluch|syn)|logoped\w*|jaselk\w*|pasowani\w*|"
            r"dzien\s+(babci|dziadka|dziecka|mamy|taty)|bal\s+karnawal\w*|"
            r"bawialni\w*|plac\s+zabaw|rytmik\w*|basen\s+(dla\s+dzieci|maluch\w*)|"
            r"rada\s+rodzic\w*|zebranie\s+rodzic\w*|wywiadowk\w*|niania|opiekunk\w*|"
            r"urodzin\w*\s+(koleg|kolezank|w\s+sali|w\s+bawialni|przedszkol)"
            r")\b"
        ),
    ),
    (
        ("marta",),
        0.88,
        "semantyka (uroda / pielęgnacja)",
        re.compile(
            r"\b("
            r"manicur\w*|pedicur\w*|hybryd\w*|paznokc\w*|studio\s+paznokc\w*|"
            r"stylizacj\w*\s+(rzes|brwi|paznokc)|laminacj\w*\s+(rzes|brwi)|"
            r"henn\w*\s+brwi|regulacj\w*\s+brwi|przedluzan\w*\s+rzes|"
            r"kosmetyczk\w*|makijaz\w*|ginekolog\w*|polozn\w*|fryzjerk\w*|"
            r"depilacj\w*|pilates\w*|babski\w*|wieczor\s+z\s+kolezank\w*"
            r")\b"
        ),
    ),
    (
        ("przemek",),
        0.86,
        "semantyka (usługi męskie)",
        re.compile(r"\b(barber\w*|meski\s+fryzjer|urolog\w*|meski\s+wypad|mecz\s+z\s+chlopak\w*)\b"),
    ),
    (
        ("przemek", "marta", "romek"),
        0.84,
        "semantyka (wyjazd / rodzina)",
        re.compile(
            r"\b("
            r"wakacj\w*|urlop\s+rodzin\w*|wyjazd\s+rodzin\w*|wycieczk\w*\s+rodzin\w*|"
            r"wigili\w*|swieta\b|obiad\s+u\s+(babci|dziadk\w*|rodzic\w*|tesci\w*)|"
            r"odwiedziny|goscie\b|chrzcin\w*|komuni\w*|wesele\b|aquapark\w*"
            r")\b"
        ),
    ),
    (
        ("przemek", "marta"),
        0.84,
        "semantyka (wyjście we dwoje)",
        re.compile(r"\b(randk\w*|rocznic\w*\s+slub\w*|kolacja\s+we\s+dwoje|kino\s+we\s+dwoje|wieczor\s+we\s+dwoje)\b"),
    ),
    (
        ("household",),
        0.84,
        "semantyka (dom / serwis)",
        re.compile(
            r"\b("
            r"kominiarz\w*|hydraulik\w*|elektryk\w*|"
            r"przeglad\s+(pieca|kotla|gaz\w*|kominiars\w*|klima\w*)|"
            r"serwis\s+(pieca|kotla|klimatyzacj\w*|ogrzew\w*)|"
            r"montaz\s+(klima\w*|pieca|kotla)|kurier\b|dostawa\s+(mebl|agd|pacz)|"
            r"spoldzielni\w*|zebranie\s+wspolnot\w*|remont\w*\s+mieszkan\w*"
            r")\b"
        ),
    ),
)

# Polish semantic prototypes for E5-Large zero-shot fallback
_E5_PROTOTYPE_PHRASES: dict[str, tuple[str, ...]] = {
    "romek": (
        "przedszkole dziecka zajęcia adaptacja zebranie rodziców",
        "pediatra szczepienie bilans zdrowia małego dziecka",
        "urodziny kolegi w sali zabaw bawialnia plac zabaw basen dla dzieci",
        "jasełka dzień babci i dziadka bal karnawałowy w przedszkolu",
    ),
    "marta": (
        "manicure hybrydowy pedicure studio paznokci kosmetyczka brwi rzęsy",
        "wizyta u ginekologa położnej badania kobiet",
        "fryzjerka koloryzacja włosów makijaż pilates joga z koleżankami",
    ),
    "przemek": (
        "barber męski fryzjer strzyżenie brody",
        "wizyta u urologa męski wypad piwo z kolegami",
    ),
    "family": (
        "wakacje rodzinny wyjazd lot samolotem hotel zwiedzanie",
        "wigilia święta obiad u dziadków babci odwiedziny rodziny goście",
    ),
    "household": (
        "przegląd pieca kominiarz hydraulik elektryk serwis klimatyzacji mieszkanie",
        "odbiór paczki kurier dostawa do domu zebranie wspólnoty mieszkaniowej",
    ),
}

_PROTO_LOCK = threading.Lock()
_PROTO_CACHE: dict[int, dict[str, list[float]]] = {}
_HINT_CACHE_LOCK = threading.Lock()
_L3_HINTS_CACHE: tuple[float, dict[str, list[str]]] | None = None


@dataclass(frozen=True)
class CalendarSubjectGuess:
    concerns: tuple[str, ...]
    concerns_label: str
    clean_summary: str
    method: str  # 'prefix' | 'mention' | 'attendee' | 'semantic' | 'calendar_owner' | 'shared_default'
    confidence: float
    reason: str


def _fold(text: str) -> str:
    s = (text or "").strip().lower()
    s = s.replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def format_concerns_label(concerns: Sequence[str]) -> str:
    ordered = _normalize_concerns(concerns)
    if not ordered or ordered == ("household",):
        return "Wspólne / Dom"
    if set(ordered) == {"przemek", "marta", "romek"}:
        return "Cała rodzina"
    names = [RESIDENT_DISPLAY.get(c, c.capitalize()) for c in ordered]
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} i {names[1]}"
    return ", ".join(names[:-1]) + f" i {names[-1]}"


def _normalize_concerns(raw: Sequence[str]) -> tuple[str, ...]:
    vals = {str(x).strip().lower() for x in (raw or ()) if str(x).strip()}
    if not vals:
        return ("household",)
    if "family" in vals:
        vals.discard("family")
        vals.update(CORE_RESIDENTS)
    residents = [r for r in CORE_RESIDENTS if r in vals]
    if residents:
        return tuple(residents)
    if "household" in vals:
        return ("household",)
    return tuple(sorted(vals))


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def _avg_vectors(vecs: Sequence[Sequence[float]]) -> list[float]:
    if not vecs:
        return []
    dim = len(vecs[0])
    acc = [0.0] * dim
    for v in vecs:
        for i, val in enumerate(v):
            acc[i] += float(val)
    norm = math.sqrt(sum(x * x for x in acc)) or 1.0
    return [x / norm for x in acc]


def _get_static_centroids(embedder: Any) -> dict[str, list[float]]:
    eid = id(embedder)
    with _PROTO_LOCK:
        cached = _PROTO_CACHE.get(eid)
        if cached is not None:
            return cached
    out: dict[str, list[float]] = {}
    try:
        for bucket, phrases in _E5_PROTOTYPE_PHRASES.items():
            vecs = [embedder.embed_passage(p) for p in phrases]
            vecs = [v for v in vecs if v]
            if vecs:
                out[bucket] = _avg_vectors(vecs)
    except Exception as exc:
        log.debug("Calendar subject E5 prototype init skipped: %s", exc)
        return {}
    with _PROTO_LOCK:
        _PROTO_CACHE[eid] = out
    return out


def _build_alias_lookup(person_registry: Any | None) -> dict[str, str]:
    """Map unique folded aliases of core residents (Przemek/Marta/Romek) to canonical person_id."""
    if person_registry is None or not hasattr(person_registry, "all"):
        return {}
    raw_hits: dict[str, set[str]] = {}
    try:
        for p in person_registry.all():
            pid = str(getattr(p, "person_id", "") or "").strip().lower()
            if pid not in CORE_RESIDENTS:
                continue
            candidates = [pid, str(getattr(p, "display_name", "") or "")]
            candidates.extend(str(a) for a in (getattr(p, "aliases", ()) or ()))
            for cand in candidates:
                fc = _fold(cand)
                if len(fc) < 3:
                    continue
                # Skip shared surname alone (e.g. "swiercz")
                if fc in ("swiercz", "dom", "rodzina"):
                    continue
                raw_hits.setdefault(fc, set()).add(pid)
                first_tok = fc.split()[0]
                if len(first_tok) >= 3 and first_tok not in ("swiercz", "pani", "pan"):
                    raw_hits.setdefault(first_tok, set()).add(pid)
    except Exception:
        return {}
    return {tok: next(iter(pids)) for tok, pids in raw_hits.items() if len(pids) == 1}


def _parse_prefix_who(who_raw: str, alias_map: Mapping[str, str]) -> tuple[str, ...] | None:
    """Parse prefix token(s) such as `Marta`, `Przemek i Marta`, `M+R`, `Wszyscy`, `Dom`."""
    folded = _fold(who_raw)
    if not folded or len(folded) > 36:
        return None
    # Direct whole-phrase match first (handles `p+m`, `wszyscy`, etc.)
    if folded in _PREFIX_TOKEN_MAP:
        return _PREFIX_TOKEN_MAP[folded]
    if folded in alias_map:
        return (alias_map[folded],)

    # Split compound prefixes (`Przemek i Marta`, `Marta + Romek`, `Marta, Romek`, `Przemek / Marta`)
    parts = [p.strip() for p in re.split(r"(?:\s+i\s+|\s+oraz\s+|\s*[+,/&]\s*)", folded) if p.strip()]
    if not parts or len(parts) > 4:
        return None
    found: list[str] = []
    for part in parts:
        if part in _PREFIX_TOKEN_MAP:
            found.extend(_PREFIX_TOKEN_MAP[part])
        elif part in alias_map:
            found.append(alias_map[part])
        else:
            # Any unknown word in prefix (e.g. "CCAR-F", "Spotkanie", "Wizytówka") rejects prefix match!
            return None
    return _normalize_concerns(found)


def _match_attendees(
    attendees: Sequence[str],
    organizer: str,
    alias_map: Mapping[str, str],
) -> tuple[str, ...] | None:
    found: set[str] = set()
    all_raw = [*(str(a) for a in (attendees or ()) if a), *( [str(organizer)] if organizer else [] )]
    for item in all_raw:
        low = _fold(item)
        if not low:
            continue
        # Ignore automated booking/system senders
        if any(skip in low for skip in ("noreply", "no-reply", "admin@", "terminka", "booksy", "calendar-notification")):
            continue
        for pid, pat in _MENTION_PATTERNS.items():
            # Split email local-part / CN tokens cleanly
            toks = re.sub(r"[@._\-+<>:;=\"',()]+", " ", low)
            if pat.search(toks):
                found.add(pid)
        for alias_tok, pid in alias_map.items():
            if len(alias_tok) >= 3 and re.search(rf"\b{re.escape(alias_tok)}\b", re.sub(r"[@._\-+<>:;=\"',()]+", " ", low)):
                found.add(pid)
    if found:
        return _normalize_concerns(sorted(found))
    return None


def infer_calendar_event_subject(
    *,
    summary: str,
    description: str = "",
    location: str = "",
    owner: str = "household",
    scope: str = "HOUSEHOLD",
    category: str = "shared",
    is_work_busy: bool = False,
    attendees: Sequence[str] = (),
    organizer: str = "",
    person_registry: Any | None = None,
    embedder: Any | None = None,
    household_hints: Mapping[str, Sequence[str]] | None = None,
    hint_vectors: Mapping[str, Sequence[tuple[str, list[float]]]] | None = None,
) -> CalendarSubjectGuess:
    """Estimate who a calendar event concerns (Przemek, Marta, Romek, combinations, or Household)."""
    raw_sum = (summary or "").strip()
    owner_low = (owner or "household").strip().lower()
    scope_up = (scope or "HOUSEHOLD").strip().upper()
    alias_map = _build_alias_lookup(person_registry)

    # 0. Opaque work-busy slot on private work calendar
    if is_work_busy and owner_low in CORE_RESIDENTS:
        return CalendarSubjectGuess(
            concerns=(owner_low,),
            concerns_label=format_concerns_label((owner_low,)),
            clean_summary=raw_sum,
            method="calendar_owner",
            confidence=0.96,
            reason=f"kalendarz służbowy ({RESIDENT_DISPLAY.get(owner_low, owner_low)})",
        )

    # 1. Explicit prefix / bracket tag (highest priority!)
    m_pfx = _PREFIX_RE.match(raw_sum)
    if m_pfx:
        who_raw = (m_pfx.group("br_who") or m_pfx.group("who") or "").strip()
        rest_raw = (m_pfx.group("br_rest") or m_pfx.group("rest") or "").strip()
        parsed_who = _parse_prefix_who(who_raw, alias_map)
        if parsed_who is not None and rest_raw:
            return CalendarSubjectGuess(
                concerns=parsed_who,
                concerns_label=format_concerns_label(parsed_who),
                clean_summary=rest_raw,
                method="prefix",
                confidence=0.98,
                reason=f"prefiks „{who_raw}:”",
            )

    # 2. Explicit Polish inflected name mentions in summary/description/location
    combined_folded = _fold(f"{raw_sum} {description} {location}")
    mentioned: list[str] = []
    for pid, pat in _MENTION_PATTERNS.items():
        if pat.search(combined_folded):
            mentioned.append(pid)
    if not mentioned and _FAMILY_MENTION_RE.search(combined_folded):
        return CalendarSubjectGuess(
            concerns=CORE_RESIDENTS,
            concerns_label=format_concerns_label(CORE_RESIDENTS),
            clean_summary=raw_sum,
            method="mention",
            confidence=0.90,
            reason="wzmianka rodzinna w treści",
        )
    if mentioned:
        norm = _normalize_concerns(mentioned)
        return CalendarSubjectGuess(
            concerns=norm,
            concerns_label=format_concerns_label(norm),
            clean_summary=raw_sum,
            method="mention",
            confidence=0.91,
            reason=f"wzmianka w treści ({format_concerns_label(norm)})",
        )

    # 2b. Attendee / Organizer match against household names & unique aliases
    att_match = _match_attendees(attendees, organizer, alias_map)
    if att_match is not None:
        return CalendarSubjectGuess(
            concerns=att_match,
            concerns_label=format_concerns_label(att_match),
            clean_summary=raw_sum,
            method="attendee",
            confidence=0.88,
            reason=f"uczestnik w zaproszeniu ({format_concerns_label(att_match)})",
        )

    # 3A. High-precision Polish domain semantic rules
    for target_ids, conf, reason, pat in _DOMAIN_RULES:
        if pat.search(combined_folded):
            norm = _normalize_concerns(target_ids)
            return CalendarSubjectGuess(
                concerns=norm,
                concerns_label=format_concerns_label(norm),
                clean_summary=raw_sum,
                method="semantic",
                confidence=conf,
                reason=reason,
            )

    # 3B. Semantic E5-Large estimation (dynamic household exemplars + curated prototypes)
    # Run primarily on shared calendars (or generic events) when an embedder is available
    is_shared = (owner_low not in CORE_RESIDENTS) or (scope_up == "HOUSEHOLD" and category in ("shared", "family"))
    if embedder is not None and raw_sum and is_shared:
        query_txt = f"{raw_sum}. {location}. {description}".strip(" .")[:320]
        try:
            q_vec = embedder.embed_passage(query_txt)
        except Exception:
            q_vec = None

        if q_vec:
            # First compare against real household exemplars (same-calendar prefixed events + L3 facts)
            dyn_scores: dict[str, tuple[float, str]] = {}
            if hint_vectors:
                for pid, items in hint_vectors.items():
                    best_s = 0.0
                    best_lbl = ""
                    for txt_lbl, vec in items:
                        sim = _cosine(q_vec, vec)
                        if sim > best_s:
                            best_s = sim
                            best_lbl = txt_lbl
                    if best_s > 0:
                        dyn_scores[pid] = (best_s, best_lbl)
            elif household_hints:
                for pid, texts in household_hints.items():
                    best_s = 0.0
                    best_lbl = ""
                    for txt_lbl in texts[:12]:
                        try:
                            hv = embedder.embed_passage(str(txt_lbl)[:200])
                        except Exception:
                            continue
                        sim = _cosine(q_vec, hv)
                        if sim > best_s:
                            best_s = sim
                            best_lbl = str(txt_lbl)[:48]
                    if best_s > 0:
                        dyn_scores[pid] = (best_s, best_lbl)

            if dyn_scores:
                ranked_dyn = sorted(dyn_scores.items(), key=lambda kv: kv[1][0], reverse=True)
                top_pid, (top_sim, top_ref) = ranked_dyn[0]
                sec_sim = ranked_dyn[1][1][0] if len(ranked_dyn) > 1 else 0.0
                if top_sim >= 0.835 and (top_sim - sec_sim) >= 0.022:
                    norm = _normalize_concerns((top_pid,))
                    return CalendarSubjectGuess(
                        concerns=norm,
                        concerns_label=format_concerns_label(norm),
                        clean_summary=raw_sum,
                        method="semantic",
                        confidence=round(min(0.87, max(0.68, top_sim - 0.05)), 2),
                        reason=f"semantyka E5 (podobne do: „{top_ref[:40]}”)",
                    )

            # Second compare against static Polish household prototypes
            centroids = _get_static_centroids(embedder)
            if centroids:
                scored = sorted(
                    ((b, _cosine(q_vec, vec)) for b, vec in centroids.items()),
                    key=lambda kv: kv[1],
                    reverse=True,
                )
                top_b, top_s = scored[0]
                sec_s = scored[1][1] if len(scored) > 1 else 0.0
                if top_s >= 0.825 and (top_s - sec_s) >= 0.025:
                    target = CORE_RESIDENTS if top_b == "family" else (top_b,)
                    norm = _normalize_concerns(target)
                    return CalendarSubjectGuess(
                        concerns=norm,
                        concerns_label=format_concerns_label(norm),
                        clean_summary=raw_sum,
                        method="semantic",
                        confidence=round(min(0.84, max(0.66, top_s - 0.06)), 2),
                        reason=f"semantyka E5 ({format_concerns_label(norm)}, {int(round(top_s * 100))}%)",
                    )

    # 4. Safe fallback
    if owner_low in CORE_RESIDENTS:
        return CalendarSubjectGuess(
            concerns=(owner_low,),
            concerns_label=format_concerns_label((owner_low,)),
            clean_summary=raw_sum,
            method="calendar_owner",
            confidence=0.85,
            reason=f"kalendarz ({RESIDENT_DISPLAY.get(owner_low, owner_low)})",
        )

    return CalendarSubjectGuess(
        concerns=("household",),
        concerns_label="Wspólne / Dom",
        clean_summary=raw_sum,
        method="shared_default",
        confidence=0.50,
        reason="wspólny kalendarz (brak jednoznacznej osoby)",
    )


def _load_resident_l3_hints(pg: Any | None) -> dict[str, list[str]]:
    """Load lightweight cached (5 min) per-resident L3 context hints for E5 semantic calendar matching."""
    global _L3_HINTS_CACHE
    if pg is None or not hasattr(pg, "_tx"):
        return {}
    now_m = time.monotonic()
    with _HINT_CACHE_LOCK:
        if _L3_HINTS_CACHE is not None and (now_m - _L3_HINTS_CACHE[0]) < 300.0:
            return {k: list(v) for k, v in _L3_HINTS_CACHE[1].items()}

    hints: dict[str, list[str]] = {r: [] for r in CORE_RESIDENTS}
    try:
        with pg._tx() as cur:
            cur.execute(
                """
                SELECT owner_id, category, content
                FROM memory_l3
                WHERE category IN ('work', 'preferences', 'health', 'schedule', 'hobby', 'family')
                  AND LENGTH(content) BETWEEN 8 AND 260
                ORDER BY confirmed DESC, created_at DESC
                LIMIT 60
                """
            )
            for owner_id, _cat, content in cur.fetchall():
                txt = str(content or "").strip()
                if not txt:
                    continue
                low = _fold(txt)
                # Prefer explicit resident name inside the fact text over DB owner_id (which often defaults to przemek)
                matched = [r for r, pat in _MENTION_PATTERNS.items() if pat.search(low)]
                if len(matched) == 1:
                    if len(hints[matched[0]]) < 10:
                        hints[matched[0]].append(txt[:160])
                elif not matched and str(owner_id or "").lower() in CORE_RESIDENTS:
                    ow = str(owner_id).lower()
                    if len(hints[ow]) < 6:
                        hints[ow].append(txt[:160])
    except Exception as exc:
        log.debug("Could not load L3 resident hints for calendar subject estimator: %s", exc)
        return {}

    with _HINT_CACHE_LOCK:
        _L3_HINTS_CACHE = (now_m, hints)
    return {k: list(v) for k, v in hints.items()}


def enrich_calendar_events_subjects(
    events: Sequence[Any],
    *,
    embedder: Any | None = None,
    person_registry: Any | None = None,
    pg: Any | None = None,
) -> list[Any]:
    """Enrich a list of `CalendarEvent` instances in one pass with `concerns*` & `clean_summary`.

    Learns dynamic hints from explicitly-prefixed events inside the same batch (e.g.
    `"Marta: CCAR-F: Claude..."`) plus recent resident L3 facts so unprefixed shared
    calendar events benefit from real household context.
    """
    if not events:
        return []
    alias_map = _build_alias_lookup(person_registry)

    # First collect same-calendar prefixed examples per single resident (deduplicated)
    hints: dict[str, list[str]] = _load_resident_l3_hints(pg)
    seen_hint: set[tuple[str, str]] = {(k, _fold(t)) for k, vs in hints.items() for t in vs}
    for ev in events:
        raw_sum = str(getattr(ev, "summary", "") or "").strip()
        m_pfx = _PREFIX_RE.match(raw_sum)
        if not m_pfx:
            continue
        who_raw = (m_pfx.group("br_who") or m_pfx.group("who") or "").strip()
        rest_raw = (m_pfx.group("br_rest") or m_pfx.group("rest") or "").strip()
        parsed_who = _parse_prefix_who(who_raw, alias_map)
        if parsed_who and len(parsed_who) == 1 and parsed_who[0] in CORE_RESIDENTS and len(rest_raw) >= 4:
            pid = parsed_who[0]
            key = (pid, _fold(rest_raw))
            if key not in seen_hint:
                seen_hint.add(key)
                hints.setdefault(pid, []).insert(0, rest_raw[:160])

    # Pre-embed dynamic hints ONCE per batch (only if we actually have unprefixed shared events needing E5)
    hint_vectors: dict[str, list[tuple[str, list[float]]]] = {}
    if embedder is not None and any(hints.values()):
        needs_e5 = any(
            not _PREFIX_RE.match(str(getattr(ev, "summary", "") or "").strip())
            and (str(getattr(ev, "owner", "household") or "household").lower() not in CORE_RESIDENTS)
            for ev in events
        )
        if needs_e5:
            for pid, texts in hints.items():
                vecs: list[tuple[str, list[float]]] = []
                for t in texts[:12]:
                    try:
                        v = embedder.embed_passage(t[:200])
                        if v:
                            vecs.append((t, v))
                    except Exception:
                        continue
                if vecs:
                    hint_vectors[pid] = vecs

    out: list[Any] = []
    for ev in events:
        guess = infer_calendar_event_subject(
            summary=str(getattr(ev, "summary", "") or ""),
            description=str(getattr(ev, "description", "") or ""),
            location=str(getattr(ev, "location", "") or ""),
            owner=str(getattr(ev, "owner", "household") or "household"),
            scope=str(getattr(ev, "scope", "HOUSEHOLD") or "HOUSEHOLD"),
            category=str(getattr(ev, "category", "shared") or "shared"),
            is_work_busy=bool(getattr(ev, "is_work_busy", False)),
            attendees=getattr(ev, "attendees", ()) or (),
            organizer=str(getattr(ev, "organizer", "") or ""),
            person_registry=person_registry,
            embedder=embedder,
            hint_vectors=hint_vectors or None,
        )
        if dataclasses.is_dataclass(ev):
            out.append(
                dataclasses.replace(
                    ev,
                    concerns=guess.concerns,
                    concerns_label=guess.concerns_label,
                    concerns_method=guess.method,
                    concerns_confidence=guess.confidence,
                    concerns_reason=guess.reason,
                    clean_summary=guess.clean_summary,
                )
            )
        else:
            out.append(ev)
    return out
