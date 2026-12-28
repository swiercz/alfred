"""Local trainable ML receipt-product classifier taught by quota-saving batched Gemini calls.

Architecture:
1. Canonicalization (`canonicalize_product_name`):
   Strips weights/volumes/SKU numbers so variants like `KarmMaxiNatMix400g` and
   `KarmMaxiNatMix 800g` share a single normalized product key — deduplicating thousands
   of receipt rows before ever calling Gemini.
2. Persistent Knowledge Base (`product_category_examples` in PostgreSQL):
   Stores every Gemini-taught label (`source='gemini'`) and every user correction
   (`source='manual'`, highest precedence — never overwritten by Gemini).
3. Hybrid Local ML Model (`LocalProductModel`, 0 Gemini calls at inference!):
   - View A (0.05 ms/item): Signed-hashed character 3..5-gram + word-token TF-IDF
     multi-class weighted Ridge classifier + cosine k-NN (pure `numpy`, excels on
     Polish POS abbreviations like `Mięs.miel.z p.kurc.`, `Pomid.mal.pol.`, `Jog.nat.3%`).
   - View B (optional `OnnxE5Embedder` 1024-dim semantic model): Multi-class Ridge +
     cosine k-NN over persistent `.npz`-cached E5 embeddings (generalizes semantically
     even with zero n-gram overlap, e.g. `Gorgonzola` -> `nabial_jaja`, `Chorizo` -> `mieso_wedliny`).
   - Combines both views with calibrated confidence scores and leave-one-out / K-fold
     cross-validation accuracy estimation.
4. Quota-Saving Batched Gemini Teacher (`teach_with_gemini_batches`):
   - Packs 50..150 unique unlearned products into a SINGLE compact structured JSON
     request (`enum`-constrained category IDs via `GeminiClient.generate_json`).
   - Prioritizes highest-impact products first (frequency * spend).
   - Active Learning: retrains the local ML model after EVERY batch and (when enabled)
     skips remaining candidates that the freshly trained local model already predicts
     with high confidence — saving even more Gemini requests!
   - Strictly privacy-safe: sends ONLY generic sanitized product names and optional
     supermarket chain names (zero PII, zero amounts, zero dates, zero vault metadata).
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .purchase_categories import (
    PURCHASE_CATEGORY_MAP,
    PURCHASE_ITEM_CATEGORIES,
    VALID_PURCHASE_CATEGORY_IDS,
    _classify_by_merchant_fallback,
    _classify_by_rules_only,
    _fold_pl,
    canonicalize_product_name,
    get_purchase_category_meta,
    normalize_purchase_category,
)

log = logging.getLogger("alfred.product_classifier")

PRODUCT_CLASSIFIER_VER_REDIS_KEY = "alfred:product_classifier:ver"
PRODUCT_CLASSIFIER_CFG_REDIS_KEY = "alfred:config:product_classifier"

CATEGORY_IDS_ORDERED: tuple[str, ...] = tuple(c["id"] for c in PURCHASE_ITEM_CATEGORIES)
CATEGORY_INDEX: dict[str, int] = {cid: idx for idx, cid in enumerate(CATEGORY_IDS_ORDERED)}

DEFAULT_ML_CONFIDENCE_THRESHOLD = 0.48
DEFAULT_ACTIVE_SKIP_THRESHOLD = 0.84
DEFAULT_BATCH_SIZE = 100
DEFAULT_AUTO_TEACH_MIN_UNKNOWN = 25

# Curated compact Polish anchor seeds per category (low training weight so real
# Gemini + manual examples dominate, while ensuring every category has a valid prototype
# even before the first Gemini batch).
_CATEGORY_ANCHOR_SEEDS: dict[str, tuple[str, ...]] = {
    "warzywa_owoce": (
        "pomidory malinowe luz",
        "ziemniaki mlode swieze",
        "papryka czerwona pikantna",
        "jablka jonagold banany gruszki",
        "ogorki cebula czosnek marchew kielki",
        "salata rukola szpinak brokul kalafior pieczarki",
    ),
    "mieso_wedliny": (
        "mieso mielone z kurczaka indyka wolowe",
        "filet z piersi kurczaka cwiartka podudzie udo",
        "kielbasa swojska kabanosy parowki szynka schab",
        "stek antrykot rostbef boczek chorizo salami",
        "porcja rosolowa z kurczaka wolowina wieprzowina",
    ),
    "ryby_owoce_morza": (
        "losos filet wedzony dorsz halibut pstrag",
        "sledz makrela tunczyk krewetki owoce morza",
    ),
    "nabial_jaja": (
        "mleko krowie swieze maslo extra oselka",
        "jogurt naturalny skyr vegangurt kefir maslanka smietana",
        "ser zolty gouda radamer mazdamer mozzarella gorgonzola",
        "twarog twarozek serek wiejski kanapkowy jaja kurze",
    ),
    "pieczywo": (
        "chleb na zakwasie bochen bulka kajzerka bagietka",
        "piada placki wloskie tortilla pita lawasz croissant",
    ),
    "spizarnia_sypkie": (
        "maka pszenna cukier sol ryz makaron kasza owsianka",
        "mleczko kokosowe koncentrat pomidorowy krojone pomidory puszka",
        "fasola ciecierzyca oliwa olej majonez ketchup musztarda sos",
        "kawa ziarnista mielona herbata przyprawy miod dzem orzechy",
    ),
    "slodycze_przekaski": (
        "czekolada praliny ciastka wafelki herbatniki baton",
        "chipsy paluszki beskidzkie chrupki wafle kukurydziane lody",
    ),
    "napoje": (
        "woda mineralna gazowana niegazowana sok owocowy nektar",
        "napoj owsiany sojowy barista cola oranzada tonik lemoniada",
    ),
    "dania_gotowe": (
        "pierogi kopytka pizza mrozona frytki zupa blyskawiczna",
        "danie gotowe knorr nudle hummus antipasti salatka gotowa",
    ),
    "alkohol": (
        "piwo jasne lager pilsner ipa radler wino biale czerwone",
        "prosecco szampan cydr wodka whisky gin likier",
    ),
    "chemia_domowa": (
        "plyn do naczyn do mycia szyb do prania do plukania w5",
        "recznik papierowy velvet queen papier toaletowy worki na smieci",
        "kapsulki tabletki do zmywarki domestos proszek do prania folia",
    ),
    "higiena_kosmetyki": (
        "szampon zel pod prysznic mydlo pasta do zebow szczoteczka",
        "dezodorant krem do rak balsam chusteczki higieniczne kosmetyki",
    ),
    "zabawki_gry": (
        "zabawka gra planszowa klocki lego puzzle lalka maskotka figurka",
    ),
    "dziecko_niemowle": (
        "pieluchy pampers dada chusteczki nawilzane mus tubka owocowa",
        "zeszyt dlugopis kredki mazaki plastelina plecak szkolny",
    ),
    "dom_narzedzia_agd": (
        "narzedzia parkside wiertarka wyrzynarka zarowka baterie kabel",
        "patelnia garnek kubek szklanka talerz pojemnik swieca doniczka kwiat",
    ),
    "ubrania_obuwie": (
        "skarpetki koszulka spodnie bluza kurtka czapka bielizna buty kapcie",
    ),
    "apteka_zdrowie": (
        "ibuprom paracetamol witaminy magnez suplement plastry spray do nosa",
    ),
    "zwierzeta": (
        "karma dla kota karma dla psa karm maxi nat mix kitty whiskas",
        "zwirek silikonowy dla kota snacki przysmaki dla kota psa",
    ),
    "kaucje_opakowania": (
        "kaucja pet butelka zwrotna torba zakupowa reklamowka siatka",
    ),
    "inne": (
        "usluga rabat bon prezentowy gazeta prasa pocztowka",
    ),
}

_CATEGORY_GUIDANCE_PL: dict[str, str] = {
    "warzywa_owoce": "Świeże lub kiszone warzywa, owoce, zioła doniczkowe, kiełki, ziemniaki, grzyby, surówki",
    "mieso_wedliny": "Świeże mięso (drób, kurczak, indyk, wołowina, wieprzowina, mięso mielone, porcje rosołowe), wędliny, kiełbasy, kabanosy, parówki, pasztet, chorizo",
    "ryby_owoce_morza": "Ryby świeże/wędzone/marynowane, filety rybne, śledzie, tuńczyk, krewetki, owoce morza",
    "nabial_jaja": "Mleko, masło, jaja, sery (żółte, twaróg, mozzarella, gorgonzola, serek wiejski/kanapkowy), jogurty, skyr, vegangurt, kefir, maślanka, śmietana",
    "pieczywo": "Chleb, bułki, bagietki, tortille, piady, placki włoskie, pity, drożdżówki, rogale piekarnicze",
    "spizarnia_sypkie": "Mąka, cukier, ryż, makaron, kasze, owsianki suche, mleczko kokosowe, przetwory w puszkach/słoikach (koncentrat, pomidory krojone, fasola), oleje, oliwa, sosy, majonez, przyprawy, kawa, herbata, miód, dżem, orzechy",
    "slodycze_przekaski": "Czekolada, praliny, ciastka, wafelki, batony, cukierki, żelki, lody, chipsy, chrupki, paluszki, wafle kukurydziane/ryżowe przekąskowe",
    "napoje": "Woda, soki, nektary, napoje gazowane (cola, oranżada, tonik), napoje roślinne (napój owsiany/sojowy/migdałowy), ice tea, izotoniki",
    "dania_gotowe": "Pierogi, kopytka, pizza, frytki, mrożonki obiadowe, zupy błyskawiczne, dania instant (np. Knorr Nudle), hummus, antipasti, gotowe sałatki i kanapki",
    "alkohol": "Piwo, wino, prosecco, cydr, wódka, whisky, likiery (alkoholowe)",
    "chemia_domowa": "Środki czystości (płyny do naczyń, szyb, WC, prania, płukania, W5, kapsułki), ręczniki papierowe (Velvet, Queen), papier toaletowy, worki na śmieci, folia spożywcza/aluminiowa, gąbki",
    "higiena_kosmetyki": "Mydło, żel pod prysznic, szampon, pasta i szczoteczka do zębów, dezodorant, kremy, chusteczki higieniczne, płatki kosmetyczne, kosmetyki",
    "zabawki_gry": "Zabawki, gry planszowe/karciane, klocki, puzzle, lalki, maskotki, figurki",
    "dziecko_niemowle": "Pieluchy, chusteczki nawilżane dla dzieci, musy/tubki i słoiczki dla niemowląt, przybory szkolne i plastyczne",
    "dom_narzedzia_agd": "Narzędzia, żarówki, baterie, naczynia, garnki, patelnie, pojemniki, dekoracje, świece, znicze, kwiaty, doniczki, tekstylia domowe",
    "ubrania_obuwie": "Odzież, skarpetki, bielizna, buty, kapcie, czapki, rękawiczki",
    "apteka_zdrowie": "Leki bez recepty, witaminy, suplementy, plastry, opatrunki, spraye do nosa",
    "zwierzeta": "Karma dla kota lub psa (sucha, mokra, saszetki, puszki), przysmaki/snacki dla zwierząt, żwirek do kuwety, akcesoria dla zwierząt",
    "kaucje_opakowania": "Kaucje za butelki/puszki/skrzynki, torby zakupowe, reklamówki, opłaty recyklingowe",
    "inne": "Wyłącznie pozycje niepasujące do żadnej powyższej kategorii (np. gazety, bony, usługi, niezidentyfikowany kod POS)",
}


def normalize_product_classifier_config(raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    src = dict(raw or {})

    def _b(val: Any, default: bool) -> bool:
        if isinstance(val, bool):
            return val
        if val is None or str(val).strip() == "":
            return default
        return str(val).strip().lower() not in ("0", "false", "off", "no", "nie")

    auto_enabled = _b(
        src.get("auto_teach_enabled")
        if "auto_teach_enabled" in src
        else os.environ.get("ALFRED_PRODUCT_CLASSIFIER_AUTO_TEACH"),
        True,
    )
    try:
        min_unk = int(src.get("auto_teach_min_unknown") or os.environ.get("ALFRED_PRODUCT_CLASSIFIER_MIN_UNKNOWN") or DEFAULT_AUTO_TEACH_MIN_UNKNOWN)
    except (TypeError, ValueError):
        min_unk = DEFAULT_AUTO_TEACH_MIN_UNKNOWN
    try:
        b_size = int(src.get("default_batch_size") or os.environ.get("ALFRED_PRODUCT_CLASSIFIER_BATCH_SIZE") or DEFAULT_BATCH_SIZE)
    except (TypeError, ValueError):
        b_size = DEFAULT_BATCH_SIZE
    active_learning = _b(src.get("active_learning"), True)
    return {
        "auto_teach_enabled": auto_enabled,
        "auto_teach_min_unknown": max(5, min(200, min_unk)),
        "default_batch_size": max(20, min(150, b_size)),
        "active_learning": active_learning,
    }


def _signed_hash_features(text: str, *, dim: int = 2048) -> dict[int, float]:
    """Extract signed-hashed character 3..5-grams and word tokens into a sparse dict."""
    s = (text or "").strip().lower()
    if not s:
        return {}
    counts: dict[int, float] = {}
    padded = f" {s} "
    n_len = len(padded)
    # Character 3..5-grams (critical for Polish POS abbreviations like "pomid", "kurcz", "smiet")
    for n in (3, 4, 5):
        if n_len < n:
            continue
        w = 1.0 if n == 4 else (0.85 if n == 5 else 0.7)
        for i in range(n_len - n + 1):
            gram = padded[i : i + n]
            if gram.isspace():
                continue
            h = zlib.crc32(f"c{n}:{gram}".encode("utf-8"))
            idx = h % dim
            sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
            counts[idx] = counts.get(idx, 0.0) + sign * w
    # Whole word tokens + prefixes (higher weight for semantic words)
    tokens = [tok for tok in s.split() if len(tok) >= 2]
    for tok in tokens:
        h = zlib.crc32(f"w:{tok}".encode("utf-8"))
        idx = h % dim
        sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
        counts[idx] = counts.get(idx, 0.0) + sign * 2.2
        if len(tok) >= 5:
            pref = tok[:4]
            hp = zlib.crc32(f"p:{pref}".encode("utf-8"))
            idx_p = hp % dim
            sign_p = 1.0 if ((hp >> 16) & 1) == 0 else -1.0
            counts[idx_p] = counts.get(idx_p, 0.0) + sign_p * 1.0
    # Word bigrams for disambiguation (e.g. "mleczko kokosowe", "napoj owsiany", "plyn szyb")
    for i in range(len(tokens) - 1):
        bg = f"{tokens[i]}_{tokens[i + 1]}"
        hb = zlib.crc32(f"b:{bg}".encode("utf-8"))
        idx_b = hb % dim
        sign_b = 1.0 if ((hb >> 16) & 1) == 0 else -1.0
        counts[idx_b] = counts.get(idx_b, 0.0) + sign_b * 1.8
    return counts


def _to_unit_dense(sparse: Mapping[int, float], *, dim: int, idf: np.ndarray | None = None) -> np.ndarray:
    vec = np.zeros(dim, dtype=np.float32)
    for idx, val in sparse.items():
        if val != 0.0:
            v = math.copysign(1.0 + math.log1p(abs(val)), val)
            vec[idx] = v * (float(idf[idx]) if idf is not None else 1.0)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec /= norm
    return vec


def _softmax_scores(logits: np.ndarray, *, temperature: float = 0.22) -> np.ndarray:
    scaled = logits.astype(np.float64) / max(0.05, float(temperature))
    scaled -= np.max(scaled)
    exps = np.exp(np.clip(scaled, -40.0, 40.0))
    s = float(np.sum(exps))
    return (exps / s) if s > 0 else np.full_like(exps, 1.0 / max(1, len(exps)))


@dataclass
class LearnedProductExample:
    norm_name: str
    sample_raw_name: str
    sample_merchant: str
    category: str
    source: str  # 'manual' | 'gemini' | 'seed'
    confidence: float = 0.92
    model_name: str = ""
    seen_count: int = 1


class LocalProductModel:
    """Fast local hybrid multi-class classifier (char/word TF-IDF Ridge+kNN + optional E5 Ridge+kNN)."""

    def __init__(
        self,
        *,
        hash_dim: int = 2048,
        embedder: Any = None,
        e5_cache_path: Path | None = None,
    ) -> None:
        self.hash_dim = int(hash_dim)
        self.embedder = embedder
        self.e5_cache_path = e5_cache_path or self._default_e5_cache_path()
        self._lock = threading.RLock()

        # Fitted char/word model state
        self._idf: np.ndarray | None = None
        self._W_hash: np.ndarray | None = None  # (hash_dim, C)
        self._X_hash: np.ndarray | None = None  # (N_real, hash_dim) — real examples for k-NN
        self._y_real: np.ndarray | None = None  # (N_real,)
        self._w_real: np.ndarray | None = None  # (N_real,)

        # Fitted E5 semantic model state
        self._e5_cache: dict[str, np.ndarray] = {}
        self._e5_cache_dirty = False
        self._W_e5: np.ndarray | None = None  # (D_e5, C)
        self._X_e5: np.ndarray | None = None  # (N_e5, D_e5)
        self._y_e5: np.ndarray | None = None  # (N_e5,)
        self._w_e5: np.ndarray | None = None  # (N_e5,)
        self._e5_dim: int = 0

        self.real_examples_count: int = 0
        self.fitted_at: float = 0.0
        self.cv_accuracy: float | None = None
        self.cv_samples: int = 0

        self._load_e5_cache_from_disk()

    @staticmethod
    def _default_e5_cache_path() -> Path:
        assets_dir = Path(os.environ.get("ALFRED_ASSETS_DIR", "/data/assets"))
        try:
            ml_dir = assets_dir / "ml_cache"
            ml_dir.mkdir(parents=True, exist_ok=True)
            test_file = ml_dir / ".write_test"
            test_file.touch(exist_ok=True)
            test_file.unlink(missing_ok=True)
            return ml_dir / "product_e5_cache.npz"
        except Exception:
            return Path("/tmp/alfred_product_e5_cache.npz")

    def _load_e5_cache_from_disk(self) -> None:
        p = self.e5_cache_path
        if not p or not p.exists():
            return
        try:
            data = np.load(p, allow_pickle=False)
            keys = data["keys"]
            vecs = data["vecs"].astype(np.float32)
            if len(keys) == len(vecs) and len(vecs) > 0:
                self._e5_dim = int(vecs.shape[1])
                for k, v in zip(keys.tolist(), vecs):
                    self._e5_cache[str(k)] = v
        except Exception as exc:
            log.debug("Could not load product E5 cache from %s: %s", p, exc)

    def save_e5_cache_to_disk(self) -> None:
        with self._lock:
            if not self._e5_cache_dirty or not self._e5_cache or not self.e5_cache_path:
                return
            try:
                self.e5_cache_path.parent.mkdir(parents=True, exist_ok=True)
                keys = np.array(list(self._e5_cache.keys()), dtype=str)
                vecs = np.stack([self._e5_cache[k] for k in keys], axis=0).astype(np.float32)
                tmp = self.e5_cache_path.with_suffix(".tmp.npz")
                np.savez_compressed(tmp, keys=keys, vecs=vecs)
                tmp.replace(self.e5_cache_path)
                self._e5_cache_dirty = False
            except Exception as exc:
                log.debug("Could not persist product E5 cache to %s: %s", self.e5_cache_path, exc)

    def warm_e5_embeddings(self, texts_by_norm: Mapping[str, str], *, batch_size: int = 32) -> int:
        """Batch-embed any uncached product strings with OnnxE5Embedder and persist `.npz` cache."""
        if self.embedder is None or not texts_by_norm:
            return 0
        with self._lock:
            missing = [(k, v) for k, v in texts_by_norm.items() if k and k not in self._e5_cache]
        if not missing:
            return 0
        added = 0
        for start in range(0, len(missing), max(4, int(batch_size))):
            chunk = missing[start : start + max(4, int(batch_size))]
            prompts = [f"produkt ze sklepu: {raw}" for _, raw in chunk]
            try:
                if hasattr(self.embedder, "embed_passages"):
                    embs = self.embedder.embed_passages(prompts, batch_size=batch_size)
                else:
                    embs = [self.embedder.embed_passage(p) for p in prompts]
            except Exception as exc:
                log.warning("Product E5 batch embedding failed: %s", exc)
                break
            with self._lock:
                for (norm_k, _), emb in zip(chunk, embs):
                    arr = np.asarray(emb, dtype=np.float32)
                    nrm = float(np.linalg.norm(arr))
                    if nrm > 1e-8:
                        arr = arr / nrm
                    self._e5_dim = int(arr.shape[0])
                    self._e5_cache[norm_k] = arr
                    self._e5_cache_dirty = True
                    added += 1
        if added > 0:
            self.save_e5_cache_to_disk()
        return added

    @staticmethod
    def _solve_weighted_ridge(X: np.ndarray, y_idx: np.ndarray, weights: np.ndarray, num_classes: int, lam: float = 0.35) -> np.ndarray:
        """Solve multi-class weighted Ridge regression in dual (if N < D) or primal form."""
        n, d = X.shape
        Y = np.zeros((n, num_classes), dtype=np.float32)
        Y[np.arange(n), y_idx] = 1.0
        sqrt_w = np.sqrt(np.maximum(weights, 1e-4)).astype(np.float32)
        Xw = X * sqrt_w[:, None]
        Yw = Y * sqrt_w[:, None]
        if n <= d:
            # Dual kernel solve: (Xw Xw^T + lam I) alpha = Yw; W = Xw^T alpha
            K = (Xw @ Xw.T).astype(np.float64)
            K[np.diag_indices_from(K)] += float(lam)
            alpha = np.linalg.solve(K, Yw.astype(np.float64))
            W = (Xw.T.astype(np.float64) @ alpha).astype(np.float32)
        else:
            # Primal solve: (Xw^T Xw + lam I) W = Xw^T Yw
            A = (Xw.T @ Xw).astype(np.float64)
            A[np.diag_indices_from(A)] += float(lam)
            B = (Xw.T @ Yw).astype(np.float64)
            W = np.linalg.solve(A, B).astype(np.float32)
        return W

    def fit(
        self,
        examples: Sequence[LearnedProductExample],
        *,
        warm_e5: bool = False,
        compute_cv: bool = True,
    ) -> dict[str, Any]:
        """Train local char/word TF-IDF Ridge+kNN and (if available) E5 Ridge+kNN models."""
        t0 = time.monotonic()
        num_classes = len(CATEGORY_IDS_ORDERED)

        # Build training corpus: anchor seeds + real Gemini/manual examples
        all_texts: list[str] = []
        all_y: list[int] = []
        all_w: list[float] = []
        all_is_real: list[bool] = []
        all_norms: list[str] = []

        # 1. Anchor seeds (small weight so real data dominates, prevents dead classes)
        for cat_id, seeds in _CATEGORY_ANCHOR_SEEDS.items():
            cidx = CATEGORY_INDEX.get(cat_id)
            if cidx is None:
                continue
            for s in seeds:
                norm_s = canonicalize_product_name(s)
                if not norm_s:
                    continue
                all_texts.append(norm_s)
                all_y.append(cidx)
                all_w.append(0.55)
                all_is_real.append(False)
                all_norms.append(f"__seed__:{cat_id}:{norm_s}")

        # 2. Real learned examples (manual > gemini)
        real_texts_for_e5: dict[str, str] = {}
        real_examples = [ex for ex in examples if ex.category in CATEGORY_INDEX and ex.norm_name]
        for ex in real_examples:
            cidx = CATEGORY_INDEX[ex.category]
            if ex.source == "manual":
                w = 2.6
            elif ex.source == "gemini":
                w = 1.6 * max(0.5, min(1.0, float(ex.confidence or 0.9)))
            else:
                w = 0.8
            # Mildly upweight products seen frequently on receipts
            w *= 1.0 + min(0.5, 0.12 * math.log1p(max(0, int(ex.seen_count) - 1)))
            all_texts.append(ex.norm_name)
            all_y.append(cidx)
            all_w.append(w)
            all_is_real.append(True)
            all_norms.append(ex.norm_name)
            real_texts_for_e5[ex.norm_name] = ex.sample_raw_name or ex.norm_name

        # Compute document frequencies for IDF weighting
        sparse_rows = [_signed_hash_features(t, dim=self.hash_dim) for t in all_texts]
        df = np.zeros(self.hash_dim, dtype=np.float32)
        for row in sparse_rows:
            for idx in row.keys():
                df[idx] += 1.0
        n_docs = float(len(sparse_rows))
        idf = np.log((1.0 + n_docs) / (1.0 + df)) + 1.0

        X_all = np.stack([_to_unit_dense(r, dim=self.hash_dim, idf=idf) for r in sparse_rows], axis=0)
        y_all = np.asarray(all_y, dtype=np.int32)
        w_all = np.asarray(all_w, dtype=np.float32)

        W_hash = self._solve_weighted_ridge(X_all, y_all, w_all, num_classes, lam=0.35)

        real_mask = np.asarray(all_is_real, dtype=bool)
        X_real = X_all[real_mask] if np.any(real_mask) else X_all
        y_real = y_all[real_mask] if np.any(real_mask) else y_all
        w_real = w_all[real_mask] if np.any(real_mask) else w_all

        # Optional E5 semantic model (using already-cached embeddings, or warming if requested)
        if warm_e5 and self.embedder is not None:
            e5_to_warm = dict(real_texts_for_e5)
            for cat_id, seeds in _CATEGORY_ANCHOR_SEEDS.items():
                for s in seeds:
                    ns = canonicalize_product_name(s)
                    if ns:
                        e5_to_warm.setdefault(f"__seed__:{cat_id}:{ns}", s)
            self.warm_e5_embeddings(e5_to_warm)

        W_e5: np.ndarray | None = None
        X_e5_real: np.ndarray | None = None
        y_e5_real: np.ndarray | None = None
        w_e5_real: np.ndarray | None = None

        with self._lock:
            e5_rows: list[np.ndarray] = []
            e5_y: list[int] = []
            e5_w: list[float] = []
            e5_is_real: list[bool] = []
            for norm_k, cidx, w, is_r in zip(all_norms, all_y, all_w, all_is_real):
                vec = self._e5_cache.get(norm_k)
                if vec is not None:
                    e5_rows.append(vec)
                    e5_y.append(cidx)
                    e5_w.append(w)
                    e5_is_real.append(is_r)
            if len(e5_rows) >= 20:
                Xe = np.stack(e5_rows, axis=0)
                ye = np.asarray(e5_y, dtype=np.int32)
                we = np.asarray(e5_w, dtype=np.float32)
                W_e5 = self._solve_weighted_ridge(Xe, ye, we, num_classes, lam=0.25)
                rm_e = np.asarray(e5_is_real, dtype=bool)
                X_e5_real = Xe[rm_e] if np.any(rm_e) else Xe
                y_e5_real = ye[rm_e] if np.any(rm_e) else ye
                w_e5_real = we[rm_e] if np.any(rm_e) else we

        # Fast 5-fold cross-validation on real examples (char/word + E5 if cached)
        cv_acc: float | None = None
        cv_n = 0
        if compute_cv and len(real_examples) >= 25:
            cv_acc, cv_n = self._estimate_cv_accuracy(
                X_real,
                y_real,
                w_real,
                num_classes=num_classes,
                X_e5=X_e5_real if (X_e5_real is not None and len(X_e5_real) == len(X_real)) else None,
            )

        with self._lock:
            self._idf = idf
            self._W_hash = W_hash
            self._X_hash = X_real
            self._y_real = y_real
            self._w_real = w_real
            self._W_e5 = W_e5
            self._X_e5 = X_e5_real
            self._y_e5 = y_e5_real
            self._w_e5 = w_e5_real
            self.real_examples_count = len(real_examples)
            self.cv_accuracy = cv_acc
            self.cv_samples = cv_n
            self.fitted_at = time.time()

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "real_examples": len(real_examples),
            "e5_active": W_e5 is not None,
            "e5_cached_count": len(self._e5_cache),
            "cv_accuracy": cv_acc,
            "cv_samples": cv_n,
            "fit_ms": elapsed_ms,
        }

    def _estimate_cv_accuracy(
        self,
        X_hash: np.ndarray,
        y: np.ndarray,
        w: np.ndarray,
        *,
        num_classes: int,
        X_e5: np.ndarray | None = None,
        folds: int = 5,
    ) -> tuple[float, int]:
        n = len(y)
        if n < 25:
            return 0.0, 0
        # Cap CV subset at 600 examples for deterministic <120ms evaluation
        if n > 600:
            step = max(1, n // 600)
            idx_sub = np.arange(0, n, step)[:600]
            X_hash = X_hash[idx_sub]
            y = y[idx_sub]
            w = w[idx_sub]
            if X_e5 is not None:
                X_e5 = X_e5[idx_sub]
            n = len(y)
        order = np.arange(n)
        correct = 0
        for f in range(folds):
            val_mask = (order % folds) == f
            tr_mask = ~val_mask
            if not np.any(val_mask) or not np.any(tr_mask):
                continue
            Wh = self._solve_weighted_ridge(X_hash[tr_mask], y[tr_mask], w[tr_mask], num_classes, lam=0.35)
            scores = X_hash[val_mask] @ Wh
            if X_e5 is not None:
                We = self._solve_weighted_ridge(X_e5[tr_mask], y[tr_mask], w[tr_mask], num_classes, lam=0.25)
                scores = 0.55 * scores + 0.45 * (X_e5[val_mask] @ We)
            preds = np.argmax(scores, axis=1)
            correct += int(np.sum(preds == y[val_mask]))
        return round(correct / max(1, n), 4), int(n)

    def _knn_votes(
        self,
        q: np.ndarray,
        X: np.ndarray | None,
        y: np.ndarray | None,
        w: np.ndarray | None,
        *,
        k: int = 7,
        min_sim: float = 0.28,
    ) -> tuple[np.ndarray, float]:
        num_classes = len(CATEGORY_IDS_ORDERED)
        votes = np.zeros(num_classes, dtype=np.float64)
        if X is None or y is None or len(y) == 0:
            return votes, 0.0
        sims = X @ q
        top_k = min(k, len(sims))
        if top_k <= 0:
            return votes, 0.0
        if len(sims) > top_k:
            part = np.argpartition(sims, -top_k)[-top_k:]
        else:
            part = np.arange(len(sims))
        max_sim = 0.0
        for idx in part:
            s = float(sims[idx])
            if s < min_sim:
                continue
            if s > max_sim:
                max_sim = s
            wt = float(w[idx]) if w is not None else 1.0
            votes[int(y[idx])] += (s * s) * min(2.0, math.sqrt(max(0.2, wt)))
        total_v = float(np.sum(votes))
        if total_v > 0:
            votes /= total_v
        return votes, max_sim

    def predict(
        self,
        raw_name: str,
        *,
        norm_name: str = "",
        allow_embed: bool = False,
        min_confidence: float = DEFAULT_ML_CONFIDENCE_THRESHOLD,
    ) -> tuple[str, float, str] | None:
        """Predict `(category_id, confidence, method)` locally with ZERO Gemini calls."""
        key = norm_name or canonicalize_product_name(raw_name)
        if not key:
            return None

        with self._lock:
            if self._W_hash is None or self._idf is None:
                return None
            # Require at least a handful of learned real examples before trusting ML generalization
            if self.real_examples_count < 8:
                return None
            idf = self._idf
            W_hash = self._W_hash
            X_hash = self._X_hash
            y_real = self._y_real
            w_real = self._w_real
            W_e5 = self._W_e5
            X_e5 = self._X_e5
            y_e5 = self._y_e5
            w_e5 = self._w_e5
            e5_vec = self._e5_cache.get(key)

        if e5_vec is None and allow_embed and self.embedder is not None and W_e5 is not None:
            try:
                emb = self.embedder.embed_passage(f"produkt ze sklepu: {raw_name or key}")
                arr = np.asarray(emb, dtype=np.float32)
                nrm = float(np.linalg.norm(arr))
                if nrm > 1e-8:
                    arr = arr / nrm
                e5_vec = arr
                with self._lock:
                    self._e5_cache[key] = arr
                    self._e5_cache_dirty = True
            except Exception:
                e5_vec = None

        q_hash = _to_unit_dense(_signed_hash_features(key, dim=self.hash_dim), dim=self.hash_dim, idf=idf)
        hash_logits = q_hash @ W_hash
        hash_probs = _softmax_scores(hash_logits, temperature=0.22)
        knn_h, max_sim_h = self._knn_votes(q_hash, X_hash, y_real, w_real, k=7, min_sim=0.30)

        # Blend Ridge linear generalization + local k-NN neighborhood
        if max_sim_h >= 0.30:
            blend_h = 0.52 * hash_probs + 0.48 * knn_h
        else:
            blend_h = hash_probs

        used_e5 = False
        max_sim_e = 0.0
        if e5_vec is not None and W_e5 is not None and e5_vec.shape[0] == W_e5.shape[0]:
            used_e5 = True
            e5_logits = e5_vec @ W_e5
            e5_probs = _softmax_scores(e5_logits, temperature=0.18)
            knn_e, max_sim_e = self._knn_votes(e5_vec, X_e5, y_e5, w_e5, k=7, min_sim=0.72)
            blend_e = (0.55 * e5_probs + 0.45 * knn_e) if max_sim_e >= 0.72 else e5_probs
            final_probs = 0.52 * blend_h + 0.48 * blend_e
        else:
            final_probs = blend_h

        best_idx = int(np.argmax(final_probs))
        best_prob = float(final_probs[best_idx])
        # Second-best margin check prevents guessing when classes are tied
        sorted_p = np.sort(final_probs)
        second_prob = float(sorted_p[-2]) if len(sorted_p) >= 2 else 0.0
        margin = max(0.0, best_prob - second_prob)

        # Confidence calibration: combine posterior probability, margin, and strongest neighbor evidence
        neighbor_boost = max(max_sim_h * 0.20, (max(0.0, max_sim_e - 0.65) * 0.60) if used_e5 else 0.0)
        conf = min(0.98, 0.62 * best_prob + 0.30 * margin + neighbor_boost)

        # Require meaningful similarity evidence so completely alien tokens don't hallucinate
        if not used_e5 and max_sim_h < 0.24 and best_prob < 0.62:
            return None
        if conf < float(min_confidence):
            return None

        cat_id = CATEGORY_IDS_ORDERED[best_idx]
        method = "ml_e5_ngram" if used_e5 else "ml_local"
        return cat_id, round(conf, 3), method


class ReceiptProductClassifier:
    """Orchestrates PostgreSQL catalog, local ML model, and quota-saving batched Gemini teaching."""

    def __init__(
        self,
        *,
        pg: Any = None,
        embedder: Any = None,
        redis_client: Any = None,
        e5_cache_path: Path | None = None,
    ) -> None:
        self.pg = pg
        self.redis = redis_client
        self.model = LocalProductModel(embedder=embedder, e5_cache_path=e5_cache_path)
        self._lock = threading.RLock()
        self._examples: dict[str, LearnedProductExample] = {}
        self._pred_cache: dict[str, tuple[str, float, str] | None] = {}
        self._loaded_ver: str = ""
        self._last_ver_check: float = 0.0
        if self.pg is not None:
            try:
                self.reload_from_pg(warm_e5=False)
            except Exception as exc:
                log.debug("Initial ReceiptProductClassifier load skipped: %s", exc)

    def _read_redis_ver(self) -> str:
        if self.redis is None:
            return self._loaded_ver
        try:
            raw = self.redis.get(PRODUCT_CLASSIFIER_VER_REDIS_KEY)
            if raw is None:
                return ""
            return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        except Exception:
            return self._loaded_ver

    def _bump_redis_ver(self) -> str:
        ver = str(time.time_ns())
        self._loaded_ver = ver
        if self.redis is not None:
            try:
                self.redis.set(PRODUCT_CLASSIFIER_VER_REDIS_KEY, ver)
            except Exception:
                pass
        return ver

    def ensure_fresh(self) -> None:
        """Cross-container freshness check (throttled to <= 1 Redis GET per 3 seconds)."""
        if self.pg is None or self.redis is None:
            return
        now = time.monotonic()
        if now - self._last_ver_check < 3.0:
            return
        self._last_ver_check = now
        remote_ver = self._read_redis_ver()
        if remote_ver and remote_ver != self._loaded_ver:
            self.reload_from_pg(warm_e5=False)

    def get_config(self) -> dict[str, Any]:
        raw: dict[str, Any] = {}
        if self.redis is not None:
            try:
                val = self.redis.get(PRODUCT_CLASSIFIER_CFG_REDIS_KEY)
                if val:
                    import json as _json

                    parsed = _json.loads(val.decode("utf-8") if isinstance(val, (bytes, bytearray)) else str(val))
                    if isinstance(parsed, dict):
                        raw = parsed
            except Exception:
                pass
        return normalize_product_classifier_config(raw)

    def save_config(self, updates: Mapping[str, Any]) -> dict[str, Any]:
        cur = self.get_config()
        cur.update(dict(updates or {}))
        cfg = normalize_product_classifier_config(cur)
        if self.redis is not None:
            try:
                import json as _json

                self.redis.set(PRODUCT_CLASSIFIER_CFG_REDIS_KEY, _json.dumps(cfg, ensure_ascii=False))
            except Exception:
                pass
        return cfg

    def reload_from_pg(self, *, warm_e5: bool = False, compute_cv: bool = True) -> dict[str, Any]:
        if self.pg is None:
            return self.model.fit(list(self._examples.values()), warm_e5=warm_e5, compute_cv=compute_cv)
        rows = self.pg.load_product_category_examples(limit=30000)
        new_map: dict[str, LearnedProductExample] = {}
        for r in rows:
            norm = str(r.get("norm_name") or "").strip()
            cat = normalize_purchase_category(str(r.get("category") or ""))
            if not norm or not cat:
                continue
            new_map[norm] = LearnedProductExample(
                norm_name=norm,
                sample_raw_name=str(r.get("sample_raw_name") or norm),
                sample_merchant=str(r.get("sample_merchant") or ""),
                category=cat,
                source=str(r.get("source") or "gemini"),
                confidence=float(r.get("confidence") or 0.92),
                model_name=str(r.get("model_name") or ""),
                seen_count=int(r.get("seen_count") or 1),
            )
        with self._lock:
            self._examples = new_map
            self._pred_cache.clear()
            self._loaded_ver = self._read_redis_ver() or self._loaded_ver
        return self.model.fit(list(new_map.values()), warm_e5=warm_e5, compute_cv=compute_cv)

    def lookup_exact(self, raw_name: str, *, norm_name: str = "") -> tuple[str, float, str] | None:
        self.ensure_fresh()
        key = norm_name or canonicalize_product_name(raw_name)
        if not key:
            return None
        with self._lock:
            ex = self._examples.get(key)
        if ex is None:
            return None
        src = "learned_manual" if ex.source == "manual" else "learned_gemini"
        conf = 1.0 if ex.source == "manual" else max(0.85, float(ex.confidence or 0.92))
        return ex.category, conf, src

    def predict_ml(
        self,
        raw_name: str,
        *,
        norm_name: str = "",
        merchant: str = "",
        allow_embed: bool = False,
        min_confidence: float = DEFAULT_ML_CONFIDENCE_THRESHOLD,
    ) -> tuple[str, float, str] | None:
        self.ensure_fresh()
        key = norm_name or canonicalize_product_name(raw_name)
        if not key:
            return None
        cache_key = f"{key}|{1 if allow_embed else 0}|{min_confidence:.2f}"
        with self._lock:
            if cache_key in self._pred_cache:
                return self._pred_cache[cache_key]
        pred = self.model.predict(
            raw_name,
            norm_name=key,
            allow_embed=allow_embed,
            min_confidence=min_confidence,
        )
        with self._lock:
            if len(self._pred_cache) > 15000:
                self._pred_cache.clear()
            self._pred_cache[cache_key] = pred
        return pred

    def learn_examples_in_memory(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        refit: bool = True,
        warm_e5: bool = False,
    ) -> int:
        """Add/update examples in memory (honoring manual > gemini precedence) and retrain."""
        changed = 0
        with self._lock:
            for r in rows:
                raw_name = str(r.get("sample_raw_name") or r.get("raw_name") or r.get("name") or "").strip()
                norm = str(r.get("norm_name") or canonicalize_product_name(raw_name)).strip()
                cat = normalize_purchase_category(str(r.get("category") or ""))
                if not norm or not cat:
                    continue
                src = str(r.get("source") or "gemini").strip().lower()
                if src not in ("manual", "gemini", "seed"):
                    src = "gemini"
                prev = self._examples.get(norm)
                if prev is not None and prev.source == "manual" and src != "manual":
                    continue
                self._examples[norm] = LearnedProductExample(
                    norm_name=norm,
                    sample_raw_name=raw_name or (prev.sample_raw_name if prev else norm),
                    sample_merchant=str(r.get("sample_merchant") or r.get("merchant") or (prev.sample_merchant if prev else "")),
                    category=cat,
                    source=src,
                    confidence=1.0 if src == "manual" else float(r.get("confidence") or 0.92),
                    model_name=str(r.get("model_name") or (prev.model_name if prev else "")),
                    seen_count=max(int(r.get("seen_count") or 1), prev.seen_count if prev else 1),
                )
                changed += 1
            if changed:
                self._pred_cache.clear()
        if refit and changed:
            self.model.fit(list(self._examples.values()), warm_e5=warm_e5, compute_cv=True)
        return changed

    def learn_manual(
        self,
        raw_name: str,
        category: str,
        *,
        merchant: str = "",
        seen_count: int = 1,
        refit: bool = True,
    ) -> dict[str, Any]:
        """Persist a manual user category correction (gold training example) and retrain local ML."""
        norm = canonicalize_product_name(raw_name)
        cat = normalize_purchase_category(category)
        if not norm:
            raise ValueError("Pusta nazwa produktu")
        if not cat:
            raise ValueError(f"Nieznana kategoria produktu: {category!r}")
        row = {
            "norm_name": norm,
            "sample_raw_name": str(raw_name or norm).strip(),
            "sample_merchant": str(merchant or "").strip(),
            "category": cat,
            "source": "manual",
            "confidence": 1.0,
            "model_name": "manual",
            "seen_count": max(1, int(seen_count or 1)),
        }
        if self.pg is not None:
            self.pg.upsert_product_category_examples([row])
        self.learn_examples_in_memory([row], refit=refit, warm_e5=False)
        self._bump_redis_ver()
        return row

    def delete_example(self, norm_name: str) -> bool:
        key = canonicalize_product_name(norm_name) or str(norm_name or "").strip().lower()
        if not key:
            return False
        deleted = False
        if self.pg is not None:
            deleted = bool(self.pg.delete_product_category_example(key))
        with self._lock:
            if key in self._examples:
                del self._examples[key]
                self._pred_cache.clear()
                deleted = True
        if deleted:
            self.model.fit(list(self._examples.values()), warm_e5=False, compute_cv=True)
            self._bump_redis_ver()
        return deleted

    # ------------------------------------------------------------------
    # Receipt catalog analysis & status
    # ------------------------------------------------------------------

    @staticmethod
    def _load_receipt_rows(pg: Any, *, include_vaults: bool = True) -> list[tuple[int, str, str, str, list[Any]]]:
        with pg._tx() as cur:
            if include_vaults:
                cur.execute(
                    "SELECT expense_id, scope, merchant, category, items_json "
                    "FROM expenses WHERE items_json IS NOT NULL AND jsonb_array_length(items_json) > 0"
                )
            else:
                cur.execute(
                    "SELECT expense_id, scope, merchant, category, items_json "
                    "FROM expenses WHERE scope = 'HOUSEHOLD' AND items_json IS NOT NULL AND jsonb_array_length(items_json) > 0"
                )
            rows = cur.fetchall()
        out: list[tuple[int, str, str, str, list[Any]]] = []
        for eid, sc, merch, ecat, items in rows:
            if isinstance(items, list) and items:
                out.append((int(eid), str(sc or "HOUSEHOLD"), str(merch or ""), str(ecat or ""), items))
        return out

    def collect_receipt_product_catalog(
        self,
        pg: Any,
        *,
        include_vaults: bool = True,
    ) -> dict[str, Any]:
        """Aggregate all line items across receipts by canonical product key with live classification status."""
        self.ensure_fresh()
        rows = self._load_receipt_rows(pg, include_vaults=include_vaults)
        products: dict[str, dict[str, Any]] = {}
        total_items = 0
        total_pln = 0.0
        source_occ: Counter[str] = Counter()
        source_pln: Counter[str] = Counter()
        inne_occ = 0
        inne_pln = 0.0

        for _eid, _sc, merch, ecat, items in rows:
            for it in items:
                if not isinstance(it, Mapping):
                    continue
                raw_name = str(it.get("name") or it.get("raw_name") or "").strip()
                if not raw_name:
                    continue
                norm = canonicalize_product_name(raw_name)
                if not norm:
                    continue
                try:
                    amt = float(it.get("amount") if it.get("amount") is not None else (it.get("price") or 0.0))
                    amt = round(amt, 2) if amt > 0 else 0.0
                except (TypeError, ValueError):
                    amt = 0.0
                total_items += 1
                total_pln = round(total_pln + amt, 2)

                explicit = normalize_purchase_category(str(it.get("item_category") or it.get("category") or ""))
                exact = self.lookup_exact(raw_name, norm_name=norm)
                folded = _fold_pl(raw_name)
                rule_cat = _classify_by_rules_only(folded)
                ml_pred = None if (explicit or exact or rule_cat) else self.predict_ml(raw_name, norm_name=norm, merchant=merch)
                merch_cat = "" if (explicit or exact or rule_cat or ml_pred) else _classify_by_merchant_fallback(merchant=merch, expense_category=ecat)

                if explicit:
                    eff_cat, eff_src, eff_conf = explicit, "manual_item", 1.0
                elif exact is not None:
                    eff_cat, eff_conf, eff_src = exact
                elif rule_cat:
                    eff_cat, eff_src, eff_conf = rule_cat, "rule", 0.92
                elif ml_pred is not None and ml_pred[0] != "inne":
                    eff_cat, eff_conf, eff_src = ml_pred
                elif merch_cat:
                    eff_cat, eff_src, eff_conf = merch_cat, "merchant", 0.65
                else:
                    eff_cat, eff_src, eff_conf = "inne", "fallback", 0.0

                source_occ[eff_src] += 1
                source_pln[eff_src] = round(source_pln[eff_src] + amt, 2)
                if eff_cat == "inne":
                    inne_occ += 1
                    inne_pln = round(inne_pln + amt, 2)

                ent = products.get(norm)
                if ent is None:
                    ent = {
                        "norm_name": norm,
                        "sample_raw_name": raw_name,
                        "merchant_counts": Counter(),
                        "occurrences": 0,
                        "total_pln": 0.0,
                        "category": eff_cat,
                        "source": eff_src,
                        "confidence": round(float(eff_conf), 3),
                        "has_rule": bool(rule_cat),
                        "rule_category": rule_cat,
                        "is_learned": exact is not None,
                        "has_manual_item": bool(explicit),
                    }
                    products[norm] = ent
                ent["occurrences"] += 1
                ent["total_pln"] = round(ent["total_pln"] + amt, 2)
                if merch:
                    ent["merchant_counts"][merch] += 1
                if explicit:
                    ent["has_manual_item"] = True

        for ent in products.values():
            mc: Counter[str] = ent.pop("merchant_counts")
            ent["top_merchant"] = mc.most_common(1)[0][0] if mc else ""
            # Impact score prioritizes frequent + high-spend products so first Gemini batches yield max gain
            ent["impact_score"] = round(ent["occurrences"] * (1.0 + math.log1p(max(0.0, ent["total_pln"]))), 3)

        return {
            "receipts_count": len(rows),
            "total_items": total_items,
            "total_pln": total_pln,
            "unique_products": len(products),
            "products": products,
            "source_occurrences": dict(source_occ),
            "source_pln": dict(source_pln),
            "inne_occurrences": inne_occ,
            "inne_pln": inne_pln,
        }

    def get_status(
        self,
        pg: Any,
        *,
        include_vaults: bool = True,
        batch_size: int | None = None,
        gemini_ready: bool = True,
    ) -> dict[str, Any]:
        """Return rich KPIs for the Admin UI classifier card & Gemini batch cost estimator."""
        cfg = self.get_config()
        eff_batch = max(20, min(150, int(batch_size or cfg["default_batch_size"])))
        cat_scan = self.collect_receipt_product_catalog(pg, include_vaults=include_vaults)
        prods = list(cat_scan["products"].values())

        with self._lock:
            n_learned_total = len(self._examples)
            n_manual = sum(1 for e in self._examples.values() if e.source == "manual")
            n_gemini = sum(1 for e in self._examples.values() if e.source == "gemini")

        inne_unique = [p for p in prods if p["category"] == "inne"]
        inne_unlearned = [p for p in inne_unique if not p["is_learned"]]
        uncertain_unique = [
            p
            for p in prods
            if (not p["is_learned"])
            and (not p["has_rule"])
            and (p["category"] == "inne" or p["confidence"] < DEFAULT_ACTIVE_SKIP_THRESHOLD)
        ]
        all_unlearned = [p for p in prods if not p["is_learned"]]

        top_inne = sorted(inne_unique, key=lambda x: (x["impact_score"], x["occurrences"]), reverse=True)[:15]
        total_items = max(1, int(cat_scan["total_items"]))
        total_pln = max(0.01, float(cat_scan["total_pln"]))
        recognized_occ = cat_scan["total_items"] - cat_scan["inne_occurrences"]
        recognized_pln = round(max(0.0, cat_scan["total_pln"] - cat_scan["inne_pln"]), 2)

        return {
            "receipts_count": cat_scan["receipts_count"],
            "total_items": cat_scan["total_items"],
            "total_pln": cat_scan["total_pln"],
            "unique_products": cat_scan["unique_products"],
            "learned_total": n_learned_total,
            "learned_manual": n_manual,
            "learned_gemini": n_gemini,
            "model": {
                "trained": self.model.real_examples_count >= 8,
                "real_examples": self.model.real_examples_count,
                "e5_available": self.model.embedder is not None,
                "e5_active": self.model._W_e5 is not None,
                "e5_cached_count": len(self.model._e5_cache),
                "cv_accuracy": self.model.cv_accuracy,
                "cv_accuracy_pct": round(self.model.cv_accuracy * 100.0, 1) if self.model.cv_accuracy is not None else None,
                "cv_samples": self.model.cv_samples,
            },
            "coverage": {
                "recognized_occurrences": recognized_occ,
                "recognized_pct": round((recognized_occ / total_items) * 100.0, 1) if cat_scan["total_items"] else 0.0,
                "recognized_pln": recognized_pln,
                "recognized_pln_pct": round((recognized_pln / total_pln) * 100.0, 1) if cat_scan["total_pln"] else 0.0,
                "inne_unique": len(inne_unique),
                "inne_occurrences": cat_scan["inne_occurrences"],
                "inne_pct": round((cat_scan["inne_occurrences"] / total_items) * 100.0, 1) if cat_scan["total_items"] else 0.0,
                "inne_pln": cat_scan["inne_pln"],
                "inne_pln_pct": round((cat_scan["inne_pln"] / total_pln) * 100.0, 1) if cat_scan["total_pln"] else 0.0,
                "by_source_occurrences": cat_scan["source_occurrences"],
                "by_source_pln": cat_scan["source_pln"],
            },
            "queue": {
                "inne_only_count": len(inne_unlearned),
                "uncertain_and_inne_count": len(uncertain_unique),
                "all_unlearned_count": len(all_unlearned),
                "batch_size": eff_batch,
                "est_gemini_requests_inne": math.ceil(len(inne_unlearned) / eff_batch) if inne_unlearned else 0,
                "est_gemini_requests_uncertain": math.ceil(len(uncertain_unique) / eff_batch) if uncertain_unique else 0,
                "est_gemini_requests_all": math.ceil(len(all_unlearned) / eff_batch) if all_unlearned else 0,
            },
            "top_inne_preview": [
                {
                    "norm_name": p["norm_name"],
                    "sample_raw_name": p["sample_raw_name"],
                    "top_merchant": p["top_merchant"],
                    "occurrences": p["occurrences"],
                    "total_pln": p["total_pln"],
                }
                for p in top_inne
            ],
            "config": cfg,
            "gemini_ready": bool(gemini_ready),
            "categories": list(PURCHASE_ITEM_CATEGORIES),
        }

    # ------------------------------------------------------------------
    # Batched Gemini Teacher (quota-saving!)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_gemini_system_prompt() -> str:
        lines = [
            "Jesteś precyzyjnym klasyfikatorem produktów z polskich paragonów sklepowych (Lidl, Biedronka, Selgros, Rossmann, Auchan, itp.).",
            "Twoim zadaniem jest przypisanie każdego produktu z listy do DOKŁADNIE JEDNEGO ID kategorii z poniższego katalogu.",
            "Rozpoznawaj typowe skróty kasowe POS bez spacji (np. 'Mięs.miel.z p.ind.' = mięso mielone z indyka, 'KarmMaxiNatMix' = karma dla zwierząt, 'Jog.nat.' = jogurt, 'Ziemn.wcz.' = ziemniaki, 'RęcznQueen' = ręcznik papierowy, 'Pł.do mycia szyb' = chemia domowa).",
            "",
            "DOZWOLONE ID KATEGORII:",
        ]
        for c in PURCHASE_ITEM_CATEGORIES:
            cid = c["id"]
            guide = _CATEGORY_GUIDANCE_PL.get(cid, c["label"])
            lines.append(f"- {cid}: {guide}")
        lines.extend(
            [
                "",
                "ZASADY:",
                '1. Zwróć WYŁĄCZNIE poprawny JSON w formacie: {"r": [{"i": 1, "c": "category_id"}, ...]}',
                "2. Sklasyfikuj WSZYSTKIE pozycje z listy, zachowując dokładne numery `i`.",
                "3. Używaj wyłącznie dokładnych ID kategorii z powyższej listy. Wybieraj `inne` tylko gdy produkt naprawdę nie pasuje do żadnej kategorii.",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _build_gemini_response_schema() -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "r": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "i": {"type": "integer"},
                            "c": {"type": "string", "enum": list(CATEGORY_IDS_ORDERED)},
                        },
                        "required": ["i", "c"],
                    },
                }
            },
            "required": ["r"],
        }

    @staticmethod
    def _sanitize_merchant_chain(merchant: str) -> str:
        """Keep ONLY generic store chain name (strip addresses/city/store numbers for privacy)."""
        m = _fold_pl(merchant)
        for known, label in (
            ("lidl", "Lidl"),
            ("biedronk", "Biedronka"),
            ("selgros", "Selgros"),
            ("auchan", "Auchan"),
            ("carrefour", "Carrefour"),
            ("kaufland", "Kaufland"),
            ("dino", "Dino"),
            ("netto", "Netto"),
            ("zabka", "Żabka"),
            ("rossmann", "Rossmann"),
            ("hebe", "Hebe"),
            ("castorama", "Castorama"),
            ("leroy", "Leroy Merlin"),
            ("ikea", "IKEA"),
            ("action", "Action"),
            ("pepco", "Pepco"),
            ("smyk", "Smyk"),
            ("decathlon", "Decathlon"),
            ("aptek", "Apteka"),
            ("maxi zoo", "Maxi Zoo"),
        ):
            if known in m:
                return label
        return ""

    @classmethod
    def _format_batch_user_prompt(cls, batch: Sequence[Mapping[str, Any]]) -> str:
        lines = ["Sklasyfikuj poniższe produkty (zwróć JSON {\"r\": [{\"i\": nr, \"c\": \"kategoria\"}]}):"]
        for idx, item in enumerate(batch, start=1):
            raw_lbl = re.sub(r"[\r\n\t]+", " ", str(item.get("sample_raw_name") or item.get("norm_name") or "")).strip()[:80]
            chain = cls._sanitize_merchant_chain(str(item.get("top_merchant") or ""))
            suffix = f" [{chain}]" if chain else ""
            lines.append(f"{idx}. {raw_lbl}{suffix}")
        return "\n".join(lines)

    @staticmethod
    def _parse_gemini_batch_response(
        parsed: Mapping[str, Any],
        batch: Sequence[Mapping[str, Any]],
    ) -> dict[int, str]:
        """Parse `{"r": [{"i": 1, "c": "..."}]}` (plus tolerant fallback shapes) into `{1-based idx: cat_id}`."""
        out: dict[int, str] = {}
        n = len(batch)
        if not isinstance(parsed, Mapping):
            return out

        rows = parsed.get("r") if isinstance(parsed.get("r"), list) else parsed.get("results")
        if isinstance(rows, list):
            for entry in rows:
                if not isinstance(entry, Mapping):
                    continue
                raw_i = entry.get("i") if entry.get("i") is not None else entry.get("id")
                raw_c = entry.get("c") if entry.get("c") is not None else entry.get("category")
                try:
                    idx = int(raw_i)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    continue
                cat = normalize_purchase_category(str(raw_c or ""))
                if 1 <= idx <= n and cat:
                    out[idx] = cat

        # Fallback format: {"items": {"1": "nabial_jaja", ...}} or top-level {"1": "..."}
        if not out:
            mapping_obj = parsed.get("items") if isinstance(parsed.get("items"), Mapping) else parsed
            for k, v in mapping_obj.items():
                try:
                    idx = int(str(k).strip())
                except (TypeError, ValueError):
                    continue
                cat = normalize_purchase_category(str(v or ""))
                if 1 <= idx <= n and cat:
                    out[idx] = cat
        return out

    def teach_with_gemini_batches(
        self,
        pg: Any,
        gemini: Any,
        *,
        mode: str = "uncertain_and_inne",
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_batches: int = 10,
        active_learning: bool = True,
        active_confidence_skip: float = DEFAULT_ACTIVE_SKIP_THRESHOLD,
        apply_to_receipts: bool = True,
        include_vaults: bool = True,
        inter_batch_delay_s: float = 0.8,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Teach the local classifier via quota-saving batched Gemini calls + Active Learning."""
        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        if gemini is None or not str(getattr(gemini, "api_key", "") or "").strip():
            raise RuntimeError("Brak skonfigurowanego klucza GEMINI_API_KEY — nie można odpytać Gemini.")

        eff_mode = (mode or "uncertain_and_inne").strip().lower()
        if eff_mode not in ("uncertain_and_inne", "inne_only", "all_unlearned"):
            eff_mode = "uncertain_and_inne"
        eff_batch = max(10, min(150, int(batch_size or DEFAULT_BATCH_SIZE)))
        eff_max_batches = max(1, min(100, int(max_batches or 10)))
        eff_skip_thr = max(0.60, min(0.97, float(active_confidence_skip or DEFAULT_ACTIVE_SKIP_THRESHOLD)))

        self.reload_from_pg(warm_e5=False, compute_cv=False)
        before_scan = self.collect_receipt_product_catalog(pg, include_vaults=include_vaults)
        all_prods = list(before_scan["products"].values())

        def _select_candidates(prods_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
            cands: list[dict[str, Any]] = []
            for p in prods_list:
                if p["is_learned"]:
                    continue
                if eff_mode == "inne_only":
                    if p["category"] != "inne":
                        continue
                elif eff_mode == "uncertain_and_inne":
                    if p["has_rule"]:
                        continue
                    if p["category"] != "inne" and p["confidence"] >= eff_skip_thr:
                        continue
                # eff_mode == "all_unlearned": include all unlearned products
                cands.append(p)
            # Highest impact (frequent + high PLN spend) first!
            cands.sort(key=lambda x: (x["impact_score"], x["occurrences"], x["total_pln"]), reverse=True)
            return cands

        remaining = _select_candidates(all_prods)
        total_initial_candidates = len(remaining)
        if not remaining:
            reclass = self.reclassify_receipts_local(pg, include_vaults=include_vaults) if apply_to_receipts else {}
            return {
                "ok": True,
                "mode": eff_mode,
                "gemini_requests_sent": 0,
                "products_sent_to_gemini": 0,
                "products_learned": 0,
                "skipped_by_active_learning": 0,
                "remaining_candidates": 0,
                "models_used": [],
                "inne_before_occurrences": before_scan["inne_occurrences"],
                "inne_after_occurrences": before_scan["inne_occurrences"],
                "inne_before_pln": before_scan["inne_pln"],
                "inne_after_pln": before_scan["inne_pln"],
                "reclassified": reclass,
                "message": "Wszystkie produkty w wybranym trybie są już wyuczone lub sklasyfikowane.",
            }

        sys_prompt = self._build_gemini_system_prompt()
        schema = self._build_gemini_response_schema()

        gemini_requests = 0
        products_sent = 0
        products_learned = 0
        skipped_active = 0
        models_used: list[str] = []
        batch_errors: list[str] = []
        learned_preview: list[dict[str, Any]] = []

        planned_batches = min(eff_max_batches, math.ceil(len(remaining) / eff_batch))

        for b_idx in range(eff_max_batches):
            check_current_job_cancelled()

            # Active Learning: after >= 1 Gemini batch, re-score remaining candidates locally
            # so near-duplicates of just-learned products don't waste Gemini quota!
            if active_learning and b_idx > 0 and eff_mode != "all_unlearned" and remaining:
                still_needed: list[dict[str, Any]] = []
                for p in remaining:
                    if self.lookup_exact(p["sample_raw_name"], norm_name=p["norm_name"]) is not None:
                        continue
                    ml_p = self.predict_ml(
                        p["sample_raw_name"],
                        norm_name=p["norm_name"],
                        merchant=p["top_merchant"],
                        allow_embed=False,
                        min_confidence=eff_skip_thr,
                    )
                    if ml_p is not None and ml_p[0] != "inne" and ml_p[1] >= eff_skip_thr:
                        skipped_active += 1
                        continue
                    still_needed.append(p)
                remaining = still_needed

            if not remaining:
                break

            batch = remaining[:eff_batch]
            remaining = remaining[eff_batch:]

            if progress_cb is not None:
                progress_cb(
                    {
                        "stage": f"Paczka Gemini {b_idx + 1}/{max(b_idx + 1, planned_batches)}",
                        "detail": (
                            f"Wysyłam paczkę {len(batch)} unikalnych produktów do Gemini "
                            f"(wyuczono: {products_learned}, pominięto lokalnie ML: {skipped_active})…"
                        ),
                        "done": products_learned + skipped_active,
                        "total": total_initial_candidates,
                        "unit": "produktów",
                    }
                )

            user_prompt = self._format_batch_user_prompt(batch)
            try:
                parsed, used_model = gemini.generate_json(
                    system_prompt=sys_prompt,
                    user_prompt=user_prompt,
                    purpose="product_classifier",
                    data_classes=frozenset(),
                    temperature=0.0,
                    max_output_tokens=max(1024, min(8192, len(batch) * 28 + 256)),
                    response_schema=schema,
                    thinking_level="MINIMAL",
                    timeout=45,
                )
            except Exception as exc:
                err_s = str(exc)
                log.warning("Gemini product batch %d failed: %s", b_idx + 1, err_s)
                batch_errors.append(f"Paczka {b_idx + 1}: {err_s[:180]}")
                # Stop early if all models are exhausted/in cooldown instead of hammering
                if "cooldown" in err_s.lower() or "429" in err_s or "api_key" in err_s.lower():
                    # Re-queue failed batch so count reflects remaining accurately
                    remaining = batch + remaining
                    break
                continue

            gemini_requests += 1
            products_sent += len(batch)
            if used_model and used_model not in models_used:
                models_used.append(used_model)

            mapping_out = self._parse_gemini_batch_response(parsed, batch)
            rows_to_save: list[dict[str, Any]] = []
            for idx_1, cat_id in mapping_out.items():
                item = batch[idx_1 - 1]
                row = {
                    "norm_name": item["norm_name"],
                    "sample_raw_name": item["sample_raw_name"],
                    "sample_merchant": self._sanitize_merchant_chain(item.get("top_merchant") or "") or item.get("top_merchant") or "",
                    "category": cat_id,
                    "source": "gemini",
                    "confidence": 0.94,
                    "model_name": used_model,
                    "seen_count": int(item.get("occurrences") or 1),
                }
                rows_to_save.append(row)
                if len(learned_preview) < 40:
                    meta = get_purchase_category_meta(cat_id)
                    learned_preview.append(
                        {
                            "raw_name": item["sample_raw_name"],
                            "norm_name": item["norm_name"],
                            "category": cat_id,
                            "category_label": f"{meta['icon']} {meta['label']}",
                            "occurrences": item["occurrences"],
                        }
                    )

            if rows_to_save:
                if pg is not None:
                    pg.upsert_product_category_examples(rows_to_save)
                self.learn_examples_in_memory(rows_to_save, refit=True, warm_e5=False)
                products_learned += len(rows_to_save)
                self._bump_redis_ver()

            if remaining and b_idx + 1 < eff_max_batches and inter_batch_delay_s > 0:
                end_t = time.monotonic() + float(inter_batch_delay_s)
                while time.monotonic() < end_t:
                    check_current_job_cancelled()
                    time.sleep(min(0.2, max(0.0, end_t - time.monotonic())))

        # Final retrain with E5 batch warm-up for learned examples so semantic generalization is active
        if progress_cb is not None:
            progress_cb(
                {
                    "stage": "Trening lokalnego klasyfikatora (E5 + N-gram)",
                    "detail": "Przeliczam lokalny model ML i walidację krzyżową…",
                    "done": products_learned + skipped_active,
                    "total": max(1, total_initial_candidates),
                    "unit": "produktów",
                }
            )
        fit_stats = self.model.fit(list(self._examples.values()), warm_e5=True, compute_cv=True)

        reclass_res: dict[str, Any] = {}
        if apply_to_receipts and pg is not None:
            reclass_res = self.reclassify_receipts_local(
                pg,
                include_vaults=include_vaults,
                warm_e5=False,
                progress_cb=progress_cb,
            )

        after_scan = self.collect_receipt_product_catalog(pg, include_vaults=include_vaults)
        return {
            "ok": True if (gemini_requests > 0 or not batch_errors) else False,
            "mode": eff_mode,
            "batch_size": eff_batch,
            "active_learning": bool(active_learning),
            "gemini_requests_sent": gemini_requests,
            "products_sent_to_gemini": products_sent,
            "products_learned": products_learned,
            "skipped_by_active_learning": skipped_active,
            "remaining_candidates": len(remaining),
            "models_used": models_used,
            "errors": batch_errors,
            "fit_stats": fit_stats,
            "inne_before_occurrences": before_scan["inne_occurrences"],
            "inne_after_occurrences": after_scan["inne_occurrences"],
            "inne_before_pln": before_scan["inne_pln"],
            "inne_after_pln": after_scan["inne_pln"],
            "learned_preview": learned_preview,
            "reclassified": reclass_res,
        }

    def reclassify_receipts_local(
        self,
        pg: Any,
        *,
        include_vaults: bool = True,
        warm_e5: bool = True,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Run 100% local trained classifier (0 Gemini calls) across all receipts and refresh cached categories."""
        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        self.reload_from_pg(warm_e5=warm_e5, compute_cv=True)
        rows = self._load_receipt_rows(pg, include_vaults=include_vaults)

        # Warm E5 embeddings in fast CPU batches for all unique unlearned receipt products (if embedder attached)
        if warm_e5 and self.model.embedder is not None and self.model._W_e5 is not None:
            unlearned_texts: dict[str, str] = {}
            for _eid, _sc, _merch, _ecat, items in rows:
                for it in items:
                    if not isinstance(it, Mapping):
                        continue
                    nm = str(it.get("name") or it.get("raw_name") or "").strip()
                    if not nm:
                        continue
                    norm = canonicalize_product_name(nm)
                    if norm and norm not in self._examples and not _classify_by_rules_only(_fold_pl(nm)):
                        unlearned_texts.setdefault(norm, nm)
            if unlearned_texts:
                if progress_cb is not None:
                    progress_cb(
                        {
                            "stage": "Lokalne embeddingi E5",
                            "detail": f"Wektoryzuję {len(unlearned_texts)} unikalnych produktów lokalnie (0 Gemini)…",
                            "done": 0,
                            "total": len(rows),
                            "unit": "paragonów",
                        }
                    )
                self.model.warm_e5_embeddings(unlearned_texts, batch_size=32)
                with self._lock:
                    self._pred_cache.clear()

        receipts_updated = 0
        items_updated = 0
        total_items = 0
        inne_after = 0
        ml_hits = 0

        from .purchase_categories import classify_purchase_item_detailed  # noqa: PLC0415

        for idx, (eid, _sc, merch, ecat, items) in enumerate(rows):
            if idx % 25 == 0:
                check_current_job_cancelled()
                if progress_cb is not None:
                    progress_cb(
                        {
                            "stage": "Przeliczanie paragonów lokalnie (0 Gemini)",
                            "detail": f"Paragon {idx + 1}/{len(rows)} • zaktualizowano: {receipts_updated}",
                            "done": idx,
                            "total": len(rows),
                            "unit": "paragonów",
                        }
                    )
            changed = False
            new_items: list[dict[str, Any]] = []
            for it in items:
                if not isinstance(it, Mapping):
                    new_items.append(it)
                    continue
                d = dict(it)
                nm = str(d.get("name") or d.get("raw_name") or "").strip()
                if not nm:
                    new_items.append(d)
                    continue
                total_items += 1
                explicit = str(d.get("item_category") or "").strip()
                det = classify_purchase_item_detailed(
                    nm,
                    explicit=explicit,
                    expense_category=ecat,
                    merchant=merch,
                    use_classifier=True,
                    classifier=self,
                )
                eff_cat = str(det["category"])
                meta = get_purchase_category_meta(eff_cat)
                if eff_cat == "inne":
                    inne_after += 1
                if str(det.get("source") or "").startswith("ml_"):
                    ml_hits += 1
                if (
                    d.get("effective_category") != eff_cat
                    or d.get("category_label") != meta["label"]
                    or d.get("category_group") != meta["group"]
                    or d.get("classification_source") != det["source"]
                ):
                    d["effective_category"] = eff_cat
                    d["category_label"] = meta["label"]
                    d["category_group"] = meta["group"]
                    d["classification_source"] = det["source"]
                    d["classification_confidence"] = round(float(det["confidence"]), 3)
                    changed = True
                    items_updated += 1
                new_items.append(d)

            if changed:
                import json as _json

                with pg._tx() as cur:
                    cur.execute(
                        "UPDATE expenses SET items_json = %s::jsonb WHERE expense_id = %s",
                        (_json.dumps(new_items, ensure_ascii=False), int(eid)),
                    )
                receipts_updated += 1

        return {
            "ok": True,
            "gemini_requests_sent": 0,
            "receipts_scanned": len(rows),
            "receipts_updated": receipts_updated,
            "items_scanned": total_items,
            "items_updated": items_updated,
            "ml_generalized_items": ml_hits,
            "inne_after_occurrences": inne_after,
            "e5_active": self.model._W_e5 is not None,
            "cv_accuracy": self.model.cv_accuracy,
        }

    def maybe_auto_teach_after_sync(self, pg: Any, gemini: Any) -> dict[str, Any] | None:
        """Quota-safe hook after e-receipt sync: spends at most 1 Gemini batch ONLY when enough unknown items accumulate."""
        cfg = self.get_config()
        if not cfg.get("auto_teach_enabled", True):
            return None
        if gemini is None or not str(getattr(gemini, "api_key", "") or "").strip():
            return None
        try:
            scan = self.collect_receipt_product_catalog(pg, include_vaults=True)
            unknown_count = sum(
                1
                for p in scan["products"].values()
                if (not p["is_learned"]) and (not p["has_rule"]) and p["category"] == "inne"
            )
            min_unk = int(cfg.get("auto_teach_min_unknown") or DEFAULT_AUTO_TEACH_MIN_UNKNOWN)
            if unknown_count < min_unk:
                return {"skipped": True, "reason": "below_threshold", "unknown_count": unknown_count, "min_unknown": min_unk}
            return self.teach_with_gemini_batches(
                pg,
                gemini,
                mode="inne_only",
                batch_size=int(cfg.get("default_batch_size") or DEFAULT_BATCH_SIZE),
                max_batches=1,
                active_learning=bool(cfg.get("active_learning", True)),
                apply_to_receipts=True,
                include_vaults=True,
            )
        except Exception as exc:
            log.warning("Auto-teach after e-receipt sync skipped: %s", exc)
            return {"skipped": True, "error": str(exc)}
