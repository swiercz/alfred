"""Fast (<1 ms), universal, continuously-trainable Polish query classifier (DESIGN.md 1.7, docs/modele.md).

Uses character 3-5-grams + word unigrams (handles Polish inflections and ASR typos naturally)
with a Multinomial Naive Bayes model and calibrated Fail-Safe Local thresholds.
Hard safety rules run first (never delegated to ML). Uncertain queries can be labeled in the
background by Gemma-4-12B (`label_with_gemma`) and fed back via `learn()` to continuously improve.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Mapping


class RouteTarget(str, Enum):
    LOCAL_HA = "LOCAL_HA"
    LOCAL_PRIVATE = "LOCAL_PRIVATE"
    GEMINI_GENERAL = "GEMINI_GENERAL"
    GEMINI_WITH_CONTEXT = "GEMINI_WITH_CONTEXT"


@dataclass(frozen=True)
class RouteDecision:
    target: RouteTarget
    reason: str
    needs_house_context: bool = False
    allow_cloud: bool = False
    confidence: float = 1.0
    probabilities: Mapping[str, float] | None = None
    needs_background_label: bool = False


# Non-learned hard safety gate (always checked before ML; DESIGN.md 1.4 / docs/modele.md sec. 1)
_HARD_LOCAL_PRIVATE_RE = re.compile(
    r"\b(sejf|tryb\s+prywatny|zapomnij\s+ostatni|tego\s+nie\s+zapisuj|hasło|pin\b|pesel|numer\s+konta)",
    re.IGNORECASE,
)
_HARD_LOCAL_HA_RE = re.compile(
    r"\b(rozbrój\s+alarm|uzbrój\s+alarm|otwórz\s+(?:drzwi|zamek|bram|klatk)|zamknij\s+zamek|wyłącz\s+kamer)",
    re.IGNORECASE,
)

# Balanced Polish seed corpus (~64 examples across all 4 classes)
SEED_EXAMPLES: tuple[tuple[str, RouteTarget], ...] = (
    # --- LOCAL_HA: Home Assistant, lighting, climate, media, house modes, shopping list ---
    ("Zgaś światło w kuchni.", RouteTarget.LOCAL_HA),
    ("Zapal światło w salonie.", RouteTarget.LOCAL_HA),
    ("Przyciemnij światło w salonie do trzydziestu procent.", RouteTarget.LOCAL_HA),
    ("Włącz kinkiety w sypialni.", RouteTarget.LOCAL_HA),
    ("Rozjaśnij lampkę w biurze.", RouteTarget.LOCAL_HA),
    ("Zgaś lampę w pokoju Romka.", RouteTarget.LOCAL_HA),
    ("Ustaw w salonie dwadzieścia dwa stopnie.", RouteTarget.LOCAL_HA),
    ("Podkręć klimatyzację w sypialni na dwadzieścia jeden stopni.", RouteTarget.LOCAL_HA),
    ("Wyłącz klimatyzację w salonie.", RouteTarget.LOCAL_HA),
    ("Opuść ekran projekcyjny w salonie.", RouteTarget.LOCAL_HA),
    ("Podnieś ekran projekcyjny.", RouteTarget.LOCAL_HA),
    ("Puszczamy film, przygotuj salon.", RouteTarget.LOCAL_HA),
    ("Włącz tryb nocny.", RouteTarget.LOCAL_HA),
    ("Jedziemy na tydzień na urlop, włącz tryb wyjazdowy.", RouteTarget.LOCAL_HA),
    ("Wyłącz telewizor w salonie.", RouteTarget.LOCAL_HA),
    ("Dopisz mleko do listy zakupów.", RouteTarget.LOCAL_HA),
    ("Dopisz do zakupów masło, dwa jogurty naturalne i papier do pieczenia.", RouteTarget.LOCAL_HA),
    ("Odhacz chleb na liście zakupów, już kupiłem.", RouteTarget.LOCAL_HA),
    # --- LOCAL_PRIVATE: health, allergies, medicine, finance, bills, receipts, salaries, secrets ---
    ("Czy Romek ma uczulenie na orzechy?", RouteTarget.LOCAL_PRIVATE),
    ("Na jaki antybiotyk Romek miał wysypkę?", RouteTarget.LOCAL_PRIVATE),
    ("Kiedy Romek brał ostatnio syrop na gorączkę?", RouteTarget.LOCAL_PRIVATE),
    ("Jaką dawkę leku na gorączkę albo kaszel podać Romkowi?", RouteTarget.LOCAL_PRIVATE),
    ("Jakie były wyniki badań krwi Marty?", RouteTarget.LOCAL_PRIVATE),
    ("Przypomnij mi o odbiorze recepty z apteki.", RouteTarget.LOCAL_PRIVATE),
    ("O której Marta ma wizytę u lekarza?", RouteTarget.LOCAL_PRIVATE),
    ("Ile wyniosła ostatnia faktura za prąd?", RouteTarget.LOCAL_PRIVATE),
    ("Do kiedy trzeba opłacić rachunek za gaz?", RouteTarget.LOCAL_PRIVATE),
    ("Ile wydaliśmy w tym miesiącu na zakupy spożywcze?", RouteTarget.LOCAL_PRIVATE),
    ("Sprawdź paragony z zeszłego tygodnia.", RouteTarget.LOCAL_PRIVATE),
    ("Czy przelew dla wspólnoty został już zrobiony?", RouteTarget.LOCAL_PRIVATE),
    ("Kiedy mam rozmowę o podwyżkę z szefem?", RouteTarget.LOCAL_PRIVATE),
    ("Zapisz prywatnie pomysł na prezent urodzinowy dla Marty.", RouteTarget.LOCAL_PRIVATE),
    ("Co mam zapisane w prywatnym sejfie?", RouteTarget.LOCAL_PRIVATE),
    ("Dopisz prywatnie książkę dla Przemka na urodziny.", RouteTarget.LOCAL_PRIVATE),
    ("Czy mamy jakieś nieopłacone rachunki w tym miesiącu?", RouteTarget.LOCAL_PRIVATE),
    # --- GEMINI_WITH_CONTEXT: household/family/calendar/digests/weather+plan MIX ---
    ("Co mam jutro w kalendarzu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co mamy zaplanowane w tym tygodniu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("O której jutro jest zebranie w przedszkolu Romka?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Kiedy Romek ma basen w tym tygodniu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co pisał dzisiaj kurier na WhatsAppie?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Czy przyszła jakaś ważna wiadomość z grupy przedszkolnej?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Czy mam jakąś paczkę do odbioru w paczkomacie?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Kiedy jest następny wywóz szkła i bioodpadów?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co ustaliliśmy wczoraj w sprawie ferii zimowych?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Jaką kurtkę zabrać dla Romka na nasz wyjazd w góry?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Jak dojechać tramwajem do centrum przy dzisiejszym objeździe?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co jest obecnie na naszej liście zakupów?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Kiedy babcia Zosia przyjeżdża w odwiedziny?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("O której w sobotę są urodziny babci w restauracji?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Czy mamy coś ważnego do załatwienia w piątek?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Gdzie jedziemy na kolację z Tomkiem i Kasią?", RouteTarget.GEMINI_WITH_CONTEXT),
    # --- GEMINI_GENERAL: encyclopedic, science, history, recipes, math, translations ---
    ("Dlaczego niebo jest niebieskie?", RouteTarget.GEMINI_GENERAL),
    ("Kto wynalazł żarówkę?", RouteTarget.GEMINI_GENERAL),
    ("Ile trwa lot z Warszawy do Tokio?", RouteTarget.GEMINI_GENERAL),
    ("Jak działa pompa ciepła powietrze woda?", RouteTarget.GEMINI_GENERAL),
    ("Podaj prosty przepis na naleśniki z bananami.", RouteTarget.GEMINI_GENERAL),
    ("Jak przetłumaczyć na angielski słowo przytulny?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest stolica Australii?", RouteTarget.GEMINI_GENERAL),
    ("W którym roku wybuchła druga wojna światowa?", RouteTarget.GEMINI_GENERAL),
    ("Ile kalorii ma średnie jabłko?", RouteTarget.GEMINI_GENERAL),
    ("Wyjaśnij krótko czym różni się SSD od HDD.", RouteTarget.GEMINI_GENERAL),
    ("Jak długo gotować jajko na miękko?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest najwyższa góra w Europie?", RouteTarget.GEMINI_GENERAL),
    ("Ile to jest osiemnaście razy dwadzieścia cztery?", RouteTarget.GEMINI_GENERAL),
    ("Jakie ciśnienie powinno być w oponach samochodu osobowego?", RouteTarget.GEMINI_GENERAL),
    ("Opowiedz ciekawostkę o pingwinach dla trzylatka.", RouteTarget.GEMINI_GENERAL),
    ("Co oznacza skrót HTTP?", RouteTarget.GEMINI_GENERAL),
)

_TOKEN_RE = re.compile(r"[a-ząćęłńóśźż0-9]+", re.IGNORECASE)


def extract_features(text: str) -> list[str]:
    """Extract word unigrams + char 3-5-grams (robust to Polish inflections & ASR typos)."""
    norm = " ".join(_TOKEN_RE.findall((text or "").lower()))
    if not norm:
        return []
    words = norm.split()
    feats: list[str] = [f"w:{w}" for w in words]
    # Word bigrams
    for i in range(len(words) - 1):
        feats.append(f"b:{words[i]}_{words[i + 1]}")
    # Character n-grams (3..5) within each word
    for w in words:
        padded = f"<{w}>"
        for n in (3, 4, 5):
            if len(padded) >= n:
                for i in range(len(padded) - n + 1):
                    feats.append(f"c{n}:{padded[i:i + n]}")
    return feats


class AdaptiveQueryClassifier:
    """Fast (<0.5 ms) online-trainable Multinomial Naive Bayes query router with Fail-Safe Local."""

    def __init__(
        self,
        *,
        alpha: float = 0.5,
        cloud_threshold: float = 0.55,
        max_private_prob_for_cloud: float = 0.25,
        uncertain_threshold: float = 0.80,
        seed: bool = True,
    ) -> None:
        self.alpha = alpha
        self.cloud_threshold = cloud_threshold
        self.max_private_prob_for_cloud = max_private_prob_for_cloud
        self.uncertain_threshold = uncertain_threshold
        self.class_counts: Counter[str] = Counter()
        self.feature_counts: dict[str, Counter[str]] = defaultdict(Counter)
        self.total_features: Counter[str] = Counter()
        self.vocab: set[str] = set()
        self.history: list[dict[str, str]] = []
        if seed:
            for text, label in SEED_EXAMPLES:
                self.learn(text, label, source="seed")

    def learn(self, text: str, label: RouteTarget | str, *, source: str = "gemma", weight: int = 1) -> None:
        """Incrementally update the classifier with a labeled example (online learning)."""
        lbl = label.value if isinstance(label, RouteTarget) else str(label)
        feats = extract_features(text)
        if not feats:
            return
        self.class_counts[lbl] += weight
        fc = self.feature_counts[lbl]
        for f in feats:
            fc[f] += weight
            self.vocab.add(f)
        self.total_features[lbl] += len(feats) * weight
        if source != "seed":
            self.history.append({"text": text, "label": lbl, "source": source})

    def predict_proba(self, text: str) -> dict[str, float]:
        """Return calibrated posterior probabilities over all RouteTarget classes."""
        feats = [f for f in extract_features(text) if f in self.vocab]
        classes = [t.value for t in RouteTarget]
        total_docs = sum(self.class_counts.values()) or 1
        vocab_size = max(len(self.vocab), 1)
        if not feats:
            return {cls: 1.0 / len(classes) for cls in classes}

        log_scores: dict[str, float] = {}
        for cls in classes:
            prior = math.log((self.class_counts[cls] + self.alpha) / (total_docs + self.alpha * len(classes)))
            denom = self.total_features[cls] + self.alpha * vocab_size
            fc = self.feature_counts[cls]
            ll = sum(math.log((fc[f] + self.alpha) / denom) for f in feats)
            # Temperature scaling on log-likelihood keeps probabilities well-calibrated for long n-gram vectors
            scale = 1.0 / max(1.0, math.sqrt(len(feats) / 6.0))
            log_scores[cls] = prior + ll * scale

        m = max(log_scores.values())
        exps = {cls: math.exp(s - m) for cls, s in log_scores.items()}
        z = sum(exps.values()) or 1.0
        return {cls: exps[cls] / z for cls in classes}

    def classify(
        self,
        text: str,
        *,
        private_mode: bool = False,
        cloud_available: bool = True,
    ) -> RouteDecision:
        """Classify a query in <0.5 ms with hard safety gates and Fail-Safe Local fallback."""
        q = (text or "").strip()

        # 1. Hard non-learned safety rules (never delegated to ML)
        if _HARD_LOCAL_HA_RE.search(q):
            return RouteDecision(RouteTarget.LOCAL_HA, "hard HA safety rule", needs_house_context=False, allow_cloud=False)
        if private_mode or not cloud_available or _HARD_LOCAL_PRIVATE_RE.search(q):
            return RouteDecision(
                RouteTarget.LOCAL_PRIVATE,
                "private_mode / offline / hard privacy keyword",
                needs_house_context=True,
                allow_cloud=False,
            )

        # 2. Fast ML scoring
        probs = self.predict_proba(q)
        best_cls = max(probs, key=probs.get)
        best_prob = probs[best_cls]
        private_prob = probs[RouteTarget.LOCAL_PRIVATE.value]
        uncertain = best_prob < self.uncertain_threshold

        # 3. Fail-Safe Local gate: never send to cloud if private probability is non-trivial or confidence is low
        if best_cls in (RouteTarget.GEMINI_GENERAL.value, RouteTarget.GEMINI_WITH_CONTEXT.value):
            if private_prob >= self.max_private_prob_for_cloud or best_prob < self.cloud_threshold:
                return RouteDecision(
                    target=RouteTarget.LOCAL_PRIVATE,
                    reason=f"fail-safe local (best={best_cls}:{best_prob:.2f}, private={private_prob:.2f})",
                    needs_house_context=True,
                    allow_cloud=False,
                    confidence=best_prob,
                    probabilities=probs,
                    needs_background_label=True,
                )

        target = RouteTarget(best_cls)
        return RouteDecision(
            target=target,
            reason=f"adaptive classifier ({best_cls}={best_prob:.2f})",
            needs_house_context=target in (RouteTarget.LOCAL_PRIVATE, RouteTarget.GEMINI_WITH_CONTEXT),
            allow_cloud=target in (RouteTarget.GEMINI_GENERAL, RouteTarget.GEMINI_WITH_CONTEXT),
            confidence=best_prob,
            probabilities=probs,
            needs_background_label=uncertain,
        )

    def save(self, path: Path) -> None:
        """Persist learned non-seed examples to JSON so continuous learning survives restarts."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.history, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self, path: Path) -> int:
        """Load persisted learned examples and replay them into the model."""
        if not path.is_file():
            return 0
        items = json.loads(path.read_text(encoding="utf-8"))
        for item in items:
            self.learn(item["text"], item["label"], source=item.get("source", "loaded"))
        return len(items)

    def label_with_gemma(self, text: str, local_llm) -> RouteTarget | None:
        """Background teacher: ask Gemma-4-12B (node 0) to classify an uncertain query for online training."""
        prompt = (
            "Sklasyfikuj polecenie albo pytanie domownika do dokładnie jednej kategorii:\n"
            "- LOCAL_HA: sterowanie urządzeniami domu, tryby domu, lista zakupów\n"
            "- LOCAL_PRIVATE: zdrowie, leki, alergie, finanse, faktury, paragony, tajemnice, sejf\n"
            "- GEMINI_WITH_CONTEXT: pytanie o kalendarz, plany rodziny, wiadomości, zakupy albo mix wiedzy ogólnej z planami domu\n"
            "- GEMINI_GENERAL: czysta wiedza ogólna (nauka, historia, przepisy, tłumaczenia, ciekawostki)\n"
            f"Wypowiedź: „{text}”\n"
            'Zwróć wyłącznie JSON: {"label": "LOCAL_HA"|"LOCAL_PRIVATE"|"GEMINI_WITH_CONTEXT"|"GEMINI_GENERAL"}'
        )
        schema = {
            "type": "object",
            "properties": {
                "label": {"type": "string", "enum": [t.value for t in RouteTarget]},
            },
            "required": ["label"],
            "additionalProperties": False,
        }
        body = {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 30,
            "temperature": 0.0,
            "response_format": {"type": "json_schema", "json_schema": {"name": "route_label", "strict": True, "schema": schema}},
        }
        import urllib.request  # noqa: PLC0415

        url = local_llm.urls["night"]
        req = urllib.request.Request(
            f"{url}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with local_llm._locks["night"]:
            with urllib.request.urlopen(req, timeout=60, context=local_llm._ssl_context(url)) as resp:
                data = json.load(resp)
        raw = json.loads(data["choices"][0]["message"]["content"])
        lbl = RouteTarget(raw["label"])
        self.learn(text, lbl, source="gemma")
        return lbl
