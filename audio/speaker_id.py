"""Local voice biometrics / speaker identification (STRICT_LOCAL, DESIGN.md 3.2, docs/transkrypcja.md).

Uses `sherpa_onnx.SpeakerEmbeddingExtractor` (CAM++_LM / ECAPA-TDNN ONNX on CPU) when installed
and model weights are present, with cosine-similarity matching against enrolled household profiles.
Voiceprints live strictly in local files (never in PostgreSQL, never transmitted outside Newton).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .vad import SAMPLE_RATE, UtteranceSegment, pcm16_rms

log = logging.getLogger("alfred.audio.speaker_id")

DEFAULT_SPEAKER_MODEL_CANDIDATES: tuple[str, ...] = (
    "wespeaker_en_voxceleb_CAM++_LM.onnx",
    "wespeaker_en_voxceleb_CAM++.onnx",
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
    "wespeaker_en_voxceleb_resnet34_LM.onnx",
    "nemo_en_titanet_large.onnx",
    "nemo_en_titanet_small.onnx",
)

DEFAULT_SPEAKER_THRESHOLD = 0.58
DEFAULT_SPEAKER_MIN_MARGIN = 0.06
MIN_IDENTIFY_PCM_BYTES = int(SAMPLE_RATE * 2 * 0.35)  # 350 ms of 16 kHz mono PCM16


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def _l2_normalize(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(float(x) * float(x) for x in vec))
    if norm <= 0.0:
        return [float(x) for x in vec]
    return [float(x) / norm for x in vec]


@dataclass(frozen=True)
class SpeakerMatch:
    person_id: str  # 'przemek' | 'marta' | ... | 'unknown'
    score: float
    confident: bool
    second_best_id: str | None = None
    margin: float = 0.0
    scores: dict[str, float] = field(default_factory=dict)
    latency_ms: float = 0.0
    reason: str = "matched"


class SherpaSpeakerExtractor:
    """CPU ONNX speaker embedding extractor via `sherpa_onnx` (CAM++_LM / ECAPA-TDNN)."""

    def __init__(self, model_path: str | Path, *, num_threads: int = 2) -> None:
        import numpy as np  # noqa: PLC0415
        import sherpa_onnx  # noqa: PLC0415

        self._np = np
        self.model_path = Path(model_path)
        self.model_name = self.model_path.stem
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(self.model_path),
            num_threads=max(1, int(num_threads)),
            provider="cpu",
        )
        if not cfg.validate():
            raise ValueError(f"Invalid speaker embedding model config: {model_path}")
        self._ext = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self.dim = int(getattr(self._ext, "dim", 0) or 0)

    def extract(self, pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> list[float]:
        if not pcm16 or len(pcm16) < 640:
            return []
        audio = self._np.frombuffer(pcm16[: len(pcm16) - (len(pcm16) % 2)], dtype=self._np.int16).astype(self._np.float32) / 32768.0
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
        sample_counts: Mapping[str, int] | None = None,
        updated_at: Mapping[str, str] | None = None,
        threshold: float = 0.62,
        min_margin: float = 0.06,
        model_name: str = "speaker-onnx",
        profiles_path: str | Path | None = None,
    ) -> None:
        self.extractor = extractor
        self._lock = threading.RLock()
        self.profiles: dict[str, list[float]] = {
            str(k).strip().lower(): _l2_normalize(v) for k, v in (profiles or {}).items() if v
        }
        self.sample_counts: dict[str, int] = {
            pid: max(1, int((sample_counts or {}).get(pid, 1))) for pid in self.profiles
        }
        self.updated_at: dict[str, str] = {
            pid: str((updated_at or {}).get(pid) or "") for pid in self.profiles
        }
        self.threshold = float(threshold)
        self.min_margin = float(min_margin)
        self.model_name = model_name
        self.profiles_path = Path(profiles_path) if profiles_path else None
        self._last_mtime_ns: int = 0

    def enroll(self, person_id: str, pcm16: bytes) -> list[float]:
        pid = (person_id or "").strip().lower()
        if not pid or pid in ("auto", "unknown"):
            raise ValueError(f"Nieprawidłowe person_id do rejestracji głosu: {person_id!r}")
        raw_vec = [float(x) for x in self.extractor(pcm16)]
        if not raw_vec:
            raise ValueError("Could not extract speaker embedding from audio")
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            if pid in self.profiles and len(self.profiles[pid]) == len(raw_vec):
                # Equal-weighted running mean centroid + L2 renorm across all enrolled samples
                prev = self.profiles[pid]
                n = max(1, self.sample_counts.get(pid, 1))
                merged = [(a * n + b) / (n + 1) for a, b in zip(prev, raw_vec)]
                self.profiles[pid] = _l2_normalize(merged)
                self.sample_counts[pid] = n + 1
            else:
                self.profiles[pid] = list(raw_vec)
                self.sample_counts[pid] = 1
            self.updated_at[pid] = now_iso
            return list(self.profiles[pid])

    def remove_profile(self, person_id: str) -> bool:
        pid = (person_id or "").strip().lower()
        with self._lock:
            existed = pid in self.profiles
            self.profiles.pop(pid, None)
            self.sample_counts.pop(pid, None)
            self.updated_at.pop(pid, None)
            return existed

    def rebuild_profile_from_pcms(self, person_id: str, pcm_samples: Sequence[bytes]) -> list[float] | None:
        """Recompute a person's voiceprint centroid cleanly from a list of 16 kHz mono PCM16 samples."""
        pid = (person_id or "").strip().lower()
        if not pid or pid in ("auto", "unknown"):
            raise ValueError(f"Nieprawidłowe person_id: {person_id!r}")
        vecs: list[list[float]] = []
        for pcm in pcm_samples:
            v = [float(x) for x in self.extractor(pcm)]
            if v:
                vecs.append(v)
        with self._lock:
            if not vecs:
                self.profiles.pop(pid, None)
                self.sample_counts.pop(pid, None)
                self.updated_at.pop(pid, None)
                return None
            dim = len(vecs[0])
            valid = [v for v in vecs if len(v) == dim]
            n = len(valid)
            mean_v = [sum(v[i] for v in valid) / n for i in range(dim)]
            self.profiles[pid] = _l2_normalize(mean_v) if n > 1 else list(valid[0])
            self.sample_counts[pid] = n
            self.updated_at[pid] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            return list(self.profiles[pid])

    def clear_profiles(self) -> int:
        with self._lock:
            n = len(self.profiles)
            self.profiles.clear()
            self.sample_counts.clear()
            self.updated_at.clear()
            return n

    def profile_summary(self) -> list[dict[str, Any]]:
        """Return safe non-biometric metadata for enrolled profiles (NEVER exposes raw float vectors!)."""
        with self._lock:
            return [
                {
                    "person_id": pid,
                    "samples_count": int(self.sample_counts.get(pid, 1)),
                    "dim": len(vec),
                    "updated_at": self.updated_at.get(pid) or None,
                }
                for pid, vec in sorted(self.profiles.items())
            ]

    def identify(self, pcm16: bytes) -> SpeakerMatch:
        t0 = time.monotonic()
        with self._lock:
            profs = {k: list(v) for k, v in self.profiles.items()}
            thresh = self.threshold
            margin_req = self.min_margin
        if not profs:
            return SpeakerMatch(
                person_id="unknown",
                score=0.0,
                confident=False,
                latency_ms=round((time.monotonic() - t0) * 1000, 1),
                reason="no_profiles_enrolled",
            )
        vec = list(self.extractor(pcm16))
        dt_ms = round((time.monotonic() - t0) * 1000, 1)
        if not vec:
            return SpeakerMatch(
                person_id="unknown",
                score=0.0,
                confident=False,
                latency_ms=dt_ms,
                reason="audio_too_short",
            )
        scored = sorted(
            ((pid, cosine_similarity(vec, ref)) for pid, ref in profs.items()),
            key=lambda item: item[1],
            reverse=True,
        )
        scores_map = {pid: round(sc, 4) for pid, sc in scored}
        best_id, best_score = scored[0]
        second_id = scored[1][0] if len(scored) > 1 else None
        second_score = scored[1][1] if len(scored) > 1 else -1.0
        margin = best_score - second_score if len(scored) > 1 else best_score

        if best_score < thresh:
            return SpeakerMatch(
                person_id="unknown",
                score=best_score,
                confident=False,
                second_best_id=second_id,
                margin=margin,
                scores=scores_map,
                latency_ms=dt_ms,
                reason="below_threshold",
            )
        if len(scored) > 1 and (best_score - second_score) < margin_req:
            return SpeakerMatch(
                person_id="unknown",
                score=best_score,
                confident=False,
                second_best_id=second_id,
                margin=margin,
                scores=scores_map,
                latency_ms=dt_ms,
                reason="ambiguous_margin",
            )
        return SpeakerMatch(
            person_id=best_id,
            score=best_score,
            confident=True,
            second_best_id=second_id,
            margin=margin,
            scores=scores_map,
            latency_ms=dt_ms,
            reason="matched",
        )

    def identify_dict(self, pcm16: bytes) -> dict[str, Any]:
        """Run local voice biometrics and return a unified JSON-safe result dict (never exposes raw vectors)."""
        if self.profiles_path is not None:
            self.reload_if_changed()
        with self._lock:
            enrolled_ids = sorted(self.profiles.keys())
            thresh = round(float(self.threshold), 3)
            margin = round(float(self.min_margin), 3)
        base: dict[str, Any] = {
            "available": True,
            "model": self.model_name,
            "enrolled_count": len(enrolled_ids),
            "enrolled_persons": enrolled_ids,
            "threshold": thresh,
            "min_margin": margin,
        }
        if not enrolled_ids:
            return {
                **base,
                "detected_speaker": "unknown",
                "detected_name": "Brak wzorców głosu",
                "score": 0.0,
                "margin": 0.0,
                "second_best": None,
                "confident": False,
                "scores": {},
                "latency_ms": 0.0,
                "reason": "no_profiles_enrolled",
            }
        if len(pcm16) < MIN_IDENTIFY_PCM_BYTES:
            return {
                **base,
                "detected_speaker": "unknown",
                "detected_name": "Za krótkie nagranie",
                "score": 0.0,
                "margin": 0.0,
                "second_best": None,
                "confident": False,
                "scores": {},
                "latency_ms": 0.0,
                "reason": "audio_too_short",
            }
        m = self.identify(pcm16)
        det_name = m.person_id.capitalize() if m.confident and m.person_id != "unknown" else "Nieznany głos"
        return {
            **base,
            "detected_speaker": m.person_id,
            "detected_name": det_name,
            "score": round(float(m.score), 4),
            "margin": round(float(m.margin), 4),
            "second_best": m.second_best_id,
            "confident": bool(m.confident),
            "scores": dict(m.scores),
            "latency_ms": round(float(m.latency_ms), 1),
            "reason": m.reason,
        }

    def as_gateway_resolver(self) -> Callable[[UtteranceSegment], str]:
        """Return a `speaker_resolver(segment) -> person_id` callback for `AudioGateway` (with live file hot-reload)."""
        def _resolve(seg: UtteranceSegment) -> str:
            if self.profiles_path is not None:
                self.reload_if_changed()
            return self.identify(seg.pcm).person_id

        return _resolve

    def save_profiles(self, path: str | Path | None = None) -> Path:
        target = Path(path) if path is not None else self.profiles_path
        if target is None:
            raise ValueError("profiles_path is not set")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            payload = {
                "version": 2,
                "model": self.model_name,
                "profiles": self.profiles,
                "sample_counts": self.sample_counts,
                "updated_at": self.updated_at,
            }
            data = json.dumps(payload, ensure_ascii=False)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(data, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
            self._last_mtime_ns = target.stat().st_mtime_ns
        except OSError:
            pass
        return target

    def reload_from_file(self, path: str | Path | None = None) -> bool:
        target = Path(path) if path is not None else self.profiles_path
        if target is None or not target.is_file():
            return False
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "profiles" in raw and isinstance(raw["profiles"], dict):
            profs = raw["profiles"]
            counts = raw.get("sample_counts") or {}
            upd = raw.get("updated_at") or {}
        elif isinstance(raw, dict):
            # Backwards-compatible legacy flat format: {person_id: [floats]}
            profs = raw
            counts = {}
            upd = {}
        else:
            return False
        with self._lock:
            self.profiles = {str(k).strip().lower(): _l2_normalize(v) for k, v in profs.items() if isinstance(v, list) and v}
            self.sample_counts = {pid: max(1, int(counts.get(pid, 1))) for pid in self.profiles}
            self.updated_at = {pid: str(upd.get(pid) or "") for pid in self.profiles}
            try:
                self._last_mtime_ns = target.stat().st_mtime_ns
            except OSError:
                pass
        return True

    def reload_if_changed(self) -> bool:
        if self.profiles_path is None:
            return False
        if not self.profiles_path.is_file():
            # File was removed (e.g. biometrics wipe / factory reset): clear in-memory profiles cleanly
            with self._lock:
                if self.profiles or self._last_mtime_ns != 0:
                    self.profiles.clear()
                    self.sample_counts.clear()
                    self.updated_at.clear()
                    self._last_mtime_ns = 0
                    return True
            return False
        try:
            mtime = self.profiles_path.stat().st_mtime_ns
        except OSError:
            return False
        if mtime != self._last_mtime_ns:
            try:
                return self.reload_from_file(self.profiles_path)
            except Exception as exc:
                log.debug("Hot-reload of speaker profiles skipped: %s", exc)
        return False

    @classmethod
    def load_profiles(cls, path: str | Path, *, extractor: Callable[[bytes], Sequence[float]], **kwargs) -> "SpeakerIdentifier":
        inst = cls(extractor=extractor, profiles_path=path, **kwargs)
        inst.reload_from_file(path)
        return inst


def discover_speaker_model_path(models_dir: str | Path | None = None) -> Path | None:
    """Locate an installed ONNX speaker embedding model (CAM++_LM / ECAPA-TDNN / ResNet34)."""
    explicit = os.environ.get("ALFRED_SPEAKER_MODEL_PATH", "").strip()
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    search_dirs: list[Path] = []
    if models_dir:
        search_dirs.append(Path(models_dir))
    env_dir = os.environ.get("ALFRED_SPEAKER_MODELS_DIR", "").strip()
    if env_dir:
        search_dirs.append(Path(env_dir))
    search_dirs.extend([Path("/models/speaker"), Path("/srv/models/speaker")])
    for d in search_dirs:
        if not d.is_dir():
            continue
        for name in DEFAULT_SPEAKER_MODEL_CANDIDATES:
            cand = d / name
            if cand.is_file():
                return cand
        any_onnx = sorted(d.glob("*.onnx"))
        if any_onnx:
            return any_onnx[0]
    return None


def create_default_speaker_identifier(
    *,
    model_path: str | Path | None = None,
    profiles_path: str | Path | None = None,
    threshold: float | None = None,
    min_margin: float | None = None,
    num_threads: int = 2,
) -> SpeakerIdentifier | None:
    """Build production local CPU ONNX `SpeakerIdentifier` and load persisted local voiceprints if present."""
    mp = Path(model_path) if model_path else discover_speaker_model_path()
    if mp is None or not mp.is_file():
        return None
    eff_profiles = Path(
        profiles_path
        or os.environ.get("ALFRED_VOICEPRINTS_FILE", "").strip()
        or "/data/voiceprints/profiles.json"
    )
    eff_thresh = (
        float(threshold)
        if threshold is not None
        else float(os.environ.get("ALFRED_SPEAKER_THRESHOLD", str(DEFAULT_SPEAKER_THRESHOLD)))
    )
    eff_margin = (
        float(min_margin)
        if min_margin is not None
        else float(os.environ.get("ALFRED_SPEAKER_MIN_MARGIN", str(DEFAULT_SPEAKER_MIN_MARGIN)))
    )
    ext = SherpaSpeakerExtractor(mp, num_threads=num_threads)
    ident = SpeakerIdentifier(
        extractor=ext.extract,
        threshold=eff_thresh,
        min_margin=eff_margin,
        model_name=ext.model_name,
        profiles_path=eff_profiles,
    )
    if eff_profiles.is_file():
        try:
            ident.reload_from_file(eff_profiles)
        except Exception as exc:
            log.warning("Could not load voiceprints from %s: %s", eff_profiles, exc)
    log.info(
        "Loaded local speaker biometrics %s (dim=%d, threshold=%.2f, margin=%.2f, enrolled=%d)",
        ext.model_name,
        ext.dim,
        eff_thresh,
        eff_margin,
        len(ident.profiles),
    )
    return ident
