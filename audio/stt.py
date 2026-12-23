"""Dual-pass Polish Speech-to-Text (fast + accurate) with pluggable backends.

Supported backends:
- `faster-whisper`: small (fast) + large-v3 / large-v3-turbo (accurate), INT8 on CPU,
  with Polish house dictionary initial_prompt and anti-hallucination filter.
- `sherpa-onnx`: Parakeet TDT 0.6B v3 INT8 (fast) + Canary-1B-v2 INT8 (accurate)
  (docs/transkrypcja.md — fast on CPU with zero silence hallucinations).
- `mock`: deterministic backend for unit and integration tests.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Callable, Protocol, Sequence

SAMPLE_RATE = 16000


# Common Whisper hallucinations on Polish silence / TV noise
_HALLUCINATION_PATTERNS = (
    re.compile(r"amara\.org", re.IGNORECASE),
    re.compile(r"napisy\s+stworzone\s+przez", re.IGNORECASE),
    re.compile(r"tłumaczenie\s+i\s+korekta", re.IGNORECASE),
    re.compile(r"dziękuj[ęe]\s+za\s+(obejrzenie|uwagę|wysłuchanie)\.?$", re.IGNORECASE),
    re.compile(r"subskrybuj(\s+kanał)?", re.IGNORECASE),
    re.compile(r"^\s*[\.\,\!\?\-\u2026]+\s*$"),
)

_WAKE_RE = re.compile(
    r"^\s*(?:hej|cześć|słuchaj|ej|ok|okej)?[\s,]*alfred(?:zie|a)?\b[\s,:\-]*",
    re.IGNORECASE,
)

_NUMBER_OR_MONEY_RE = re.compile(
    r"\b(\d+|złot|grosz|euro|dolar|procent|stopni|godzin|minut|stów|tysi[ąa]c|dwieście|trzysta|czterysta|pięćset)\w*",
    re.IGNORECASE,
)


def is_hallucination(text: str) -> bool:
    cleaned = (text or "").strip()
    if len(cleaned) < 2:
        return True
    return any(pat.search(cleaned) for pat in _HALLUCINATION_PATTERNS)


def detect_wake_word(text: str, *, local_wake: bool = False) -> tuple[bool, str]:
    """Return (is_wake, stripped_command_text)."""
    cleaned = (text or "").strip()
    m = _WAKE_RE.match(cleaned)
    if m:
        return True, cleaned[m.end() :].strip() or cleaned
    return bool(local_wake), cleaned


class PolishHouseDictionary:
    """Household vocabulary for STT prompting and light post-STT canonicalization (F26)."""

    DEFAULT_TERMS = (
        "Alfred",
        "Przemek",
        "Marta",
        "Romek",
        "salon",
        "kuchnia",
        "biuro",
        "sypialnia",
        "przedpokój",
        "rolety",
        "klimatyzacja",
        "światło",
        "żyrandol",
        "Denon",
        "Biedronka",
        "Lidl",
        "Żabka",
    )

    DEFAULT_FIXES = (
        (re.compile(r"\balfret\b", re.IGNORECASE), "Alfred"),
        (re.compile(r"\balfręd\b", re.IGNORECASE), "Alfred"),
        (re.compile(r"\bpszemek\b", re.IGNORECASE), "Przemek"),
        (re.compile(r"\bromek\b", re.IGNORECASE), "Romek"),
    )

    def __init__(
        self,
        terms: Sequence[str] = DEFAULT_TERMS,
        fixes: Sequence[tuple[re.Pattern[str], str]] = DEFAULT_FIXES,
    ) -> None:
        self.terms = tuple(terms)
        self.fixes = tuple(fixes)

    def initial_prompt(self) -> str:
        """Short Polish prompt biasing Whisper toward household names and punctuation."""
        return "Rozmowa domowa po polsku. Imiona i nazwy: " + ", ".join(self.terms) + "."

    def normalize(self, text: str) -> str:
        out = " ".join((text or "").split())
        for pat, repl in self.fixes:
            out = pat.sub(repl, out)
        return out


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    model: str
    confidence: float  # 0.0..1.0
    latency_ms: float
    is_hallucination: bool = False


class STTBackend(Protocol):
    model_name: str

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult: ...


class MockSTTBackend:
    """Deterministic STT backend for tests."""

    def __init__(
        self,
        model_name: str,
        fn: Callable[[bytes], tuple[str, float]] | None = None,
    ) -> None:
        self.model_name = model_name
        self._fn = fn or (lambda _pcm: ("Przykładowa wypowiedź po polsku.", 0.92))
        self.calls: int = 0

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        self.calls += 1
        text, conf = self._fn(pcm16)
        elapsed = (time.monotonic() - t0) * 1000.0
        return TranscriptionResult(
            text=text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(text),
        )


class FasterWhisperBackend:
    """CPU INT8 faster-whisper backend tuned for Polish accuracy and low hallucinations."""

    def __init__(
        self,
        model_size_or_path: str = "small",
        *,
        compute_type: str = "int8",
        cpu_threads: int = 4,
        beam_size: int = 1,
        download_root: str | None = None,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        from faster_whisper import WhisperModel  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        self._np = np
        self.model_name = f"faster-whisper:{model_size_or_path}"
        self.beam_size = beam_size
        self.dictionary = dictionary or PolishHouseDictionary()
        self._model = WhisperModel(
            model_size_or_path,
            device="cpu",
            compute_type=compute_type,
            cpu_threads=cpu_threads,
            download_root=download_root or os.environ.get("ALFRED_STT_MODELS_DIR", "/srv/models/stt"),
        )

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        audio = self._np.frombuffer(pcm16, dtype=self._np.int16).astype(self._np.float32) / 32768.0
        segments, _info = self._model.transcribe(
            audio,
            language=language,
            beam_size=self.beam_size,
            vad_filter=True,
            condition_on_previous_text=False,
            initial_prompt=self.dictionary.initial_prompt(),
        )
        texts: list[str] = []
        logprobs: list[float] = []
        for seg in segments:
            t = (seg.text or "").strip()
            if t and not is_hallucination(t):
                texts.append(t)
                if getattr(seg, "avg_logprob", None) is not None:
                    logprobs.append(float(seg.avg_logprob))

        raw_text = self.dictionary.normalize(" ".join(texts))
        # Map avg_logprob (~ -1.5 .. 0.0) into 0.0 .. 1.0 confidence
        if logprobs:
            avg_lp = sum(logprobs) / len(logprobs)
            conf = max(0.0, min(1.0, 1.0 + avg_lp / 1.5))
        else:
            conf = 0.0
        elapsed = (time.monotonic() - t0) * 1000.0
        return TranscriptionResult(
            text=raw_text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(raw_text),
        )


class SherpaOnnxBackend:
    """CPU INT8 sherpa-onnx backend (Parakeet TDT 0.6B v3 / Canary-1B-v2, docs/transkrypcja.md)."""

    def __init__(
        self,
        *,
        model_name: str,
        model_dir: str,
        model_type: str = "transducer",
        num_threads: int = 4,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        import numpy as np  # noqa: PLC0415
        import sherpa_onnx  # noqa: PLC0415

        self._np = np
        self.model_name = f"sherpa-onnx:{model_name}"
        self.dictionary = dictionary or PolishHouseDictionary()

        if model_type == "nemo_canary":
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_nemo_canary(
                encoder=os.path.join(model_dir, "encoder.int8.onnx"),
                decoder=os.path.join(model_dir, "decoder.int8.onnx"),
                tokens=os.path.join(model_dir, "tokens.txt"),
                src_lang="pl",
                tgt_lang="pl",
                use_pnc="yes",
                num_threads=num_threads,
            )
        else:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=os.path.join(model_dir, "encoder.int8.onnx"),
                decoder=os.path.join(model_dir, "decoder.int8.onnx"),
                joiner=os.path.join(model_dir, "joiner.int8.onnx"),
                tokens=os.path.join(model_dir, "tokens.txt"),
                model_type="nemo_transducer",
                num_threads=num_threads,
            )

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        audio = self._np.frombuffer(pcm16, dtype=self._np.int16).astype(self._np.float32) / 32768.0
        stream = self._recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, audio)
        self._recognizer.decode_stream(stream)
        text = self.dictionary.normalize(stream.result.text or "")
        elapsed = (time.monotonic() - t0) * 1000.0
        # Transducers don't hallucinate on silence; baseline confidence 0.85 when non-empty
        conf = 0.85 if text else 0.0
        return TranscriptionResult(
            text=text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(text),
        )


@dataclass(frozen=True)
class DualPassPolicy:
    """Decides when an utterance should be queued for the accurate 2nd-pass STT model."""

    mode: str = "always"  # "always" (max Polish accuracy in background) | "selective"
    min_refine_ms: int = 800
    confidence_threshold: float = 0.80

    def should_refine(
        self,
        fast_result: TranscriptionResult,
        *,
        duration_ms: int,
        is_wake: bool = False,
    ) -> bool:
        if fast_result.is_hallucination or not fast_result.text.strip():
            return False
        if self.mode == "always":
            return duration_ms >= self.min_refine_ms
        if is_wake and fast_result.confidence < 0.90:
            return True
        if fast_result.confidence < self.confidence_threshold:
            return True
        if _NUMBER_OR_MONEY_RE.search(fast_result.text):
            return True
        return False


class DualPassTranscriber:
    """Coordinates fast (immediate) and accurate (background refinement) STT backends."""

    def __init__(
        self,
        *,
        fast: STTBackend,
        accurate: STTBackend | None = None,
        policy: DualPassPolicy | None = None,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        self.fast = fast
        self.accurate = accurate
        self.policy = policy or DualPassPolicy()
        self.dictionary = dictionary or PolishHouseDictionary()

    def transcribe_fast(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        res = self.fast.transcribe(pcm16, language=language)
        cleaned = self.dictionary.normalize(res.text)
        return TranscriptionResult(
            text=cleaned,
            model=res.model,
            confidence=res.confidence,
            latency_ms=res.latency_ms,
            is_hallucination=res.is_hallucination or is_hallucination(cleaned),
        )

    def transcribe_accurate(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult | None:
        if self.accurate is None:
            return None
        res = self.accurate.transcribe(pcm16, language=language)
        cleaned = self.dictionary.normalize(res.text)
        return TranscriptionResult(
            text=cleaned,
            model=res.model,
            confidence=res.confidence,
            latency_ms=res.latency_ms,
            is_hallucination=res.is_hallucination or is_hallucination(cleaned),
        )
