"""100% Local Polish Sentiment Analysis Engine for Alfred (home voice L1 + chat archives).

Design invariants:
- ZERO cloud / ZERO Gemini API calls — all scoring and narrative summaries run 100% locally on Newton.
- Fast hybrid scoring (~10-20 ms/item) combining already-loaded 1024-dim `OnnxE5Embedder` semantic
  prototypes (cached in `/tmp` `.npz`) with a Polish affective lexicon, negation handling, and emoji polarity.
- Supports both continuous background scoring (`score_pending`) and on-demand backfill (`run_backfill`).
- Produces both an instant deterministic Polish descriptive summary (`build_descriptive_summary`) and an
  optional deep narrative synthesis via local Gemma-4-12B (`prompts/skills/sentiment-summary/`).
- Strictly preserves bi-temporal original timestamps (`occurred_at` = L1 `ts` or chat `sent_at`) and
  vault isolation (`PRIVATE:*` hidden unless `include_vaults=True` in debug mode).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .priority_guard import PreemptionStatus, PriorityGuard, SentimentPreemptedError, get_priority_guard

log = logging.getLogger("alfred.sentiment")

SENTIMENT_CONFIG_REDIS_KEY = "alfred:config:sentiment"
SENTIMENT_LEARNED_VER_REDIS_KEY = "alfred:sentiment:learned_ver"
SENTIMENT_RUN_LOCK_REDIS_KEY = "alfred:sentiment:run_lock"
SENTIMENT_LAST_RUN_REDIS_KEY = "alfred:sentiment:last_run"
DEFAULT_SENTIMENT_INTERVAL_MINUTES = 15

_LOCAL_SENTIMENT_RUN_LOCK = threading.Lock()
_LOCAL_SENTIMENT_RUN_OWNER: str | None = None

SENTIMENT_MODEL_CATALOG: dict[str, dict[str, str]] = {
    "gemma": {
        "id": "gemma",
        "label": "Gemma-4-12B (lokalny, Node 0)",
        "slot": "night",
        "kind": "llm",
        "display_model": "gemma-4-12b (100% lokalnie)",
    },
    "bocian": {
        "id": "bocian",
        "label": "Bocian S 1.01 (lokalny, Node 1 — szybki)",
        "slot": "continuous",
        "kind": "llm",
        "display_model": "bocian-s-1.01 (100% lokalnie)",
    },
    "qwen-flash": {
        "id": "qwen-flash",
        "label": "Qwen3.8-Flash (lokalny, profil night)",
        "slot": "weekly",
        "kind": "llm",
        "display_model": "qwen3.8-flash (100% lokalnie)",
    },
    "e5_lexicon": {
        "id": "e5_lexicon",
        "label": "E5-Large + Leksykon PL (lokalny CPU, bez LLM)",
        "slot": "cpu",
        "kind": "heuristic",
        "display_model": "e5+lexicon+thread (instant)",
    },
}

VALID_SENTIMENT_PRIMARY_MODELS: tuple[str, ...] = tuple(SENTIMENT_MODEL_CATALOG.keys())
VALID_SENTIMENT_FALLBACK_MODELS: tuple[str, ...] = (*SENTIMENT_MODEL_CATALOG.keys(), "none")
VALID_SENTIMENT_POLICIES: tuple[str, ...] = ("primary_with_fallback", "primary_only", "fallback_only")
VALID_SENTIMENT_LLM_SCOPES: tuple[str, ...] = ("summary_only", "summary_and_uncertain", "summary_and_all_threads")
VALID_SENTIMENT_PREEMPT_ACTIONS: tuple[str, ...] = ("yield_and_resume", "fallback_model", "abort")


def _parse_bool_env(val: Any, default: bool = True) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or str(val).strip() == "":
        return default
    return str(val).strip().lower() not in ("0", "false", "off", "no", "nie")


def normalize_sentiment_model_config(raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Validate & normalize Sentiment model & preemption configuration with safe local-only defaults."""
    src = dict(raw or {})
    primary = str(src.get("primary_model") or os.environ.get("ALFRED_SENTIMENT_PRIMARY_MODEL") or "gemma").strip().lower()
    if primary not in VALID_SENTIMENT_PRIMARY_MODELS:
        primary = "gemma"
    fallback = str(src.get("fallback_model") or os.environ.get("ALFRED_SENTIMENT_FALLBACK_MODEL") or "bocian").strip().lower()
    if fallback not in VALID_SENTIMENT_FALLBACK_MODELS:
        fallback = "e5_lexicon"
    policy = str(src.get("model_policy") or os.environ.get("ALFRED_SENTIMENT_MODEL_POLICY") or "primary_with_fallback").strip().lower()
    if policy not in VALID_SENTIMENT_POLICIES:
        policy = "primary_with_fallback"
    llm_scope = str(src.get("llm_scope") or os.environ.get("ALFRED_SENTIMENT_LLM_SCOPE") or "summary_only").strip().lower()
    if llm_scope not in VALID_SENTIMENT_LLM_SCOPES:
        llm_scope = "summary_only"
    p_crit = _parse_bool_env(
        src.get("preempt_on_critical") if "preempt_on_critical" in src else os.environ.get("ALFRED_SENTIMENT_PREEMPT_CRITICAL"),
        default=True,
    )
    p_drm = _parse_bool_env(
        src.get("preempt_on_dreaming") if "preempt_on_dreaming" in src else os.environ.get("ALFRED_SENTIMENT_PREEMPT_DREAMING"),
        default=True,
    )
    p_act = str(src.get("preempt_action") or os.environ.get("ALFRED_SENTIMENT_PREEMPT_ACTION") or "yield_and_resume").strip().lower()
    if p_act not in VALID_SENTIMENT_PREEMPT_ACTIONS:
        p_act = "yield_and_resume"
    wk_dig = _parse_bool_env(
        src.get("weekly_digest_enabled") if "weekly_digest_enabled" in src else os.environ.get("ALFRED_SENTIMENT_WEEKLY_DIGEST"),
        default=False,
    )
    raw_iv = (
        src.get("auto_interval_minutes")
        if "auto_interval_minutes" in src and src.get("auto_interval_minutes") is not None
        else os.environ.get("ALFRED_SENTIMENT_INTERVAL_MINUTES")
    )
    iv_explicit_zero = False
    try:
        iv_parsed = int(str(raw_iv).strip()) if (raw_iv is not None and str(raw_iv).strip() != "") else DEFAULT_SENTIMENT_INTERVAL_MINUTES
    except (TypeError, ValueError):
        iv_parsed = DEFAULT_SENTIMENT_INTERVAL_MINUTES
    if iv_parsed <= 0:
        iv_explicit_zero = True
        iv_minutes = DEFAULT_SENTIMENT_INTERVAL_MINUTES
    else:
        iv_minutes = max(1, min(1440, iv_parsed))

    raw_auto_en = (
        src.get("auto_enabled")
        if "auto_enabled" in src and src.get("auto_enabled") is not None
        else os.environ.get("ALFRED_SENTIMENT_AUTO_ENABLED")
    )
    auto_enabled = False if iv_explicit_zero else _parse_bool_env(raw_auto_en, default=True)

    return {
        "primary_model": primary,
        "fallback_model": fallback,
        "model_policy": policy,
        "llm_scope": llm_scope,
        "preempt_on_critical": p_crit,
        "preempt_on_dreaming": p_drm,
        "preempt_action": p_act,
        "weekly_digest_enabled": wk_dig,
        "auto_enabled": auto_enabled,
        "auto_interval_minutes": iv_minutes,
    }


def try_acquire_sentiment_run_lock(redis_client: Any, owner: str, *, ttl_s: int = 900) -> bool:
    """Acquire non-overlapping process + cross-container lock for background sentiment analysis.

    Returns False immediately if another automatic tick or manual backfill is still running.
    """
    global _LOCAL_SENTIMENT_RUN_OWNER
    owner_s = str(owner or f"sentiment-{time.time_ns()}").strip()
    ttl = max(60, int(ttl_s or 900))
    if not _LOCAL_SENTIMENT_RUN_LOCK.acquire(blocking=False):
        return False
    if redis_client is not None:
        try:
            ok = bool(redis_client.set(SENTIMENT_RUN_LOCK_REDIS_KEY, owner_s, nx=True, ex=ttl))
            if not ok:
                _LOCAL_SENTIMENT_RUN_LOCK.release()
                return False
        except Exception:
            pass
    _LOCAL_SENTIMENT_RUN_OWNER = owner_s
    return True


def refresh_sentiment_run_lock(redis_client: Any, owner: str, *, ttl_s: int = 900) -> None:
    """Extend TTL on the cross-container sentiment lock while the owning run is still active."""
    if redis_client is None:
        return
    owner_s = str(owner or "").strip()
    if not owner_s:
        return
    try:
        cur = redis_client.get(SENTIMENT_RUN_LOCK_REDIS_KEY)
        cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else (str(cur) if cur is not None else "")
        if cur_s == owner_s:
            redis_client.expire(SENTIMENT_RUN_LOCK_REDIS_KEY, max(60, int(ttl_s or 900)))
    except Exception:
        pass


def release_sentiment_run_lock(redis_client: Any, owner: str) -> None:
    """Release sentiment run lock only if still owned by `owner`."""
    global _LOCAL_SENTIMENT_RUN_OWNER
    owner_s = str(owner or "").strip()
    if redis_client is not None and owner_s:
        try:
            cur = redis_client.get(SENTIMENT_RUN_LOCK_REDIS_KEY)
            cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else (str(cur) if cur is not None else "")
            if cur_s == owner_s:
                redis_client.delete(SENTIMENT_RUN_LOCK_REDIS_KEY)
        except Exception:
            pass
    if _LOCAL_SENTIMENT_RUN_OWNER == owner_s:
        _LOCAL_SENTIMENT_RUN_OWNER = None
        try:
            _LOCAL_SENTIMENT_RUN_LOCK.release()
        except RuntimeError:
            pass


def get_sentiment_run_lock_owner(redis_client: Any = None) -> str | None:
    """Return current owner string if a sentiment run is active (local or cross-container Redis)."""
    if _LOCAL_SENTIMENT_RUN_OWNER:
        return _LOCAL_SENTIMENT_RUN_OWNER
    if redis_client is not None:
        try:
            cur = redis_client.get(SENTIMENT_RUN_LOCK_REDIS_KEY)
            if cur:
                return cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else str(cur)
        except Exception:
            pass
    return None


def clear_stale_sentiment_run_lock(redis_client: Any, source_prefix: str) -> bool:
    """Clear an orphaned Redis sentiment run lock left behind after container restart."""
    if redis_client is None or not source_prefix:
        return False
    pfx = f"{str(source_prefix).strip()}:"
    try:
        cur = redis_client.get(SENTIMENT_RUN_LOCK_REDIS_KEY)
        if not cur:
            return False
        cur_s = cur.decode("utf-8") if isinstance(cur, (bytes, bytearray)) else str(cur)
        if cur_s.startswith(pfx):
            redis_client.delete(SENTIMENT_RUN_LOCK_REDIS_KEY)
            return True
    except Exception:
        pass
    return False


def record_sentiment_last_run(
    redis_client: Any,
    *,
    status: str = "ok",
    detail: str = "",
    scored: int = 0,
    threads_scored: int = 0,
) -> dict[str, Any]:
    now_iso = dt.datetime.now().astimezone().isoformat()
    payload = {
        "status": str(status or "ok"),
        "detail": str(detail or ""),
        "scored": int(scored or 0),
        "threads_scored": int(threads_scored or 0),
        "finished_ts": time.time(),
        "finished_at": now_iso,
    }
    if redis_client is not None:
        try:
            redis_client.set(SENTIMENT_LAST_RUN_REDIS_KEY, json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass
    return payload


def load_sentiment_last_run(redis_client: Any) -> dict[str, Any] | None:
    if redis_client is None:
        return None
    try:
        raw = redis_client.get(SENTIMENT_LAST_RUN_REDIS_KEY)
        if raw:
            txt = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            obj = json.loads(txt)
            if isinstance(obj, dict):
                return obj
    except Exception:
        pass
    return None


def load_sentiment_model_config(redis_client: Any = None) -> dict[str, Any]:
    """Read live Sentiment model config from Redis (shared cross-container) with env fallback."""
    if redis_client is not None:
        try:
            raw = redis_client.get(SENTIMENT_CONFIG_REDIS_KEY)
            if raw:
                txt = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                parsed = json.loads(txt)
                if isinstance(parsed, Mapping):
                    return normalize_sentiment_model_config(parsed)
        except Exception:
            pass
    return normalize_sentiment_model_config(None)


def resolve_sentiment_model_chain(cfg: Mapping[str, Any]) -> list[str]:
    """Return ordered list of candidate models according to `model_policy` (primary / fallback / both)."""
    norm = normalize_sentiment_model_config(cfg)
    pol = norm["model_policy"]
    prim = norm["primary_model"]
    fb = norm["fallback_model"]
    if pol == "primary_only":
        return [prim]
    if pol == "fallback_only":
        return [fb] if fb != "none" else ["e5_lexicon"]
    chain = [prim]
    if fb != "none" and fb != prim:
        chain.append(fb)
    return chain


def model_blocked_by_preemption(
    model_id: str,
    st: PreemptionStatus,
    cfg: Mapping[str, Any],
) -> bool:
    """Return True if `model_id` must yield under the active `PreemptionStatus` & config."""
    meta = SENTIMENT_MODEL_CATALOG.get(model_id)
    if not meta or meta["kind"] == "heuristic":
        return False
    slot = meta["slot"]
    norm = normalize_sentiment_model_config(cfg)
    crit = bool(st.critical_active and norm["preempt_on_critical"])
    drm = bool(st.dreaming_active and norm["preempt_on_dreaming"])
    if not crit and not drm:
        return False
    # Direct slot collision always yields (Bocian <-> critical voice/chat, Gemma/Qwen <-> dreaming)
    if slot in st.blocking_slots:
        return True
    # Under `yield_and_resume` or `abort`, ANY local LLM yields during critical/dreaming to preserve NUMA/RAM bandwidth
    if norm["preempt_action"] in ("yield_and_resume", "abort"):
        return True
    return False


def _probe_local_llm_slot_ready(llm: Any, slot: str) -> bool:
    """Quick non-blocking health probe for a local llama-server slot (`continuous` / `night` / `weekly`)."""
    urls = getattr(llm, "urls", None)
    if slot == "weekly":
        base = getattr(llm, "weekly_url", None)
    elif isinstance(urls, Mapping):
        base = urls.get(slot)
    else:
        return True  # Minimal mock LLM in unit tests
    if not base:
        return False
    try:
        import ssl  # noqa: PLC0415
        import urllib.request  # noqa: PLC0415

        url_s = f"{str(base).rstrip('/')}/health"
        ctx = None
        if url_s.startswith("https://"):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(url_s, timeout=1.5, context=ctx) as hr:
            data = json.loads(hr.read().decode("utf-8"))
        return isinstance(data, dict) and data.get("status") == "ok" and int(data.get("slots_idle", 1)) > 0
    except Exception:
        return False

VALID_SENTIMENT_CATEGORIES: tuple[str, ...] = (
    "residents_dm",
    "home_voice",
    "group_chats",
    "other_dm",
)

CATEGORY_LABELS_PL: dict[str, str] = {
    "all": "wszystkie źródła (dom + czaty)",
    "residents_dm": "czaty 1:1 pomiędzy domownikami (Przemek ↔ Marta)",
    "home_voice": "wypowiedzi głosowe w domu (mikrofony L1)",
    "group_chats": "czaty grupowe (WhatsApp / Messenger / Signal)",
    "other_dm": "pozostałe czaty 1:1",
}

ARC_LABELS_PL: dict[str, tuple[str, str]] = {
    "resolution_positive": ("Napięcie → uspokojenie", "📉→📈"),
    "escalation": ("Eskalacja napięcia", "📈→📉"),
    "sustained_positive": ("Stabilnie ciepły wątek", "☀️"),
    "sustained_negative": ("Utrzymujące się napięcie", "⛈️"),
    "mixed_dynamic": ("Zmienna dynamika", "🌊"),
    "steady_neutral": ("Rzeczowy / organizacyjny", "⚖️"),
}

_LAUGHTER_RE = re.compile(r"(?:😂|🤣|\b(?:haha+|hehe+|hihi+|buahaha+|xdd?)\b)", re.IGNORECASE)

_TRIVIAL_RE = re.compile(
    r"^\s*(?:"
    r"\[(?:zdj[eę]cie|obraz|film|wideo|naklejka|sticker|plik|za[łl][aą]cznik|audio|g[łl]os[oó]wka|lokalizacja|kontakt)[^\]]*\]"
    r"|https?://\S+"
    r"|ok|oki|okej|k|kk|spoko|tak|nie|no|aha|yhm|hm+|hmm+|\.+|\?+|!+"
    r")\s*$",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Polish Semantic Prototypes (1024-dim E5 cosine similarity)
# ---------------------------------------------------------------------------

_VALENCE_PROTOTYPES: dict[str, tuple[str, ...]] = {
    "positive": (
        "Dziękuję bardzo, super to załatwiłeś, jestem Ci wdzięczna.",
        "Ale się cieszę, świetnie poszło, brawo dla nas!",
        "Kocham Cię, dziękuję za miły dzień i wsparcie.",
        "Super pomysł, chętnie pojedziemy, będzie rewelacyjnie!",
        "Romek był dzisiaj taki radosny i grzeczny, cudownie się bawił.",
        "Haha ale śmieszne, uśmiałem się do łez, świetny żart!",
        "Wspaniała wiadomość, gratulacje, bardzo się cieszę!",
        "Wszystko się udało, piękna pogoda i super atmosfera w domu.",
        "Dzięki skarbie, jesteś najlepsza, bardzo mi pomogłaś.",
        "Smaczny obiad, miło spędziliśmy razem wieczór.",
        "Świetnie to wygląda, dobra robota, jestem zadowolony.",
        "Cudownie, nie mogę się doczekać naszego wyjazdu!",
    ),
    "neutral": (
        "Kup proszę mleko, chleb i masło wracając z pracy.",
        "O której jutro odbieramy Romka z przedszkola?",
        "Faktura za klimatyzację wynosi 2700 złotych, płatna do piątku.",
        "Wyjazd zaplanowany jest na 6 stycznia, ruszamy o ósmej rano.",
        "Wysłali wiadomość z przedszkola w sprawie zebrania rodziców.",
        "Paczka jest już w paczkomacie, kod odbioru wysłałem wcześniej.",
        "Prześlij proszę numer konta albo link do tego produktu.",
        "Spotkanie przeniesiono na czwartek na godzinę piętnastą.",
        "Jutro ma padać deszcz, weź kurtkę przeciwdeszczową.",
        "Sprawdź proszę czy zamknęliśmy drzwi na taras.",
        "Zastanawiam się jaki model wybrać, porównam parametry.",
        "Będę w domu około siedemnastej trzydzieści.",
        "Czy pamiętasz gdzie położyliśmy klucze albo dokumenty?",
        "Nie wiem jeszcze dokładnie, sprawdzę później i dam Ci znać.",
        "Wysłałem Ci link i zdjęcie, rzuć okiem w wolnej chwili.",
        "Romek już śpi, zjadł kolację, wszystko spakowane na jutro.",
        "Czy jedziemy dzisiaj autem czy idziemy pieszo?",
    ),
    "negative": (
        "Mam już dość, jestem strasznie zmęczony i wkurzony tą sytuacją.",
        "Znowu zapomniałeś o tym, ile razy można prosić o to samo?!",
        "To jest jakaś masakra i totalna porażka, nic nie działa.",
        "Strasznie mnie to denerwuje i stresuje, nie daję już rady.",
        "Przykro mi i jestem zawiedziona, nie tak się umawialiśmy.",
        "Bardzo się martwię, bo znowu jest problem i nikt nie odpowiada.",
        "Fatalna obsługa, szkoda nerwów i straconego czasu.",
        "Nie mam już siły na te ciągłe kłótnie i pretensje.",
        "Boli mnie głowa, wszystko dzisiaj idzie nie tak, beznadziejny dzień.",
        "Złości mnie to, że ciągle muszę wszystko załatwiać sam.",
        "To było nie fair i bardzo przykre zachowanie.",
        "Koszmarny korek, znowu się spóźnimy, co za chaos!",
    ),
}

_EMOTION_PROTOTYPES: dict[str, tuple[str, ...]] = {
    "ciepło/radość": (
        "Kocham Cię, cudownie spędziliśmy czas, ale się cieszę!",
        "Romek taki szczęśliwy i uśmiechnięty, piękny dzień!",
        "Wspaniała wiadomość, nie mogę się doczekać, rewelacja!",
    ),
    "wdzięczność/wsparcie": (
        "Dziękuję bardzo za pomoc, jesteś super, doceniam to!",
        "Nie martw się, ogarniemy to razem, pomogę Ci ze wszystkim.",
        "Dzięki że o tym pamiętałeś, świetna robota!",
    ),
    "humor/luz": (
        "Haha ale śmieszne, padłem ze śmiechu, dobry żart!",
        "Hehe no nieźle, niezły numer, luzik!",
    ),
    "logistyka/sprawy": (
        "Kup mleko i chleb, o której odbieramy Romka z przedszkola?",
        "Faktura, termin spotkania, adres, przelew i lista zakupów.",
        "Będę w domu o osiemnastej, paczka czeka w paczkomacie.",
    ),
    "stres/pośpiech": (
        "Nie wyrobimy się na czas, straszny pośpiech, korek i napięty grafik!",
        "Dużo stresu w pracy, za dużo rzeczy naraz, wszystko na wczoraj.",
    ),
    "zmęczenie": (
        "Padam z nóg, jestem wykończony, nie mam już siły, ledwo żyję.",
        "Nieprzespana noc, boli mnie głowa, potrzebuję odpoczynku.",
    ),
    "napięcie/irytacja": (
        "Wkurza mnie to, znowu to samo, ile razy mam powtarzać?!",
        "Totalna masakra, bez sensu, denerwuje mnie to i mam dość!",
    ),
    "troska/niepokój": (
        "Martwię się o zdrowie, gorączka, lekarz, oby wszystko było dobrze.",
        "Trochę się boję i niepokoję, czy zdążymy i jak to wyjdzie.",
    ),
}

# ---------------------------------------------------------------------------
# Polish Lexical, Negation & Emoji Boosters (folded without diacritics)
# ---------------------------------------------------------------------------

_POS_PHRASES: tuple[tuple[str, float, str], ...] = (
    ("kocham cie", 0.90, "ciepło/radość"),
    ("bardzo dziekuje", 0.78, "wdzięczność/wsparcie"),
    ("dziekuje bardzo", 0.78, "wdzięczność/wsparcie"),
    ("wielkie dzieki", 0.72, "wdzięczność/wsparcie"),
    ("dobra robota", 0.70, "wdzięczność/wsparcie"),
    ("swietny pomysl", 0.72, "ciepło/radość"),
    ("super pomysl", 0.70, "ciepło/radość"),
    ("nie moge sie doczekac", 0.75, "ciepło/radość"),
    ("bardzo sie ciesze", 0.80, "ciepło/radość"),
    ("nie ma problemu", 0.40, "wdzięczność/wsparcie"),
    ("nie ma za co", 0.45, "wdzięczność/wsparcie"),
    ("nie jest zle", 0.30, "wdzięczność/wsparcie"),
    ("wszystko dobrze", 0.50, "ciepło/radość"),
    ("udalo sie", 0.60, "ciepło/radość"),
    ("caluje", 0.75, "ciepło/radość"),
    ("buziaki", 0.75, "ciepło/radość"),
    ("sciskam", 0.68, "ciepło/radość"),
)

_NEG_PHRASES: tuple[tuple[str, float, str], ...] = (
    ("mam dosc", -0.82, "napięcie/irytacja"),
    ("mam juz dosc", -0.88, "napięcie/irytacja"),
    ("nie mam sily", -0.72, "zmęczenie"),
    ("nie daje rady", -0.78, "zmęczenie"),
    ("ile razy", -0.60, "napięcie/irytacja"),
    ("znowu zapomnial", -0.70, "napięcie/irytacja"),
    ("bez sensu", -0.58, "napięcie/irytacja"),
    ("szkoda nerwow", -0.68, "napięcie/irytacja"),
    ("nie podoba mi sie", -0.62, "napięcie/irytacja"),
    ("nie lubie", -0.52, "napięcie/irytacja"),
    ("nie chce mi sie", -0.45, "zmęczenie"),
    ("boli mnie", -0.55, "troska/niepokój"),
    ("martwie sie", -0.55, "troska/niepokój"),
    ("przykro mi", -0.55, "troska/niepokój"),
    ("nie fair", -0.62, "napięcie/irytacja"),
    ("padam z nog", -0.62, "zmęczenie"),
    ("nie wyrobie", -0.55, "stres/pośpiech"),
    ("nie zdazymy", -0.52, "stres/pośpiech"),
)

_POS_STEMS: tuple[tuple[str, float, str], ...] = (
    ("dziekuj", 0.62, "wdzięczność/wsparcie"),
    ("dzieki", 0.50, "wdzięczność/wsparcie"),
    ("kocham", 0.85, "ciepło/radość"),
    ("uwielbi", 0.72, "ciepło/radość"),
    ("cudown", 0.78, "ciepło/radość"),
    ("wspanial", 0.78, "ciepło/radość"),
    ("rewelac", 0.75, "ciepło/radość"),
    ("swietn", 0.68, "ciepło/radość"),
    ("fantastycz", 0.75, "ciepło/radość"),
    ("genialn", 0.72, "ciepło/radość"),
    ("super", 0.56, "ciepło/radość"),
    ("ekstra", 0.55, "ciepło/radość"),
    ("fajn", 0.48, "ciepło/radość"),
    ("brawo", 0.70, "wdzięczność/wsparcie"),
    ("gratulac", 0.72, "ciepło/radość"),
    ("ciesz", 0.68, "ciepło/radość"),
    ("rados", 0.68, "ciepło/radość"),
    ("szczesl", 0.72, "ciepło/radość"),
    ("usmiech", 0.60, "ciepło/radość"),
    ("milo", 0.52, "ciepło/radość"),
    ("sympatycz", 0.52, "ciepło/radość"),
    ("smaczn", 0.50, "ciepło/radość"),
    ("piekn", 0.58, "ciepło/radość"),
    ("pysz", 0.60, "ciepło/radość"),
    ("zadowol", 0.60, "ciepło/radość"),
    ("wdziecz", 0.68, "wdzięczność/wsparcie"),
    ("doceni", 0.62, "wdzięczność/wsparcie"),
    ("najlepsz", 0.62, "ciepło/radość"),
    ("pomogl", 0.52, "wdzięczność/wsparcie"),
    ("wsparci", 0.55, "wdzięczność/wsparcie"),
    ("haha", 0.52, "humor/luz"),
    ("hehe", 0.46, "humor/luz"),
    ("smieszn", 0.52, "humor/luz"),
    ("zabawn", 0.50, "humor/luz"),
    ("polecam", 0.45, "wdzięczność/wsparcie"),
)

_NEG_STEMS: tuple[tuple[str, float, str], ...] = (
    ("wkurz", -0.82, "napięcie/irytacja"),
    ("wkurw", -0.92, "napięcie/irytacja"),
    ("denerw", -0.72, "napięcie/irytacja"),
    ("iryt", -0.72, "napięcie/irytacja"),
    ("zlosc", -0.74, "napięcie/irytacja"),
    ("wsciek", -0.82, "napięcie/irytacja"),
    ("masakr", -0.76, "napięcie/irytacja"),
    ("dramat", -0.68, "napięcie/irytacja"),
    ("koszmar", -0.78, "napięcie/irytacja"),
    ("porazk", -0.72, "napięcie/irytacja"),
    ("fataln", -0.72, "napięcie/irytacja"),
    ("okropn", -0.72, "napięcie/irytacja"),
    ("beznadziej", -0.78, "napięcie/irytacja"),
    ("tragiczn", -0.72, "napięcie/irytacja"),
    ("klotni", -0.78, "napięcie/irytacja"),
    ("pretensj", -0.68, "napięcie/irytacja"),
    ("awantur", -0.82, "napięcie/irytacja"),
    ("szlag", -0.78, "napięcie/irytacja"),
    ("kurde", -0.45, "napięcie/irytacja"),
    ("cholera", -0.68, "napięcie/irytacja"),
    ("stres", -0.62, "stres/pośpiech"),
    ("zmeczon", -0.58, "zmęczenie"),
    ("wykonczon", -0.72, "zmęczenie"),
    ("przemeczon", -0.68, "zmęczenie"),
    ("smutn", -0.60, "troska/niepokój"),
    ("przykro", -0.58, "troska/niepokój"),
    ("zawiedz", -0.68, "troska/niepokój"),
    ("rozczarow", -0.68, "troska/niepokój"),
    ("martwi", -0.52, "troska/niepokój"),
    ("niepoko", -0.55, "troska/niepokój"),
    ("boje", -0.48, "troska/niepokój"),
    ("chorob", -0.42, "troska/niepokój"),
    ("goraczk", -0.48, "troska/niepokój"),
    ("problem", -0.34, "stres/pośpiech"),
    ("zepsul", -0.50, "napięcie/irytacja"),
    ("awari", -0.48, "stres/pośpiech"),
    ("spozn", -0.42, "stres/pośpiech"),
    ("chaos", -0.58, "stres/pośpiech"),
    ("slabo", -0.46, "napięcie/irytacja"),
    ("kiepsk", -0.52, "napięcie/irytacja"),
    ("glupi", -0.58, "napięcie/irytacja"),
    ("niemil", -0.58, "napięcie/irytacja"),
)

_POS_EMOJIS: dict[str, tuple[float, str]] = {
    "❤️": (0.75, "ciepło/radość"),
    "❤": (0.75, "ciepło/radość"),
    "🥰": (0.80, "ciepło/radość"),
    "😍": (0.78, "ciepło/radość"),
    "😘": (0.75, "ciepło/radość"),
    "😊": (0.60, "ciepło/radość"),
    "😁": (0.62, "ciepło/radość"),
    "😄": (0.62, "ciepło/radość"),
    "😃": (0.60, "ciepło/radość"),
    "🙂": (0.35, "ciepło/radość"),
    "😂": (0.58, "humor/luz"),
    "🤣": (0.62, "humor/luz"),
    "😉": (0.40, "humor/luz"),
    "👍": (0.45, "wdzięczność/wsparcie"),
    "👏": (0.60, "wdzięczność/wsparcie"),
    "🎉": (0.68, "ciepło/radość"),
    "🥳": (0.72, "ciepło/radość"),
    "🙏": (0.45, "wdzięczność/wsparcie"),
    "💪": (0.50, "wdzięczność/wsparcie"),
    "🤗": (0.65, "ciepło/radość"),
    "💕": (0.75, "ciepło/radość"),
    "💖": (0.75, "ciepło/radość"),
    "🌟": (0.55, "ciepło/radość"),
}

_NEG_EMOJIS: dict[str, tuple[float, str]] = {
    "😡": (-0.85, "napięcie/irytacja"),
    "🤬": (-0.92, "napięcie/irytacja"),
    "😠": (-0.75, "napięcie/irytacja"),
    "😤": (-0.65, "napięcie/irytacja"),
    "😢": (-0.68, "troska/niepokój"),
    "😭": (-0.72, "troska/niepokój"),
    "😞": (-0.62, "troska/niepokój"),
    "😔": (-0.58, "troska/niepokój"),
    "😟": (-0.55, "troska/niepokój"),
    "😩": (-0.65, "zmęczenie"),
    "😫": (-0.68, "zmęczenie"),
    "😣": (-0.58, "stres/pośpiech"),
    "😖": (-0.60, "stres/pośpiech"),
    "💔": (-0.78, "troska/niepokój"),
    "👎": (-0.58, "napięcie/irytacja"),
    "😒": (-0.52, "napięcie/irytacja"),
    "🤦": (-0.48, "napięcie/irytacja"),
    "😰": (-0.62, "stres/pośpiech"),
    "😨": (-0.62, "troska/niepokój"),
    "🤢": (-0.55, "troska/niepokój"),
}

_NEGATION_WORDS = frozenset({"nie", "bez", "brak", "ani", "nigdy", "wcale"})


def _fold_pl(text: str) -> str:
    raw = (text or "").strip().lower().replace("ł", "l")
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _norm_vec(vec: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


def _mean_norm(vecs: Sequence[Sequence[float]]) -> list[float]:
    if not vecs:
        return []
    dim = len(vecs[0])
    acc = [0.0] * dim
    for v in vecs:
        for i, x in enumerate(v):
            acc[i] += float(x)
    return _norm_vec(acc)


def classify_sentiment_category(
    *,
    source_kind: str,
    is_group: bool = False,
    canonical_chat_id: str | None = None,
    chat_id: str | None = None,
    chat_name: str | None = None,
    owner_user_id: str | None = None,
    sender_person_id: str | None = None,
    resident_ids: Sequence[str] = ("przemek", "marta"),
    resident_names: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Classify an L1 utterance or archived chat message into one of 4 analysis buckets:
    - `home_voice`: in-home microphone transcripts (`memory_l1`)
    - `residents_dm`: 1:1 chats strictly between household adult residents (Przemek <-> Marta)
    - `group_chats`: any group chat (`is_group=True`)
    - `other_dm`: 1:1 chats with external contacts (or Note-to-Self)
    """
    if (source_kind or "").strip().lower() == "l1":
        return "home_voice"
    if is_group:
        return "group_chats"

    canon = (canonical_chat_id or "").strip().lower()
    if "marta+przemek" in canon or "przemek+marta" in canon:
        return "residents_dm"

    res_set = {r.strip().lower() for r in resident_ids if r and r.strip()}
    owner = (owner_user_id or "").strip().lower()
    sender = (sender_person_id or "").strip().lower()
    if owner in res_set and sender in res_set and sender != owner:
        return "residents_dm"

    cname_f = _fold_pl(chat_name or "")
    # Strip trailing bridge tags like " (WA)" / "Signal: "
    cname_clean = re.sub(r"^signal\s*:\s*", "", cname_f)
    cname_clean = re.sub(r"\s*\(wa\)\s*$", "", cname_clean).strip()
    if cname_clean and owner in res_set:
        other_residents = [r for r in res_set if r != owner]
        for other in other_residents:
            aliases = list((resident_names or {}).get(other) or [other])
            for al in aliases:
                af = _fold_pl(al)
                if not af or len(af) < 3:
                    continue
                if cname_clean == af or cname_clean.startswith(af + " "):
                    return "residents_dm"

    return "other_dm"


@dataclass(frozen=True)
class SentimentResult:
    score: float            # -1.0 .. +1.0
    label: str              # 'positive' | 'neutral' | 'negative'
    confidence: float       # 0.0 .. 1.0
    emotions: tuple[str, ...]
    analyzer: str           # 'e5+lexicon' | 'lexicon'


class PolishSentimentAnalyzer:
    """Hybrid Polish sentiment scorer using optional OnnxE5Embedder + Polish lexicon/emoji rules."""

    def __init__(self, embedder: Any = None) -> None:
        self._embedder = None
        self._lock = threading.RLock()
        self._base_valence_centroids: dict[str, list[float]] = {}
        self._valence_centroids: dict[str, list[float]] = {}
        self._emotion_centroids: dict[str, list[float]] = {}
        self._learned_examples: list[dict[str, Any]] = []
        self._semantic_ready = False
        if embedder is not None:
            self.attach_embedder(embedder)

    @property
    def semantic_active(self) -> bool:
        return self._semantic_ready

    def attach_embedder(self, embedder: Any) -> bool:
        """Attach an already-loaded E5 embedder and load/build cached prototype centroids."""
        if embedder is None or not hasattr(embedder, "embed_passage"):
            return False
        with self._lock:
            self._embedder = embedder
            sig_payload = json.dumps(
                {
                    "cls": type(embedder).__name__,
                    "v": _VALENCE_PROTOTYPES,
                    "e": _EMOTION_PROTOTYPES,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
            h = hashlib.sha256(sig_payload).hexdigest()[:16]
            cache_path = Path(f"/tmp/alfred_sentiment_e5_{h}.npz")

            loaded = False
            if cache_path.is_file():
                try:
                    import numpy as np  # noqa: PLC0415

                    data = np.load(cache_path)
                    v_c: dict[str, list[float]] = {}
                    e_c: dict[str, list[float]] = {}
                    for k in _VALENCE_PROTOTYPES:
                        v_c[k] = data[f"v_{k}"].tolist()
                    for k in _EMOTION_PROTOTYPES:
                        e_c[k] = data[f"e_{k}"].tolist()
                    self._base_valence_centroids = {k: list(v) for k, v in v_c.items()}
                    self._valence_centroids = v_c
                    self._emotion_centroids = e_c
                    self._semantic_ready = True
                    loaded = True
                except Exception as exc:
                    log.debug("Sentiment E5 cache reload failed (%s): %s", cache_path, exc)

            if not loaded:
                try:
                    v_c = {}
                    for k, exs in _VALENCE_PROTOTYPES.items():
                        vecs = [embedder.embed_passage(t) for t in exs]
                        v_c[k] = _mean_norm(vecs)
                    e_c = {}
                    for k, exs in _EMOTION_PROTOTYPES.items():
                        vecs = [embedder.embed_passage(t) for t in exs]
                        e_c[k] = _mean_norm(vecs)
                    self._base_valence_centroids = {k: list(v) for k, v in v_c.items()}
                    self._valence_centroids = v_c
                    self._emotion_centroids = e_c
                    self._semantic_ready = True
                    try:
                        import numpy as np  # noqa: PLC0415

                        arrays = {f"v_{k}": np.asarray(v, dtype=np.float32) for k, v in v_c.items()}
                        arrays.update({f"e_{k}": np.asarray(v, dtype=np.float32) for k, v in e_c.items()})
                        np.savez(cache_path, **arrays)
                    except Exception:
                        pass
                except Exception as exc:
                    log.warning("Could not initialize E5 sentiment centroids (falling back to lexicon): %s", exc)
                    self._semantic_ready = False
                    return False
            if self._learned_examples:
                self._rebuild_learned_vectors_locked()
            return True

    @staticmethod
    def _token_set(text: str) -> frozenset[str]:
        return frozenset(t for t in re.findall(r"[a-z0-9]{3,}", _fold_pl(text)) if len(t) >= 3)

    def _rebuild_learned_vectors_locked(self) -> None:
        """Re-embed stored learned examples and blend calibrated valence centroids."""
        if not self._learned_examples:
            if self._base_valence_centroids:
                self._valence_centroids = {k: list(v) for k, v in self._base_valence_centroids.items()}
            return
        if self._semantic_ready and self._embedder is not None:
            missing_idx = [i for i, ex in enumerate(self._learned_examples) if not ex.get("vec")]
            if missing_idx:
                texts = [str(self._learned_examples[i]["text_sample"])[:500] for i in missing_idx]
                embs = self._embed_many(texts)
                for pos, idx in enumerate(missing_idx):
                    if embs[pos] is not None:
                        self._learned_examples[idx]["vec"] = _norm_vec(embs[pos])  # type: ignore[arg-type]
            if self._base_valence_centroids:
                new_vc: dict[str, list[float]] = {}
                for lbl in ("positive", "neutral", "negative"):
                    base_v = self._base_valence_centroids.get(lbl)
                    if not base_v:
                        continue
                    cls_vecs = [ex["vec"] for ex in self._learned_examples if ex["label"] == lbl and ex.get("vec")]
                    if cls_vecs:
                        learned_c = _mean_norm(cls_vecs)
                        alpha = min(0.30, 0.05 * len(cls_vecs))
                        blended = [
                            (1.0 - alpha) * base_v[j] + alpha * learned_c[j]
                            for j in range(min(len(base_v), len(learned_c)))
                        ]
                        new_vc[lbl] = _norm_vec(blended)
                    else:
                        new_vc[lbl] = list(base_v)
                self._valence_centroids = new_vc

    def load_learned_examples(self, examples: Sequence[Mapping[str, Any]]) -> int:
        """Replace in-memory learned sentiment examples from DB and recalibrate E5 k-NN + centroids."""
        cleaned: list[dict[str, Any]] = []
        for ex in examples:
            txt = re.sub(r"\s+", " ", str(ex.get("text_sample") or "")).strip()
            lbl = str(ex.get("label") or "").strip().lower()
            if len(txt) < 3 or lbl not in ("positive", "neutral", "negative"):
                continue
            sc = float(ex.get("score") if ex.get("score") is not None else (0.65 if lbl == "positive" else (-0.65 if lbl == "negative" else 0.0)))
            cleaned.append(
                {
                    "example_id": ex.get("example_id"),
                    "text_sample": txt[:1200],
                    "label": lbl,
                    "score": max(-1.0, min(1.0, sc)),
                    "emotions": [str(e).strip() for e in (ex.get("emotions") or []) if str(e).strip()][:3],
                    "source": str(ex.get("source") or "manual"),
                    "tokens": self._token_set(txt),
                    "vec": None,
                }
            )
        with self._lock:
            self._learned_examples = cleaned
            self._rebuild_learned_vectors_locked()
            return len(self._learned_examples)

    def learn_example(
        self,
        *,
        text_sample: str,
        label: str,
        score: float | None = None,
        emotions: Sequence[str] | None = None,
        example_id: int | None = None,
        source: str = "manual",
    ) -> int:
        """Add or update one learned sentiment example live in memory."""
        txt = re.sub(r"\s+", " ", (text_sample or "")).strip()
        lbl = (label or "").strip().lower()
        if len(txt) < 3 or lbl not in ("positive", "neutral", "negative"):
            return len(self._learned_examples)
        sc = float(score) if score is not None else (0.65 if lbl == "positive" else (-0.65 if lbl == "negative" else 0.0))
        rec = {
            "example_id": example_id,
            "text_sample": txt[:1200],
            "label": lbl,
            "score": max(-1.0, min(1.0, sc)),
            "emotions": [str(e).strip() for e in (emotions or []) if str(e).strip()][:3],
            "source": source,
            "tokens": self._token_set(txt),
            "vec": None,
        }
        with self._lock:
            if example_id is not None:
                self._learned_examples = [e for e in self._learned_examples if e.get("example_id") != example_id]
            self._learned_examples.insert(0, rec)
            self._rebuild_learned_vectors_locked()
            return len(self._learned_examples)

    def learned_stats(self) -> dict[str, Any]:
        with self._lock:
            by_lbl = {"positive": 0, "neutral": 0, "negative": 0}
            for ex in self._learned_examples:
                lbl = ex.get("label")
                if lbl in by_lbl:
                    by_lbl[lbl] += 1
            return {
                "examples_count": len(self._learned_examples),
                "by_label": by_lbl,
                "semantic_active": self._semantic_ready,
            }

    def _match_learned_examples(
        self,
        clean_text: str,
        vec_n: Sequence[float] | None,
    ) -> tuple[float | None, float, list[str], list[dict[str, Any]]]:
        """Find top-k matching user-taught examples (semantic E5 cosine or lexical Jaccard fallback)."""
        with self._lock:
            exs = list(self._learned_examples)
        if not exs:
            return None, 0.0, [], []

        scored: list[tuple[float, dict[str, Any], str]] = []
        q_fold = _fold_pl(clean_text)
        q_toks = self._token_set(clean_text)
        for ex in exs:
            sim = 0.0
            mode = "lexical"
            if vec_n is not None and ex.get("vec"):
                sim = _dot(vec_n, ex["vec"])
                mode = "e5"
            else:
                ex_fold = _fold_pl(ex["text_sample"])
                if q_fold and q_fold == ex_fold:
                    sim = 1.0
                elif q_toks and ex["tokens"]:
                    inter = len(q_toks & ex["tokens"])
                    union = len(q_toks | ex["tokens"])
                    sim = inter / float(union) if union else 0.0
            threshold = 0.83 if mode == "e5" else 0.55
            if sim >= threshold:
                scored.append((sim, ex, mode))

        if not scored:
            return None, 0.0, [], []

        scored.sort(key=lambda x: x[0], reverse=True)
        top_k = scored[:3]
        w_sum = 0.0
        sc_sum = 0.0
        emo_votes: dict[str, float] = {}
        matches_meta: list[dict[str, Any]] = []
        for sim, ex, mode in top_k:
            base_t = 0.80 if mode == "e5" else 0.50
            w = max(0.01, (sim - base_t) ** 2)
            w_sum += w
            sc_sum += w * float(ex["score"])
            for em in ex.get("emotions") or []:
                emo_votes[em] = emo_votes.get(em, 0.0) + w
            matches_meta.append(
                {
                    "example_id": ex.get("example_id"),
                    "label": ex["label"],
                    "score": round(float(ex["score"]), 3),
                    "similarity": round(float(sim), 4),
                    "mode": mode,
                    "text_sample": str(ex["text_sample"])[:140],
                }
            )
        learned_score = max(-1.0, min(1.0, sc_sum / w_sum))
        best_sim, _best_ex, best_mode = top_k[0]
        if best_mode == "e5":
            blend_w = max(0.22, min(0.82, 0.22 + (best_sim - 0.83) * 5.5))
        else:
            blend_w = max(0.30, min(0.85, 0.30 + (best_sim - 0.55) * 1.25))
        top_emos = [k for k, _ in sorted(emo_votes.items(), key=lambda kv: kv[1], reverse=True)[:2]]
        return learned_score, blend_w, top_emos, matches_meta

    def explain_text(self, text: str) -> dict[str, Any]:
        """Score text and return detailed explanation including any matched learned examples."""
        clean = re.sub(r"\s+", " ", (text or "")).strip()
        vec_n = None
        if self._semantic_ready and self._embedder is not None and len(clean) >= 6:
            try:
                vec_n = _norm_vec(self._embedder.embed_passage(clean[:500]))
            except Exception:
                vec_n = None
        res = self.score_text(clean, embedding=vec_n)
        l_sc, l_w, _l_emos, matches = self._match_learned_examples(clean, vec_n)
        return {
            "text": clean,
            "score": res.score,
            "label": res.label,
            "confidence": res.confidence,
            "emotions": list(res.emotions),
            "analyzer": res.analyzer,
            "learned_influence": round(l_w, 3) if l_sc is not None else 0.0,
            "learned_target_score": round(l_sc, 3) if l_sc is not None else None,
            "matched_examples": matches,
        }

    def _lexical_score(self, text: str) -> tuple[float, float, dict[str, float]]:
        """Return `(lex_score -1..+1, lex_strength 0..1, emotion_weights)`."""
        raw = (text or "").strip()
        if not raw or _TRIVIAL_RE.match(raw):
            return 0.0, 0.0, {"logistyka/sprawy": 0.4}

        folded = _fold_pl(raw)
        emotion_w: dict[str, float] = {}
        hits: list[float] = []

        # 1. Multi-word phrases (checked first; track consumed spans to avoid double counting)
        consumed = folded
        for phrase, weight, emo in (*_POS_PHRASES, *_NEG_PHRASES):
            if phrase in consumed:
                hits.append(weight)
                emotion_w[emo] = emotion_w.get(emo, 0.0) + abs(weight)
                consumed = consumed.replace(phrase, " ")

        # 2. Token-level stem matching with 2-word Polish negation window
        tokens = re.findall(r"[a-z0-9]+", consumed)
        for idx, tok in enumerate(tokens):
            if len(tok) < 3:
                continue
            prev_window = tokens[max(0, idx - 2) : idx]
            negated = any(w in _NEGATION_WORDS for w in prev_window)
            matched_w: float | None = None
            matched_emo: str | None = None
            for stem, w, emo in _POS_STEMS:
                if tok.startswith(stem):
                    matched_w = -0.55 * w if negated else w
                    matched_emo = "napięcie/irytacja" if negated else emo
                    break
            if matched_w is None:
                for stem, w, emo in _NEG_STEMS:
                    if tok.startswith(stem):
                        # Negating a negative ("nie jest źle" / "nie martw się") softens toward mild positive/support
                        matched_w = -0.45 * w if negated else w
                        matched_emo = "wdzięczność/wsparcie" if negated else emo
                        break
            if matched_w is not None:
                hits.append(matched_w)
                if matched_emo:
                    emotion_w[matched_emo] = emotion_w.get(matched_emo, 0.0) + abs(matched_w)

        # 3. Emojis (preserve raw Unicode!)
        for ch in raw:
            if ch in _POS_EMOJIS:
                w, emo = _POS_EMOJIS[ch]
                hits.append(w)
                emotion_w[emo] = emotion_w.get(emo, 0.0) + abs(w)
            elif ch in _NEG_EMOJIS:
                w, emo = _NEG_EMOJIS[ch]
                hits.append(w)
                emotion_w[emo] = emotion_w.get(emo, 0.0) + abs(w)

        # 4. Playful banter / laughter damper ("Ale dramat 😂", "Padam ze śmiechu haha")
        has_laughter = bool(_LAUGHTER_RE.search(raw))
        if has_laughter and hits:
            dampened_hits: list[float] = []
            for h in hits:
                if h < 0 and h > -0.85:
                    dampened_hits.append(h * 0.25)
                else:
                    dampened_hits.append(h)
            hits = dampened_hits
            emotion_w["humor/luz"] = emotion_w.get("humor/luz", 0.0) + 0.75

        if not hits:
            # Mild intensity signal for angry ALL CAPS or "?!?"
            if ("?!" in raw or "!?" in raw or "!!!" in raw) and len(tokens) >= 3:
                return -0.22, 0.25, {"stres/pośpiech": 0.35}
            return 0.0, 0.0, {"logistyka/sprawy": 0.35}

        # Aggregate with diminishing returns (`tanh`) so 5 emojis don't saturate unfairly
        raw_sum = sum(hits)
        score = math.tanh(raw_sum * 0.85)
        # Boost intensity slightly for exclamations on strong polarity
        if "!" in raw and abs(score) > 0.25:
            score = max(-1.0, min(1.0, score * 1.08))
        strength = min(1.0, 0.35 + 0.22 * len(hits))
        return score, strength, emotion_w

    def score_text(self, text: str, *, embedding: Sequence[float] | None = None) -> SentimentResult:
        """Score a single Polish utterance or chat message locally."""
        clean = re.sub(r"\s+", " ", (text or "")).strip()
        if not clean or len(clean) < 2 or _TRIVIAL_RE.match(clean):
            return SentimentResult(
                score=0.0,
                label="neutral",
                confidence=0.80,
                emotions=("logistyka/sprawy",),
                analyzer="e5+lexicon" if self._semantic_ready else "lexicon",
            )

        lex_score, lex_strength, emo_w = self._lexical_score(clean)

        sem_score = 0.0
        sem_conf = 0.0
        used_semantic = False
        vec_n: list[float] | None = None
        if self._semantic_ready and self._embedder is not None and len(clean) >= 6:
            try:
                vec = list(embedding) if embedding is not None else self._embedder.embed_passage(clean[:500])
                vec_n = _norm_vec(vec)
                sim_pos = _dot(vec_n, self._valence_centroids["positive"])
                sim_neu = _dot(vec_n, self._valence_centroids["neutral"])
                sim_neg = _dot(vec_n, self._valence_centroids["negative"])

                # E5 cosine similarities live in ~[0.72, 0.90]; scale differences sensitively
                margin_pn = sim_pos - sim_neg
                best_pol = max(sim_pos, sim_neg)
                neutral_pull = max(0.0, sim_neu - best_pol + 0.006)

                raw_sem = math.tanh(margin_pn * 11.5)
                if neutral_pull > 0.008:
                    # Clearly closer to neutral logistics than either pole
                    damp = max(0.12, 1.0 - neutral_pull * 20.0)
                    raw_sem *= damp
                sem_score = max(-1.0, min(1.0, raw_sem))
                sem_conf = min(0.95, 0.50 + abs(margin_pn) * 8.0)
                used_semantic = True

                # Semantic emotion enrichment
                emo_sims = [
                    (ek, _dot(vec_n, ec))
                    for ek, ec in self._emotion_centroids.items()
                ]
                emo_sims.sort(key=lambda x: x[1], reverse=True)
                if emo_sims:
                    top_k, top_s = emo_sims[0]
                    sec_k, sec_s = emo_sims[1] if len(emo_sims) > 1 else ("", 0.0)
                    if top_s >= 0.78:
                        emo_w[top_k] = emo_w.get(top_k, 0.0) + (top_s - 0.74) * 4.0
                    if sec_k and sec_s >= 0.80 and (top_s - sec_s) <= 0.025:
                        emo_w[sec_k] = emo_w.get(sec_k, 0.0) + (sec_s - 0.75) * 3.0
            except Exception as exc:
                log.debug("E5 sentiment embed failed, using lexicon: %s", exc)

        # Combine semantic + lexical signals cleanly
        if used_semantic:
            if lex_strength >= 0.55:
                # Strong explicit Polish cues (e.g. "kocham Cię", "mam dość!", emojis) weigh heavily
                final_score = 0.62 * lex_score + 0.38 * sem_score
                conf = min(0.97, max(sem_conf, 0.65 + 0.25 * lex_strength))
            elif lex_strength > 0.0:
                final_score = 0.45 * lex_score + 0.55 * sem_score
                conf = min(0.94, 0.55 + 0.25 * max(lex_strength, abs(sem_score)))
            else:
                # Pure semantic (zero explicit affective cues): keep everyday neutral logistics cleanly neutral
                if abs(sem_score) < 0.22:
                    final_score = sem_score * 0.55
                else:
                    final_score = sem_score * 0.72
                conf = sem_conf
            analyzer_name = "e5+lexicon"
        else:
            final_score = lex_score
            conf = 0.55 + 0.35 * lex_strength if lex_strength > 0 else 0.60
            analyzer_name = "lexicon"

        # Blend user-taught learned sentiment examples (k-NN semantic E5 or lexical match)
        learned_score, learned_w, learned_emos, _l_matches = self._match_learned_examples(clean, vec_n)
        if learned_score is not None and learned_w > 0.0:
            final_score = (1.0 - learned_w) * final_score + learned_w * learned_score
            conf = min(0.98, max(conf, 0.72 + 0.24 * learned_w))
            for lem in learned_emos:
                emo_w[lem] = emo_w.get(lem, 0.0) + 1.2 * learned_w
            analyzer_name = f"{analyzer_name}+learned"

        final_score = round(max(-1.0, min(1.0, final_score)), 4)
        if final_score >= 0.18:
            label = "positive"
        elif final_score <= -0.18:
            label = "negative"
        else:
            label = "neutral"

        # Filter emotions to stay coherent with final polarity
        pos_emos = {"ciepło/radość", "wdzięczność/wsparcie", "humor/luz"}
        neg_emos = {"stres/pośpiech", "zmęczenie", "napięcie/irytacja", "troska/niepokój"}
        ranked_emos = sorted(emo_w.items(), key=lambda kv: kv[1], reverse=True)
        chosen: list[str] = []
        for ek, ew in ranked_emos:
            if ew <= 0.05:
                continue
            if label == "positive" and ek in neg_emos and ew < 0.7:
                continue
            if label == "negative" and ek in pos_emos and ew < 0.7:
                continue
            chosen.append(ek)
            if len(chosen) >= 2:
                break
        if not chosen:
            if label == "positive":
                chosen = ["ciepło/radość"]
            elif label == "negative":
                chosen = ["napięcie/irytacja"]
            else:
                chosen = ["logistyka/sprawy"]

        return SentimentResult(
            score=final_score,
            label=label,
            confidence=round(min(0.99, max(0.35, conf)), 3),
            emotions=tuple(chosen),
            analyzer=analyzer_name,
        )

    def _embed_many(self, texts: Sequence[str]) -> list[Sequence[float] | None]:
        """Batch-embed non-trivial texts with attached E5 embedder in one ONNX call."""
        embs: list[Sequence[float] | None] = [None] * len(texts)
        if not (self._semantic_ready and self._embedder is not None):
            return embs
        non_trivial_idx: list[int] = []
        non_trivial_txt: list[str] = []
        for i, t in enumerate(texts):
            c = re.sub(r"\s+", " ", (t or "")).strip()
            if len(c) >= 6 and not _TRIVIAL_RE.match(c):
                non_trivial_idx.append(i)
                non_trivial_txt.append(c[:500])
        if non_trivial_txt:
            try:
                if hasattr(self._embedder, "embed_passages"):
                    vecs = self._embedder.embed_passages(non_trivial_txt)
                else:
                    vecs = [self._embedder.embed_passage(t) for t in non_trivial_txt]
                for idx, vec in zip(non_trivial_idx, vecs):
                    embs[idx] = vec
            except Exception as exc:
                log.debug("Batch E5 embed failed in sentiment scorer: %s", exc)
        return embs

    def score_batch(self, texts: Sequence[str]) -> list[SentimentResult]:
        """Score a batch of texts efficiently (uses batched ONNX E5 inference when available)."""
        if not texts:
            return []
        embs = self._embed_many(texts)
        return [self.score_text(t, embedding=embs[i]) for i, t in enumerate(texts)]

    def score_thread(
        self,
        items: Sequence[Mapping[str, Any]],
        *,
        l2_topic: str = "",
        l2_summary: str = "",
    ) -> dict[str, Any]:
        """Score an entire conversation/thread as a coherent unit AND compute context-adjusted turn scores.

        Why thread-level + sliding-window scoring beats isolated single-message scoring:
        - Merges same-speaker multi-message bursts (Enter-pressed mid-thought) into one logical turn.
        - Evaluates the whole dialogue holistically (plus optional L2 rolling summary).
        - Evaluates each turn inside a +/-2 turn conversational window so short replies ("Tak!", "Serio?",
          "Super.", "Bez sensu") inherit the actual dialogue context instead of false standalone polarity.
        - Detects emotional arcs (e.g. `resolution_positive`: tension early -> warm resolution at the end)
          and weights closing resolution higher so resolved difficulties don't skew the whole thread negative.
        """
        if not items:
            raise ValueError("score_thread requires at least one item")
        return self.score_threads_batch(
            [{"items": list(items), "l2_topic": l2_topic, "l2_summary": l2_summary}]
        )[0]

    def score_threads_batch(
        self,
        thread_specs: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Score many conversation threads in ONE batched ONNX E5 pass for maximum speed on Newton."""
        if not thread_specs:
            return []

        prepared: list[dict[str, Any]] = []
        embed_queue: list[str] = []

        def _queue_text(txt: str) -> int:
            idx = len(embed_queue)
            embed_queue.append(txt)
            return idx

        for spec in thread_specs:
            raw_items = list(spec.get("items") or [])
            if not raw_items:
                continue
            logical_turns = merge_speaker_bursts(raw_items)
            l2_sum = re.sub(r"\s+", " ", str(spec.get("l2_summary") or "")).strip()
            l2_top = re.sub(r"\s+", " ", str(spec.get("l2_topic") or "")).strip()

            # Build whole-thread dialogue lines (skip pure [Zdjęcie]/ok filler if substantive lines exist)
            all_lines = [f"{lt['speaker_name']}: {lt['text']}" for lt in logical_turns if lt["text"]]
            substantive_lines = [
                f"{lt['speaker_name']}: {lt['text']}"
                for lt in logical_turns
                if lt["text"] and not _TRIVIAL_RE.match(lt["text"])
            ]
            dialogue_lines = substantive_lines or all_lines
            full_dialogue = "\n".join(dialogue_lines)

            # Chunk dialogue into 1..3 overlapping 480-char windows for full-thread E5 representation
            chunk_indices: list[int] = []
            if len(full_dialogue) <= 480:
                chunk_indices.append(_queue_text(full_dialogue))
            else:
                # Opening, middle (if long), and closing chunk so emotional resolution is captured!
                chunk_indices.append(_queue_text(full_dialogue[:480]))
                if len(full_dialogue) > 900:
                    mid_start = max(0, (len(full_dialogue) - 480) // 2)
                    chunk_indices.append(_queue_text(full_dialogue[mid_start : mid_start + 480]))
                chunk_indices.append(_queue_text(full_dialogue[-480:]))

            l2_emb_idx = _queue_text(l2_sum[:480]) if len(l2_sum) >= 15 else -1

            # Queue logical turn texts selectively (skip redundant E5 on very short <=25ch or strong-lexicon turns,
            # which inherit whole-thread / neighbor semantic vectors + exact Polish lexical scoring — 3x faster!).
            turn_emb_idx: list[int] = []
            win_texts: list[str] = []
            n_lt = len(logical_turns)
            for ti, lt in enumerate(logical_turns):
                t_txt = lt["text"]
                need_turn_emb = (
                    len(t_txt) >= 24
                    and not _TRIVIAL_RE.match(t_txt)
                    and (n_lt <= 6 or self._lexical_score(t_txt)[1] < 0.55)
                )
                turn_emb_idx.append(_queue_text(t_txt[:280]) if need_turn_emb else -1)
                w_parts: list[str] = []
                if ti >= 2 and len(logical_turns[ti - 1]["text"]) < 35:
                    w_parts.append(f"{logical_turns[ti - 2]['speaker_name']}: {logical_turns[ti - 2]['text'][:110]}")
                if ti >= 1:
                    w_parts.append(f"{logical_turns[ti - 1]['speaker_name']}: {logical_turns[ti - 1]['text'][:150]}")
                w_parts.append(f"{lt['speaker_name']}: {lt['text'][:220]}")
                if ti + 1 < n_lt:
                    w_parts.append(f"{logical_turns[ti + 1]['speaker_name']}: {logical_turns[ti + 1]['text'][:150]}")
                win_texts.append("\n".join(w_parts))

            # Queue individual burst sub-items ONLY when long and lacking explicit lexical cues
            item_raw_emb_idx: dict[int, int] = {}
            for lt in logical_turns:
                if len(lt["item_indices"]) > 1:
                    for ii in lt["item_indices"]:
                        rtxt = str(raw_items[ii].get("text") or "").strip()
                        if len(rtxt) >= 32 and self._lexical_score(rtxt)[1] < 0.35:
                            item_raw_emb_idx[ii] = _queue_text(rtxt[:240])

            prepared.append(
                {
                    "items": raw_items,
                    "logical_turns": logical_turns,
                    "l2_topic": l2_top,
                    "l2_summary": l2_sum,
                    "full_dialogue": full_dialogue,
                    "chunk_indices": chunk_indices,
                    "l2_emb_idx": l2_emb_idx,
                    "turn_emb_idx": turn_emb_idx,
                    "win_texts": win_texts,
                    "item_raw_emb_idx": item_raw_emb_idx,
                }
            )

        # ONE batched E5 forward pass for ALL queued texts across the batch!
        embs = self._embed_many(embed_queue)
        results: list[dict[str, Any]] = []

        for p in prepared:
            raw_items = p["items"]
            logical_turns = p["logical_turns"]
            n_lt = len(logical_turns)

            # 1. Whole-thread holistic score (averaged chunk vectors + optional 20% L2 summary vector)
            chunk_vecs = [embs[idx] for idx in p["chunk_indices"] if embs[idx] is not None]
            if p["l2_emb_idx"] >= 0 and embs[p["l2_emb_idx"]] is not None:
                l2_v = embs[p["l2_emb_idx"]]
                if chunk_vecs:
                    base_v = _mean_norm(chunk_vecs)
                    whole_vec: Sequence[float] | None = _norm_vec(
                        [0.80 * float(a) + 0.20 * float(b) for a, b in zip(base_v, l2_v)]
                    )
                else:
                    whole_vec = l2_v
            elif chunk_vecs:
                whole_vec = _mean_norm(chunk_vecs)
            else:
                whole_vec = None

            whole_res = self.score_text(p["full_dialogue"], embedding=whole_vec)

            # 2. Score each logical turn standalone AND inside its local dialogue window
            turn_raw_res: list[SentimentResult] = []
            turn_win_res: list[SentimentResult] = []
            turn_ctx_scores: list[float] = []
            turn_lex_strengths: list[float] = []
            turn_is_trivial: list[bool] = []
            emo_acc: dict[str, float] = {}
            for ek in whole_res.emotions:
                emo_acc[ek] = emo_acc.get(ek, 0.0) + 1.4

            turn_vecs = [(embs[idx] if idx >= 0 else None) for idx in p["turn_emb_idx"]]
            for ti, lt in enumerate(logical_turns):
                t_txt = lt["text"]
                triv = (not t_txt) or len(t_txt) < 2 or bool(_TRIVIAL_RE.match(t_txt))
                turn_is_trivial.append(triv)
                _, lex_str, _ = self._lexical_score(t_txt)
                turn_lex_strengths.append(lex_str)

                r_res = self.score_text(t_txt, embedding=turn_vecs[ti])

                # Derive sliding-window semantic embedding via weighted neighbor pooling (zero extra ONNX passes!)
                w_vec_parts: list[tuple[float, Sequence[float]]] = []
                if ti >= 2 and turn_vecs[ti - 2] is not None and len(logical_turns[ti - 1]["text"]) < 35:
                    w_vec_parts.append((0.15, turn_vecs[ti - 2]))
                if ti >= 1 and turn_vecs[ti - 1] is not None:
                    w_vec_parts.append((0.28, turn_vecs[ti - 1]))
                if turn_vecs[ti] is not None:
                    w_vec_parts.append((0.42 if not triv else 0.10, turn_vecs[ti]))
                if ti + 1 < n_lt and turn_vecs[ti + 1] is not None:
                    w_vec_parts.append((0.22, turn_vecs[ti + 1]))
                if not w_vec_parts and whole_vec is not None:
                    w_vec_parts.append((1.0, whole_vec))
                if w_vec_parts:
                    dim_v = len(w_vec_parts[0][1])
                    acc_v = [0.0] * dim_v
                    for wt, vv in w_vec_parts:
                        for k_i, val in enumerate(vv):
                            acc_v[k_i] += wt * float(val)
                    win_vec: Sequence[float] | None = _norm_vec(acc_v)
                else:
                    win_vec = whole_vec

                w_res = self.score_text(p["win_texts"][ti], embedding=win_vec)
                turn_raw_res.append(r_res)
                turn_win_res.append(w_res)

                if triv:
                    tc = 0.0
                elif len(t_txt) <= 35 or lex_str < 0.35:
                    tc = 0.35 * r_res.score + 0.65 * w_res.score
                else:
                    tc = 0.60 * r_res.score + 0.40 * w_res.score
                turn_ctx_scores.append(tc)
                if not triv:
                    for ek in w_res.emotions:
                        emo_acc[ek] = emo_acc.get(ek, 0.0) + (0.65 if abs(tc) >= 0.16 else 0.35)

            # 3. Emotional Arc (Opening vs Closing across substantive logical turns)
            subst_scores = [turn_ctx_scores[i] for i in range(n_lt) if not turn_is_trivial[i]]
            if len(subst_scores) >= 2:
                mid = max(1, len(subst_scores) // 2)
                open_sc = sum(subst_scores[:mid]) / mid
                close_sc = sum(subst_scores[mid:]) / max(1, len(subst_scores) - mid)
                arc_delta = close_sc - open_sc
                spread = max(subst_scores) - min(subst_scores)
            elif len(subst_scores) == 1:
                open_sc = close_sc = subst_scores[0]
                arc_delta = 0.0
                spread = 0.0
            else:
                open_sc = close_sc = whole_res.score
                arc_delta = 0.0
                spread = 0.0

            if len(subst_scores) >= 2 and open_sc <= -0.14 and close_sc >= 0.05 and arc_delta >= 0.24:
                arc = "resolution_positive"
            elif len(subst_scores) >= 2 and close_sc <= -0.20 and arc_delta <= -0.24:
                arc = "escalation"
            elif open_sc >= 0.14 and close_sc >= 0.14:
                arc = "sustained_positive"
            elif open_sc <= -0.16 and close_sc <= -0.16:
                arc = "sustained_negative"
            elif len(subst_scores) >= 3 and spread >= 0.55:
                arc = "mixed_dynamic"
            else:
                arc = "steady_neutral"

            # 4. Final Thread Score (closing/resolution weighted higher than opening!)
            if len(subst_scores) >= 2:
                arc_weighted = 0.38 * open_sc + 0.62 * close_sc
                thread_score = 0.55 * whole_res.score + 0.45 * arc_weighted
                if arc == "resolution_positive" and thread_score < 0.08:
                    # Resolved tension should not appear as an unresolved negative conversation
                    thread_score = max(thread_score, 0.08 + 0.35 * max(0.0, close_sc))
                elif arc == "escalation" and thread_score > -0.18:
                    thread_score = min(thread_score, 0.45 * whole_res.score + 0.55 * close_sc)
            else:
                thread_score = whole_res.score

            thread_score = round(max(-1.0, min(1.0, thread_score)), 4)
            if thread_score >= 0.18:
                thread_label = "positive"
            elif thread_score <= -0.18:
                thread_label = "negative"
            else:
                thread_label = "neutral"

            # Coherent thread emotions (top 3)
            pos_emos = {"ciepło/radość", "wdzięczność/wsparcie", "humor/luz"}
            neg_emos = {"stres/pośpiech", "zmęczenie", "napięcie/irytacja", "troska/niepokój"}
            ranked_emos = sorted(emo_acc.items(), key=lambda kv: kv[1], reverse=True)
            thread_emos: list[str] = []
            for ek, ew in ranked_emos:
                if ew <= 0.15:
                    continue
                if thread_label == "positive" and ek in neg_emos and arc != "resolution_positive" and ew < 1.8:
                    continue
                if thread_label == "negative" and ek in pos_emos and ew < 1.8:
                    continue
                thread_emos.append(ek)
                if len(thread_emos) >= 3:
                    break
            if not thread_emos:
                thread_emos = list(whole_res.emotions[:2]) or ["logistyka/sprawy"]

            # 5. Context-adjusted per-item scores (comparing standalone vs conversation context!)
            item_results: list[dict[str, Any]] = [{} for _ in raw_items]
            adjusted_cnt = 0
            for ti, lt in enumerate(logical_turns):
                w_sc = turn_win_res[ti].score
                w_emos = turn_win_res[ti].emotions
                is_burst = len(lt["item_indices"]) > 1
                for ii in lt["item_indices"]:
                    raw_txt = re.sub(r"\s+", " ", str(raw_items[ii].get("text") or "")).strip()
                    if is_burst:
                        raw_e_idx = p["item_raw_emb_idx"].get(ii)
                        raw_e = embs[raw_e_idx] if raw_e_idx is not None else None
                        raw_res = self.score_text(raw_txt, embedding=raw_e)
                        _, item_lex_str, _ = self._lexical_score(raw_txt)
                    else:
                        raw_res = turn_raw_res[ti]
                        item_lex_str = turn_lex_strengths[ti]

                    item_triv = (not raw_txt) or len(raw_txt) < 2 or bool(_TRIVIAL_RE.match(raw_txt))
                    if item_triv:
                        ctx_sc = round(max(-1.0, min(1.0, 0.12 * thread_score)), 4)
                    elif is_burst or len(raw_txt) <= 35:
                        # Short / reactive / fragmented burst messages strongly inherit dialogue window & thread context
                        ctx_sc = round(
                            max(-1.0, min(1.0, 0.25 * raw_res.score + 0.45 * w_sc + 0.30 * thread_score)),
                            4,
                        )
                    elif item_lex_str < 0.20 and abs(raw_res.score) < 0.14:
                        # Substantive neutral logistics message: keep gently anchored so factual questions stay neutral
                        ctx_sc = round(
                            max(-1.0, min(1.0, 0.65 * raw_res.score + 0.20 * w_sc + 0.15 * thread_score)),
                            4,
                        )
                    else:
                        # Substantive emotional message: preserve turn nuance while still grounding in thread outcome
                        ctx_sc = round(
                            max(-1.0, min(1.0, 0.56 * raw_res.score + 0.26 * w_sc + 0.18 * thread_score)),
                            4,
                        )

                    if ctx_sc >= 0.18:
                        ctx_lbl = "positive"
                    elif ctx_sc <= -0.18:
                        ctx_lbl = "negative"
                    else:
                        ctx_lbl = "neutral"

                    was_adj = (abs(ctx_sc - raw_res.score) >= 0.15) or (ctx_lbl != raw_res.label)
                    if was_adj:
                        adjusted_cnt += 1

                    # Choose context-coherent emotions for this message
                    it_emos = list(raw_res.emotions)
                    if was_adj and ctx_lbl != raw_res.label:
                        it_emos = list(w_emos) if w_emos else list(thread_emos[:2])
                    elif not it_emos:
                        it_emos = list(thread_emos[:2])

                    item_results[ii] = {
                        "score": ctx_sc,
                        "raw_score": raw_res.score,
                        "context_adjusted": was_adj,
                        "label": ctx_lbl,
                        "confidence": round(min(0.99, max(raw_res.confidence, 0.62 if n_lt >= 2 else raw_res.confidence)), 3),
                        "emotions": it_emos[:2],
                        "analyzer": "e5+lexicon+thread" if self._semantic_ready else "lexicon+thread",
                    }

            # 6. Build participant breakdown, topic, dialogue preview & Polish context note
            part_map: dict[str, dict[str, Any]] = {}
            part_ids_set: set[str] = set()
            for ii, it in enumerate(raw_items):
                sp_id = str(it.get("speaker_id")).strip() if it.get("speaker_id") else None
                sp_name = str(it.get("speaker_name") or sp_id or "?").strip()
                pkey = (sp_id or _fold_pl(sp_name) or "?").lower()
                if sp_id:
                    part_ids_set.add(sp_id.lower())
                if sp_name and sp_name != "?":
                    part_ids_set.add(_fold_pl(sp_name))
                entry = part_map.setdefault(
                    pkey,
                    {"speaker_id": sp_id, "speaker_name": sp_name, "messages": 0, "score_sum": 0.0},
                )
                entry["messages"] += 1
                entry["score_sum"] += float(item_results[ii]["score"])
            participants = [
                {
                    "speaker_id": v["speaker_id"],
                    "speaker_name": v["speaker_name"],
                    "messages": v["messages"],
                    "avg_score": round(v["score_sum"] / max(1, v["messages"]), 3),
                }
                for v in sorted(part_map.values(), key=lambda x: x["messages"], reverse=True)
            ]

            topic = p["l2_topic"]
            if not topic:
                # Pick first informative logical turn as natural thread topic snippet
                first_subst = next(
                    (lt["text"] for lt in logical_turns if lt["text"] and not _TRIVIAL_RE.match(lt["text"]) and len(lt["text"]) >= 8),
                    logical_turns[0]["text"] if logical_turns else "",
                )
                topic = first_subst[:110]

            # Dialogue preview: opening + middle/peak + closing turns so reader & LLM see the full arc
            preview_idxs: list[int] = []
            if n_lt <= 4:
                preview_idxs = list(range(n_lt))
            else:
                preview_idxs = [0, 1]
                # Include most emotionally salient middle turn
                mid_candidates = list(range(2, n_lt - 1))
                if mid_candidates:
                    peak_i = max(mid_candidates, key=lambda idx: abs(turn_ctx_scores[idx]))
                    preview_idxs.append(peak_i)
                preview_idxs.append(n_lt - 1)
            prev_parts = []
            for idx in preview_idxs:
                lt = logical_turns[idx]
                prev_parts.append(f"{lt['speaker_name']}: {lt['text'][:150]}")
            dialogue_preview = " | ".join(prev_parts)[:850]

            arc_lbl, _ = ARC_LABELS_PL.get(arc, ("Rzeczowy / organizacyjny", "⚖️"))
            p_names = ", ".join(x["speaker_name"] for x in participants[:3])
            if len(participants) > 3:
                p_names += f" +{len(participants) - 3}"
            note_bits = [f"Wątek {len(raw_items)} wiad."]
            if p_names:
                note_bits.append(f"({p_names})")
            if n_lt >= 2 and abs(arc_delta) >= 0.18:
                note_bits.append(f"• {arc_lbl.lower()} ({open_sc:+.2f} → {close_sc:+.2f})")
            else:
                note_bits.append(f"• {arc_lbl.lower()}")
            if adjusted_cnt > 0:
                note_bits.append(f"• kontekst skorygował {adjusted_cnt} wiad.")
            context_note = " ".join(note_bits)[:255]

            th_conf = min(
                0.98,
                max(
                    whole_res.confidence,
                    0.62 + 0.04 * min(6, len(subst_scores)),
                ),
            )

            results.append(
                {
                    "score": thread_score,
                    "label": thread_label,
                    "confidence": round(th_conf, 3),
                    "opening_score": round(open_sc, 4),
                    "closing_score": round(close_sc, 4),
                    "arc": arc,
                    "emotions": thread_emos,
                    "turn_count": n_lt,
                    "message_count": len(raw_items),
                    "participants": participants,
                    "participant_ids": sorted(part_ids_set),
                    "topic": topic[:180],
                    "dialogue_preview": dialogue_preview,
                    "context_note": context_note,
                    "context_adjusted_count": adjusted_cnt,
                    "analyzer": "e5+lexicon+thread" if self._semantic_ready else "lexicon+thread",
                    "item_results": item_results,
                }
            )
        return results


# ---------------------------------------------------------------------------
# Conversation / Thread Segmentation & Burst Merging
# ---------------------------------------------------------------------------

def _as_utc_dt(val: Any) -> dt.datetime:
    if isinstance(val, dt.datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=dt.timezone.utc)
        return val.astimezone(dt.timezone.utc)
    if isinstance(val, str) and val.strip():
        s = val.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            d = dt.datetime.fromisoformat(s)
            return d.replace(tzinfo=dt.timezone.utc) if d.tzinfo is None else d.astimezone(dt.timezone.utc)
        except ValueError:
            pass
    return dt.datetime.now(dt.timezone.utc)


def segment_channel_into_threads(
    items: Sequence[Mapping[str, Any]],
    *,
    chat_gap_minutes: float = 45.0,
    voice_gap_minutes: float = 15.0,
    max_span_minutes_chat: float = 240.0,
    max_span_minutes_voice: float = 60.0,
    soft_max_msgs: int = 24,
    hard_max_msgs: int = 35,
) -> list[list[Mapping[str, Any]]]:
    """Segment chronologically ordered messages/utterances of ONE channel into coherent conversation threads.

    Respects existing `l2_session_id` boundaries when present while still splitting long silence gaps so
    multi-day batches never collapse into one artificial thread.
    """
    if not items:
        return []

    ordered = sorted(
        items,
        key=lambda r: (_as_utc_dt(r.get("occurred_at")), int(r.get("source_id") or 0)),
    )
    threads: list[list[Mapping[str, Any]]] = []
    cur: list[Mapping[str, Any]] = [ordered[0]]
    cur_start = _as_utc_dt(ordered[0].get("occurred_at"))
    prev_ts = cur_start
    prev_l2 = ordered[0].get("l2_session_id") or None

    for item in ordered[1:]:
        sk = str(item.get("source_kind") or "message")
        ts = _as_utc_dt(item.get("occurred_at"))
        gap_min = max(0.0, (ts - prev_ts).total_seconds() / 60.0)
        span_min = max(0.0, (ts - cur_start).total_seconds() / 60.0)
        l2_sid = item.get("l2_session_id") or None

        base_gap = voice_gap_minutes if sk == "l1" else chat_gap_minutes
        max_span = max_span_minutes_voice if sk == "l1" else max_span_minutes_chat
        same_l2 = bool(prev_l2 and l2_sid and prev_l2 == l2_sid)

        split = False
        if prev_l2 and l2_sid and prev_l2 != l2_sid:
            split = True
        elif same_l2:
            # Keep same L2 session together unless there is a very long silence gap
            if gap_min > (base_gap * 2.0) or len(cur) >= hard_max_msgs:
                split = True
        else:
            if gap_min > base_gap:
                split = True
            elif span_min > max_span and gap_min >= 5.0:
                split = True
            elif len(cur) >= soft_max_msgs and gap_min >= 8.0:
                split = True
            elif len(cur) >= hard_max_msgs:
                split = True

        if split:
            threads.append(cur)
            cur = [item]
            cur_start = ts
        else:
            cur.append(item)
        prev_ts = ts
        prev_l2 = l2_sid

    if cur:
        threads.append(cur)
    return threads


def merge_speaker_bursts(
    items: Sequence[Mapping[str, Any]],
    *,
    burst_gap_seconds: float = 180.0,
) -> list[dict[str, Any]]:
    """Merge consecutive messages by the same speaker sent within `burst_gap_seconds` into one logical turn.

    Fixes classic chat fragmentation where one sentence is split across 2-4 quick messages.
    """
    turns: list[dict[str, Any]] = []
    for idx, it in enumerate(items):
        txt = re.sub(r"\s+", " ", str(it.get("text") or "")).strip()
        sp_id = str(it.get("speaker_id")).strip() if it.get("speaker_id") else None
        sp_name = str(it.get("speaker_name") or sp_id or "?").strip()
        sp_key = (sp_id or _fold_pl(sp_name) or "?").lower()
        ts = _as_utc_dt(it.get("occurred_at"))

        if (
            turns
            and turns[-1]["speaker_key"] == sp_key
            and (ts - turns[-1]["ended_at"]).total_seconds() <= burst_gap_seconds
            and len(turns[-1]["text"]) + len(txt) <= 420
        ):
            if txt:
                sep = " " if turns[-1]["text"] else ""
                turns[-1]["text"] = f"{turns[-1]['text']}{sep}{txt}"
            turns[-1]["item_indices"].append(idx)
            turns[-1]["ended_at"] = ts
        else:
            turns.append(
                {
                    "speaker_key": sp_key,
                    "speaker_id": sp_id,
                    "speaker_name": sp_name,
                    "text": txt,
                    "item_indices": [idx],
                    "started_at": ts,
                    "ended_at": ts,
                }
            )
    return turns


def make_thread_key(
    *,
    source_kind: str,
    platform: str,
    canonical_chat_id: str,
    first_source_id: int,
    existing_thread_key: str | None = None,
) -> str:
    """Stable deterministic thread identifier (reuses existing key when incrementally extending an active thread)."""
    if existing_thread_key and str(existing_thread_key).strip():
        return str(existing_thread_key).strip()
    raw = f"{source_kind}|{platform}|{canonical_chat_id}|{int(first_source_id)}".encode("utf-8")
    return f"thr:{source_kind}:{hashlib.sha1(raw).hexdigest()[:16]}"


# ---------------------------------------------------------------------------
# Descriptive Summary Builder (Instant Deterministic + Optional Local Gemma)
# ---------------------------------------------------------------------------

def mood_index_from_score(score: float) -> int:
    """Map sentiment score [-1.0, +1.0] to an intuitive 0..100 mood index (50 = neutral)."""
    clamped = max(-1.0, min(1.0, float(score)))
    return int(round((clamped + 1.0) * 50.0))


def atmosphere_label_for_score(avg_score: float, neg_pct: float, pos_pct: float) -> tuple[str, str]:
    """Return `(polish_label, emoji)` describing the aggregate atmosphere."""
    if avg_score >= 0.30:
        return ("Bardzo ciepły i pozytywny", "☀️")
    if avg_score >= 0.12:
        return ("Pogodny i życzliwy", "🌤️")
    if avg_score <= -0.25 or neg_pct >= 38.0:
        return ("Wyraźnie napięty / wymagający uwagi", "⛈️")
    if avg_score <= -0.08 or neg_pct >= 24.0:
        return ("Podwyższone napięcie / zmęczenie", "🌥️")
    if pos_pct >= 25.0 and neg_pct < 15.0:
        return ("Zrównoważony z ciepłym tonem", "⛅")
    return ("Zrównoważony i rzeczowy", "⚖️")


def period_label_pl(days: int) -> str:
    d = int(days or 0)
    if d <= 0:
        return "całej dostępnej historii"
    if d == 1:
        return "ostatnich 24 godzin"
    if d == 7:
        return "ostatnich 7 dni"
    if d == 30:
        return "ostatnich 30 dni"
    if d == 90:
        return "ostatnich 90 dni (3 mies.)"
    if d == 365:
        return "ostatniego roku (365 dni)"
    return f"ostatnich {d} dni"


def build_descriptive_summary(
    *,
    category: str,
    days: int,
    summary: Mapping[str, Any],
    by_category: Sequence[Mapping[str, Any]],
    by_speaker: Sequence[Mapping[str, Any]],
    by_chat: Sequence[Mapping[str, Any]],
    timeline: Sequence[Mapping[str, Any]],
    chat_filter_label: str = "",
    speaker_filter_label: str = "",
) -> dict[str, Any]:
    """Build an instant, zero-latency Polish descriptive narrative summary from aggregated sentiment metrics."""
    total = int(summary.get("total") or 0)
    scope_desc = CATEGORY_LABELS_PL.get(category, CATEGORY_LABELS_PL["all"])
    if chat_filter_label:
        scope_desc = f"{scope_desc} • czat/strefa: „{chat_filter_label}”"
    if speaker_filter_label:
        scope_desc = f"{scope_desc} • osoba: {speaker_filter_label}"
    per_lbl = period_label_pl(days)

    if total == 0:
        return {
            "headline": f"Brak ocenionych wypowiedzi dla wybranego filtra ({scope_desc}).",
            "atmosphere_label": "Brak danych",
            "atmosphere_emoji": "📭",
            "narrative": (
                f"W zakresie „{scope_desc}” w okresie {per_lbl} nie ma jeszcze ocenionych wpisów sentymentu. "
                "Uruchom przycisk „Uruchom Backfill sentymentu” powyżej, aby przeanalizować historyczne rozmowy i wypowiedzi "
                "(100% lokalnie na Newtonie), albo poszerz zakres czasowy."
            ),
            "highlights_positive": [],
            "tension_sources": [],
            "dynamics": "Brak danych do oceny dynamiki komunikacji.",
            "recommendations": [
                "Kliknij „📥 Uruchom Backfill sentymentu”, aby w kilka sekund ocenić całą dostępną historię czatów i wypowiedzi L1."
            ],
            "model_used": "rule-based (instant)",
            "sample_count": 0,
        }

    avg = float(summary.get("avg_score") or 0.0)
    mood_idx = mood_index_from_score(avg)
    pos_pct = float(summary.get("positive_pct") or 0.0)
    neu_pct = float(summary.get("neutral_pct") or 0.0)
    neg_pct = float(summary.get("negative_pct") or 0.0)
    trend_delta = summary.get("trend_delta")
    top_emos = list(summary.get("top_emotions") or [])

    atm_label, atm_emoji = atmosphere_label_for_score(avg, neg_pct, pos_pct)

    # Trend sentence
    trend_txt = ""
    if trend_delta is not None:
        td = float(trend_delta)
        if td >= 0.05:
            trend_txt = f" W porównaniu do poprzedniego analogicznego okresu nastrój wyraźnie się poprawił (+{td:.2f})."
        elif td <= -0.05:
            trend_txt = f" W porównaniu do poprzedniego okresu widać spadek nastroju ({td:.2f}), co sugeruje więcej stresu lub zmęczenia."
        else:
            trend_txt = " W porównaniu do poprzedniego okresu ton komunikacji pozostaje stabilny."

    emo_names = [str(e.get("emotion") or "") for e in top_emos[:3] if e.get("emotion")]
    emo_txt = f" Dominujące tony to: {', '.join(emo_names)}." if emo_names else ""

    unit = str(summary.get("unit") or "threads")
    is_threads = unit == "threads"
    threads_tot = int(summary.get("threads_total") or total)
    msgs_tot = int(summary.get("messages_total") or total)
    ctx_adj = int(summary.get("context_adjusted_count") or 0)
    ctx_adj_pct = float(summary.get("context_adjusted_pct") or 0.0)
    arc_counts = dict(summary.get("arc_counts") or {})
    unit_word = "wątków rozmów" if is_threads else "wypowiedzi/wiadomości"

    caution_txt = (
        f" Próba jest niewielka (< 5 {unit_word}), więc wnioski należy traktować orientacyjnie."
        if total < 5
        else ""
    )

    scope_count_txt = (
        f"{threads_tot} wątków rozmów (łącznie {msgs_tot} wypowiedzi/wiadomości)"
        if is_threads and msgs_tot >= threads_tot
        else f"{total} wypowiedzi/wiadomości"
    )
    ctx_note_txt = (
        f" Kontekst rozmowy skorygował ocenę {ctx_adj} pojedynczych wiadomości ({ctx_adj_pct:.0f}%), które w izolacji wyglądały inaczej."
        if ctx_adj > 0
        else ""
    )

    narrative = (
        f"W okresie {per_lbl} przeanalizowano {scope_count_txt} w zakresie: {scope_desc}. "
        f"Ogólny charakter rozmów jest {atm_label.lower()} "
        f"(indeks nastroju {mood_idx}/100, średni wynik {avg:+.2f}): "
        f"{pos_pct:.0f}% {unit_word} ma wydźwięk pozytywny, {neu_pct:.0f}% neutralny/rzeczowy, a {neg_pct:.0f}% nosi oznaki napięcia lub negatywnych emocji."
        f"{emo_txt}{trend_txt}{ctx_note_txt}{caution_txt}"
    )

    highlights_pos: list[str] = []
    tension_src: list[str] = []

    res_pos_cnt = int(arc_counts.get("resolution_positive") or 0)
    esc_cnt = int(arc_counts.get("escalation") or 0)
    if res_pos_cnt > 0:
        highlights_pos.append(
            f"W {res_pos_cnt} wątkach początkowe napięcie lub stres zostały rozładowane i rozmowa zakończyła się pozytywnie / spokojnie."
        )
    if esc_cnt > 0:
        tension_src.append(
            f"W {esc_cnt} wątkach nastąpiła eskalacja napięcia pod koniec rozmowy — warto rzucić na nie okiem poniżej."
        )

    # Warmest & most tense chats/zones
    qualified_chats = [c for c in by_chat if int(c.get("total") or 0) >= 2]
    if qualified_chats:
        warmest = max(qualified_chats, key=lambda c: float(c.get("avg_score") or 0.0))
        if float(warmest.get("avg_score") or 0.0) >= 0.08:
            highlights_pos.append(
                f"Najcieplejszy ton panuje w „{warmest.get('chat_name')}” ({warmest.get('platform')}): "
                f"średnio {float(warmest.get('avg_score')):+.2f} ({warmest.get('positive_cnt')}/{warmest.get('total')} pozytywnych)."
            )
        tensest = min(qualified_chats, key=lambda c: float(c.get("avg_score") or 0.0))
        if float(tensest.get("avg_score") or 0.0) <= -0.05 or int(tensest.get("negative_cnt") or 0) >= 3:
            tension_src.append(
                f"Najwięcej napięcia lub skarg pojawia się w „{tensest.get('chat_name')}” ({tensest.get('platform')}): "
                f"średnio {float(tensest.get('avg_score')):+.2f} ({tensest.get('negative_cnt')} napiętych)."
            )

    # Best & worst day on timeline
    qualified_days = [d for d in timeline if int(d.get("total") or 0) >= 2]
    if len(qualified_days) >= 2:
        best_d = max(qualified_days, key=lambda d: float(d.get("avg_score") or 0.0))
        worst_d = min(qualified_days, key=lambda d: float(d.get("avg_score") or 0.0))
        if float(best_d.get("avg_score") or 0.0) >= 0.15:
            highlights_pos.append(
                f"Najbardziej pogodny dzień: {best_d['day']} (średnio {float(best_d['avg_score']):+.2f}, {best_d['total']} {unit_word})."
            )
        if float(worst_d.get("avg_score") or 0.0) <= -0.10:
            tension_src.append(
                f"Dzień o podwyższonym napięciu: {worst_d['day']} (średnio {float(worst_d['avg_score']):+.2f}, {worst_d['neg']} napiętych)."
            )

    # Emotion-driven cues
    neg_emo_hits = [
        e for e in top_emos
        if str(e.get("emotion") or "") in ("stres/pośpiech", "zmęczenie", "napięcie/irytacja", "troska/niepokój")
        and int(e.get("count") or 0) >= 2
    ]
    if neg_emo_hits:
        top_ne = neg_emo_hits[0]
        tension_src.append(
            f"Wśród sygnałów trudniejszych najczęściej przewija się „{top_ne['emotion']}” ({top_ne['count']} razy)."
        )
    pos_emo_hits = [
        e for e in top_emos
        if str(e.get("emotion") or "") in ("ciepło/radość", "wdzięczność/wsparcie", "humor/luz")
        and int(e.get("count") or 0) >= 2
    ]
    if pos_emo_hits:
        top_pe = pos_emo_hits[0]
        highlights_pos.append(
            f"W pozytywnych rozmowach dominuje „{top_pe['emotion']}” ({top_pe['count']} wystąpień)."
        )

    # Communication dynamics across categories & speakers
    dyn_parts: list[str] = []
    if category == "all" and len(by_category) >= 2:
        cat_bits = [
            f"{CATEGORY_LABELS_PL.get(str(c['category']), c['category']).split(' (')[0]}: {float(c['avg_score']):+.2f} ({c['total']})"
            for c in by_category
            if int(c.get("total") or 0) > 0
        ]
        if cat_bits:
            dyn_parts.append("Porównanie kanałów — " + "; ".join(cat_bits) + ".")
    qual_sp = [s for s in by_speaker if int(s.get("total") or 0) >= 2][:4]
    if qual_sp:
        sp_bits = [
            f"{s.get('speaker_name') or s.get('speaker_id')}: {float(s['avg_score']):+.2f} ({s['total']})"
            for s in qual_sp
        ]
        dyn_parts.append("Rozkład wg głównych mówców/nadawców (z uwzględnieniem kontekstu wątku): " + ", ".join(sp_bits) + ".")
    if neu_pct >= 65.0:
        dyn_parts.append("Rozmowy są w dużej mierze zadaniowo-logistyczne (sprawy codzienne, ustalenia).")
    dynamics = " ".join(dyn_parts) if dyn_parts else "Równomierny rozkład rozmów w analizowanym okresie."

    recs: list[str] = []
    if neg_pct >= 25.0:
        recs.append("Warto rozwinąć poniżej najbardziej napięte wątki rozmów i wygenerować lokalny raport opisowy AI, aby wychwycić powtarzające się przyczyny stresu.")
    elif pos_pct >= 30.0:
        recs.append("Atmosfera rozmów jest wyraźnie sprzyjająca — warto utrzymać obecny balans między sprawami organizacyjnymi a pozytywnymi gestami.")
    else:
        recs.append("Dominują rzeczowe wątki organizacyjne; dla pogłębionej syntezy całych dialogów możesz kliknąć „🧠 Raport opisowy AI (lokalnie)”.")

    hdr_count = f"{threads_tot} wątków / {msgs_tot} wiad." if is_threads and msgs_tot >= threads_tot else f"{total} wpisów"
    return {
        "headline": f"{atm_emoji} {atm_label} — indeks nastroju {mood_idx}/100 ({hdr_count})",
        "atmosphere_label": atm_label,
        "atmosphere_emoji": atm_emoji,
        "narrative": narrative,
        "highlights_positive": highlights_pos[:4],
        "tension_sources": tension_src[:4],
        "dynamics": dynamics,
        "recommendations": recs[:3],
        "model_used": "e5+lexicon+thread (instant)",
        "sample_count": total,
    }


def generate_gemma_narrative_summary(
    *,
    llm: Any,
    category: str,
    days: int,
    overview: Mapping[str, Any],
    chat_filter_label: str = "",
    speaker_filter_label: str = "",
    model_config: Mapping[str, Any] | None = None,
    priority_guard: PriorityGuard | None = None,
    redis_client: Any = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Generate a rich Polish descriptive sentiment report using configured local primary/fallback model with preemption."""
    summary = overview.get("summary") or {}
    total = int(summary.get("total") or 0)
    cfg = normalize_sentiment_model_config(model_config) if model_config is not None else load_sentiment_model_config(redis_client)
    guard = priority_guard or get_priority_guard()

    fallback = build_descriptive_summary(
        category=category,
        days=days,
        summary=summary,
        by_category=overview.get("by_category") or [],
        by_speaker=overview.get("by_speaker") or [],
        by_chat=overview.get("by_chat") or [],
        timeline=overview.get("timeline") or [],
        chat_filter_label=chat_filter_label,
        speaker_filter_label=speaker_filter_label,
    )
    if total == 0:
        return fallback

    scope_desc = CATEGORY_LABELS_PL.get(category, CATEGORY_LABELS_PL["all"])
    if chat_filter_label:
        scope_desc += f" (czat/strefa: {chat_filter_label})"
    if speaker_filter_label:
        scope_desc += f" (osoba: {speaker_filter_label})"

    unit_lbl = "wątków rozmów" if summary.get("unit") == "threads" else "wpisów"
    stats_lines = [
        f"- Łącznie ocenionych {unit_lbl}: {total}"
        + (f" (łącznie {summary.get('messages_total')} wiadomości/wypowiedzi)" if summary.get("unit") == "threads" and summary.get("messages_total") else ""),
        f"- Średni sentyment: {float(summary.get('avg_score') or 0.0):+.2f} (indeks {summary.get('mood_index_0_100', 50)}/100)",
        f"- Pozytywne: {summary.get('positive_cnt', 0)} ({summary.get('positive_pct', 0)}%) | Neutralne: {summary.get('neutral_cnt', 0)} ({summary.get('neutral_pct', 0)}%) | Napięte/negatywne: {summary.get('negative_cnt', 0)} ({summary.get('negative_pct', 0)}%)",
    ]
    arc_counts = summary.get("arc_counts") or {}
    if arc_counts:
        arc_bits = [f"{ARC_LABELS_PL.get(k, (k, ''))[0]}={v}" for k, v in arc_counts.items() if v]
        if arc_bits:
            stats_lines.append(f"- Przebieg rozmów (arcs): {', '.join(arc_bits)}")
    if summary.get("context_adjusted_count"):
        stats_lines.append(
            f"- Wiadomości skorygowane przez kontekst wątku: {summary.get('context_adjusted_count')} ({summary.get('context_adjusted_pct', 0)}%)"
        )
    if summary.get("trend_delta") is not None:
        stats_lines.append(f"- Zmiana vs poprzedni okres: {float(summary['trend_delta']):+.2f}")
    emos = [f"{e['emotion']} ({e['count']})" for e in (summary.get("top_emotions") or [])[:5]]
    if emos:
        stats_lines.append(f"- Najczęstsze emocje/tony: {', '.join(emos)}")

    bd_lines: list[str] = []
    for c in (overview.get("by_category") or [])[:4]:
        bd_lines.append(
            f"- Kategoria {CATEGORY_LABELS_PL.get(c['category'], c['category'])}: {c['total']} {unit_lbl}, średnia {float(c['avg_score']):+.2f}"
        )
    for s in (overview.get("by_speaker") or [])[:6]:
        bd_lines.append(
            f"- Osoba {s.get('speaker_name') or s.get('speaker_id')}: {s['total']} wiad. w {s.get('threads_cnt', '?')} wątkach, średnia {float(s['avg_score']):+.2f} (+{s['positive_cnt']}/-{s['negative_cnt']})"
        )
    for ch in (overview.get("by_chat") or [])[:6]:
        bd_lines.append(
            f"- Czat/strefa {ch.get('chat_name')} [{ch.get('platform')}]: {ch['total']} {unit_lbl}, średnia {float(ch['avg_score']):+.2f}"
        )

    def _fmt_thread_samples(rows: Sequence[Mapping[str, Any]], cap: int = 3) -> str:
        out = []
        for r in rows[:cap]:
            day = str(r.get("ended_at") or r.get("started_at") or "")[:10]
            ch = str(r.get("chat_name") or r.get("platform") or "")
            sc = float(r.get("score") or 0.0)
            op = float(r.get("opening_score") or sc)
            cl = float(r.get("closing_score") or sc)
            mc = int(r.get("message_count") or 1)
            arc_txt = ARC_LABELS_PL.get(str(r.get("arc") or ""), ("rzeczowy", ""))[0]
            dlg = str(r.get("dialogue_preview") or r.get("topic") or "").replace("\n", " ").strip()[:210]
            if dlg:
                out.append(f"[{day} | {ch} | {mc} wiad. | {sc:+.2f} ({op:+.2f}->{cl:+.2f}) | {arc_txt}] {dlg}")
        return "\n".join(out) or "(brak)"

    def _fmt_item_samples(rows: Sequence[Mapping[str, Any]], cap: int = 4) -> str:
        out = []
        for r in rows[:cap]:
            day = str(r.get("occurred_at") or "")[:10]
            sp = str(r.get("speaker_name") or r.get("speaker_id") or "?")
            ch = str(r.get("chat_name") or r.get("platform") or "")
            sc = float(r.get("score") or 0.0)
            txt = str(r.get("excerpt") or "").replace("\n", " ").strip()[:105]
            if txt:
                out.append(f"[{day} | {ch} | {sp} | {sc:+.2f}] {txt}")
        return "\n".join(out) or "(brak)"

    samples = overview.get("samples_for_report") or {}
    has_thread_samples = bool(
        samples.get("positive_threads")
        or samples.get("negative_threads")
        or samples.get("recent_threads")
        or overview.get("threads")
    )
    if has_thread_samples:
        pos_s = _fmt_thread_samples(samples.get("positive_threads") or [], cap=3)
        neg_s = _fmt_thread_samples(samples.get("negative_threads") or [], cap=3)
        rec_rows = list(samples.get("resolved_threads") or [])[:2] + list(samples.get("recent_threads") or overview.get("threads") or [])[:2]
        rec_s = _fmt_thread_samples(rec_rows, cap=3)
    else:
        pos_s = _fmt_item_samples(samples.get("positive") or [])
        neg_s = _fmt_item_samples(samples.get("negative") or [])
        rec_s = _fmt_item_samples(samples.get("recent") or overview.get("items") or [], cap=4)

    skill_inputs = {
        "scope_label": scope_desc,
        "period_label": period_label_pl(days),
        "stats_block": "\n".join(stats_lines),
        "breakdown_block": "\n".join(bd_lines) or "(brak)",
        "positive_samples": pos_s,
        "negative_samples": neg_s,
        "recent_samples": rec_s,
    }

    chain = resolve_sentiment_model_chain(cfg)
    attempted: list[dict[str, Any]] = []
    preempted_by: str | None = None
    resp: dict[str, Any] | None = None
    chosen_model_id: str | None = None
    fallback_used = False

    for idx, mid in enumerate(chain):
        meta = SENTIMENT_MODEL_CATALOG.get(mid)
        if not meta:
            continue
        if meta["kind"] == "heuristic":
            chosen_model_id = mid
            fallback_used = idx > 0
            attempted.append({"model": mid, "status": "ok_heuristic"})
            break
        if llm is None:
            attempted.append({"model": mid, "status": "unavailable_no_llm"})
            continue

        st = guard.status(
            check_critical=bool(cfg["preempt_on_critical"]),
            check_dreaming=bool(cfg["preempt_on_dreaming"]),
        )
        if model_blocked_by_preemption(mid, st, cfg):
            preempted_by = st.reason or "higher_priority"
            attempted.append({"model": mid, "status": "preempted_before_start", "reason": preempted_by})
            log.info("Sentiment narrative skipped %s due to preemption (%s)", mid, preempted_by)
            continue

        slot = meta["slot"]
        # When running against real llama-server URLs, avoid hitting an offline/busy model when a fallback exists
        if isinstance(getattr(llm, "urls", None), Mapping) and (idx + 1 < len(chain) or slot == "weekly"):
            if not _probe_local_llm_slot_ready(llm, slot):
                attempted.append({"model": mid, "status": "busy_or_offline"})
                continue

        def _should_abort(_mid: str = mid) -> bool:
            if cancel_event is not None and cancel_event.is_set():
                return True
            cur_st = guard.status(
                check_critical=bool(cfg["preempt_on_critical"]),
                check_dreaming=bool(cfg["preempt_on_dreaming"]),
            )
            return model_blocked_by_preemption(_mid, cur_st, cfg)

        def _abort_reason() -> tuple[str, str]:
            if cancel_event is not None and cancel_event.is_set():
                return ("cancelled", "anulowano ręcznie")
            cur_st = guard.status(
                check_critical=bool(cfg["preempt_on_critical"]),
                check_dreaming=bool(cfg["preempt_on_dreaming"]),
            )
            return (cur_st.reason or "higher_priority", cur_st.human_reason_pl())

        try:
            if hasattr(llm, "run_skill_interruptible"):
                resp = llm.run_skill_interruptible(
                    "sentiment-summary",
                    skill_inputs,
                    slot_override=slot,
                    should_abort=_should_abort,
                    abort_reason_fn=_abort_reason,
                )
            else:
                try:
                    resp = llm.run_skill("sentiment-summary", skill_inputs, slot_override=slot)
                except TypeError:
                    resp = llm.run_skill("sentiment-summary", skill_inputs)
            chosen_model_id = mid
            fallback_used = idx > 0
            attempted.append({"model": mid, "status": "ok"})
            break
        except SentimentPreemptedError as pexc:
            preempted_by = pexc.reason
            attempted.append({"model": mid, "status": "preempted_mid_flight", "reason": pexc.reason})
            log.info("Sentiment narrative preempted mid-flight on %s by %s — trying fallback", mid, pexc.reason)
            continue
        except Exception as exc:
            attempted.append({"model": mid, "status": "error", "error": str(exc)[:140]})
            log.warning("Sentiment narrative failed on %s (%s) — trying fallback", mid, exc)
            continue

    if resp is None or chosen_model_id == "e5_lexicon":
        out_fb = dict(fallback)
        if preempted_by:
            out_fb["model_used"] = f"e5+lexicon+thread (przerwano przez {preempted_by} — tryb natychmiastowy)"
        elif chosen_model_id == "e5_lexicon":
            out_fb["model_used"] = "e5+lexicon+thread (skonfigurowany bez LLM)"
        else:
            out_fb["model_used"] = "e5+lexicon+thread (fallback — LLM niedostępny)"
        out_fb["preempted"] = bool(preempted_by)
        out_fb["preempted_by"] = preempted_by
        out_fb["fallback_used"] = bool(fallback_used or (chosen_model_id != chain[0] if chain else False))
        out_fb["attempted_models"] = attempted
        out_fb["model_config"] = cfg
        return out_fb

    model_label = SENTIMENT_MODEL_CATALOG[chosen_model_id]["display_model"]
    if fallback_used:
        model_label = f"{model_label} [zapasowy]"
    if preempted_by:
        model_label = f"{model_label} (po ustąpieniu: {preempted_by})"

    raw = resp["choices"][0]["message"]["content"]
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            # Extract first JSON object or gracefully fall back without HTTP 400
            m_obj = re.search(r"\{[\s\S]*\}", cleaned)
            if m_obj:
                try:
                    parsed = json.loads(m_obj.group(0))
                except json.JSONDecodeError:
                    log.warning("Sentiment narrative JSON truncated (%s): %r", exc, cleaned[:220])
                    parsed = {"summary_narrative": cleaned}
            else:
                log.warning("Sentiment narrative non-JSON (%s): %r", exc, cleaned[:220])
                parsed = {"summary_narrative": cleaned}
    else:
        parsed = dict(raw)
    _, atm_emoji = atmosphere_label_for_score(
        float(summary.get("avg_score") or 0.0),
        float(summary.get("negative_pct") or 0.0),
        float(summary.get("positive_pct") or 0.0),
    )
    return {
        "headline": str(parsed.get("headline") or fallback["headline"]).strip(),
        "atmosphere_label": str(parsed.get("atmosphere_label") or fallback["atmosphere_label"]).strip(),
        "atmosphere_emoji": atm_emoji,
        "narrative": str(parsed.get("summary_narrative") or fallback["narrative"]).strip(),
        "highlights_positive": [str(x).strip() for x in (parsed.get("highlights_positive") or []) if str(x).strip()][:5],
        "tension_sources": [str(x).strip() for x in (parsed.get("tension_sources") or []) if str(x).strip()][:5],
        "dynamics": str(parsed.get("communication_dynamics") or fallback["dynamics"]).strip(),
        "recommendations": [str(x).strip() for x in (parsed.get("recommendations") or []) if str(x).strip()][:4],
        "model_used": model_label,
        "model_id": chosen_model_id,
        "fallback_used": fallback_used,
        "preempted": bool(preempted_by),
        "preempted_by": preempted_by,
        "attempted_models": attempted,
        "model_config": cfg,
        "sample_count": total,
    }


# ---------------------------------------------------------------------------
# Engine Orchestrating Ongoing Scoring & Backfill Against PostgresStore
# ---------------------------------------------------------------------------

class SentimentEngine:
    """Runs incremental live scoring and on-demand backfill for L1 utterances & chat messages.

    Always cooperative with `PriorityGuard`: yields or aborts cleanly whenever a higher-priority
    workload (critical voice/chat path or Dreaming) becomes active.
    """

    def __init__(
        self,
        *,
        pg: Any,
        embedder: Any = None,
        analyzer: PolishSentimentAnalyzer | None = None,
        llm: Any = None,
        priority_guard: PriorityGuard | None = None,
        redis_client: Any = None,
        model_config_provider: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.pg = pg
        self.analyzer = analyzer or PolishSentimentAnalyzer(embedder=embedder)
        self.llm = llm
        self.priority_guard = priority_guard or get_priority_guard()
        self.redis_client = redis_client
        self._model_config_provider = model_config_provider
        self._learned_ver_seen: str | None = None
        self.reload_learned_examples(bump_redis=False)

    def reload_learned_examples(self, *, bump_redis: bool = False) -> int:
        """Load persisted `sentiment_training_examples` from Postgres into the live analyzer."""
        loaded = 0
        if hasattr(self.pg, "list_sentiment_training_examples"):
            try:
                data = self.pg.list_sentiment_training_examples(limit=300)
                loaded = self.analyzer.load_learned_examples(data.get("items") or [])
            except Exception as exc:
                log.debug("Could not load sentiment_training_examples: %s", exc)
        if bump_redis and self.redis_client is not None:
            try:
                ver = str(time.time_ns())
                self.redis_client.set(SENTIMENT_LEARNED_VER_REDIS_KEY, ver)
                self._learned_ver_seen = ver
            except Exception:
                pass
        elif self.redis_client is not None:
            try:
                raw = self.redis_client.get(SENTIMENT_LEARNED_VER_REDIS_KEY)
                if raw is not None:
                    self._learned_ver_seen = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            except Exception:
                pass
        return loaded

    def _maybe_sync_learned_from_redis(self) -> None:
        if self.redis_client is None:
            return
        try:
            raw = self.redis_client.get(SENTIMENT_LEARNED_VER_REDIS_KEY)
            if raw is None:
                return
            ver = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            if ver and ver != self._learned_ver_seen:
                self.reload_learned_examples(bump_redis=False)
                self._learned_ver_seen = ver
        except Exception:
            pass

    def active_model_config(self) -> dict[str, Any]:
        if self._model_config_provider is not None:
            try:
                return normalize_sentiment_model_config(self._model_config_provider())
            except Exception:
                pass
        return load_sentiment_model_config(self.redis_client)

    def _preemption_status(self, cfg: Mapping[str, Any]) -> PreemptionStatus:
        return self.priority_guard.status(
            check_critical=bool(cfg.get("preempt_on_critical", True)),
            check_dreaming=bool(cfg.get("preempt_on_dreaming", True)),
        )

    def _refine_thread_with_llm(
        self,
        th_res: dict[str, Any],
        *,
        cfg: Mapping[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """Optional interruptible local LLM refinement for uncertain/tense (or all) threads."""
        if self.llm is None:
            return th_res, None
        scope_mode = str(cfg.get("llm_scope") or "summary_only")
        if scope_mode == "summary_only":
            return th_res, None
        if scope_mode == "summary_and_uncertain":
            conf = float(th_res.get("confidence") or 1.0)
            arc = str(th_res.get("arc") or "")
            lbl = str(th_res.get("label") or "neutral")
            if conf >= 0.68 and lbl != "negative" and arc not in ("escalation", "mixed_dynamic", "resolution_positive"):
                return th_res, None

        chain = resolve_sentiment_model_chain(cfg)
        dlg = str(th_res.get("dialogue_preview") or "").strip()[:900]
        if not dlg:
            return th_res, None

        body = {
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Jesteś lokalnym analitykiem sentymentu rozmów po polsku. "
                        "Oceń CAŁY wątek rozmowy w kontekście (nie pojedyncze słowo). "
                        "Zwróć wyłącznie JSON: {\"score\": float -1..1, \"label\": \"positive|neutral|negative\", "
                        "\"arc\": \"resolution_positive|escalation|sustained_positive|sustained_negative|mixed_dynamic|steady_neutral\", "
                        "\"context_note\": \"krótkie 1 zdanie po polsku\"}."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Wątek rozmowy ({th_res.get('message_count', 1)} wiad.):\n{dlg}",
                },
            ],
            "max_tokens": 180,
            "temperature": 0.1,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "sentiment_thread_refine",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {
                            "score": {"type": "number"},
                            "label": {"type": "string", "enum": ["positive", "neutral", "negative"]},
                            "arc": {
                                "type": "string",
                                "enum": [
                                    "resolution_positive",
                                    "escalation",
                                    "sustained_positive",
                                    "sustained_negative",
                                    "mixed_dynamic",
                                    "steady_neutral",
                                ],
                            },
                            "context_note": {"type": "string"},
                        },
                        "required": ["score", "label", "arc", "context_note"],
                        "additionalProperties": False,
                    },
                },
            },
        }

        for mid in chain:
            meta = SENTIMENT_MODEL_CATALOG.get(mid)
            if not meta or meta["kind"] != "llm":
                return th_res, None
            st = self._preemption_status(cfg)
            if model_blocked_by_preemption(mid, st, cfg):
                continue
            slot = meta["slot"]
            url_target = getattr(self.llm, "weekly_url", None) if slot == "weekly" else (getattr(self.llm, "urls", {}) or {}).get(slot)
            if not url_target:
                continue

            def _should_abort(_mid: str = mid) -> bool:
                if cancel_event is not None and cancel_event.is_set():
                    return True
                return model_blocked_by_preemption(_mid, self._preemption_status(cfg), cfg)

            def _abort_reason() -> tuple[str, str]:
                if cancel_event is not None and cancel_event.is_set():
                    return ("cancelled", "anulowano ręcznie")
                cur_st = self._preemption_status(cfg)
                return (cur_st.reason or "higher_priority", cur_st.human_reason_pl())

            try:
                if hasattr(self.llm, "post_chat_interruptible"):
                    resp = self.llm.post_chat_interruptible(
                        url_target,
                        body,
                        should_abort=_should_abort,
                        abort_reason_fn=_abort_reason,
                        timeout=45,
                    )
                else:
                    continue
                raw = resp["choices"][0]["message"]["content"]
                parsed = json.loads(raw) if isinstance(raw, str) else dict(raw)
                sc = max(-1.0, min(1.0, float(parsed.get("score", th_res["score"]))))
                lbl = str(parsed.get("label") or th_res["label"])
                if lbl not in ("positive", "neutral", "negative"):
                    lbl = th_res["label"]
                arc = str(parsed.get("arc") or th_res["arc"])
                if arc not in ARC_LABELS_PL:
                    arc = th_res["arc"]
                note = str(parsed.get("context_note") or th_res.get("context_note") or "").strip()[:240]
                updated = dict(th_res)
                updated["score"] = round(sc, 3)
                updated["label"] = lbl
                updated["arc"] = arc
                updated["context_note"] = note
                updated["confidence"] = round(max(float(th_res.get("confidence") or 0.7), 0.84), 3)
                updated["analyzer"] = f"{th_res.get('analyzer', 'e5+lexicon+thread')}+{mid}"
                return updated, mid
            except SentimentPreemptedError:
                raise
            except Exception as exc:
                log.debug("LLM thread sentiment refinement failed on %s: %s", mid, exc)
                continue
        return th_res, None

    def _resident_names_map(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {"przemek": ["przemek", "przemysław"], "marta": ["marta"]}
        if hasattr(self.pg, "load_persons"):
            try:
                reg = self.pg.load_persons()
                for rid in ("przemek", "marta"):
                    prof = reg.get(rid)
                    if prof is not None:
                        names = [prof.display_name, prof.person_id, *list(prof.aliases or ())]
                        out[rid] = [str(n).strip() for n in names if str(n).strip()]
            except Exception:
                pass
        return out

    def _supports_thread_storage(self) -> bool:
        return (
            hasattr(self.pg, "fetch_pending_sentiment_channels")
            and hasattr(self.pg, "fetch_sentiment_channel_items")
            and hasattr(self.pg, "upsert_sentiment_threads")
            and hasattr(self.pg, "upsert_sentiment_records")
        )

    def _score_channel_threads(
        self,
        items: Sequence[Mapping[str, Any]],
        *,
        res_names: Mapping[str, Sequence[str]],
        category_filter: str = "all",
        reuse_existing_keys: bool = True,
        skip_already_scored: bool = False,
        on_chunk: Callable[[int, int], None] | None = None,
        on_batch_commit: Callable[[list[dict[str, Any]], list[dict[str, Any]], int, int, int], None] | None = None,
        cfg: Mapping[str, Any] | None = None,
        cancel_event: threading.Event | None = None,
        yield_fn: Callable[[], None] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int, int]:
        """Segment ONE channel's items into threads, score them in full dialogue context, and build DB payloads.

        When `on_batch_commit` is supplied, every scored chunk of 16 threads is flushed immediately to PostgreSQL
        so preemption, cancellation, or restarts never discard progress on large multi-thousand-message chats.
        """
        if not items:
            return [], [], 0, 0, 0
        eff_cfg = normalize_sentiment_model_config(cfg) if cfg is not None else self.active_model_config()

        # Determine unified channel category (e.g. residents_dm if ANY turn/header identifies residents 1:1!)
        sample_first = items[0]
        sk = str(sample_first.get("source_kind") or "message")
        is_grp = any(bool(r.get("is_group", False)) for r in items)
        canon = str(sample_first.get("canonical_chat_id") or sample_first.get("chat_id") or "")
        plat = str(sample_first.get("platform") or ("voice" if sk == "l1" else "whatsapp"))
        cat_candidates = {
            classify_sentiment_category(
                source_kind=sk,
                is_group=is_grp,
                canonical_chat_id=r.get("canonical_chat_id"),
                chat_id=r.get("chat_id"),
                chat_name=r.get("chat_name"),
                owner_user_id=r.get("owner_user_id"),
                sender_person_id=r.get("speaker_id"),
                resident_names=res_names,
            )
            for r in items
        }
        if sk == "l1":
            channel_cat = "home_voice"
        elif is_grp:
            channel_cat = "group_chats"
        elif "residents_dm" in cat_candidates:
            channel_cat = "residents_dm"
        else:
            channel_cat = "other_dm"

        if category_filter and category_filter != "all" and channel_cat != category_filter:
            return [], [], 0, 0, 0

        raw_threads = segment_channel_into_threads(items)
        if not raw_threads:
            return [], [], 0, 0, 0

        # When resuming an incremental pass on a huge chat, skip threads where EVERY message is already scored
        if skip_already_scored:
            raw_threads = [
                th_items
                for th_items in raw_threads
                if any(not x.get("existing_thread_key") for x in th_items)
            ]
            if not raw_threads:
                return [], [], 0, 0, 0

        thread_specs: list[dict[str, Any]] = []
        for th_items in raw_threads:
            l2_topic = next((str(x.get("l2_topic") or "").strip() for x in th_items if x.get("l2_topic")), "")
            l2_summary = next((str(x.get("l2_summary") or "").strip() for x in th_items if x.get("l2_summary")), "")
            thread_specs.append({"items": th_items, "l2_topic": l2_topic, "l2_summary": l2_summary})

        def _build_rows_for_chunk(
            th_items_slice: Sequence[Sequence[Mapping[str, Any]]],
            th_res_slice: Sequence[Mapping[str, Any]],
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int, int]:
            c_threads: list[dict[str, Any]] = []
            c_records: list[dict[str, Any]] = []
            c_l1 = 0
            c_msg = 0
            c_adj = 0
            for th_items, th_res in zip(th_items_slice, th_res_slice):
                first_it = th_items[0]
                last_it = th_items[-1]
                tkey = make_thread_key(
                    source_kind=sk,
                    platform=plat,
                    canonical_chat_id=canon,
                    first_source_id=int(first_it["source_id"]),
                    existing_thread_key=(first_it.get("existing_thread_key") if reuse_existing_keys else None),
                )
                chat_id = str(first_it.get("chat_id") or "")
                chat_name = str(first_it.get("chat_name") or chat_id)
                if channel_cat == "residents_dm":
                    chat_name = "Przemek ↔ Marta"
                elif sk == "l1" and not chat_name:
                    chat_name = f"Dom: {chat_id or 'salon'}"

                scopes = [str(x.get("scope") or "HOUSEHOLD") for x in th_items]
                priv_scopes = [sc for sc in scopes if sc.startswith("PRIVATE:")]
                th_scope = priv_scopes[0] if priv_scopes else "HOUSEHOLD"
                l2_sid = next((str(x.get("l2_session_id")) for x in th_items if x.get("l2_session_id")), None)

                c_threads.append(
                    {
                        "thread_key": tkey,
                        "source_kind": sk,
                        "category": channel_cat,
                        "platform": plat,
                        "chat_id": chat_id,
                        "canonical_chat_id": canon,
                        "chat_name": chat_name,
                        "is_group": is_grp,
                        "l2_session_id": l2_sid,
                        "scope": th_scope,
                        "started_at": first_it.get("occurred_at"),
                        "ended_at": last_it.get("occurred_at"),
                        "turn_count": th_res["turn_count"],
                        "message_count": th_res["message_count"],
                        "participants": th_res["participants"],
                        "participant_ids": th_res["participant_ids"],
                        "score": th_res["score"],
                        "label": th_res["label"],
                        "confidence": th_res["confidence"],
                        "opening_score": th_res["opening_score"],
                        "closing_score": th_res["closing_score"],
                        "arc": th_res["arc"],
                        "emotions": th_res["emotions"],
                        "topic": th_res["topic"],
                        "dialogue_preview": th_res["dialogue_preview"],
                        "context_note": th_res["context_note"],
                        "first_source_id": int(first_it["source_id"]),
                        "last_source_id": int(last_it["source_id"]),
                        "analyzer": th_res["analyzer"],
                    }
                )
                c_adj += int(th_res.get("context_adjusted_count") or 0)

                for it, ires in zip(th_items, th_res["item_results"]):
                    if sk == "l1":
                        c_l1 += 1
                    else:
                        c_msg += 1
                    clean_exc = re.sub(r"\s+", " ", str(it.get("text") or "")).strip()[:220]
                    c_records.append(
                        {
                            "source_kind": sk,
                            "source_id": int(it["source_id"]),
                            "thread_key": tkey,
                            "category": channel_cat,
                            "platform": plat,
                            "chat_id": str(it.get("chat_id") or chat_id),
                            "chat_name": chat_name,
                            "is_group": is_grp,
                            "speaker_id": it.get("speaker_id"),
                            "speaker_name": str(it.get("speaker_name") or it.get("speaker_id") or "?"),
                            "scope": str(it.get("scope") or th_scope),
                            "occurred_at": it.get("occurred_at"),
                            "score": ires["score"],
                            "raw_score": ires["raw_score"],
                            "context_adjusted": ires["context_adjusted"],
                            "label": ires["label"],
                            "confidence": ires["confidence"],
                            "emotions": ires["emotions"],
                            "excerpt": clean_exc,
                            "analyzer": ires["analyzer"],
                        }
                    )
            return c_threads, c_records, c_l1, c_msg, c_adj

        # Process large mega-chats in bounded chunks of 16 threads so RAM stays flat,
        # preemption checkpoints fire frequently, AND progress commits incrementally to PostgreSQL!
        thread_rows: list[dict[str, Any]] = []
        record_rows: list[dict[str, Any]] = []
        n_l1 = 0
        n_msg = 0
        n_adj = 0
        threads_done = 0
        chunk_sz = 16
        use_llm_refine = (
            self.llm is not None
            and eff_cfg.get("llm_scope") in ("summary_and_uncertain", "summary_and_all_threads")
        )
        for c_start in range(0, len(thread_specs), chunk_sz):
            if cancel_event is not None and cancel_event.is_set():
                raise SentimentPreemptedError("cancelled", "anulowano ręcznie")
            if yield_fn is not None:
                yield_fn()
            c_end = min(len(thread_specs), c_start + chunk_sz)
            chunk_res = self.analyzer.score_threads_batch(thread_specs[c_start:c_end])
            if use_llm_refine:
                refined_chunk: list[dict[str, Any]] = []
                for tr in chunk_res:
                    if cancel_event is not None and cancel_event.is_set():
                        raise SentimentPreemptedError("cancelled", "anulowano ręcznie")
                    if yield_fn is not None:
                        yield_fn()
                    try:
                        tr_upd, _used_mid = self._refine_thread_with_llm(tr, cfg=eff_cfg, cancel_event=cancel_event)
                        refined_chunk.append(tr_upd)
                    except SentimentPreemptedError:
                        if eff_cfg.get("preempt_action") == "fallback_model":
                            refined_chunk.append(tr)
                        else:
                            raise
                chunk_res = refined_chunk

            c_th, c_rec, c_l1, c_msg, c_adj = _build_rows_for_chunk(raw_threads[c_start:c_end], chunk_res)
            n_l1 += c_l1
            n_msg += c_msg
            n_adj += c_adj
            threads_done += len(c_th)

            if on_batch_commit is not None:
                on_batch_commit(c_th, c_rec, c_l1, c_msg, c_adj)
            else:
                thread_rows.extend(c_th)
                record_rows.extend(c_rec)

            if on_chunk is not None:
                try:
                    on_chunk(threads_done, len(thread_specs))
                except Exception:
                    pass

        return thread_rows, record_rows, n_l1, n_msg, n_adj

    def score_pending(
        self,
        *,
        limit: int = 80,
        days: int | None = None,
        category: str = "all",
        force_recompute: bool = False,
        include_vaults: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        """Incrementally score newly arrived L1 utterances & chat messages inside their live conversation threads."""
        from .job_tracker import JobCancelledError, is_current_job_cancelled  # noqa: PLC0415

        def _check_live_cancelled() -> None:
            if (cancel_event is not None and cancel_event.is_set()) or is_current_job_cancelled():
                raise JobCancelledError(reason="Zatrzymano ręcznie analizę sentymentu")

        _check_live_cancelled()
        self._maybe_sync_learned_from_redis()
        cat_f = (category or "all").strip().lower()
        res_names = self._resident_names_map()
        cfg = self.active_model_config()

        # Immediate preemption check BEFORE touching DB/E5/LLM — honor `preempt_action="fallback_model"`
        # so Dreaming only skips LLM refinement (falling back cleanly to CPU E5+lexicon) instead of starving channels!
        def _must_abort_live(st_now: PreemptionStatus) -> bool:
            if not st_now.preempted:
                return False
            act = str(cfg.get("preempt_action") or "yield_and_resume")
            if act == "fallback_model":
                return bool(st_now.critical_active and cfg.get("preempt_on_critical", True))
            return True

        pre_st = self._preemption_status(cfg)
        if _must_abort_live(pre_st):
            log.debug("Live sentiment score_pending yielded before start (%s)", pre_st.reason)
            return {
                "scored": 0,
                "threads_scored": 0,
                "l1_scored": 0,
                "messages_scored": 0,
                "context_adjusted": 0,
                "batches": 0,
                "preempted": True,
                "preempted_by": pre_st.reason,
                "preempted_reason_pl": pre_st.human_reason_pl(),
            }

        def _live_yield_check() -> None:
            _check_live_cancelled()
            st_now = self._preemption_status(cfg)
            if _must_abort_live(st_now):
                raise SentimentPreemptedError(st_now.reason or "higher_priority", st_now.human_reason_pl())

        if self._supports_thread_storage():
            channels = self.pg.fetch_pending_sentiment_channels(
                days=days,
                force_recompute=force_recompute,
                include_vaults=include_vaults,
                limit=min(12, max(2, int(limit) // 10)),
            )
            if not channels:
                return {"scored": 0, "threads_scored": 0, "l1_scored": 0, "messages_scored": 0, "context_adjusted": 0, "batches": 0}

            total_scored = 0
            total_threads = 0
            l1_scored = 0
            msg_scored = 0
            adj_total = 0
            ch_done = 0
            preempted_by: str | None = None
            if progress_cb is not None:
                try:
                    progress_cb(
                        {
                            "channels_done": 0,
                            "channels_total": len(channels),
                            "threads_scored": 0,
                            "scored": 0,
                        }
                    )
                except Exception:
                    pass

            for ch in channels:
                _check_live_cancelled()
                st_loop = self._preemption_status(cfg)
                if _must_abort_live(st_loop):
                    preempted_by = st_loop.reason or "higher_priority"
                    log.info("Live sentiment score_pending preempted mid-batch by %s after %d channel(s)", preempted_by, ch_done)
                    break
                min_ts = ch.get("min_ts")
                # Pull 6-hour context lookback around the earliest pending message so active threads stay intact!
                since_dt = (_as_utc_dt(min_ts) - dt.timedelta(hours=6)) if (min_ts and not force_recompute) else None
                fetch_lim = 25000
                items = self.pg.fetch_sentiment_channel_items(
                    source_kind=ch["source_kind"],
                    platform=ch["platform"],
                    channel_key=ch["channel_key"],
                    since=since_dt,
                    days=days if since_dt is None else None,
                    include_vaults=include_vaults,
                    limit=fetch_lim,
                )
                if not items:
                    continue
                ch_lbl = str(ch.get("chat_name") or ch.get("channel_key") or ch.get("platform") or "")
                ch_kept_keys: list[str] = []

                def _commit_live_chunk(
                    c_th: list[dict[str, Any]],
                    c_rec: list[dict[str, Any]],
                    c_l1: int,
                    c_msg: int,
                    c_adj: int,
                ) -> None:
                    nonlocal total_threads, total_scored, l1_scored, msg_scored, adj_total
                    if _LOCAL_SENTIMENT_RUN_OWNER:
                        refresh_sentiment_run_lock(self.redis_client, _LOCAL_SENTIMENT_RUN_OWNER, ttl_s=900)
                    if c_th:
                        total_threads += self.pg.upsert_sentiment_threads(c_th, replace_channel=None)
                        ch_kept_keys.extend(str(r["thread_key"]) for r in c_th if r.get("thread_key"))
                    if c_rec:
                        total_scored += self.pg.upsert_sentiment_records(c_rec)
                        l1_scored += c_l1
                        msg_scored += c_msg
                        adj_total += c_adj

                try:
                    def _on_live_sub(done_th: int, tot_th: int, _lbl: str = ch_lbl) -> None:
                        if progress_cb is not None and tot_th > 0:
                            try:
                                progress_cb(
                                    {
                                        "channels_done": ch_done,
                                        "channels_total": len(channels),
                                        "current_channel": _lbl,
                                        "sub_done": done_th,
                                        "sub_total": tot_th,
                                        "threads_scored": total_threads,
                                        "scored": total_scored,
                                    }
                                )
                            except Exception:
                                pass

                    self._score_channel_threads(
                        items,
                        res_names=res_names,
                        category_filter=cat_f,
                        reuse_existing_keys=not force_recompute,
                        skip_already_scored=not force_recompute,
                        cfg=cfg,
                        cancel_event=cancel_event,
                        yield_fn=_live_yield_check,
                        on_chunk=_on_live_sub,
                        on_batch_commit=_commit_live_chunk,
                    )
                except SentimentPreemptedError as pexc:
                    preempted_by = pexc.reason
                    log.info(
                        "Live sentiment score_pending yielded inside channel %s by %s (saved so far: %d threads / %d msgs)",
                        ch_lbl, preempted_by, total_threads, total_scored,
                    )
                    break
                if since_dt is None and len(items) < fetch_lim and ch_kept_keys and hasattr(self.pg, "prune_sentiment_channel_threads"):
                    self.pg.prune_sentiment_channel_threads(
                        ch["source_kind"],
                        ch["platform"],
                        ch["channel_key"],
                        ch_kept_keys,
                    )
                ch_done += 1
                if progress_cb is not None:
                    try:
                        progress_cb(
                            {
                                "channels_done": ch_done,
                                "channels_total": len(channels),
                                "threads_scored": total_threads,
                                "scored": total_scored,
                                "l1_scored": l1_scored,
                                "messages_scored": msg_scored,
                                "context_adjusted": adj_total,
                                "batches": ch_done,
                            }
                        )
                    except Exception:
                        pass

            return {
                "scored": total_scored,
                "threads_scored": total_threads,
                "l1_scored": l1_scored,
                "messages_scored": msg_scored,
                "context_adjusted": adj_total,
                "batches": ch_done,
                "preempted": bool(preempted_by),
                "preempted_by": preempted_by,
                "analyzer": "e5+lexicon+thread" if self.analyzer.semantic_active else "lexicon+thread",
            }

        # Fallback for minimal mock PG stores implementing only legacy `fetch_sentiment_candidates`
        if not hasattr(self.pg, "fetch_sentiment_candidates") or not hasattr(self.pg, "upsert_sentiment_records"):
            return {"scored": 0, "threads_scored": 0, "l1_scored": 0, "messages_scored": 0, "batches": 0}

        batch_size = max(10, min(int(limit), 150))
        rows = self.pg.fetch_sentiment_candidates(
            limit=batch_size,
            days=days,
            force_recompute=force_recompute,
            include_vaults=include_vaults,
            after_cursor=None,
        )
        if not rows:
            return {"scored": 0, "threads_scored": 0, "l1_scored": 0, "messages_scored": 0, "batches": 0}
        records, n_l1, n_msg = self._score_candidate_rows(rows, res_names=res_names, category_filter=cat_f)
        saved = self.pg.upsert_sentiment_records(records) if records else 0
        return {
            "scored": saved,
            "threads_scored": 0,
            "l1_scored": n_l1,
            "messages_scored": n_msg,
            "batches": 1 if saved else 0,
            "analyzer": "e5+lexicon" if self.analyzer.semantic_active else "lexicon",
        }

    def list_backfill_targets(self, *, include_vaults: bool = True, limit: int = 250) -> list[dict[str, Any]]:
        """Return all voice zones and chat channels (scored + unscored) enriched with sentiment category."""
        if not hasattr(self.pg, "list_sentiment_backfill_targets"):
            return []
        raw = self.pg.list_sentiment_backfill_targets(include_vaults=include_vaults, limit=limit)
        res_names = self._resident_names_map()
        out: list[dict[str, Any]] = []
        for item in raw:
            sk = str(item.get("source_kind") or "message")
            plat = str(item.get("platform") or ("voice" if sk == "l1" else "whatsapp"))
            ch_key = str(item.get("channel_key") or item.get("chat_id") or "")
            is_grp = bool(item.get("is_group", False))
            senders = list(item.get("sample_sender_ids") or [])
            if sk == "l1":
                cat = "home_voice"
            elif is_grp:
                cat = "group_chats"
            else:
                cats = {
                    classify_sentiment_category(
                        source_kind=sk,
                        is_group=False,
                        canonical_chat_id=item.get("canonical_chat_id"),
                        chat_id=item.get("chat_id"),
                        chat_name=item.get("chat_name"),
                        owner_user_id=item.get("owner_user_id"),
                        sender_person_id=sid,
                        resident_names=res_names,
                    )
                    for sid in (senders or [None])
                }
                cat = "residents_dm" if "residents_dm" in cats else "other_dm"
            cname = str(item.get("chat_name") or item.get("chat_id") or ch_key)
            if cat == "residents_dm":
                cname = "Przemek ↔ Marta"
            out.append(
                {
                    "target_key": f"{plat}::{ch_key}",
                    "source_kind": sk,
                    "category": cat,
                    "platform": plat,
                    "chat_id": str(item.get("chat_id") or ch_key),
                    "channel_key": ch_key,
                    "chat_name": cname,
                    "is_group": is_grp,
                    "total_count": int(item.get("total_count") or 0),
                    "scored_count": int(item.get("scored_count") or 0),
                    "pending_count": int(item.get("pending_count") or 0),
                    "latest_at": item.get("latest_at"),
                }
            )
        # Float channels with pending unscored messages first, then most recently active
        out.sort(key=lambda x: (1 if x["pending_count"] > 0 else 0, x.get("latest_at") or ""), reverse=True)
        return out

    def run_backfill(
        self,
        *,
        days: int | None = None,
        date_from: str = "",
        date_to: str = "",
        category: str = "all",
        platform: str = "",
        chat_id: str = "",
        chat_ids: Sequence[str] | None = None,
        zone: str = "",
        speaker: str = "",
        force_recompute: bool = False,
        include_vaults: bool = True,
        batch_size: int = 80,
        max_items: int = 50000,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
        model_config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Idempotent thread-first backfill across all channels or a chosen scope (chat, platform, category, person, dates).

        Cooperatively yields/resumes or aborts immediately whenever a higher-priority critical path or Dreaming job starts.
        """
        self._maybe_sync_learned_from_redis()
        eff_cfg = normalize_sentiment_model_config(model_config) if model_config is not None else self.active_model_config()
        cat_f = (category or "all").strip().lower()
        plat_f = (platform or "").strip().lower()
        cid_f = (chat_id or "").strip()
        cids_list = [str(x).strip() for x in (chat_ids or []) if str(x or "").strip()]
        zone_f = (zone or "").strip()
        sp_f = (speaker or "").strip()
        df_s = (date_from or "").strip()
        dt_s = (date_to or "").strip()
        res_names = self._resident_names_map()

        if plat_f == "voice" or cat_f == "home_voice" or (zone_f and not cid_f and not cids_list):
            source_kind_hint = "l1"
        elif plat_f in ("whatsapp", "messenger", "signal") or cat_f in ("residents_dm", "group_chats", "other_dm"):
            source_kind_hint = "message"
        else:
            source_kind_hint = ""
        # Contradictory explicit filters (e.g. home_voice + whatsapp) yield empty scope safely
        if cat_f == "home_voice" and plat_f and plat_f != "voice":
            return {
                "channels_done": 0,
                "channels_total": 0,
                "scanned": 0,
                "threads_scored": 0,
                "scored": 0,
                "l1_scored": 0,
                "messages_scored": 0,
                "context_adjusted": 0,
                "batches": 0,
                "days": days or 0,
                "date_from": df_s,
                "date_to": dt_s,
                "category": cat_f,
                "platform": plat_f,
                "chat_id": cid_f,
                "chat_ids": cids_list,
                "zone": zone_f,
                "speaker": sp_f,
                "force_recompute": bool(force_recompute),
                "analyzer": "e5+lexicon+thread" if self.analyzer.semantic_active else "lexicon+thread",
            }
        if cat_f in ("residents_dm", "group_chats", "other_dm") and plat_f == "voice":
            return {
                "channels_done": 0,
                "channels_total": 0,
                "scanned": 0,
                "threads_scored": 0,
                "scored": 0,
                "l1_scored": 0,
                "messages_scored": 0,
                "context_adjusted": 0,
                "batches": 0,
                "days": days or 0,
                "date_from": df_s,
                "date_to": dt_s,
                "category": cat_f,
                "platform": plat_f,
                "chat_id": cid_f,
                "chat_ids": cids_list,
                "zone": zone_f,
                "speaker": sp_f,
                "force_recompute": bool(force_recompute),
                "analyzer": "e5+lexicon+thread" if self.analyzer.semantic_active else "lexicon+thread",
            }

        has_time_filter = bool((days is not None and int(days) > 0) or df_s or dt_s)

        if self._supports_thread_storage():
            channels = self.pg.fetch_pending_sentiment_channels(
                days=days,
                date_from=df_s,
                date_to=dt_s,
                platform=plat_f,
                chat_id=cid_f,
                chat_ids=cids_list or None,
                zone=zone_f,
                speaker=sp_f,
                source_kind=source_kind_hint,
                only_groups=(cat_f == "group_chats"),
                force_recompute=force_recompute,
                include_vaults=include_vaults,
                limit=500,
            )
            total_scored = 0
            total_scanned = 0
            total_threads = 0
            l1_scored = 0
            msg_scored = 0
            adj_total = 0
            ch_done = 0
            preempt_pauses = 0
            preempted_by: str | None = None
            cancelled = False
            cap = max(200, int(max_items))

            def _bf_yield_check(_cur_label: str = "") -> None:
                nonlocal preempt_pauses, preempted_by, cancelled
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    raise SentimentPreemptedError("cancelled", "anulowano ręcznie")
                st_now = self._preemption_status(eff_cfg)
                if not st_now.preempted:
                    return
                act = str(eff_cfg.get("preempt_action") or "yield_and_resume")
                if act == "abort":
                    preempted_by = st_now.reason or "higher_priority"
                    raise SentimentPreemptedError(preempted_by, st_now.human_reason_pl())
                if act == "fallback_model":
                    # Stay fast on E5+lexicon (non-blocking), unless critical path requires yielding CPU
                    if st_now.critical_active and eff_cfg.get("preempt_on_critical"):
                        preempt_pauses += 1
                        ok = self.priority_guard.wait_until_clear(
                            check_critical=True,
                            check_dreaming=False,
                            cancel_event=cancel_event,
                            max_wait_s=120.0,
                            on_wait=lambda s, el: progress_cb(
                                {
                                    "channels_done": ch_done,
                                    "channels_total": len(channels),
                                    "current_channel": _cur_label,
                                    "threads_scored": total_threads,
                                    "scored": total_scored,
                                    "paused_by": s.reason,
                                    "paused_reason_pl": s.human_reason_pl(),
                                    "paused_s": round(el, 1),
                                }
                            )
                            if progress_cb is not None
                            else None,
                        )
                        if not ok:
                            cancelled = bool(cancel_event is not None and cancel_event.is_set())
                            preempted_by = "cancelled" if cancelled else (st_now.reason or "critical_path")
                            raise SentimentPreemptedError(preempted_by, st_now.human_reason_pl())
                    return
                # Default: yield_and_resume — pause cleanly until critical/dreaming finishes, then resume!
                preempt_pauses += 1
                ok = self.priority_guard.wait_until_clear(
                    check_critical=bool(eff_cfg.get("preempt_on_critical", True)),
                    check_dreaming=bool(eff_cfg.get("preempt_on_dreaming", True)),
                    cancel_event=cancel_event,
                    max_wait_s=600.0,
                    on_wait=lambda s, el: progress_cb(
                        {
                            "channels_done": ch_done,
                            "channels_total": len(channels),
                            "current_channel": _cur_label,
                            "threads_scored": total_threads,
                            "scored": total_scored,
                            "paused_by": s.reason,
                            "paused_reason_pl": s.human_reason_pl(),
                            "paused_s": round(el, 1),
                        }
                    )
                    if progress_cb is not None
                    else None,
                )
                if not ok:
                    cancelled = bool(cancel_event is not None and cancel_event.is_set())
                    preempted_by = "cancelled" if cancelled else (st_now.reason or "higher_priority")
                    raise SentimentPreemptedError(preempted_by, st_now.human_reason_pl())

            for ch in channels:
                if total_scanned >= cap:
                    break
                ch_label = str(ch.get("chat_name") or ch.get("channel_key") or "")
                try:
                    _bf_yield_check(ch_label)
                except SentimentPreemptedError as pexc:
                    if pexc.reason == "cancelled":
                        cancelled = True
                    else:
                        preempted_by = pexc.reason
                    break
                fetch_lim = min(25000, cap - total_scanned)
                items = self.pg.fetch_sentiment_channel_items(
                    source_kind=ch["source_kind"],
                    platform=ch["platform"],
                    channel_key=ch["channel_key"],
                    since=None,
                    until=None,
                    days=days,
                    date_from=df_s,
                    date_to=dt_s,
                    include_vaults=include_vaults,
                    limit=fetch_lim,
                )
                total_scanned += len(items)
                if items:
                    ch_kept_keys: list[str] = []

                    def _commit_bf_chunk(
                        c_th: list[dict[str, Any]],
                        c_rec: list[dict[str, Any]],
                        c_l1: int,
                        c_msg: int,
                        c_adj: int,
                    ) -> None:
                        nonlocal total_threads, total_scored, l1_scored, msg_scored, adj_total
                        if _LOCAL_SENTIMENT_RUN_OWNER:
                            refresh_sentiment_run_lock(self.redis_client, _LOCAL_SENTIMENT_RUN_OWNER, ttl_s=900)
                        if c_th:
                            total_threads += self.pg.upsert_sentiment_threads(c_th, replace_channel=None)
                            ch_kept_keys.extend(str(r["thread_key"]) for r in c_th if r.get("thread_key"))
                        if c_rec:
                            total_scored += self.pg.upsert_sentiment_records(c_rec)
                            l1_scored += c_l1
                            msg_scored += c_msg
                            adj_total += c_adj

                    def _on_sub(done_th: int, tot_th: int, _lbl: str = ch_label) -> None:
                        if progress_cb is not None and tot_th > 0:
                            progress_cb(
                                {
                                    "channels_done": ch_done,
                                    "channels_total": len(channels),
                                    "current_channel": _lbl,
                                    "scanned": total_scanned,
                                    "threads_scored": total_threads,
                                    "scored": total_scored,
                                    "l1_scored": l1_scored,
                                    "messages_scored": msg_scored,
                                    "context_adjusted": adj_total,
                                    "batches": ch_done,
                                }
                            )

                    try:
                        self._score_channel_threads(
                            items,
                            res_names=res_names,
                            category_filter=cat_f,
                            reuse_existing_keys=not force_recompute,
                            skip_already_scored=not force_recompute,
                            on_chunk=_on_sub,
                            on_batch_commit=_commit_bf_chunk,
                            cfg=eff_cfg,
                            cancel_event=cancel_event,
                            yield_fn=lambda _lbl=ch_label: _bf_yield_check(_lbl),
                        )
                    except SentimentPreemptedError as pexc:
                        if pexc.reason == "cancelled":
                            cancelled = True
                        else:
                            preempted_by = pexc.reason
                        break
                    # Prune obsolete splits ONLY after an untruncated full-channel recompute finishes cleanly
                    if (
                        force_recompute
                        and not has_time_filter
                        and len(items) < fetch_lim
                        and ch_kept_keys
                        and hasattr(self.pg, "prune_sentiment_channel_threads")
                    ):
                        self.pg.prune_sentiment_channel_threads(
                            ch["source_kind"],
                            ch["platform"],
                            ch["channel_key"],
                            ch_kept_keys,
                        )
                ch_done += 1

                if progress_cb is not None:
                    try:
                        progress_cb(
                            {
                                "channels_done": ch_done,
                                "channels_total": len(channels),
                                "current_channel": ch_label,
                                "scanned": total_scanned,
                                "threads_scored": total_threads,
                                "scored": total_scored,
                                "l1_scored": l1_scored,
                                "messages_scored": msg_scored,
                                "context_adjusted": adj_total,
                                "batches": ch_done,
                                "preempt_pauses": preempt_pauses,
                            }
                        )
                    except Exception:
                        pass

            return {
                "channels_done": ch_done,
                "channels_total": len(channels),
                "scanned": total_scanned,
                "threads_scored": total_threads,
                "scored": total_scored,
                "l1_scored": l1_scored,
                "messages_scored": msg_scored,
                "context_adjusted": adj_total,
                "batches": ch_done,
                "days": days or 0,
                "date_from": df_s,
                "date_to": dt_s,
                "category": cat_f,
                "platform": plat_f,
                "chat_id": cid_f,
                "chat_ids": cids_list,
                "zone": zone_f,
                "speaker": sp_f,
                "force_recompute": bool(force_recompute),
                "preempted": bool(preempted_by and not cancelled),
                "preempted_by": preempted_by,
                "preempt_pauses": preempt_pauses,
                "cancelled": cancelled,
                "model_config": eff_cfg,
                "analyzer": "e5+lexicon+thread" if self.analyzer.semantic_active else "lexicon+thread",
            }

        # Fallback for minimal mock PG stores implementing only legacy `fetch_sentiment_candidates`
        if not hasattr(self.pg, "fetch_sentiment_candidates") or not hasattr(self.pg, "upsert_sentiment_records"):
            return {"scored": 0, "threads_scored": 0, "l1_scored": 0, "messages_scored": 0, "batches": 0}

        bsize = max(20, min(int(batch_size), 150))
        cap = max(bsize, int(max_items))
        total_scored = 0
        total_scanned = 0
        l1_scored = 0
        msg_scored = 0
        batches = 0
        cursor: tuple[str, int] | None = None

        while total_scanned < cap:
            rows = self.pg.fetch_sentiment_candidates(
                limit=min(bsize, cap - total_scanned),
                days=days,
                force_recompute=force_recompute,
                include_vaults=include_vaults,
                after_cursor=cursor,
            )
            if not rows:
                break
            last_row = rows[-1]
            cursor = (str(last_row["source_kind"]), int(last_row["source_id"]))
            total_scanned += len(rows)
            batches += 1

            records, n_l1, n_msg = self._score_candidate_rows(rows, res_names=res_names, category_filter=cat_f)
            if records:
                saved = self.pg.upsert_sentiment_records(records)
                total_scored += saved
                l1_scored += n_l1
                msg_scored += n_msg

            if progress_cb is not None:
                try:
                    progress_cb(
                        {
                            "scanned": total_scanned,
                            "scored": total_scored,
                            "l1_scored": l1_scored,
                            "messages_scored": msg_scored,
                            "batches": batches,
                        }
                    )
                except Exception:
                    pass
            if len(rows) < bsize:
                break

        return {
            "scanned": total_scanned,
            "threads_scored": 0,
            "scored": total_scored,
            "l1_scored": l1_scored,
            "messages_scored": msg_scored,
            "batches": batches,
            "days": days or 0,
            "category": cat_f,
            "force_recompute": bool(force_recompute),
            "analyzer": "e5+lexicon" if self.analyzer.semantic_active else "lexicon",
        }

    def _score_candidate_rows(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        res_names: Mapping[str, Sequence[str]],
        category_filter: str = "all",
    ) -> tuple[list[dict[str, Any]], int, int]:
        eligible: list[tuple[Mapping[str, Any], str]] = []
        for r in rows:
            cat = classify_sentiment_category(
                source_kind=str(r.get("source_kind") or "message"),
                is_group=bool(r.get("is_group", False)),
                canonical_chat_id=r.get("canonical_chat_id"),
                chat_id=r.get("chat_id"),
                chat_name=r.get("chat_name"),
                owner_user_id=r.get("owner_user_id"),
                sender_person_id=r.get("speaker_id"),
                resident_names=res_names,
            )
            if category_filter and category_filter != "all" and cat != category_filter:
                continue
            eligible.append((r, cat))

        if not eligible:
            return [], 0, 0

        texts = [str(r.get("text") or "") for r, _ in eligible]
        scored = self.analyzer.score_batch(texts)

        out: list[dict[str, Any]] = []
        n_l1 = 0
        n_msg = 0
        for (r, cat), res in zip(eligible, scored):
            sk = str(r.get("source_kind") or "message")
            if sk == "l1":
                n_l1 += 1
            else:
                n_msg += 1
            chat_name = str(r.get("chat_name") or "")
            if cat == "residents_dm":
                chat_name = "Przemek ↔ Marta"
            elif sk == "l1" and not chat_name:
                chat_name = f"Dom: {r.get('chat_id') or 'salon'}"
            clean_exc = re.sub(r"\s+", " ", str(r.get("text") or "")).strip()[:220]
            out.append(
                {
                    "source_kind": sk,
                    "source_id": int(r["source_id"]),
                    "category": cat,
                    "platform": str(r.get("platform") or ("voice" if sk == "l1" else "whatsapp")),
                    "chat_id": str(r.get("chat_id") or ""),
                    "chat_name": chat_name,
                    "is_group": bool(r.get("is_group", False)),
                    "speaker_id": r.get("speaker_id"),
                    "speaker_name": str(r.get("speaker_name") or r.get("speaker_id") or "?"),
                    "scope": str(r.get("scope") or "HOUSEHOLD"),
                    "occurred_at": r.get("occurred_at"),
                    "score": res.score,
                    "label": res.label,
                    "confidence": res.confidence,
                    "emotions": list(res.emotions),
                    "excerpt": clean_exc,
                    "analyzer": res.analyzer,
                }
            )
        return out, n_l1, n_msg
