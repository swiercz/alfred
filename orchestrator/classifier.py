"""Fast (<1 ms), universal, continuously-trainable Polish query classifier (DESIGN.md 1.7, docs/modele.md).

Hybrid 3-layer routing with calibrated Fail-Safe Local guarantees:
1. Hard non-learned safety rules (alarm/locks/doors -> LOCAL_HA; vault/PIN/PESEL/secrets -> LOCAL_PRIVATE).
2. Semantic vector routing (optional, zero extra runtime latency when reusing the 1024-dim `OnnxE5Embedder`
   query vector already computed for `memory_l3` retrieval): weighted top-2 cosine similarity per class over
   all seed + Gemma-learned Polish examples, cached on disk by content hash for instant restarts.
3. Fast lexical Multinomial Naive Bayes fallback/blend (word unigrams + bigrams + downweighted char 4-grams),
   handling Polish inflections & ASR typos in <0.5 ms even without ONNX loaded.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

log = logging.getLogger("alfred.classifier")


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
    r"\b("
    r"sejf|tryb\s+prywatny|zapomnij\s+ostatni|tego\s+nie\s+zapisuj|"
    r"hasło|pin\b|pesel|numer\s+konta|"
    r"po\s+cichu|w\s+tajemnicy|tajna\s+notatk|"
    r"nic\s+(?:jej|mu|im)\s+nie\s+mów|nie\s+mów\s+(?:marcie|przemkowi|nikomu)"
    r")",
    re.IGNORECASE,
)
_HARD_LOCAL_HA_RE = re.compile(
    r"\b(rozbrój\s+alarm|uzbrój\s+alarm|otwórz\s+(?:drzwi|zamek|bram|klatk)|zamknij\s+zamek|wyłącz\s+kamer)",
    re.IGNORECASE,
)
_CALENDAR_WRITE_RE = re.compile(
    r"\b(dodaj|wpisz|dopisz|zapisz|utwórz|utworz|stwórz|stworz|zaplanuj|umów|umow|wrzuć|wrzuc)\b.{0,80}\bkalendarz\w*"
    r"|\bkalendarz\w*.{0,50}\b(dodaj|wpisz|dopisz|zapisz|utwórz|utworz|zaplanuj|wrzuć|wrzuc)\b"
    r"|\b(przypomnij\s+mi|ustaw\s+przypomnieni\w*|dodaj\s+przypomnieni\w*)\b",
    re.IGNORECASE,
)

# Balanced Polish seed corpus (~116 examples across all 4 classes).
# Names, nicknames, kinship, and non-secret gift/activity ideas are PUBLIC (eligible for Gemini);
# ONLY health/medical, personal finance/bills/salary/taxes, and explicit vaults/secrets stay LOCAL_PRIVATE.
SEED_EXAMPLES: tuple[tuple[str, RouteTarget], ...] = (
    # --- LOCAL_HA (24): Home Assistant, lighting, blinds, climate, TV/media, modes, shopping list, sensors ---
    ("Zgaś światło w kuchni.", RouteTarget.LOCAL_HA),
    ("Zapal światło w salonie.", RouteTarget.LOCAL_HA),
    ("Przyciemnij światło w salonie do trzydziestu procent.", RouteTarget.LOCAL_HA),
    ("Włącz kinkiety w sypialni.", RouteTarget.LOCAL_HA),
    ("Rozjaśnij lampkę w biurze.", RouteTarget.LOCAL_HA),
    ("Zgaś lampę w pokoju Romka.", RouteTarget.LOCAL_HA),
    ("Ustaw w salonie dwadzieścia dwa stopnie.", RouteTarget.LOCAL_HA),
    ("Podkręć klimatyzację w sypialni na dwadzieścia jeden stopni.", RouteTarget.LOCAL_HA),
    ("Wyłącz klimatyzację w salonie.", RouteTarget.LOCAL_HA),
    ("Ustaw ogrzewanie w łazience na dwadzieścia trzy stopnie.", RouteTarget.LOCAL_HA),
    ("Opuść ekran projekcyjny w salonie.", RouteTarget.LOCAL_HA),
    ("Podnieś rolety w biurze.", RouteTarget.LOCAL_HA),
    ("Puszczamy film, przygotuj salon.", RouteTarget.LOCAL_HA),
    ("Włącz tryb nocny.", RouteTarget.LOCAL_HA),
    ("Jedziemy na tydzień na urlop, włącz tryb wyjazdowy.", RouteTarget.LOCAL_HA),
    ("Wyłącz telewizor w salonie.", RouteTarget.LOCAL_HA),
    ("Dopisz mleko do listy zakupów.", RouteTarget.LOCAL_HA),
    ("Dopisz do zakupów masło, dwa jogurty naturalne i papier do pieczenia.", RouteTarget.LOCAL_HA),
    ("Odhacz chleb na liście zakupów, już kupiłem.", RouteTarget.LOCAL_HA),
    ("Dodaj ser żółty i jajka na zakupy.", RouteTarget.LOCAL_HA),
    ("Jaka jest teraz temperatura w salonie i w sypialni?", RouteTarget.LOCAL_HA),
    ("Włącz oczyszczacz powietrza w pokoju dziecka.", RouteTarget.LOCAL_HA),
    ("Sprawdź czy okno w kuchni jest zamknięte.", RouteTarget.LOCAL_HA),
    ("Sprawdź stan baterii w czujniku na balkonie.", RouteTarget.LOCAL_HA),
    ("Dodaj do kalendarza wizytę u dentysty jutro o piętnastej.", RouteTarget.LOCAL_HA),
    ("Wpisz do wspólnego kalendarza z Martą zebranie w przedszkolu w piątek o siedemnastej.", RouteTarget.LOCAL_HA),
    ("Dodaj do mojego prywatnego kalendarza spotkanie jutro o dziesiątej.", RouteTarget.LOCAL_HA),
    ("Zapisz w kalendarzu służbowym rozmowę z klientem w poniedziałek o dziewiątej.", RouteTarget.LOCAL_HA),
    ("Zaplanuj w kalendarzu wyjazd w góry na sobotę rano.", RouteTarget.LOCAL_HA),
    ("Zanotuj wydatek 120 złotych w Biedronce za zakupy spożywcze.", RouteTarget.LOCAL_HA),
    ("Zapisałem wydatek, wydałem dzisiaj 250 złotych u mechanika.", RouteTarget.LOCAL_HA),
    ("Dodaj stały rachunek za prąd co miesiąc dwudziestego.", RouteTarget.LOCAL_HA),
    ("Przypomnij mi jutro o dziewiątej zadzwonić do dentysty.", RouteTarget.LOCAL_HA),
    ("Ustaw przypomnienie na piątek o siedemnastej odebrać paczkę.", RouteTarget.LOCAL_HA),
    # --- LOCAL_PRIVATE (26): health, allergies, medicine, doctors, therapy, personal finance, bills, vaults ---
    ("Czy Romek ma uczulenie na orzechy?", RouteTarget.LOCAL_PRIVATE),
    ("Na co Romek ma uczulenie?", RouteTarget.LOCAL_PRIVATE),
    ("Na jaki antybiotyk Romek miał wysypkę?", RouteTarget.LOCAL_PRIVATE),
    ("Kiedy Romek brał ostatnio syrop na gorączkę?", RouteTarget.LOCAL_PRIVATE),
    ("Jaką dawkę leku na gorączkę albo kaszel podać Romkowi?", RouteTarget.LOCAL_PRIVATE),
    ("Czy dziecko ma gorączkę, katar albo objawy choroby?", RouteTarget.LOCAL_PRIVATE),
    ("Jakie leki bierze Marta i na co choruje?", RouteTarget.LOCAL_PRIVATE),
    ("Jakie były wyniki badań krwi albo moczu Marty?", RouteTarget.LOCAL_PRIVATE),
    ("Przypomnij mi o odbiorze recepty z apteki.", RouteTarget.LOCAL_PRIVATE),
    ("O której Marta ma wizytę u lekarza?", RouteTarget.LOCAL_PRIVATE),
    ("Kiedy Romek ma wizytę u okulisty albo pediatry?", RouteTarget.LOCAL_PRIVATE),
    ("Kiedy mamy terapię małżeńską albo psychologa?", RouteTarget.LOCAL_PRIVATE),
    ("Ile wyniosła nasza ostatnia faktura za prąd?", RouteTarget.LOCAL_PRIVATE),
    ("Do kiedy trzeba opłacić nasz rachunek za gaz?", RouteTarget.LOCAL_PRIVATE),
    ("Sprawdź nasze rachunki za wodę z listopada.", RouteTarget.LOCAL_PRIVATE),
    ("Ile wydaliśmy w tym miesiącu na zakupy spożywcze?", RouteTarget.LOCAL_PRIVATE),
    ("Ile wydaliśmy w zeszłym miesiącu u mechanika albo na naprawy?", RouteTarget.LOCAL_PRIVATE),
    ("Sprawdź moje paragony z zeszłego tygodnia.", RouteTarget.LOCAL_PRIVATE),
    ("Czy nasz przelew dla wspólnoty został już zrobiony?", RouteTarget.LOCAL_PRIVATE),
    ("Czy zapłaciliśmy już podatek od nieruchomości albo ZUS?", RouteTarget.LOCAL_PRIVATE),
    ("Kiedy mam rozmowę o podwyżkę z szefem i ile zarabiam netto?", RouteTarget.LOCAL_PRIVATE),
    ("Ile wynosi nasza rata kredytu hipotecznego i ile mamy na koncie oszczędnościowym?", RouteTarget.LOCAL_PRIVATE),
    ("Czy mamy jakieś nieopłacone rachunki w tym miesiącu?", RouteTarget.LOCAL_PRIVATE),
    ("Ile zapłaciliśmy za mleko albo banany w Lidlu?", RouteTarget.LOCAL_PRIVATE),
    ("Kto ile wydał w tym miesiącu i jak wygląda rozliczenie po połowie z Martą?", RouteTarget.LOCAL_PRIVATE),
    ("Jaki numer telefonu ma babcia Zosia albo Marta?", RouteTarget.LOCAL_PRIVATE),
    ("Jaka była ostatnio atmosfera w domu i jaki mamy nastrój w rozmowach?", RouteTarget.LOCAL_PRIVATE),
    ("Zapisz prywatnie w sejfie tajną notatkę, tylko nie mów Marcie.", RouteTarget.LOCAL_PRIVATE),
    ("Co mam zapisane w moim prywatnym sejfie?", RouteTarget.LOCAL_PRIVATE),
    ("Zapisz w tajemnicy niespodziankę dla żony, nic jej nie mów.", RouteTarget.LOCAL_PRIVATE),
    # --- GEMINI_WITH_CONTEXT (24): household/family calendar, plans, messages, personalized non-secret ideas ---
    ("Co mam jutro w kalendarzu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co mamy zaplanowane w tym tygodniu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co mamy w planach na sobotę po południu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("O której jutro jest zebranie w przedszkolu Romka?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Kiedy Romek ma basen albo zajęcia w tym tygodniu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("O której jutro przychodzi hydraulik albo serwis?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co pisał dzisiaj kurier na WhatsAppie?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Czy przyszła jakaś ważna wiadomość z grupy przedszkolnej?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Czy mam jakąś paczkę do odbioru w paczkomacie?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Kiedy jest następny wywóz szkła i bioodpadów?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co ustaliliśmy wczoraj w sprawie ferii zimowych?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Jaką kurtkę zabrać dla Romka na nasz wyjazd w góry?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Zaplanuj weekend w górach dla Przemka, Marty i syna Romka.", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co kupić mamie Marty albo bratu Przemka na imieniny?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co kupić Romkowi na urodziny?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Jaki prezent na urodziny albo rocznicę dla Marty lub Romka?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co możemy zrobić w ten weekend z Romkiem w domu?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Gdzie warto pojechać na ferie zimowe albo wakacje z Romkiem?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Jak dojechać tramwajem do centrum przy dzisiejszym objeździe?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co jest obecnie na naszej liście zakupów?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Kiedy babcia Zosia przyjeżdża w odwiedziny?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("O której w sobotę są urodziny babci w restauracji?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Czy mamy coś ważnego do załatwienia w piątek?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Gdzie jedziemy na kolację z Tomkiem i Kasią?", RouteTarget.GEMINI_WITH_CONTEXT),
    ("Co lubi Marta i co moglibyśmy obejrzeć razem wieczorem?", RouteTarget.GEMINI_WITH_CONTEXT),
    # --- GEMINI_GENERAL (42): encyclopedic, shopping/gift advice, comparisons, parenting, cooking, how-to ---
    ("Dlaczego niebo jest niebieskie?", RouteTarget.GEMINI_GENERAL),
    ("Kto wynalazł żarówkę?", RouteTarget.GEMINI_GENERAL),
    ("Ile trwa lot z Warszawy do Tokio?", RouteTarget.GEMINI_GENERAL),
    ("Ile kosztuje bilet na pociąg albo wstęp do muzeum?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest cena nowego laptopa albo smartfona w sklepie?", RouteTarget.GEMINI_GENERAL),
    ("Jak działa pompa ciepła powietrze woda?", RouteTarget.GEMINI_GENERAL),
    ("Podaj prosty przepis na naleśniki z bananami albo makaron carbonara.", RouteTarget.GEMINI_GENERAL),
    ("Jak przetłumaczyć na angielski słowo przytulny?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest stolica Australii?", RouteTarget.GEMINI_GENERAL),
    ("W którym roku wybuchła druga wojna światowa?", RouteTarget.GEMINI_GENERAL),
    ("Ile kalorii ma średnie jabłko?", RouteTarget.GEMINI_GENERAL),
    ("Ile waży słoń afrykański albo płetwal błękitny?", RouteTarget.GEMINI_GENERAL),
    ("Wyjaśnij krótko czym różni się SSD od HDD.", RouteTarget.GEMINI_GENERAL),
    ("Czym się różnią szachy turniejowe od zwykłych?", RouteTarget.GEMINI_GENERAL),
    ("Jak długo gotować jajko na miękko?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest najwyższa góra w Europie?", RouteTarget.GEMINI_GENERAL),
    ("Ile kilometrów dzieli Ziemię od Księżyca?", RouteTarget.GEMINI_GENERAL),
    ("Ile to jest osiemnaście razy dwadzieścia cztery?", RouteTarget.GEMINI_GENERAL),
    ("To jest 1234 razy 4565.", RouteTarget.GEMINI_GENERAL),
    ("Policz 385 razy 1327 albo 500 podzielone przez 8.", RouteTarget.GEMINI_GENERAL),
    ("Ile to jest piętnaście procent z dwustu czterdziestu?", RouteTarget.GEMINI_GENERAL),
    ("Opowiedz coś o historii Polski albo starożytnym Rzymie.", RouteTarget.GEMINI_GENERAL),
    ("Opowiedz coś o konserwacji domu, remoncie albo naprawach dachu.", RouteTarget.GEMINI_GENERAL),
    ("Jakie ciśnienie powinno być w oponach samochodu osobowego?", RouteTarget.GEMINI_GENERAL),
    ("Opowiedz ciekawostkę o pingwinach dla trzylatka.", RouteTarget.GEMINI_GENERAL),
    ("Wymyśl krótką bajkę o dinozaurach dla dziecka.", RouteTarget.GEMINI_GENERAL),
    ("Co oznacza skrót HTTP?", RouteTarget.GEMINI_GENERAL),
    ("Co polecisz jako prezent dla chłopca w wieku trzech lat?", RouteTarget.GEMINI_GENERAL),
    ("Co kupić na prezent dla pięcioletniej dziewczynki albo nastolatka?", RouteTarget.GEMINI_GENERAL),
    ("Czym bawią się chłopcy i dzieci w wieku trzech lat?", RouteTarget.GEMINI_GENERAL),
    ("Jakie zabawki edukacyjne warto kupić dla trzylatka?", RouteTarget.GEMINI_GENERAL),
    ("Jakie szachy turniejowe polecasz kupić na prezent?", RouteTarget.GEMINI_GENERAL),
    ("Jakie słuchawki albo gadżet polecasz kupić na prezent?", RouteTarget.GEMINI_GENERAL),
    ("Jaki ekspres ciśnieniowy, pralkę albo sprzęt AGD polecasz kupić?", RouteTarget.GEMINI_GENERAL),
    ("Jaką książkę, grę planszową albo film polecasz na prezent?", RouteTarget.GEMINI_GENERAL),
    ("Jakie szachy są lepsze, turniejowe czy zwykłe?", RouteTarget.GEMINI_GENERAL),
    ("Co jest lepsze: produkt profesjonalny czy zwykły amatorski?", RouteTarget.GEMINI_GENERAL),
    ("Czy lepiej kupić samochód elektryczny czy hybrydowy?", RouteTarget.GEMINI_GENERAL),
    ("Czy warto kupić używany sprzęt czy nowy ze sklepu?", RouteTarget.GEMINI_GENERAL),
    ("Czy psy albo koty mogą jeść czekoladę, mleko lub winogrona?", RouteTarget.GEMINI_GENERAL),
    ("Czy kawa odwadnia organizm i ile można jej pić?", RouteTarget.GEMINI_GENERAL),
    ("Od jakiego wieku dziecko może uczyć się grać w szachy?", RouteTarget.GEMINI_GENERAL),
    ("Jak usunąć trudną plamę z czerwonego wina, tłuszczu albo kawy z dywanu?", RouteTarget.GEMINI_GENERAL),
    ("Jak naprawić cieknący kran albo odpowietrzyć kaloryfer?", RouteTarget.GEMINI_GENERAL),
    ("Kiedy w Polsce wypadają święta i niedziele handlowe, czy sklepy są otwarte?", RouteTarget.GEMINI_GENERAL),
    ("Jakie są zasady gry w szachy i roszady?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest jutro pogoda w Krakowie albo nad morzem?", RouteTarget.GEMINI_GENERAL),
    ("Kiedy przycinać drzewa owocowe, krzewy i rośliny w ogrodzie?", RouteTarget.GEMINI_GENERAL),
    ("Ile wynosi płaca minimalna, średnie zarobki albo inflacja w Polsce i w Niemczech?", RouteTarget.GEMINI_GENERAL),
    ("Ile ludzi mieszka w Polsce i na świecie?", RouteTarget.GEMINI_GENERAL),
    ("Ilu mieszkańców ma Warszawa, Kraków, Wrocław albo Europa?", RouteTarget.GEMINI_GENERAL),
    ("Jaka jest powierzchnia Polski albo Francji?", RouteTarget.GEMINI_GENERAL),
    ("Ile województw ma Polska i jaka jest najdłuższa rzeka w Polsce?", RouteTarget.GEMINI_GENERAL),
    ("Kto jest prezydentem albo premierem Polski?", RouteTarget.GEMINI_GENERAL),
    ("Jakie są najlepsze kierunki na wakacje nad Bałtykiem albo w Tatrach?", RouteTarget.GEMINI_GENERAL),
)

_TOKEN_RE = re.compile(r"[a-ząćęłńóśźż0-9]+", re.IGNORECASE)
_ALL_CLASSES: tuple[str, ...] = tuple(t.value for t in RouteTarget)


def extract_features(text: str) -> list[tuple[str, float]]:
    """Extract weighted word unigrams (1.0), word bigrams (1.2), and char 4-grams (0.25).

    Downweighting char n-grams keeps Polish inflection robustness without letting 18 overlapping
    substrings of a single word overwhelm the entire query in Naive Bayes.
    """
    norm = " ".join(_TOKEN_RE.findall((text or "").lower()))
    if not norm:
        return []
    words = norm.split()
    feats: list[tuple[str, float]] = [(f"w:{w}", 1.0) for w in words]
    for i in range(len(words) - 1):
        feats.append((f"b:{words[i]}_{words[i + 1]}", 1.2))
    for w in words:
        if len(w) < 3:
            continue
        padded = f"<{w}>"
        # Normalized per-word char 4-gram budget (total <= 0.75 per word regardless of length)
        c4s = [padded[i : i + 4] for i in range(len(padded) - 3)]
        if c4s:
            cw = min(0.25, 0.75 / len(c4s))
            for g in c4s:
                feats.append((f"c4:{g}", cw))
    return feats


class AdaptiveQueryClassifier:
    """Fast (<0.5 ms) online-trainable hybrid Semantic (E5) + Lexical (NB) router with Fail-Safe Local."""

    def __init__(
        self,
        *,
        alpha: float = 0.5,
        cloud_threshold: float = 0.55,
        max_private_prob_for_cloud: float = 0.25,
        uncertain_threshold: float = 0.80,
        semantic_tau: float = 0.020,
        semantic_weight: float = 0.85,
        seed: bool = True,
    ) -> None:
        self.alpha = alpha
        self.cloud_threshold = cloud_threshold
        self.max_private_prob_for_cloud = max_private_prob_for_cloud
        self.uncertain_threshold = uncertain_threshold
        self.semantic_tau = semantic_tau
        self.semantic_weight = semantic_weight
        self.class_counts: Counter[str] = Counter()
        self.feature_counts: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self.total_features: Counter[str] = Counter()
        self.vocab: set[str] = set()
        self.history: list[dict[str, str]] = []
        self._all_examples: list[tuple[str, str]] = []

        # Optional neural semantic index (backed by already-loaded OnnxE5Embedder)
        self._embedder: Any = None
        self._sem_lock = threading.RLock()
        self._sem_vectors: list[list[float]] = []
        self._sem_labels: list[str] = []
        self._sem_matrix: Any = None  # numpy float32 (N, D) when numpy is available
        self._sem_idx_by_cls: dict[str, list[int]] = {c: [] for c in _ALL_CLASSES}

        if seed:
            for text, label in SEED_EXAMPLES:
                self.learn(text, label, source="seed")

    @property
    def semantic_active(self) -> bool:
        return self._embedder is not None and len(self._sem_vectors) > 0

    def attach_embedder(self, embedder: Any, *, cache_dir: Path | str | None = None) -> bool:
        """Attach a neural semantic embedder (e.g. `OnnxE5Embedder`) for zero-extra-latency vector routing.

        Non-semantic fallback embedders (like `HashingPolishEmbedder`) are intentionally skipped so we
        never degrade routing quality with random hashing collisions.
        """
        if embedder is None:
            return False
        cls_name = type(embedder).__name__
        if cls_name == "HashingPolishEmbedder" and not getattr(embedder, "is_semantic", False):
            return False
        if not hasattr(embedder, "embed_query"):
            return False

        with self._sem_lock:
            self._embedder = embedder
            examples = list(self._all_examples)
            if not examples:
                return True

            cache_path: Path | None = None
            if cache_dir is None:
                cache_dir = os.environ.get("ALFRED_ROUTER_CACHE_DIR", "/tmp")
            try:
                sig_payload = json.dumps(
                    {"embedder": cls_name, "model": getattr(embedder, "model_path", ""), "examples": examples},
                    ensure_ascii=False,
                ).encode("utf-8")
                digest = hashlib.sha256(sig_payload).hexdigest()[:16]
                cache_path = Path(cache_dir) / f"alfred_router_e5_{digest}.npz"
            except Exception:
                cache_path = None

            vectors: list[list[float]] | None = None
            if cache_path is not None and cache_path.is_file():
                try:
                    import numpy as np  # noqa: PLC0415

                    arr = np.load(cache_path)["vectors"]
                    if arr.shape[0] == len(examples):
                        vectors = arr.tolist()
                        log.info("Loaded %d cached E5 router embeddings from %s", len(vectors), cache_path)
                except Exception as exc:
                    log.debug("Router E5 cache load skipped: %s", exc)

            if vectors is None:
                vectors = [list(embedder.embed_query(txt)) for txt, _lbl in examples]
                if cache_path is not None:
                    try:
                        import numpy as np  # noqa: PLC0415

                        cache_path.parent.mkdir(parents=True, exist_ok=True)
                        np.savez(cache_path, vectors=np.asarray(vectors, dtype=np.float32))
                    except Exception as exc:
                        log.debug("Router E5 cache write skipped: %s", exc)

            self._sem_vectors = vectors
            self._sem_labels = [lbl for _, lbl in examples]
            self._rebuild_sem_index()
            return True

    def _rebuild_sem_index(self) -> None:
        self._sem_idx_by_cls = {c: [] for c in _ALL_CLASSES}
        for i, lbl in enumerate(self._sem_labels):
            if lbl in self._sem_idx_by_cls:
                self._sem_idx_by_cls[lbl].append(i)
        try:
            import numpy as np  # noqa: PLC0415

            self._sem_matrix = np.asarray(self._sem_vectors, dtype=np.float32) if self._sem_vectors else None
        except Exception:
            self._sem_matrix = None

    def learn(self, text: str, label: RouteTarget | str, *, source: str = "gemma", weight: int = 1) -> None:
        """Incrementally update both lexical and (if attached) semantic router indexes."""
        lbl = label.value if isinstance(label, RouteTarget) else str(label)
        feats = extract_features(text)
        if not feats:
            return
        self.class_counts[lbl] += weight
        fc = self.feature_counts[lbl]
        feat_sum = 0.0
        for f, fw in feats:
            delta = fw * weight
            fc[f] += delta
            feat_sum += delta
            self.vocab.add(f)
        self.total_features[lbl] += feat_sum
        self._all_examples.append((text, lbl))
        if source != "seed":
            self.history.append({"text": text, "label": lbl, "source": source})

        # Online semantic update when embedder is already attached
        if self._embedder is not None:
            with self._sem_lock:
                try:
                    vec = list(self._embedder.embed_query(text))
                    for _ in range(max(1, min(int(weight), 3))):
                        self._sem_vectors.append(vec)
                        self._sem_labels.append(lbl)
                    self._rebuild_sem_index()
                except Exception as exc:
                    log.debug("Online semantic router learn failed: %s", exc)

    def add_example(self, text: str, label: RouteTarget | str, *, source: str = "db", weight: int = 1) -> None:
        """Backwards-compatible alias for `learn()` used by startup DB loaders."""
        self.learn(text, label, source=source, weight=weight)

    def _predict_lexical(self, text: str) -> dict[str, float]:
        feats = [(f, w) for f, w in extract_features(text) if f in self.vocab]
        total_docs = sum(self.class_counts.values()) or 1
        vocab_size = max(len(self.vocab), 1)
        if not feats:
            return {cls: 1.0 / len(_ALL_CLASSES) for cls in _ALL_CLASSES}

        total_w = sum(w for _, w in feats) or 1.0
        log_scores: dict[str, float] = {}
        for cls in _ALL_CLASSES:
            prior = math.log((self.class_counts[cls] + self.alpha) / (total_docs + self.alpha * len(_ALL_CLASSES)))
            denom = self.total_features[cls] + self.alpha * vocab_size
            fc = self.feature_counts[cls]
            ll = sum(w * math.log((fc.get(f, 0.0) + self.alpha) / denom) for f, w in feats)
            scale = 1.0 / max(1.0, math.sqrt(total_w / 6.0))
            log_scores[cls] = prior + ll * scale

        m = max(log_scores.values())
        exps = {cls: math.exp(s - m) for cls, s in log_scores.items()}
        z = sum(exps.values()) or 1.0
        return {cls: exps[cls] / z for cls in _ALL_CLASSES}

    def _predict_semantic(self, text: str, query_embedding: Sequence[float] | None = None) -> dict[str, float] | None:
        if not self.semantic_active:
            return None
        with self._sem_lock:
            if not self._sem_vectors:
                return None
            q_vec = query_embedding
            if q_vec is None:
                try:
                    q_vec = self._embedder.embed_query(text)
                except Exception as exc:
                    log.debug("Semantic query embed failed; using lexical fallback: %s", exc)
                    return None
            if len(q_vec) != len(self._sem_vectors[0]):
                return None

            if self._sem_matrix is not None:
                import numpy as np  # noqa: PLC0415

                qv = np.asarray(q_vec, dtype=np.float32)
                q_norm = float(np.linalg.norm(qv))
                if q_norm > 0.0:
                    qv = qv / q_norm
                sims = (self._sem_matrix @ qv).tolist()
            else:
                q_norm = math.sqrt(sum(float(x) * float(x) for x in q_vec)) or 1.0
                qn = [float(x) / q_norm for x in q_vec]
                sims = [sum(a * b for a, b in zip(v, qn)) for v in self._sem_vectors]

            raw: dict[str, float] = {}
            for cls in _ALL_CLASSES:
                idxs = self._sem_idx_by_cls.get(cls) or []
                if not idxs:
                    raw[cls] = -1.0
                    continue
                csims = sorted((sims[i] for i in idxs), reverse=True)
                # Top-1 weighted with top-2 sharply captures multi-topic classes (e.g. health vs bills)
                top1 = csims[0]
                top2 = csims[1] if len(csims) > 1 else top1
                raw[cls] = 0.65 * top1 + 0.35 * top2

        m = max(raw.values())
        tau = max(1e-4, float(self.semantic_tau))
        exps = {cls: math.exp((val - m) / tau) for cls, val in raw.items()}
        z = sum(exps.values()) or 1.0
        return {cls: exps[cls] / z for cls in _ALL_CLASSES}

    def predict_proba(
        self,
        text: str,
        *,
        query_embedding: Sequence[float] | None = None,
    ) -> dict[str, float]:
        """Return calibrated posterior probabilities over all RouteTarget classes."""
        lex = self._predict_lexical(text)
        sem = self._predict_semantic(text, query_embedding=query_embedding)
        if sem is None:
            return lex
        w = float(self.semantic_weight)
        return {cls: w * sem[cls] + (1.0 - w) * lex[cls] for cls in _ALL_CLASSES}

    def classify(
        self,
        text: str,
        *,
        private_mode: bool = False,
        cloud_available: bool = True,
        query_embedding: Sequence[float] | None = None,
    ) -> RouteDecision:
        """Classify a query in <0.5 ms (reusing E5 embedding when available) with Fail-Safe Local."""
        q = (text or "").strip()

        # 1. Hard non-learned safety rules (never delegated to ML)
        if _HARD_LOCAL_HA_RE.search(q):
            return RouteDecision(RouteTarget.LOCAL_HA, "hard HA safety rule", needs_house_context=False, allow_cloud=False)
        if _HARD_LOCAL_PRIVATE_RE.search(q):
            return RouteDecision(
                RouteTarget.LOCAL_PRIVATE,
                "hard privacy keyword",
                needs_house_context=True,
                allow_cloud=False,
            )
        if _CALENDAR_WRITE_RE.search(q):
            return RouteDecision(
                RouteTarget.LOCAL_HA,
                "calendar write command -> local tool",
                needs_house_context=False,
                allow_cloud=False,
                confidence=0.96,
            )

        # 1b. Pure arithmetic / math calculations (including STT-clipped "To jest 1234 razy 4565."):
        #     never need personal memory and must not suffer E5 false-positive L3 downgrades.
        if is_math_calculation_query(q):
            if private_mode or not cloud_available:
                return RouteDecision(
                    target=RouteTarget.LOCAL_PRIVATE,
                    reason="pure math calculation (private_mode / offline -> local)",
                    needs_house_context=False,
                    allow_cloud=False,
                    confidence=1.0,
                )
            return RouteDecision(
                target=RouteTarget.GEMINI_GENERAL,
                reason="pure math calculation -> GEMINI_GENERAL",
                needs_house_context=False,
                allow_cloud=True,
                confidence=1.0,
            )

        # 2. Hybrid ML scoring (runs before offline gate so LOCAL_HA keeps HA tools offline/private)
        used_sem = self.semantic_active
        probs = self.predict_proba(q, query_embedding=query_embedding)
        best_cls = max(probs, key=probs.get)
        best_prob = probs[best_cls]
        private_prob = probs[RouteTarget.LOCAL_PRIVATE.value]
        cloud_prob = probs[RouteTarget.GEMINI_GENERAL.value] + probs[RouteTarget.GEMINI_WITH_CONTEXT.value]
        mode_tag = "semantic+lexical" if used_sem else "adaptive classifier"
        uncertain = best_prob < self.uncertain_threshold

        # 3. Offline / private_mode gate: keep LOCAL_HA (100% local), force all other routes to LOCAL_PRIVATE
        if private_mode or not cloud_available:
            if best_cls == RouteTarget.LOCAL_HA.value:
                return RouteDecision(
                    target=RouteTarget.LOCAL_HA,
                    reason=f"local HA in offline/private mode ({best_cls}={best_prob:.2f})",
                    needs_house_context=False,
                    allow_cloud=False,
                    confidence=best_prob,
                    probabilities=probs,
                    needs_background_label=uncertain,
                )
            return RouteDecision(
                target=RouteTarget.LOCAL_PRIVATE,
                reason="private_mode / offline -> local",
                needs_house_context=True,
                allow_cloud=False,
                confidence=best_prob,
                probabilities=probs,
                needs_background_label=False,
            )

        # 4. Fail-Safe Local gate: check combined cloud probability so splitting mass between
        #    GEMINI_GENERAL and GEMINI_WITH_CONTEXT never falsely panics to LOCAL_PRIVATE,
        #    while STILL blocking cloud whenever private_prob >= threshold or cloud_prob is low.
        if best_cls in (RouteTarget.GEMINI_GENERAL.value, RouteTarget.GEMINI_WITH_CONTEXT.value):
            if private_prob >= self.max_private_prob_for_cloud or cloud_prob < self.cloud_threshold:
                return RouteDecision(
                    target=RouteTarget.LOCAL_PRIVATE,
                    reason=(
                        f"fail-safe local [{mode_tag}] "
                        f"(best={best_cls}:{best_prob:.2f}, cloud={cloud_prob:.2f}, private={private_prob:.2f})"
                    ),
                    needs_house_context=True,
                    allow_cloud=False,
                    confidence=best_prob,
                    probabilities=probs,
                    needs_background_label=True,
                )

        target = RouteTarget(best_cls)
        return RouteDecision(
            target=target,
            reason=f"{mode_tag} ({best_cls}={best_prob:.2f}, cloud={cloud_prob:.2f}, private={private_prob:.2f})",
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
        """Background teacher: run the `query-routing` skill on Gemma-4-12B for nightly training."""
        data = local_llm.run_skill("query-routing", {"query": text})
        raw = json.loads(data["choices"][0]["message"]["content"])
        lbl = RouteTarget(raw["label"])
        self.learn(text, lbl, source="gemma")
        return lbl


# ---------------------------------------------------------------------------
# Zero-Extra-Latency Semantic Past-Recall Trigger (gates historical memory_l2 search)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PastRecallDecision:
    """Decision whether a query semantically asks about past conversations/discussions (L2 archive)."""

    triggered: bool
    score: float
    reason: str


PAST_RECALL_POSITIVES: tuple[str, ...] = (
    "O czym rozmawialiśmy wcześniej?",
    "O czym ostatnio rozmawialiśmy z Martą?",
    "Co ustaliliśmy wczoraj albo w zeszłym tygodniu?",
    "Co zdecydowaliśmy w tej rozmowie o wakacjach i remoncie?",
    "Czy rozmawialiśmy kiedyś o zmianie samochodu albo przedszkola?",
    "Co Marta mówiła wcześniej na temat wyjazdu?",
    "Przypomnij mi naszą dawną rozmowę o remoncie łazienki.",
    "Na czym stanęła nasza ostatnia dyskusja?",
    "Co wtedy ustaliliśmy w sprawie zakupu działki?",
    "Czy pamiętasz co mówiliśmy miesiąc temu o kredycie?",
    "Wróćmy do tego wątku, o którym gadaliśmy parę dni temu.",
    "Co było ustalone w tamtej rozmowie na WhatsAppie?",
    "Jakie były argumenty i stanowiska w naszej dyskusji?",
    "O czym pisał Tomek w zeszłym miesiącu na czacie?",
    "Przypomnij co uzgodniliśmy w zeszłym roku na temat urlopu.",
    "Kto miał się tym zająć według naszych wcześniejszych ustaleń?",
    "Jak zakończyła się tamta rozmowa z wykonawcą?",
    "Co dokładnie obiecałem załatwić podczas ostatniej rozmowy?",
)

PAST_RECALL_NEGATIVES: tuple[str, ...] = (
    "Zgaś światło w kuchni.",
    "Ustaw w salonie dwadzieścia dwa stopnie.",
    "Dopisz mleko i chleb do listy zakupów.",
    "Jaka jest teraz temperatura w salonie?",
    "Dlaczego niebo jest niebieskie?",
    "Czym się różnią szachy turniejowe od zwykłych?",
    "Co polecisz jako prezent dla chłopca w wieku trzech lat?",
    "Podaj prosty przepis na naleśniki.",
    "Jaka jest najwyższa góra w Europie?",
    "Ile trwa lot z Warszawy do Tokio?",
    "Na co Romek ma uczulenie?",
    "Co mam jutro w kalendarzu?",
    "O której jutro jest zebranie w przedszkolu?",
    "Kiedy jest następny wywóz śmieci?",
    "Zaplanuj weekend w górach dla rodziny.",
    "Ile kosztuje bilet na pociąg?",
    "Jaka jest jutro pogoda w Krakowie?",
    "Włącz tryb nocny w domu.",
    "Co jest na naszej liście zakupów?",
    "Ile kalorii ma jabłko?",
    "Jak naprawić cieknący kran?",
    "Jakie leki bierze Marta?",
)

_PAST_RECALL_LEXICAL_RE = re.compile(
    r"\b("
    r"rozmawialiśm\w*|ustaliliśm\w*|zdecydowaliśm\w*|uzgodniliśm\w*|gadaliśm\w*|wspominaliśm\w*|omawialiśm\w*|"
    r"(?:mówił|powiedział|pisał|napisał|obiecał)[aąeęi]?[mś]?\s+(?:\w+\s+){0,2}(?:wcześniej|ostatnio|wczoraj|kiedyś|wtedy|temu)|"
    r"przypomnij(?:\s+mi)?\s+(?:nasz[ąaęe]|tamt[ąaęe]|dawn[ąaęe]|poprzedni[ąaęe]|ostatni[ąaęe]|co\s+(?:ustal|uzgodn|mówi|zdecyd|pisa))|"
    r"o\s+czym\s+(?:ostatnio\s+|wcześniej\s+|wczoraj\s+|kiedyś\s+)?(?:rozmaw|gad|pisa|mów)|"
    r"na\s+czym\s+stanęł|"
    r"(?:wcześniejsz|poprzedni|dawn|tamt|ostatni)\w*\s+(?:rozmow|ustaleni|dyskusj|wąt[ek]|czac)|"
    r"wróćmy\s+do\s+(?:tego\s+wątku|tamtej\s+rozmowy|naszej\s+rozmowy)|"
    r"w\s+zeszłym\s+(?:tygodniu|miesiącu|roku)|"
    r"(?:parę|kilka|dwa|trzy|tydzień|miesiąc|rok)\s+(?:dni|tygodni|miesięcy|lat)?\s*temu"
    r")",
    re.IGNORECASE,
)

_FAST_NON_PAST_HA_RE = re.compile(
    r"^\s*(?:alfred(?:zie)?[\s,]*)?(?:włącz|wyłącz|zgaś|zapal|przyciemnij|rozjaśnij|podnieś|opuść|ustaw|podkręć|dopisz|dodaj|odhacz)\b",
    re.IGNORECASE,
)


class NeedsPastL2Detector:
    """Sub-millisecond semantic detector gating historical `memory_l2` DB queries.

    Reuses the already-computed 1024-dim `OnnxE5Embedder` query vector (0 extra inference cost)
    so normal present/HA/encyclopedia turns incur ZERO extra DB queries and <0.2 ms overhead.
    """

    def __init__(self, *, margin: float = 0.015, min_pos_sim: float = 0.80) -> None:
        self.margin = float(margin)
        self.min_pos_sim = float(min_pos_sim)
        self._embedder: Any = None
        self._lock = threading.RLock()
        self._pos_matrix: Any = None
        self._neg_matrix: Any = None
        self._pos_vecs: list[list[float]] = []
        self._neg_vecs: list[list[float]] = []

    @property
    def semantic_active(self) -> bool:
        return self._embedder is not None and len(self._pos_vecs) > 0 and len(self._neg_vecs) > 0

    def attach_embedder(self, embedder: Any, *, cache_dir: Path | str | None = None) -> bool:
        if embedder is None:
            return False
        cls_name = type(embedder).__name__
        if cls_name == "HashingPolishEmbedder" and not getattr(embedder, "is_semantic", False):
            return False
        if not hasattr(embedder, "embed_query"):
            return False

        with self._lock:
            self._embedder = embedder
            if cache_dir is None:
                cache_dir = os.environ.get("ALFRED_ROUTER_CACHE_DIR", "/tmp")
            cache_path: Path | None = None
            try:
                sig = json.dumps(
                    {
                        "embedder": cls_name,
                        "model": getattr(embedder, "model_path", ""),
                        "pos": list(PAST_RECALL_POSITIVES),
                        "neg": list(PAST_RECALL_NEGATIVES),
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                digest = hashlib.sha256(sig).hexdigest()[:16]
                cache_path = Path(cache_dir) / f"alfred_past_l2_e5_{digest}.npz"
            except Exception:
                cache_path = None

            pos_vecs: list[list[float]] | None = None
            neg_vecs: list[list[float]] | None = None
            if cache_path is not None and cache_path.is_file():
                try:
                    import numpy as np  # noqa: PLC0415

                    z = np.load(cache_path)
                    pa, na = z["pos"], z["neg"]
                    if pa.shape[0] == len(PAST_RECALL_POSITIVES) and na.shape[0] == len(PAST_RECALL_NEGATIVES):
                        pos_vecs = pa.tolist()
                        neg_vecs = na.tolist()
                except Exception as exc:
                    log.debug("Past-L2 E5 cache load skipped: %s", exc)

            if pos_vecs is None or neg_vecs is None:
                pos_vecs = [list(embedder.embed_query(t)) for t in PAST_RECALL_POSITIVES]
                neg_vecs = [list(embedder.embed_query(t)) for t in PAST_RECALL_NEGATIVES]
                if cache_path is not None:
                    try:
                        import numpy as np  # noqa: PLC0415

                        cache_path.parent.mkdir(parents=True, exist_ok=True)
                        np.savez(
                            cache_path,
                            pos=np.asarray(pos_vecs, dtype=np.float32),
                            neg=np.asarray(neg_vecs, dtype=np.float32),
                        )
                    except Exception as exc:
                        log.debug("Past-L2 E5 cache write skipped: %s", exc)

            self._pos_vecs = pos_vecs
            self._neg_vecs = neg_vecs
            try:
                import numpy as np  # noqa: PLC0415

                self._pos_matrix = np.asarray(pos_vecs, dtype=np.float32)
                self._neg_matrix = np.asarray(neg_vecs, dtype=np.float32)
            except Exception:
                self._pos_matrix = None
                self._neg_matrix = None
            return True

    def detect(self, text: str, *, query_embedding: Sequence[float] | None = None) -> PastRecallDecision:
        q = (text or "").strip()
        if not q:
            return PastRecallDecision(False, 0.0, "empty")

        lex_hit = bool(_PAST_RECALL_LEXICAL_RE.search(q))
        if (_HARD_LOCAL_HA_RE.search(q) or _FAST_NON_PAST_HA_RE.search(q)) and not lex_hit:
            return PastRecallDecision(False, -1.0, "ha_command_bypass")

        if self.semantic_active:
            with self._lock:
                q_vec = query_embedding
                if q_vec is None:
                    try:
                        q_vec = self._embedder.embed_query(q)
                    except Exception:
                        q_vec = None
                if q_vec is not None and len(q_vec) == len(self._pos_vecs[0]):
                    if self._pos_matrix is not None and self._neg_matrix is not None:
                        import numpy as np  # noqa: PLC0415

                        qv = np.asarray(q_vec, dtype=np.float32)
                        q_norm = float(np.linalg.norm(qv))
                        if q_norm > 0.0:
                            qv = qv / q_norm
                        p_sims = sorted((self._pos_matrix @ qv).tolist(), reverse=True)
                        n_sims = sorted((self._neg_matrix @ qv).tolist(), reverse=True)
                    else:
                        q_norm = math.sqrt(sum(float(x) * float(x) for x in q_vec)) or 1.0
                        qn = [float(x) / q_norm for x in q_vec]
                        p_sims = sorted((sum(a * b for a, b in zip(v, qn)) for v in self._pos_vecs), reverse=True)
                        n_sims = sorted((sum(a * b for a, b in zip(v, qn)) for v in self._neg_vecs), reverse=True)

                    pos_s = 0.65 * p_sims[0] + 0.35 * (p_sims[1] if len(p_sims) > 1 else p_sims[0])
                    neg_s = 0.65 * n_sims[0] + 0.35 * (n_sims[1] if len(n_sims) > 1 else n_sims[0])
                    delta = pos_s - neg_s
                    if lex_hit and pos_s >= (self.min_pos_sim - 0.05):
                        return PastRecallDecision(
                            True,
                            round(delta, 4),
                            f"semantic+lexical (pos={pos_s:.3f}, neg={neg_s:.3f}, delta={delta:+.4f})",
                        )
                    triggered = (pos_s >= self.min_pos_sim) and (delta >= self.margin)
                    return PastRecallDecision(
                        triggered,
                        round(delta, 4),
                        f"semantic (pos={pos_s:.3f}, neg={neg_s:.3f}, delta={delta:+.4f})",
                    )

        if lex_hit:
            return PastRecallDecision(True, 1.0, "lexical past-recall cue")
        return PastRecallDecision(False, 0.0, "lexical no past-recall cue")


# ---------------------------------------------------------------------------
# Fast Sub-Millisecond Intent Helpers (Daily Agenda & Raw Chat Archive Gating)
# ---------------------------------------------------------------------------

_DAILY_AGENDA_RE = re.compile(
    r"(?:"
    r"\bco\s+(?:mam|mamy|jest|słychać|zaplanowan\w*)?\s*(?:na\s+)?(?:dzisiaj|dziś|dzis|jutro|pojutrze)\b"
    r"|^\s*(?:alfred(?:zie)?[\s,]*)?(?:a\s+)?(?:co\s+)?(?:na\s+)?(?:dzisiaj|dziś|dzis|jutro|pojutrze)\s*[\.!\?]*$"
    r"|\b(?:na\s+)?(?:dzisiaj|dziś|dzis|jutro)\s+(?:do\s+zrobienia|w\s+kalendarzu|w\s+planach|zaplanowan\w*|mam|mamy)\b"
    r"|\b(?:jaki|jakie)\s+(?:mam|mamy|są|jest)\s+(?:plan\w*|zadani\w*|spotkani\w*|przypomnieni\w*|termin\w*|wydarzeni\w*)\s+(?:na\s+|w\s+)?(?:dzisiaj|dziś|dzis|jutro|ten\s+tydzień|przyszł\w*\s+tydzień|weekend|tydzień|miesiąc)\b"
    r"|\b(?:jaki|jakie)\s+(?:mam|mamy|są|jest)\s+(?:plan\w*|zadani\w*|spotkani\w*|przypomnieni\w*)\s*[\.!\?]*$"
    r"|\bco\s+(?:mam|mamy)\b.{0,35}\b(?:w\s+kalendarzu|w\s+planach|do\s+zrobienia|do\s+załatwienia|zaplanowane|na\s+weekend|w\s+(?:poniedziałek|wtorek|środ[ęea]|czwartek|piątek|sobot[ęea]|niedziel[ęea]))\b"
    r"|\b(?:w\s+kalendarzu|z\s+kalendarza|harmonogram\w*)\b"
    r"|\b(?:przypomnienia|spotkania|kalendarz|wizyt[ayę]|zebrani[ae])\s+(?:na\s+|w\s+)?(?:dzisiaj|dziś|dzis|jutro|pojutrze|ten\s+tydzień|przyszł\w*\s+(?:tydzień|miesiąc)|weekend|poniedziałek|wtorek|środ[ęea]|czwartek|piątek|sobot[ęea]|niedziel[ęea])\b"
    r"|\b(?:o\s+której|kiedy)\b.{0,50}\b(?:spotkani\w*|wizyt\w*|zebrani\w*|basen\w*|dentyst\w*|lekarz\w*|przedszkol\w*|urodzin\w*|hydraulik\w*|serwis\w*|terapi\w*)\b"
    r")",
    re.IGNORECASE,
)

_MATH_BINARY_OP_RE = re.compile(
    r"(?:\b(?:razy|pomnóż|pomnoż\w*|podziel\w*|plus|minus|dodać|odjąć)\b|\bprocent\s+z\b|[×÷*]|\d\s+[+\-/]\s+\d)",
    re.IGNORECASE,
)
_MATH_UNARY_OP_RE = re.compile(
    r"(?:\bpierwiastek(?:\s+(?:kwadratowy|sześcienny))?\s+z\b|\bdo\s+(?:kwadratu|sześcianu|potęgi)\b)",
    re.IGNORECASE,
)
_MATH_NUMBER_TOKEN_RE = re.compile(
    r"(?:\b\d+(?:[.,]\d+)?\b|\b(?:"
    r"zero|jeden|jedna|jedno|dwa|dwie|trzy|cztery|pięć|sześć|siedem|osiem|dziewięć|dziesięć|"
    r"jedenaście|dwanaście|trzynaście|czternaście|piętnaście|szesnaście|siedemnaście|osiemnaście|dziewiętnaście|"
    r"dwadzieścia|trzydzieści|czterdzieści|pięćdziesiąt|sześćdziesiąt|siedemdziesiąt|osiemdziesiąt|dziewięćdziesiąt|"
    r"sto|dwieście|trzysta|czterysta|pięćset|sześćset|siedemset|osiemset|dziewięćset|"
    r"tysiąc\w*|milion\w*"
    r")\b)",
    re.IGNORECASE,
)
_MATH_NON_PURE_RE = re.compile(
    r"(?:\+\d{2}\s*\d|\b\d{3}-\d{3}-\d{3}\b|\b\d{4}-\d{2}-\d{2}\b|\b("
    r"stopni\w*|światł\w*|lamp\w*|rolet\w*|klimat\w*|ogrzew\w*|alarm\w*|zamek\w*|drzwi\w*|"
    r"faktur\w*|rachunk\w*|kredyt\w*|rat[ayę]|zarabi\w*|pensj\w*|paragon\w*|wydat\w*|wydaliś\w*|przelew\w*|podatk\w*|zus\b|"
    r"kalendarz\w*|wizyt\w*|lek\w*|dawk\w*|syrop\w*|alergi\w*|uczuleni\w*|gorączk\w*|"
    r"romek|romk\w*|mart[aeyę]|przemek|przemk\w*|zuzann\w*|babci\w*|"
    r"whatsapp\w*|messenger\w*|signal\w*|skrzynk\w*|paczkomat\w*|ryni\w*|wodomierz\w*|pełnomocnictw\w*|"
    r"telefon\w*|numer\w*|dziennie|tygodniowo|miesięcznie|w\s+tygodniu|w\s+miesiącu|w\s+roku"
    r")\b)",
    re.IGNORECASE,
)


def is_math_calculation_query(text: str) -> bool:
    """True when `text` is a pure arithmetic/calculation query (including STT-clipped 'To jest 1234 razy 4565.')."""
    q = (text or "").strip()
    if not q or len(q) > 120:
        return False
    if _HARD_LOCAL_PRIVATE_RE.search(q) or _HARD_LOCAL_HA_RE.search(q) or _MATH_NON_PURE_RE.search(q):
        return False
    words = _TOKEN_RE.findall(q)
    if len(words) > 14:
        return False
    nums = _MATH_NUMBER_TOKEN_RE.findall(q)
    if _MATH_UNARY_OP_RE.search(q) and len(nums) >= 1:
        return True
    if _MATH_BINARY_OP_RE.search(q) and len(nums) >= 2:
        return True
    return False

_MONTH_HORIZON_RE = re.compile(
    r"\b(miesiąc|miesiącu|przyszł\w*\s+miesiąc\w*|za\s+(?:trzy|cztery)\s+tygodni\w*|najbliższ\w*\s+miesiąc\w*)\b",
    re.IGNORECASE,
)
_TWO_WEEK_HORIZON_RE = re.compile(
    r"\b(przyszł\w*\s+tygodni\w*|przyszł\w*\s+tydzień|następn\w*\s+tygodni\w*|za\s+(?:dwa|2)\s+tygodni\w*|kolejn\w*\s+tydzień)\b",
    re.IGNORECASE,
)
_WEEK_HORIZON_RE = re.compile(
    r"\b(tydzień|tygodniu|weekend|sobot[ęea]|niedziel[ęea]|poniedziałek|wtorek|środ[ęea]|czwartek|piątek)\b",
    re.IGNORECASE,
)

_EXPLICIT_CHAT_CUE_RE = re.compile(
    r"\b("
    r"whatsapp\w*|whatsap\w*|messenger\w*|facebook\w*|signal\w*|"
    r"wiadomoś\w*|wiadomos\w*|czat\w*|czacie|sms\w*|"
    r"pisał\w*|napisał\w*|wysłał\w*|przysłał\w*|odpisał\w*|"
    r"kurier\w*|paczkomat\w*|paczk[aęi]|przesyłk\w*|"
    r"grup[aęy]\s+przedszkol\w*|przedszkol\w*|maple\s*bear|"
    r"link\s+od|zdjęci\w*\s+od|numer\s+od|skrzynk\w*"
    r")\b",
    re.IGNORECASE,
)


def is_daily_agenda_query(text: str) -> bool:
    """True when `text` asks about today's/tomorrow's/upcoming schedule, tasks, or reminders."""
    q = (text or "").strip()
    if not q:
        return False
    return bool(_DAILY_AGENDA_RE.search(q))


def agenda_horizon_days(text: str) -> int:
    """Return lookahead horizon in days (2 today/tomorrow, 7 week, 14 next week, 31 month)."""
    q = (text or "").strip()
    if _MONTH_HORIZON_RE.search(q):
        return 31
    if _TWO_WEEK_HORIZON_RE.search(q):
        return 14
    if _WEEK_HORIZON_RE.search(q):
        return 7
    return 2


def has_explicit_chat_cue(text: str) -> bool:
    """True when `text` explicitly asks about chat apps, messages, senders, deliveries, or preschool groups."""
    q = (text or "").strip()
    if not q:
        return False
    return bool(_EXPLICIT_CHAT_CUE_RE.search(q))


def needs_chat_archive_lookup(
    text: str,
    *,
    route: RouteTarget,
    past_l2_triggered: bool = False,
    probabilities: Mapping[str, float] | None = None,
) -> bool:
    """Gate STRICT_LOCAL `messages_archive` queries so encyclopedic / general-advice turns stay on Gemini.

    Raw `messages_archive` rows are STRICT_LOCAL and force local Bocian fallback. Querying them
    unconditionally on `GEMINI_GENERAL` or general `GEMINI_WITH_CONTEXT` advice questions caused
    noisy keyword matches to hijack Gemini routing and inflate Bocian TTFT to 20–44 s.
    """
    q = (text or "").strip()
    if not q:
        return False
    if has_explicit_chat_cue(q):
        return True
    eff_route = route
    if route == RouteTarget.LOCAL_PRIVATE and probabilities:
        # In private_mode / offline, route is forced to LOCAL_PRIVATE even for pure world/travel queries;
        # use the underlying semantic intent so offline general questions don't dump unrelated chats.
        best_cls = max(probabilities, key=probabilities.get)
        if best_cls in (RouteTarget.GEMINI_GENERAL.value, RouteTarget.GEMINI_WITH_CONTEXT.value) and probabilities.get(RouteTarget.LOCAL_PRIVATE.value, 0.0) < 0.25:
            eff_route = RouteTarget(best_cls)
    if eff_route in (RouteTarget.GEMINI_GENERAL, RouteTarget.LOCAL_HA):
        return False
    if past_l2_triggered:
        return True
    if eff_route == RouteTarget.LOCAL_PRIVATE:
        # Pure daily-agenda questions ("Co na dzisiaj?") use calendar/reminders/active digests,
        # not raw historical WhatsApp archive dumps.
        return not is_daily_agenda_query(q)
    # GEMINI_WITH_CONTEXT without explicit chat cue or past-recall intent (e.g.
    # "Gdzie warto pojechać na ferie zimowe z Romkiem?", "Co kupić Romkowi na urodziny?"):
    # rely on L3 facts, public household roster, calendar, and active digests instead of raw chat dumps.
    return False
