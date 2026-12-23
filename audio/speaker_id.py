"""Local voice biometrics / speaker identification (STRICT_LOCAL, DESIGN.md 3.2, docs/transkrypcja.md).

Uses `sherpa_onnx.SpeakerEmbeddingExtractor` (CAM++ / 3D-Speaker ONNX on CPU) when installed
and model weights are present, with cosine-similarity matching against enrolled household profiles.
Never transmits raw audio or voice embeddings outside Newton.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .vad import SAMPLE_RATE, UtteranceSegment


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


@dataclass(frozen=True)
class SpeakerMatch:
    person_id: str  # 'przemek' | 'marta' | 'unknown'
    score: float
    confident: bool


class SherpaSpeakerExtractor:
    """CPU ONNX speaker embedding extractor via `sherpa_onnx` (CAM++ / ECAPA-TDNN)."""

    def __init__(self, model_path: str | Path, *, num_threads: int = 2) -> None:
        import numpy as np  # noqa: PLC0415
        import sherpa_onnx  # noqa: PLC0415

        self._np = np
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(model_path),
            num_threads=num_threads,
            provider="cpu",
        )
        if not cfg.validate():
            raise ValueError(f"Invalid speaker embedding model config: {model_path}")
        self._ext = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def extract(self, pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> list[float]:
        audio = self._np.frombuffer(pcm16, dtype=self._np.int16).astype(self._np.float32) / 32768.0
        stream = self._ext.create_stream()
        stream.accept_waveform(sample_rate, audio)
        stream.input_finished()
        if not self._ext.is_ready(stream):
            return []
        return [float(x) for x in self._ext.compute(stream)]


class SpeakerIdentifier:
    """Matches an utterance PCM segment against enrolled local voice profiles (cosine similarity)."""

    def __init__(
        self,
        *,
        extractor: Callable[[bytes], Sequence[float]],
        profiles: Mapping[str, Sequence[float]] | None = None,
        threshold: float = 0.62,
        min_margin: float = 0.06,
    ) -> None:
        self.extractor = extractor
        self.profiles: dict[str, list[float]] = {k: list(v) for k, v in (profiles or {}).items()}
        self.threshold = threshold
        self.min_margin = min_margin

    def enroll(self, person_id: str, pcm16: bytes) -> list[float]:
        vec = list(self.extractor(pcm16))
        if not vec:
            raise ValueError("Could not extract speaker embedding from audio")
        if person_id in self.profiles and len(self.profiles[person_id]) == len(vec):
            # Running average + L2 renorm for multi-sample enrollment
            prev = self.profiles[person_id]
            merged = [(a + b) * 0.5 for a, b in zip(prev, vec)]
            norm = math.sqrt(sum(x * x for x in merged)) or 1.0
            self.profiles[person_id] = [x / norm for x in merged]
        else:
            self.profiles[person_id] = vec
        return self.profiles[person_id]

    def identify(self, pcm16: bytes) -> SpeakerMatch:
        if not self.profiles:
            return SpeakerMatch(person_id="unknown", score=0.0, confident=False)
        vec = self.extractor(pcm16)
        if not vec:
            return SpeakerMatch(person_id="unknown", score=0.0, confident=False)
        scored = sorted(
            ((pid, cosine_similarity(vec, ref)) for pid, ref in self.profiles.items()),
            key=lambda item: item[1],
            reverse=True,
        )
        best_id, best_score = scored[0]
        second_score = scored[1][1] if len(scored) > 1 else -1.0
        confident = best_score >= self.threshold and (best_score - second_score) >= self.min_margin
        return SpeakerMatch(
            person_id=best_id if confident else "unknown",
            score=best_score,
            confident=confident,
        )

    def as_gateway_resolver(self) -> Callable[[UtteranceSegment], str]:
        """Return a `speaker_resolver(segment) -> person_id` callback for `AudioGateway`."""
        return lambda seg: self.identify(seg.pcm).person_id

    def save_profiles(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.profiles), encoding="utf-8")

    @classmethod
    def load_profiles(cls, path: str | Path, *, extractor: Callable[[bytes], Sequence[float]], **kwargs) -> "SpeakerIdentifier":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(extractor=extractor, profiles=raw, **kwargs)
