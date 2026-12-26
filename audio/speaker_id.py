"""Local voice biometrics / speaker identification (STRICT_LOCAL, DESIGN.md 3.2, docs/transkrypcja.md).

Uses `sherpa_onnx.SpeakerEmbeddingExtractor` (CAM++_LM / ECAPA-TDNN ONNX on CPU) when installed
and model weights are present, with cosine-similarity matching against enrolled household profiles.
Voiceprints live strictly in local files (never in PostgreSQL, never transmitted outside Newton).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import io
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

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
DEFAULT_CLUSTER_THRESHOLD = 0.48
MIN_IDENTIFY_PCM_BYTES = int(SAMPLE_RATE * 2 * 0.35)  # 350 ms of 16 kHz mono PCM16
MIN_CLUSTER_CREATE_PCM_BYTES = int(SAMPLE_RATE * 2 * 0.85)  # 850 ms to create/update unknown cluster
MIN_CLUSTER_WAV_PCM_BYTES = int(SAMPLE_RATE * 2 * 0.90)  # 900 ms to save passive conversational WAV clip
MIN_CLUSTER_SAMPLE_RMS = 150.0
MAX_CLUSTER_WAVS = 8
MAX_CLUSTERS = 64

UNKNOWN_CLUSTER_RE = re.compile(r"^speaker_([1-9]\d*)$")


def is_unknown_cluster_id(person_id: str | None) -> bool:
    """Return True if `person_id` is an auto-clustered unknown speaker ID like `speaker_1`."""
    return bool(UNKNOWN_CLUSTER_RE.match((person_id or "").strip().lower()))


def cluster_number(person_id: str | None) -> int | None:
    """Extract numeric index from `speaker_3` -> 3 (or None if not an unknown cluster ID)."""
    m = UNKNOWN_CLUSTER_RE.match((person_id or "").strip().lower())
    return int(m.group(1)) if m else None


def format_cluster_display_name(person_id: str | None) -> str:
    """Format `speaker_3` -> `Osoba#3`; returns stripped input for other IDs."""
    num = cluster_number(person_id)
    if num is not None:
        return f"Osoba#{num}"
    return (person_id or "").strip()


def _pcm16_to_wav_bytes(pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


def load_biometrics_config(root_dir: str | Path) -> dict[str, float]:
    """Load persisted biometrics thresholds from `<root_dir>/config.json` (STRICT_LOCAL)."""
    cfg_path = Path(root_dir) / "config.json"
    if not cfg_path.is_file():
        return {}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        out: dict[str, float] = {}
        if raw.get("threshold") is not None:
            th = float(raw["threshold"])
            if 0.30 <= th <= 0.95:
                out["threshold"] = th
        if raw.get("min_margin") is not None:
            mg = float(raw["min_margin"])
            if 0.0 <= mg <= 0.30:
                out["min_margin"] = mg
        if raw.get("cluster_threshold") is not None:
            cth = float(raw["cluster_threshold"])
            if 0.30 <= cth <= 0.90:
                out["cluster_threshold"] = cth
        return out
    except Exception as exc:
        log.debug("Could not read biometrics config %s: %s", cfg_path, exc)
        return {}


def save_biometrics_config(
    root_dir: str | Path,
    *,
    threshold: float,
    min_margin: float,
    cluster_threshold: float,
) -> Path:
    """Atomically persist biometrics thresholds to `<root_dir>/config.json` (0600 perms, survives restarts & rebuilds)."""
    root = Path(root_dir)
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    cfg_path = root / "config.json"
    payload = {
        "version": 1,
        "threshold": round(float(threshold), 3),
        "min_margin": round(float(min_margin), 3),
        "cluster_threshold": round(float(cluster_threshold), 3),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, cfg_path)
    try:
        os.chmod(cfg_path, 0o600)
    except OSError:
        pass
    return cfg_path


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


class UnknownSpeakerClusterStore:
    """STRICT_LOCAL continuous unknown-speaker clustering (`speaker_1`/`Osoba#1`, `speaker_2`/`Osoba#2`, ...).

    Collects passive conversational embeddings & bounded WAV snippets for speakers not yet matched
    to an enrolled person, enabling instant live diarization AND retroactive promotion to any
    person in the directory (voiceprint + memory L1/L2/L3 + KG).

    Safe across processes/containers sharing `voiceprints_data` via `fcntl.flock` + atomic replace.
    Raw vectors & WAV files NEVER leave local disk and NEVER enter PostgreSQL.
    """

    def __init__(
        self,
        root_dir: str | Path,
        *,
        model_name: str = "speaker-onnx",
        max_clusters: int = MAX_CLUSTERS,
        max_wavs_per_cluster: int = MAX_CLUSTER_WAVS,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.index_path = self.root_dir / "unknown_clusters.json"
        self.clusters_dir = self.root_dir / "clusters"
        self.lock_path = self.root_dir / ".clusters.lock"
        self.model_name = model_name
        self.max_clusters = max(4, int(max_clusters))
        self.max_wavs_per_cluster = max(1, int(max_wavs_per_cluster))
        self._thread_lock = threading.RLock()

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with self._thread_lock:
            self.root_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.root_dir, 0o700)
            except OSError:
                pass
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _empty_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "model": self.model_name,
            "next_id": 1,
            "clusters": {},
        }

    def _load_state_unlocked(self) -> dict[str, Any]:
        if not self.index_path.is_file():
            return self._empty_state()
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return self._empty_state()
            clusters = raw.get("clusters")
            if not isinstance(clusters, dict):
                clusters = {}
            next_id = int(raw.get("next_id") or 1)
            for cid in clusters:
                num = cluster_number(cid)
                if num is not None and num >= next_id:
                    next_id = num + 1
            return {
                "version": 1,
                "model": str(raw.get("model") or self.model_name),
                "next_id": max(1, next_id),
                "clusters": clusters,
            }
        except Exception as exc:
            log.warning("Could not parse %s (%s); starting fresh unknown cluster store", self.index_path, exc)
            return self._empty_state()

    def _save_state_unlocked(self, state: dict[str, Any]) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        data = json.dumps(state, ensure_ascii=False)
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(data, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.index_path)
        try:
            os.chmod(self.index_path, 0o600)
        except OSError:
            pass

    def _save_cluster_wav_unlocked(
        self,
        cluster_id: str,
        pcm16: bytes,
        *,
        zone: str,
        text_preview: str,
        score: float,
        samples: list[dict[str, Any]],
        force_keep: bool = False,
    ) -> str | None:
        audio_ms = int(len(pcm16) / 32)
        if not force_keep and len(pcm16) < MIN_CLUSTER_WAV_PCM_BYTES:
            return None
        if len(pcm16) < MIN_CLUSTER_CREATE_PCM_BYTES:
            return None
        rms = pcm16_rms(pcm16)
        if rms < MIN_CLUSTER_SAMPLE_RMS:
            return None

        cdir = self.clusters_dir / cluster_id
        cdir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.clusters_dir, 0o700)
            os.chmod(cdir, 0o700)
        except OSError:
            pass

        # Prune missing WAV metadata entries first
        samples[:] = [s for s in samples if s.get("sample_id") and (cdir / f"{s['sample_id']}.wav").is_file()]

        if len(samples) >= self.max_wavs_per_cluster:
            # Replace shortest existing passive clip only if the new clip is meaningfully longer & confident
            shortest_idx = min(range(len(samples)), key=lambda i: int(samples[i].get("duration_ms") or 0))
            shortest_ms = int(samples[shortest_idx].get("duration_ms") or 0)
            if audio_ms <= shortest_ms + 300:
                return None
            dropped = samples.pop(shortest_idx)
            old_sid = str(dropped.get("sample_id") or "")
            if old_sid:
                try:
                    (cdir / f"{old_sid}.wav").unlink(missing_ok=True)
                except OSError:
                    pass

        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        sample_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
        wav_bytes = _pcm16_to_wav_bytes(pcm16, sample_rate=SAMPLE_RATE)
        wav_path = cdir / f"{sample_id}.wav"
        wav_path.write_bytes(wav_bytes)
        try:
            os.chmod(wav_path, 0o600)
        except OSError:
            pass

        samples.append(
            {
                "sample_id": sample_id,
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "duration_ms": audio_ms,
                "rms": round(float(rms), 1),
                "zone": (zone or "").strip()[:32],
                "text": " ".join((text_preview or "").split())[:200],
                "score": round(float(score), 4),
                "size_bytes": len(wav_bytes),
            }
        )
        return sample_id

    def _evict_overflow_unlocked(self, state: dict[str, Any]) -> None:
        clusters = state["clusters"]
        while len(clusters) > self.max_clusters:
            # Prefer evicting single-utterance oldest clusters before multi-utterance speakers
            victim_id = min(
                clusters.keys(),
                key=lambda cid: (
                    0 if int(clusters[cid].get("utterance_count") or 1) <= 1 else 1,
                    str(clusters[cid].get("last_seen_at") or ""),
                ),
            )
            clusters.pop(victim_id, None)
            shutil.rmtree(self.clusters_dir / victim_id, ignore_errors=True)

    def match_or_create(
        self,
        vec: Sequence[float],
        pcm16: bytes,
        *,
        threshold: float = DEFAULT_CLUSTER_THRESHOLD,
        zone: str = "",
        text_preview: str = "",
        allow_create: bool = True,
        allow_mutate: bool = True,
    ) -> dict[str, Any] | None:
        """Match an unknown speaker embedding to an existing `Osoba#N` cluster or spawn a new one."""
        vec_norm = _l2_normalize(vec)
        if not vec_norm:
            return None
        dim = len(vec_norm)
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        clean_zone = (zone or "").strip()[:32]
        clean_text = " ".join((text_preview or "").split())[:220]
        is_long_enough = len(pcm16) >= MIN_CLUSTER_CREATE_PCM_BYTES
        rms = pcm16_rms(pcm16) if pcm16 else 0.0
        eff_thresh = float(threshold) if is_long_enough else min(0.95, float(threshold) + 0.06)

        with self._locked():
            state = self._load_state_unlocked()
            clusters: dict[str, dict[str, Any]] = state["clusters"]

            scored: list[tuple[str, float]] = []
            for cid, rec in clusters.items():
                cent = rec.get("centroid")
                if not isinstance(cent, list) or len(cent) != dim:
                    continue
                scored.append((cid, cosine_similarity(vec_norm, cent)))
            scored.sort(key=lambda it: it[1], reverse=True)
            cluster_scores = {cid: round(sc, 4) for cid, sc in scored[:8]}

            if scored and scored[0][1] >= eff_thresh:
                best_cid, best_sc = scored[0]
                rec = clusters[best_cid]
                samples = rec.setdefault("samples", [])
                saved_sid: str | None = None
                if allow_mutate:
                    rec["utterance_count"] = int(rec.get("utterance_count") or 1) + 1
                    rec["last_seen_at"] = now_iso
                    if clean_zone:
                        rec["last_zone"] = clean_zone
                    if clean_text:
                        rec["last_text"] = clean_text
                    if is_long_enough and rms >= MIN_CLUSTER_SAMPLE_RMS:
                        emb_cnt = max(1, int(rec.get("embedding_count") or 1))
                        # Capped effective weight prevents drift while remaining adaptive across conversation
                        w = min(emb_cnt, 25)
                        old_c = rec["centroid"]
                        merged = [(float(a) * w + float(b)) / (w + 1) for a, b in zip(old_c, vec_norm)]
                        rec["centroid"] = _l2_normalize(merged)
                        rec["embedding_count"] = emb_cnt + 1
                        if len(samples) < self.max_wavs_per_cluster or best_sc >= float(threshold) + 0.04:
                            saved_sid = self._save_cluster_wav_unlocked(
                                best_cid,
                                pcm16,
                                zone=clean_zone,
                                text_preview=clean_text,
                                score=best_sc,
                                samples=samples,
                            )
                    self._save_state_unlocked(state)
                return {
                    "cluster_id": best_cid,
                    "display_name": str(rec.get("display_name") or format_cluster_display_name(best_cid)),
                    "cluster_new": False,
                    "cluster_score": round(float(best_sc), 4),
                    "cluster_samples": len(samples),
                    "cluster_utterances": int(rec.get("utterance_count") or 1),
                    "cluster_embedding_count": int(rec.get("embedding_count") or 1),
                    "sample_id": saved_sid,
                    "cluster_scores": cluster_scores,
                }

            if not (allow_create and allow_mutate and is_long_enough and rms >= MIN_CLUSTER_SAMPLE_RMS):
                return None

            num = int(state.get("next_id") or 1)
            cid = f"speaker_{num}"
            while cid in clusters:
                num += 1
                cid = f"speaker_{num}"
            state["next_id"] = num + 1
            disp = f"Osoba#{num}"
            samples_new: list[dict[str, Any]] = []
            saved_sid = self._save_cluster_wav_unlocked(
                cid,
                pcm16,
                zone=clean_zone,
                text_preview=clean_text,
                score=1.0,
                samples=samples_new,
                force_keep=True,
            )
            clusters[cid] = {
                "cluster_id": cid,
                "display_name": disp,
                "centroid": list(vec_norm),
                "embedding_count": 1,
                "utterance_count": 1,
                "first_seen_at": now_iso,
                "last_seen_at": now_iso,
                "last_zone": clean_zone,
                "last_text": clean_text,
                "samples": samples_new,
            }
            self._evict_overflow_unlocked(state)
            self._save_state_unlocked(state)
            cluster_scores[cid] = 1.0
            return {
                "cluster_id": cid,
                "display_name": disp,
                "cluster_new": True,
                "cluster_score": 1.0,
                "cluster_samples": len(samples_new),
                "cluster_utterances": 1,
                "cluster_embedding_count": 1,
                "sample_id": saved_sid,
                "cluster_scores": cluster_scores,
            }

    def update_text_preview(self, cluster_id: str, text_preview: str, *, sample_id: str | None = None) -> bool:
        cid = (cluster_id or "").strip().lower()
        clean_text = " ".join((text_preview or "").split())[:220]
        if not is_unknown_cluster_id(cid) or not clean_text:
            return False
        with self._locked():
            state = self._load_state_unlocked()
            rec = state["clusters"].get(cid)
            if not isinstance(rec, dict):
                return False
            rec["last_text"] = clean_text
            if sample_id:
                for sp in rec.get("samples") or []:
                    if sp.get("sample_id") == sample_id:
                        sp["text"] = clean_text[:200]
                        break
            self._save_state_unlocked(state)
            return True

    def list_clusters(self) -> list[dict[str, Any]]:
        """Return safe non-biometric metadata for all unknown clusters (NEVER exposes raw float centroids)."""
        with self._locked():
            state = self._load_state_unlocked()
            out: list[dict[str, Any]] = []
            for cid, rec in state["clusters"].items():
                if not isinstance(rec, dict):
                    continue
                cdir = self.clusters_dir / cid
                valid_samples: list[dict[str, Any]] = []
                total_bytes = 0
                for sp in rec.get("samples") or []:
                    sid = str(sp.get("sample_id") or "")
                    if not sid:
                        continue
                    wf = cdir / f"{sid}.wav"
                    if not wf.is_file():
                        continue
                    try:
                        sz = int(wf.stat().st_size)
                    except OSError:
                        sz = int(sp.get("size_bytes") or 0)
                    total_bytes += sz
                    valid_samples.append(
                        {
                            "sample_id": sid,
                            "created_at": sp.get("created_at"),
                            "duration_ms": int(sp.get("duration_ms") or 0),
                            "rms": sp.get("rms"),
                            "zone": str(sp.get("zone") or ""),
                            "text": str(sp.get("text") or ""),
                            "score": sp.get("score"),
                            "size_bytes": sz,
                        }
                    )
                valid_samples.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
                cent = rec.get("centroid") or []
                out.append(
                    {
                        "cluster_id": cid,
                        "display_name": str(rec.get("display_name") or format_cluster_display_name(cid)),
                        "number": cluster_number(cid) or 0,
                        "utterance_count": int(rec.get("utterance_count") or 1),
                        "embedding_count": int(rec.get("embedding_count") or 1),
                        "samples_count": len(valid_samples),
                        "dim": len(cent) if isinstance(cent, list) else 0,
                        "first_seen_at": rec.get("first_seen_at"),
                        "last_seen_at": rec.get("last_seen_at"),
                        "last_zone": str(rec.get("last_zone") or ""),
                        "last_text": str(rec.get("last_text") or ""),
                        "samples": valid_samples,
                        "size_bytes": total_bytes,
                    }
                )
            out.sort(key=lambda x: (str(x.get("last_seen_at") or ""), int(x.get("number") or 0)), reverse=True)
            return out

    def get_cluster_for_promotion(self, cluster_id: str) -> dict[str, Any] | None:
        """Read full cluster data + existing WAV file paths for safe promotion (non-destructive)."""
        cid = (cluster_id or "").strip().lower()
        if not is_unknown_cluster_id(cid):
            return None
        with self._locked():
            state = self._load_state_unlocked()
            rec = state["clusters"].get(cid)
            if not isinstance(rec, dict):
                return None
            cdir = self.clusters_dir / cid
            wav_items: list[dict[str, Any]] = []
            for sp in rec.get("samples") or []:
                sid = str(sp.get("sample_id") or "")
                wf = cdir / f"{sid}.wav"
                if sid and wf.is_file():
                    wav_items.append({**sp, "wav_path": wf})
            return {
                "cluster_id": cid,
                "display_name": str(rec.get("display_name") or format_cluster_display_name(cid)),
                "centroid": list(rec.get("centroid") or []),
                "embedding_count": int(rec.get("embedding_count") or 1),
                "utterance_count": int(rec.get("utterance_count") or 1),
                "first_seen_at": rec.get("first_seen_at"),
                "last_seen_at": rec.get("last_seen_at"),
                "last_zone": str(rec.get("last_zone") or ""),
                "last_text": str(rec.get("last_text") or ""),
                "wav_items": wav_items,
            }

    def get_cluster_sample_wav(self, cluster_id: str, sample_id: str) -> tuple[bytes, str]:
        cid = (cluster_id or "").strip().lower()
        sid = re.sub(r"[^a-z0-9_-]+", "", (sample_id or "").strip().lower())
        if not is_unknown_cluster_id(cid) or not sid:
            raise FileNotFoundError(f"Nieprawidłowy identyfikator próbki klastra: {cluster_id}/{sample_id}")
        base = self.clusters_dir.resolve()
        wav_path = (self.clusters_dir / cid / f"{sid}.wav").resolve()
        if not str(wav_path).startswith(str(base)) or not wav_path.is_file():
            raise FileNotFoundError(f"Nie znaleziono próbki klastra {cid}/{sid}")
        return wav_path.read_bytes(), f"alfred-cluster-{cid}-{sid}.wav"

    def merge_clusters(self, source_id: str, target_id: str) -> dict[str, Any]:
        """Merge `source_id` (`Osoba#A`) into `target_id` (`Osoba#B`): combine centroids, passive WAVs, and metadata."""
        src = (source_id or "").strip().lower()
        dst = (target_id or "").strip().lower()
        if not is_unknown_cluster_id(src) or not is_unknown_cluster_id(dst) or src == dst:
            raise ValueError("Wybierz dwa różne klastry nieznanych mówców (Osoba#)")
        with self._locked():
            state = self._load_state_unlocked()
            clusters = state["clusters"]
            s_rec = clusters.get(src)
            d_rec = clusters.get(dst)
            if not isinstance(s_rec, dict):
                raise FileNotFoundError(f"Nie znaleziono klastra źródłowego {src}")
            if not isinstance(d_rec, dict):
                raise FileNotFoundError(f"Nie znaleziono klastra docelowego {dst}")

            s_cent = s_rec.get("centroid") or []
            d_cent = d_rec.get("centroid") or []
            s_w = max(1, int(s_rec.get("embedding_count") or 1))
            d_w = max(1, int(d_rec.get("embedding_count") or 1))
            if len(s_cent) == len(d_cent) and d_cent:
                merged = [(float(a) * d_w + float(b) * s_w) / (d_w + s_w) for a, b in zip(d_cent, s_cent)]
                d_rec["centroid"] = _l2_normalize(merged)
            d_rec["embedding_count"] = d_w + s_w
            d_rec["utterance_count"] = int(d_rec.get("utterance_count") or 1) + int(s_rec.get("utterance_count") or 1)
            s_first = str(s_rec.get("first_seen_at") or "")
            d_first = str(d_rec.get("first_seen_at") or "")
            if s_first and (not d_first or s_first < d_first):
                d_rec["first_seen_at"] = s_first
            s_last = str(s_rec.get("last_seen_at") or "")
            d_last = str(d_rec.get("last_seen_at") or "")
            if s_last and (not d_last or s_last > d_last):
                d_rec["last_seen_at"] = s_last
                if s_rec.get("last_zone"):
                    d_rec["last_zone"] = s_rec["last_zone"]
                if s_rec.get("last_text"):
                    d_rec["last_text"] = s_rec["last_text"]

            # Copy passive WAV clips from source -> target up to max_wavs_per_cluster
            src_dir = self.clusters_dir / src
            dst_dir = self.clusters_dir / dst
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst_samples: list[dict[str, Any]] = list(d_rec.get("samples") or [])
            moved_wavs = 0
            for sp in sorted(s_rec.get("samples") or [], key=lambda x: int(x.get("duration_ms") or 0), reverse=True):
                sid = str(sp.get("sample_id") or "")
                swf = src_dir / f"{sid}.wav"
                if not sid or not swf.is_file():
                    continue
                if len(dst_samples) >= self.max_wavs_per_cluster:
                    break
                new_sid = sid if not (dst_dir / f"{sid}.wav").exists() else f"{sid}_{uuid.uuid4().hex[:4]}"
                dwf = dst_dir / f"{new_sid}.wav"
                dwf.write_bytes(swf.read_bytes())
                try:
                    os.chmod(dwf, 0o600)
                except OSError:
                    pass
                dst_samples.append({**sp, "sample_id": new_sid})
                moved_wavs += 1
            d_rec["samples"] = dst_samples
            clusters.pop(src, None)
            shutil.rmtree(src_dir, ignore_errors=True)
            self._save_state_unlocked(state)
            return {
                "ok": True,
                "source_cluster_id": src,
                "target_cluster_id": dst,
                "target_display_name": str(d_rec.get("display_name") or format_cluster_display_name(dst)),
                "moved_wavs": moved_wavs,
                "utterance_count": int(d_rec["utterance_count"]),
                "samples_count": len(dst_samples),
            }

    def delete_cluster(self, cluster_id: str) -> dict[str, Any]:
        cid = (cluster_id or "").strip().lower()
        if not is_unknown_cluster_id(cid):
            raise ValueError(f"Nieprawidłowy cluster_id: {cluster_id!r}")
        with self._locked():
            state = self._load_state_unlocked()
            existed = cid in state["clusters"]
            state["clusters"].pop(cid, None)
            cdir = self.clusters_dir / cid
            wavs_deleted = len(list(cdir.glob("*.wav"))) if cdir.is_dir() else 0
            shutil.rmtree(cdir, ignore_errors=True)
            self._save_state_unlocked(state)
            return {"ok": True, "deleted": 1 if existed else 0, "wav_samples_deleted": wavs_deleted, "cluster_id": cid}

    def clear_all(self) -> dict[str, Any]:
        with self._locked():
            state = self._load_state_unlocked()
            n_clusters = len(state["clusters"])
            wavs_deleted = 0
            if self.clusters_dir.is_dir():
                for wf in self.clusters_dir.rglob("*.wav"):
                    wavs_deleted += 1
                shutil.rmtree(self.clusters_dir, ignore_errors=True)
            self._save_state_unlocked(self._empty_state())
            return {"ok": True, "deleted": n_clusters, "wav_samples_deleted": wavs_deleted}

    def storage_summary(self) -> dict[str, int]:
        items = self.list_clusters()
        wavs = sum(int(c.get("samples_count") or 0) for c in items)
        sz = sum(int(c.get("size_bytes") or 0) for c in items)
        if self.index_path.is_file():
            try:
                sz += int(self.index_path.stat().st_size)
            except OSError:
                pass
        return {"clusters": len(items), "wav_samples": wavs, "size_bytes": sz}


class SpeakerIdentifier:
    """Matches an utterance PCM segment against enrolled local voice profiles + continuous unknown clusters."""

    def __init__(
        self,
        *,
        extractor: Callable[[bytes], Sequence[float]],
        profiles: Mapping[str, Sequence[float]] | None = None,
        sample_counts: Mapping[str, int] | None = None,
        updated_at: Mapping[str, str] | None = None,
        threshold: float = 0.62,
        min_margin: float = 0.06,
        cluster_threshold: float = DEFAULT_CLUSTER_THRESHOLD,
        model_name: str = "speaker-onnx",
        profiles_path: str | Path | None = None,
        cluster_store: UnknownSpeakerClusterStore | None = None,
        enable_unknown_clustering: bool = True,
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
        self.cluster_threshold = float(cluster_threshold)
        self.model_name = model_name
        self.profiles_path = Path(profiles_path) if profiles_path else None
        if cluster_store is not None:
            self.cluster_store: UnknownSpeakerClusterStore | None = cluster_store
        elif enable_unknown_clustering and self.profiles_path is not None:
            self.cluster_store = UnknownSpeakerClusterStore(self.profiles_path.parent, model_name=self.model_name)
        else:
            self.cluster_store = None
        self._last_mtime_ns: int = 0
        self._last_cfg_mtime_ns: int = 0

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

    def merge_embedding(self, person_id: str, vec: Sequence[float], *, weight: int = 1) -> list[float]:
        """Merge a pre-extracted speaker embedding centroid into `person_id`'s voiceprint profile."""
        pid = (person_id or "").strip().lower()
        if not pid or pid in ("auto", "unknown") or is_unknown_cluster_id(pid):
            raise ValueError(f"Nieprawidłowe person_id do rejestracji głosu: {person_id!r}")
        v_norm = _l2_normalize(vec)
        if not v_norm:
            raise ValueError("Empty speaker embedding vector")
        w_add = max(1, int(weight))
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            if pid in self.profiles and len(self.profiles[pid]) == len(v_norm):
                prev = self.profiles[pid]
                n = max(1, self.sample_counts.get(pid, 1))
                merged = [(a * n + b * w_add) / (n + w_add) for a, b in zip(prev, v_norm)]
                self.profiles[pid] = _l2_normalize(merged)
                self.sample_counts[pid] = n + w_add
            else:
                self.profiles[pid] = list(v_norm)
                self.sample_counts[pid] = w_add
            self.updated_at[pid] = now_iso
            return list(self.profiles[pid])

    def identify_with_embedding(self, pcm16: bytes) -> tuple[dict[str, Any], list[float]]:
        """Extract 512-dim embedding ONCE and match against enrolled known profiles (without mutating unknown clusters)."""
        t0 = time.monotonic()
        if self.profiles_path is not None:
            self.reload_if_changed()
        with self._lock:
            profs = {k: list(v) for k, v in self.profiles.items()}
            enrolled_ids = sorted(profs.keys())
            thresh = float(self.threshold)
            margin_req = float(self.min_margin)
            cl_thresh = float(self.cluster_threshold)
        base: dict[str, Any] = {
            "available": True,
            "model": self.model_name,
            "enrolled_count": len(enrolled_ids),
            "enrolled_persons": enrolled_ids,
            "threshold": round(thresh, 3),
            "min_margin": round(margin_req, 3),
            "cluster_threshold": round(cl_thresh, 3),
            "is_unknown_cluster": False,
        }
        if len(pcm16) < MIN_IDENTIFY_PCM_BYTES:
            return (
                {
                    **base,
                    "detected_speaker": "unknown",
                    "detected_name": "Za krótkie nagranie",
                    "score": 0.0,
                    "margin": 0.0,
                    "second_best": None,
                    "confident": False,
                    "scores": {},
                    "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                    "reason": "audio_too_short",
                },
                [],
            )
        if not profs and self.cluster_store is None:
            return (
                {
                    **base,
                    "detected_speaker": "unknown",
                    "detected_name": "Brak wzorców głosu",
                    "score": 0.0,
                    "margin": 0.0,
                    "second_best": None,
                    "confident": False,
                    "scores": {},
                    "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                    "reason": "no_profiles_enrolled",
                },
                [],
            )
        vec = [float(x) for x in self.extractor(pcm16)]
        dt_ms = round((time.monotonic() - t0) * 1000, 1)
        if not vec:
            return (
                {
                    **base,
                    "detected_speaker": "unknown",
                    "detected_name": "Za krótkie nagranie",
                    "score": 0.0,
                    "margin": 0.0,
                    "second_best": None,
                    "confident": False,
                    "scores": {},
                    "latency_ms": dt_ms,
                    "reason": "audio_too_short",
                },
                [],
            )
        if not profs:
            return (
                {
                    **base,
                    "detected_speaker": "unknown",
                    "detected_name": "Brak wzorców głosu",
                    "score": 0.0,
                    "margin": 0.0,
                    "second_best": None,
                    "confident": False,
                    "scores": {},
                    "latency_ms": dt_ms,
                    "reason": "no_profiles_enrolled",
                },
                vec,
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
            return (
                {
                    **base,
                    "detected_speaker": "unknown",
                    "detected_name": "Nieznany głos",
                    "score": round(float(best_score), 4),
                    "margin": round(float(margin), 4),
                    "second_best": second_id,
                    "confident": False,
                    "scores": scores_map,
                    "latency_ms": dt_ms,
                    "reason": "below_threshold",
                },
                vec,
            )
        if len(scored) > 1 and (best_score - second_score) < margin_req:
            return (
                {
                    **base,
                    "detected_speaker": "unknown",
                    "detected_name": "Nieznany głos",
                    "score": round(float(best_score), 4),
                    "margin": round(float(margin), 4),
                    "second_best": second_id,
                    "confident": False,
                    "scores": scores_map,
                    "latency_ms": dt_ms,
                    "reason": "ambiguous_margin",
                },
                vec,
            )
        return (
            {
                **base,
                "detected_speaker": best_id,
                "detected_name": best_id.capitalize(),
                "score": round(float(best_score), 4),
                "margin": round(float(margin), 4),
                "second_best": second_id,
                "confident": True,
                "scores": scores_map,
                "latency_ms": dt_ms,
                "reason": "matched",
            },
            vec,
        )

    def apply_unknown_clustering(
        self,
        bio: dict[str, Any],
        vec: Sequence[float],
        pcm16: bytes,
        *,
        zone: str = "",
        text_preview: str = "",
        allow_create: bool = True,
        allow_mutate: bool = True,
    ) -> dict[str, Any]:
        """Assign an unmatched voice to an `Osoba#N` cluster with continuous passive sampling (STRICT_LOCAL)."""
        out = dict(bio)
        if out.get("confident") or not vec or self.cluster_store is None:
            out.setdefault("is_unknown_cluster", False)
            return out
        reason = str(out.get("reason") or "")
        cl_thresh = float(self.cluster_threshold)
        eff_create = bool(allow_create)
        if reason == "ambiguous_margin":
            # Two known residents scored close — never spawn a phantom cluster; only match a clearly stronger existing cluster
            eff_create = False
            cl_thresh = min(0.95, max(cl_thresh + 0.06, float(out.get("score") or 0.0) + 0.03))
        elif reason not in ("no_profiles_enrolled", "below_threshold"):
            out.setdefault("is_unknown_cluster", False)
            return out

        cl = self.cluster_store.match_or_create(
            vec,
            pcm16,
            threshold=cl_thresh,
            zone=zone,
            text_preview=text_preview,
            allow_create=eff_create,
            allow_mutate=allow_mutate,
        )
        if cl is None:
            out["is_unknown_cluster"] = False
            return out

        out["known_best_score"] = round(float(out.get("score") or 0.0), 4)
        out["detected_speaker"] = cl["cluster_id"]
        out["detected_name"] = cl["display_name"]
        out["confident"] = False  # Unknown cluster NEVER bypasses Resident-Only Wake!
        out["is_unknown_cluster"] = True
        out["cluster_id"] = cl["cluster_id"]
        out["cluster_new"] = bool(cl["cluster_new"])
        out["cluster_score"] = round(float(cl["cluster_score"]), 4)
        out["score"] = round(float(cl["cluster_score"]), 4)
        out["cluster_samples"] = int(cl["cluster_samples"])
        out["cluster_utterances"] = int(cl["cluster_utterances"])
        out["cluster_embedding_count"] = int(cl["cluster_embedding_count"])
        out["cluster_sample_id"] = cl.get("sample_id")
        out["cluster_scores"] = dict(cl.get("cluster_scores") or {})
        out["reason"] = "unknown_cluster_created" if cl["cluster_new"] else "unknown_cluster_matched"
        return out

    def identify_dict(
        self,
        pcm16: bytes,
        *,
        zone: str = "",
        text_preview: str = "",
        allow_cluster: bool = True,
        allow_create: bool = True,
        allow_mutate: bool = True,
    ) -> dict[str, Any]:
        """Run local voice biometrics + optional continuous unknown-speaker clustering (never exposes raw vectors)."""
        bio, vec = self.identify_with_embedding(pcm16)
        if allow_cluster and self.cluster_store is not None and vec and not bio.get("confident"):
            bio = self.apply_unknown_clustering(
                bio,
                vec,
                pcm16,
                zone=zone,
                text_preview=text_preview,
                allow_create=allow_create,
                allow_mutate=allow_mutate,
            )
        return bio

    def as_gateway_resolver(self) -> Callable[[UtteranceSegment], str]:
        """Return a `speaker_resolver(segment) -> person_id` callback for `AudioGateway` (with live file hot-reload)."""
        def _resolve(seg: UtteranceSegment) -> str:
            if self.profiles_path is not None:
                self.reload_if_changed()
            m = self.identify(seg.pcm)
            if m.confident or self.cluster_store is None:
                return m.person_id
            res = self.identify_dict(seg.pcm, zone=seg.zone, allow_cluster=True)
            return str(res.get("detected_speaker") or "unknown")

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

    def reload_config_if_changed(self) -> bool:
        """Hot-reload persisted thresholds from `<profiles_dir>/config.json` when updated."""
        if self.profiles_path is None:
            return False
        cfg_path = self.profiles_path.parent / "config.json"
        if not cfg_path.is_file():
            return False
        try:
            mtime = cfg_path.stat().st_mtime_ns
        except OSError:
            return False
        if mtime == self._last_cfg_mtime_ns:
            return False
        cfg = load_biometrics_config(self.profiles_path.parent)
        with self._lock:
            if "threshold" in cfg:
                self.threshold = cfg["threshold"]
            if "min_margin" in cfg:
                self.min_margin = cfg["min_margin"]
            if "cluster_threshold" in cfg:
                self.cluster_threshold = cfg["cluster_threshold"]
            self._last_cfg_mtime_ns = mtime
        return bool(cfg)

    def reload_if_changed(self) -> bool:
        cfg_changed = self.reload_config_if_changed()
        if self.profiles_path is None:
            return cfg_changed
        if not self.profiles_path.is_file():
            # File was removed (e.g. biometrics wipe / factory reset): clear in-memory profiles cleanly
            with self._lock:
                if self.profiles or self._last_mtime_ns != 0:
                    self.profiles.clear()
                    self.sample_counts.clear()
                    self.updated_at.clear()
                    self._last_mtime_ns = 0
                    return True
            return cfg_changed
        try:
            mtime = self.profiles_path.stat().st_mtime_ns
        except OSError:
            return cfg_changed
        if mtime != self._last_mtime_ns:
            try:
                return self.reload_from_file(self.profiles_path) or cfg_changed
            except Exception as exc:
                log.debug("Hot-reload of speaker profiles skipped: %s", exc)
        return cfg_changed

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
    cluster_threshold: float | None = None,
    num_threads: int = 2,
) -> SpeakerIdentifier | None:
    """Build production local CPU ONNX `SpeakerIdentifier` and load persisted local voiceprints + unknown clusters."""
    mp = Path(model_path) if model_path else discover_speaker_model_path()
    if mp is None or not mp.is_file():
        return None
    eff_profiles = Path(
        profiles_path
        or os.environ.get("ALFRED_VOICEPRINTS_FILE", "").strip()
        or "/data/voiceprints/profiles.json"
    )
    persisted_cfg = load_biometrics_config(eff_profiles.parent)
    eff_thresh = (
        float(threshold)
        if threshold is not None
        else float(
            persisted_cfg.get(
                "threshold",
                os.environ.get("ALFRED_SPEAKER_THRESHOLD", str(DEFAULT_SPEAKER_THRESHOLD)),
            )
        )
    )
    eff_margin = (
        float(min_margin)
        if min_margin is not None
        else float(
            persisted_cfg.get(
                "min_margin",
                os.environ.get("ALFRED_SPEAKER_MIN_MARGIN", str(DEFAULT_SPEAKER_MIN_MARGIN)),
            )
        )
    )
    eff_cl_thresh = (
        float(cluster_threshold)
        if cluster_threshold is not None
        else float(
            persisted_cfg.get(
                "cluster_threshold",
                os.environ.get("ALFRED_CLUSTER_THRESHOLD", str(DEFAULT_CLUSTER_THRESHOLD)),
            )
        )
    )
    ext = SherpaSpeakerExtractor(mp, num_threads=num_threads)
    ident = SpeakerIdentifier(
        extractor=ext.extract,
        threshold=eff_thresh,
        min_margin=eff_margin,
        cluster_threshold=eff_cl_thresh,
        model_name=ext.model_name,
        profiles_path=eff_profiles,
    )
    if persisted_cfg:
        try:
            ident._last_cfg_mtime_ns = (eff_profiles.parent / "config.json").stat().st_mtime_ns
        except OSError:
            pass
    if eff_profiles.is_file():
        try:
            ident.reload_from_file(eff_profiles)
        except Exception as exc:
            log.warning("Could not load voiceprints from %s: %s", eff_profiles, exc)
    # Self-healing persistence: if profiles.json is empty/missing but saved WAV samples exist, rebuild centroids!
    samples_dir = eff_profiles.parent / "samples"
    if not ident.profiles and samples_dir.is_dir():
        rebuilt_any = False
        for pdir in sorted(samples_dir.iterdir()):
            if not pdir.is_dir():
                continue
            pcms: list[bytes] = []
            for wf in sorted(pdir.glob("*.wav")):
                try:
                    with wave.open(str(wf), "rb") as wfh:
                        if wfh.getnchannels() == 1 and wfh.getsampwidth() == 2 and wfh.getframerate() == SAMPLE_RATE:
                            pcms.append(wfh.readframes(wfh.getnframes()))
                except Exception:
                    continue
            if pcms and ident.rebuild_profile_from_pcms(pdir.name, pcms) is not None:
                rebuilt_any = True
        if rebuilt_any:
            try:
                ident.save_profiles()
                log.info("Auto-rebuilt %d voiceprint profiles from persisted WAV samples in %s", len(ident.profiles), samples_dir)
            except Exception as exc:
                log.warning("Could not save auto-rebuilt voiceprints: %s", exc)
    cl_cnt = len(ident.cluster_store.list_clusters()) if ident.cluster_store is not None else 0
    log.info(
        "Loaded local speaker biometrics %s (dim=%d, threshold=%.2f, margin=%.2f, cluster_threshold=%.2f, enrolled=%d, unknown_clusters=%d)",
        ext.model_name,
        ext.dim,
        eff_thresh,
        eff_margin,
        eff_cl_thresh,
        len(ident.profiles),
        cl_cnt,
    )
    return ident
