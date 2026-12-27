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
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

log = logging.getLogger("alfred.sentiment")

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
        self._valence_centroids: dict[str, list[float]] = {}
        self._emotion_centroids: dict[str, list[float]] = {}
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
            return True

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
                neutral_pull = max(0.0, sim_neu - best_pol)

                raw_sem = math.tanh(margin_pn * 14.0)
                if neutral_pull > 0.012:
                    # Clearly closer to neutral logistics than either pole
                    damp = max(0.15, 1.0 - neutral_pull * 18.0)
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
                # Pure semantic: keep mild neutral zone clean so logistics don't drift into false positives/negatives
                final_score = sem_score * 0.85
                conf = sem_conf
            analyzer_name = "e5+lexicon"
        else:
            final_score = lex_score
            conf = 0.55 + 0.35 * lex_strength if lex_strength > 0 else 0.60
            analyzer_name = "lexicon"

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

    def score_batch(self, texts: Sequence[str]) -> list[SentimentResult]:
        """Score a batch of texts efficiently (uses batched ONNX E5 inference when available)."""
        if not texts:
            return []
        embs: list[Sequence[float] | None] = [None] * len(texts)
        if self._semantic_ready and self._embedder is not None:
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
        return [self.score_text(t, embedding=embs[i]) for i, t in enumerate(texts)]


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

    caution_txt = (
        " Próba jest niewielka (< 5 wpisów), więc wnioski należy traktować orientacyjnie."
        if total < 5
        else ""
    )

    narrative = (
        f"W okresie {per_lbl} przeanalizowano {total} wypowiedzi/wiadomości w zakresie: {scope_desc}. "
        f"Ogólny charakter komunikacji jest {atm_label.lower()} "
        f"(indeks nastroju {mood_idx}/100, średni wynik {avg:+.2f}): "
        f"{pos_pct:.0f}% wpisów ma wydźwięk pozytywny, {neu_pct:.0f}% neutralny/rzeczowy, a {neg_pct:.0f}% nosi oznaki napięcia lub negatywnych emocji."
        f"{emo_txt}{trend_txt}{caution_txt}"
    )

    highlights_pos: list[str] = []
    tension_src: list[str] = []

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
                f"średnio {float(tensest.get('avg_score')):+.2f} ({tensest.get('negative_cnt')} wpisów napiętych)."
            )

    # Best & worst day on timeline
    qualified_days = [d for d in timeline if int(d.get("total") or 0) >= 2]
    if len(qualified_days) >= 2:
        best_d = max(qualified_days, key=lambda d: float(d.get("avg_score") or 0.0))
        worst_d = min(qualified_days, key=lambda d: float(d.get("avg_score") or 0.0))
        if float(best_d.get("avg_score") or 0.0) >= 0.15:
            highlights_pos.append(
                f"Najbardziej pogodny dzień: {best_d['day']} (średnio {float(best_d['avg_score']):+.2f}, {best_d['total']} wpisów)."
            )
        if float(worst_d.get("avg_score") or 0.0) <= -0.10:
            tension_src.append(
                f"Dzień o podwyższonym napięciu: {worst_d['day']} (średnio {float(worst_d['avg_score']):+.2f}, {worst_d['neg']} napiętych wpisów)."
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
            f"W pozytywnych momentach dominuje „{top_pe['emotion']}” ({top_pe['count']} wystąpień)."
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
        dyn_parts.append("Rozkład wg głównych mówców/nadawców: " + ", ".join(sp_bits) + ".")
    if neu_pct >= 65.0:
        dyn_parts.append("Komunikacja jest w dużej mierze zadaniowo-logistyczna (sprawy codzienne, ustalenia).")
    dynamics = " ".join(dyn_parts) if dyn_parts else "Równomierny rozkład wypowiedzi w analizowanym okresie."

    recs: list[str] = []
    if neg_pct >= 25.0:
        recs.append("Warto przejrzeć poniżej najbardziej napięte wątki i wygenerować głęboki raport Gemmy-4-12B, aby wychwycić powtarzające się przyczyny zmęczenia.")
    elif pos_pct >= 30.0:
        recs.append("Atmosfera jest wyraźnie sprzyjająca — warto utrzymać obecny balans między sprawami organizacyjnymi a pozytywnymi gestami.")
    else:
        recs.append("Dominują sprawy organizacyjne (ton rzeczowy); dla pogłębionego opisu kontekstu możesz kliknąć „Wygeneruj raport opisowy (Gemma-4-12B)”.")

    return {
        "headline": f"{atm_emoji} {atm_label} — indeks nastroju {mood_idx}/100 ({total} wpisów)",
        "atmosphere_label": atm_label,
        "atmosphere_emoji": atm_emoji,
        "narrative": narrative,
        "highlights_positive": highlights_pos[:4],
        "tension_sources": tension_src[:4],
        "dynamics": dynamics,
        "recommendations": recs[:3],
        "model_used": "e5+lexicon (instant)",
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
) -> dict[str, Any]:
    """Generate a rich Polish descriptive sentiment report 100% locally on Gemma-4-12B (`sentiment-summary`)."""
    summary = overview.get("summary") or {}
    total = int(summary.get("total") or 0)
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
    if total == 0 or llm is None:
        return fallback

    scope_desc = CATEGORY_LABELS_PL.get(category, CATEGORY_LABELS_PL["all"])
    if chat_filter_label:
        scope_desc += f" (czat/strefa: {chat_filter_label})"
    if speaker_filter_label:
        scope_desc += f" (osoba: {speaker_filter_label})"

    stats_lines = [
        f"- Łącznie ocenionych wpisów: {total}",
        f"- Średni sentyment: {float(summary.get('avg_score') or 0.0):+.2f} (indeks {summary.get('mood_index_0_100', 50)}/100)",
        f"- Pozytywne: {summary.get('positive_cnt', 0)} ({summary.get('positive_pct', 0)}%) | Neutralne: {summary.get('neutral_cnt', 0)} ({summary.get('neutral_pct', 0)}%) | Napięte/negatywne: {summary.get('negative_cnt', 0)} ({summary.get('negative_pct', 0)}%)",
    ]
    if summary.get("trend_delta") is not None:
        stats_lines.append(f"- Zmiana vs poprzedni okres: {float(summary['trend_delta']):+.2f}")
    emos = [f"{e['emotion']} ({e['count']})" for e in (summary.get("top_emotions") or [])[:5]]
    if emos:
        stats_lines.append(f"- Najczęstsze emocje/tony: {', '.join(emos)}")

    bd_lines: list[str] = []
    for c in (overview.get("by_category") or [])[:4]:
        bd_lines.append(
            f"- Kategoria {CATEGORY_LABELS_PL.get(c['category'], c['category'])}: {c['total']} wpisów, średnia {float(c['avg_score']):+.2f}"
        )
    for s in (overview.get("by_speaker") or [])[:6]:
        bd_lines.append(
            f"- Osoba {s.get('speaker_name') or s.get('speaker_id')}: {s['total']} wpisów, średnia {float(s['avg_score']):+.2f} (+{s['positive_cnt']}/-{s['negative_cnt']})"
        )
    for ch in (overview.get("by_chat") or [])[:6]:
        bd_lines.append(
            f"- Czat/strefa {ch.get('chat_name')} [{ch.get('platform')}]: {ch['total']} wpisów, średnia {float(ch['avg_score']):+.2f}"
        )

    def _fmt_samples(rows: Sequence[Mapping[str, Any]], cap: int = 4) -> str:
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
    pos_s = _fmt_samples(samples.get("positive") or [])
    neg_s = _fmt_samples(samples.get("negative") or [])
    rec_s = _fmt_samples(samples.get("recent") or overview.get("items") or [], cap=4)

    skill_inputs = {
        "scope_label": scope_desc,
        "period_label": period_label_pl(days),
        "stats_block": "\n".join(stats_lines),
        "breakdown_block": "\n".join(bd_lines) or "(brak)",
        "positive_samples": pos_s,
        "negative_samples": neg_s,
        "recent_samples": rec_s,
    }

    # Interactive on-demand UI report: run 100% locally on Bocian S 1.01 (NUMA Node 1, 14 phys cores, ~10s)
    # when available & idle, falling back to Gemma-4-12B (Node 0, 5 cores) so the user never waits 2+ minutes.
    use_bocian = False
    model_label = "gemma-4-12b (100% lokalnie)"
    urls = getattr(llm, "urls", None)
    if isinstance(urls, Mapping) and urls.get("continuous"):
        try:
            import urllib.request  # noqa: PLC0415

            with urllib.request.urlopen(f"{str(urls['continuous']).rstrip('/')}/health", timeout=1.5) as hr:
                h_data = json.loads(hr.read().decode("utf-8"))
            if isinstance(h_data, dict) and h_data.get("status") == "ok" and int(h_data.get("slots_idle", 1)) > 0:
                use_bocian = True
                model_label = "bocian-s-1.01 (100% lokalnie)"
        except Exception:
            pass

    if use_bocian:
        try:
            resp = llm.run_skill("sentiment-summary", skill_inputs, slot_override="continuous")
        except TypeError:
            resp = llm.run_skill("sentiment-summary", skill_inputs)
    else:
        resp = llm.run_skill("sentiment-summary", skill_inputs)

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
        "sample_count": total,
    }


# ---------------------------------------------------------------------------
# Engine Orchestrating Ongoing Scoring & Backfill Against PostgresStore
# ---------------------------------------------------------------------------

class SentimentEngine:
    """Runs incremental live scoring and on-demand backfill for L1 utterances & chat messages."""

    def __init__(
        self,
        *,
        pg: Any,
        embedder: Any = None,
        analyzer: PolishSentimentAnalyzer | None = None,
    ) -> None:
        self.pg = pg
        self.analyzer = analyzer or PolishSentimentAnalyzer(embedder=embedder)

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

    def score_pending(
        self,
        *,
        limit: int = 80,
        days: int | None = None,
        category: str = "all",
        force_recompute: bool = False,
        include_vaults: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Score pending (or all when `force_recompute=True`) L1 utterances and chat messages in batches."""
        if not hasattr(self.pg, "fetch_sentiment_candidates") or not hasattr(self.pg, "upsert_sentiment_records"):
            return {"scored": 0, "l1_scored": 0, "messages_scored": 0, "batches": 0}

        cat_f = (category or "all").strip().lower()
        res_names = self._resident_names_map()
        total_scored = 0
        l1_scored = 0
        msg_scored = 0
        batches = 0
        batch_size = max(10, min(int(limit), 150))
        offset_cursor: tuple[str, int] | None = None

        # When running incremental `score_pending` (non-recompute, small limit), 1 batch suffices;
        # `run_backfill` loops until drained!
        rows = self.pg.fetch_sentiment_candidates(
            limit=batch_size,
            days=days,
            force_recompute=force_recompute,
            include_vaults=include_vaults,
            after_cursor=offset_cursor,
        )
        if not rows:
            return {"scored": 0, "l1_scored": 0, "messages_scored": 0, "batches": 0}

        records, n_l1, n_msg = self._score_candidate_rows(rows, res_names=res_names, category_filter=cat_f)
        if records:
            saved = self.pg.upsert_sentiment_records(records)
            total_scored += saved
            l1_scored += n_l1
            msg_scored += n_msg
            batches = 1
            if progress_cb is not None:
                try:
                    progress_cb({"scored": total_scored, "l1_scored": l1_scored, "messages_scored": msg_scored, "batches": batches})
                except Exception:
                    pass
        return {
            "scored": total_scored,
            "l1_scored": l1_scored,
            "messages_scored": msg_scored,
            "batches": batches,
            "analyzer": "e5+lexicon" if self.analyzer.semantic_active else "lexicon",
        }

    def run_backfill(
        self,
        *,
        days: int | None = None,
        category: str = "all",
        force_recompute: bool = False,
        include_vaults: bool = True,
        batch_size: int = 80,
        max_items: int = 10000,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Full idempotent backfill across all matching L1 utterances and chat messages."""
        if not hasattr(self.pg, "fetch_sentiment_candidates") or not hasattr(self.pg, "upsert_sentiment_records"):
            return {"scored": 0, "l1_scored": 0, "messages_scored": 0, "batches": 0}

        cat_f = (category or "all").strip().lower()
        res_names = self._resident_names_map()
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
