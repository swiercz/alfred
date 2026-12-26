"""Local Polish Text-to-Speech engines on CPU (Piper, Supertonic-3, Pokka, Wilga)
with streaming sentence-by-sentence synthesis and an ElevenLabs-ready cloud interface gated by EgressGuard.

Supported local offline Polish TTS engines (zero cloud egress, zero PyTorch):
- `piper`: Piper VITS ONNX (22.05 kHz, ~40–120 ms/sentence, voices: `pl_PL-gosia-medium`, `pl_PL-darkman-medium`).
- `wilga`: lion-ai/wilga ONNX (24 kHz, ~200 ms/sentence, 7 native Polish voices: `dorota`, `marta`, `zosia`, `nela`, `tomasz`, `kuba`, `jerzy`).
- `supertonic-3`: Supertone/supertonic-3 ONNX (44.1 kHz, 31 langs incl. `pl`, 10 voices: `M1..M5`, `F1..F5`, configurable `total_steps`).
- `pokka`: bgub/pokka Q8 Rust SIMD (24 kHz, 25 langs incl. `pl`, native `pl` + cross-lingual voices).
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Protocol

log = logging.getLogger("alfred.tts")

VALID_TTS_ENGINES: tuple[str, ...] = ("piper", "wilga", "supertonic-3", "pokka")
MIN_TTS_SPEED: float = 0.5
MAX_TTS_SPEED: float = 2.0
DEFAULT_TTS_SPEED: float = 1.0


def normalize_tts_speed(raw: Any, *, default: float = DEFAULT_TTS_SPEED, strict: bool = False) -> float:
    """Parse and clamp/validate global speech speed multiplier in [0.50, 2.00] (1.0 = normal)."""
    if raw is None or raw == "":
        return round(float(default), 2)
    try:
        val = float(str(raw).strip().replace(",", "."))
    except (TypeError, ValueError) as exc:
        if strict:
            raise ValueError(f"Nieprawidłowa szybkość mowy TTS: {raw!r} (oczekiwano liczby z zakresu 0.5–2.0)") from exc
        return round(float(default), 2)
    if val != val:  # NaN guard
        if strict:
            raise ValueError("Nieprawidłowa szybkość mowy TTS (NaN)")
        return round(float(default), 2)
    if strict and (val < MIN_TTS_SPEED or val > MAX_TTS_SPEED):
        raise ValueError(f"Szybkość mowy musi mieścić się w zakresie {MIN_TTS_SPEED:.2f}–{MAX_TTS_SPEED:.2f} (podano {val:.2f})")
    return round(max(MIN_TTS_SPEED, min(MAX_TTS_SPEED, val)), 2)


def time_stretch_pcm16_preserve_pitch(pcm16: bytes, sample_rate: int, speed: float) -> bytes:
    """Pitch-preserving WSOLA time-stretch on mono PCM16 bytes via `ffmpeg -af atempo=...` (unchanged timbre)."""
    spd = normalize_tts_speed(speed)
    if not pcm16 or abs(spd - 1.0) < 0.01:
        return pcm16
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        log.warning("ffmpeg not available for pitch-preserving time-stretch (speed=%.2f); returning original audio", spd)
        return pcm16
    # Chain atempo filters cleanly if ever outside single-stage [0.5, 2.0]
    factors: list[str] = []
    rem = spd
    while rem > 2.0:
        factors.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        factors.append("atempo=0.5")
        rem /= 0.5
    factors.append(f"atempo={rem:.4f}")
    af = ",".join(factors)
    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "s16le",
                "-ar",
                str(int(sample_rate)),
                "-ac",
                "1",
                "-i",
                "pipe:0",
                "-filter:a",
                af,
                "-f",
                "s16le",
                "-ar",
                str(int(sample_rate)),
                "-ac",
                "1",
                "pipe:1",
            ],
            input=pcm16,
            capture_output=True,
            timeout=15,
            check=True,
        )
        return proc.stdout if proc.stdout else pcm16
    except Exception as exc:
        log.warning("Pitch-preserving atempo time-stretch failed (speed=%.2f): %s; returning original audio", spd, exc)
        return pcm16

_PIPER_VOICE_LABELS: dict[str, str] = {
    "pl_PL-darkman-medium": "Alfred (męski — darkman)",
    "pl_PL-gosia-medium": "Gosia (żeński — gosia)",
}

_WILGA_VOICE_LABELS: dict[str, str] = {
    "tomasz": "Tomasz (męski, baryton)",
    "kuba": "Kuba (męski, młody)",
    "jerzy": "Jerzy (męski, starszy)",
    "dorota": "Dorota (żeński, dojrzały)",
    "marta": "Marta (żeński, ciepły)",
    "zosia": "Zosia (żeński, młody)",
    "nela": "Nela (żeński, spokojny)",
}

_SUPERTONIC_VOICE_LABELS: dict[str, str] = {
    "M1": "M1 (męski 1 — domyślny)",
    "M2": "M2 (męski 2)",
    "M3": "M3 (męski 3)",
    "M4": "M4 (męski 4)",
    "M5": "M5 (męski 5)",
    "F1": "F1 (żeński 1)",
    "F2": "F2 (żeński 2)",
    "F3": "F3 (żeński 3)",
    "F4": "F4 (żeński 4)",
    "F5": "F5 (żeński 5)",
}

_POKKA_CURATED_VOICES: list[tuple[str, str]] = [
    ("pl", "Polski domyślny (pl)"),
    ("en-gb-m2", "Brytyjski męski 2 (en-gb-m2, styl Alfreda)"),
    ("en-gb-m", "Brytyjski męski (en-gb-m)"),
    ("en-us-m", "Amerykański męski (en-us-m)"),
    ("en-gb-f", "Brytyjski żeński (en-gb-f)"),
    ("en-us-f", "Amerykański żeński (en-us-f)"),
    ("de", "Niemiecki preset (de, mówi po PL)"),
    ("cs", "Czeski preset (cs, mówi po PL)"),
    ("fr", "Francuski preset (fr, mówi po PL)"),
]

TTS_ENGINE_META: dict[str, dict[str, Any]] = {
    "piper": {
        "id": "piper",
        "name": "Piper VITS (ONNX)",
        "sample_rate": 22050,
        "default_voice": "pl_PL-darkman-medium",
        "description": "Klasyczny, ultraszybki polski ONNX (~80–150 ms/zdanie, 22 kHz). Najmniejsze opóźnienie do odpowiedzi głosowych na żywo.",
    },
    "wilga": {
        "id": "wilga",
        "name": "Wilga (lion-ai, ONNX)",
        "sample_rate": 24000,
        "default_voice": "tomasz",
        "description": "Lekki polski model 24 kHz (~200 ms/zdanie, 24 MB ONNX) z własną normalizacją polskich dat/liczb i 7 polskimi głosami.",
    },
    "supertonic-3": {
        "id": "supertonic-3",
        "name": "Supertonic-3 (Supertone, ONNX)",
        "sample_rate": 44100,
        "default_voice": "M1",
        "description": "Wysoka jakość studyjna 44,1 kHz (31 języków w tym PL, 10 stylów M1–M5 / F1–F5, regulowane kroki dyfuzji).",
    },
    "pokka": {
        "id": "pokka",
        "name": "Pokka 1.0 Q8 (bgub, Rust SIMD)",
        "sample_rate": 24000,
        "default_voice": "pl",
        "description": "Wielojęzyczny model neuronowy 24 kHz w natywnym Rust SIMD (Q8, natywny głos PL + głosy cross-lingual).",
    },
}


def float32_to_pcm16(audio: Any) -> bytes:
    """Convert a 1D/2D float32 numpy waveform (or nested float sequence) in [-1.0, 1.0] into mono PCM16 bytes."""
    try:
        import numpy as np  # noqa: PLC0415

        flat = np.asarray(audio, dtype=np.float32).reshape(-1)
        if flat.size == 0:
            return b""
        clipped = np.clip(flat, -1.0, 1.0)
        return (clipped * 32767.0).astype("<i2").tobytes()
    except ImportError:
        import array  # noqa: PLC0415

        def _flatten(seq: Any) -> list[float]:
            out: list[float] = []
            for item in seq:
                if isinstance(item, (list, tuple)):
                    out.extend(_flatten(item))
                else:
                    out.append(float(item))
            return out

        vals = _flatten(audio)
        if not vals:
            return b""
        buf = array.array("h", (int(max(-1.0, min(1.0, v)) * 32767.0) for v in vals))
        return buf.tobytes()


def normalize_tts_engine(raw: str | None) -> str:
    val = (raw or "").strip().lower().replace("_", "-")
    if val in ("supertonic", "supertonic3", "supertonic-3"):
        return "supertonic-3"
    if val in ("pokka", "pokka-tts", "pokka-q8"):
        return "pokka"
    if val in ("wilga", "lion-ai/wilga"):
        return "wilga"
    if val in ("piper", "piper-tts", ""):
        return "piper"
    raise ValueError(f"Nieobsługiwany silnik TTS: {raw!r} (dozwolone: {', '.join(VALID_TTS_ENGINES)})")


def resolve_tts_models_dir(models_dir: str | Path | None = None) -> Path:
    if models_dir:
        return Path(models_dir)
    env_dir = os.environ.get("ALFRED_TTS_MODELS_DIR", "").strip()
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    for cand in (Path("/models/tts"), Path("/srv/models/tts")):
        if cand.is_dir():
            return cand
    return Path(env_dir or "/srv/models/tts")


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "", (raw or "").strip())


@dataclass(frozen=True)
class SynthesisResult:
    pcm16: bytes
    sample_rate: int
    model: str
    latency_ms: float
    text: str

    @property
    def duration_ms(self) -> int:
        return int(len(self.pcm16) / (self.sample_rate * 2) * 1000)

    def to_wav_bytes(self) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(self.pcm16)
        return buf.getvalue()


class TTSBackend(Protocol):
    model_name: str
    sample_rate: int

    def synthesize(self, text: str) -> SynthesisResult: ...


class PiperTTSBackend:
    """Local CPU Polish TTS using Piper VITS ONNX (`piper-tts`). Zero cloud egress."""

    def __init__(
        self,
        model_path: str | Path,
        *,
        config_path: str | Path | None = None,
        num_threads: int = 4,
        speed: float = DEFAULT_TTS_SPEED,
        length_scale: float | None = None,
        noise_scale: float = 0.667,
        noise_w_scale: float = 0.8,
    ) -> None:
        import onnxruntime as ort  # noqa: PLC0415

        try:
            from piper_tts.voice import PiperVoice  # noqa: PLC0415
        except ImportError:
            from piper.voice import PiperVoice  # noqa: PLC0415

        self.model_path = Path(model_path)
        self.config_path = Path(config_path) if config_path else Path(f"{self.model_path}.json")
        if not self.model_path.is_file():
            raise FileNotFoundError(f"Piper ONNX model not found: {self.model_path}")

        # Build bounded-thread ORT session first to avoid 48-thread cpuset affinity thrashing in Docker
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = int(num_threads)
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(str(self.model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        if hasattr(PiperVoice, "from_session"):
            self._voice = PiperVoice.from_session(session, config_path=str(self.config_path))
        else:
            from piper_tts.config import PiperConfig  # noqa: PLC0415
            import json  # noqa: PLC0415

            cfg = PiperConfig.from_dict(json.loads(self.config_path.read_text(encoding="utf-8")))
            self._voice = PiperVoice(session=session, config=cfg)

        self.sample_rate = int(self._voice.config.sample_rate)
        self.model_name = f"piper:{self.model_path.stem}"
        self.speed = normalize_tts_speed(speed)
        # VITS length_scale scales phoneme duration ONLY (preserves exact voice pitch/timbre):
        # speed > 1.0 -> smaller length_scale (faster); speed < 1.0 -> larger length_scale (slower).
        base_ls = float(length_scale) if length_scale is not None else float(getattr(self._voice.config, "length_scale", 1.0) or 1.0)
        self.length_scale = round(base_ls / self.speed, 4)
        self.noise_scale = noise_scale
        self.noise_w_scale = noise_w_scale

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text="")
        t0 = time.monotonic()
        chunks: list[bytes] = []
        # piper-tts 1.3+ yields AudioChunk objects from .synthesize(text, syn_config=...); older versions use .synthesize_stream_raw()
        if hasattr(self._voice, "synthesize_stream_raw"):
            for raw in self._voice.synthesize_stream_raw(
                cleaned,
                length_scale=self.length_scale,
                noise_scale=self.noise_scale,
                noise_w=self.noise_w_scale,
            ):
                chunks.append(raw)
        else:
            syn_cfg = None
            try:
                from piper_tts.config import SynthesisConfig  # noqa: PLC0415

                syn_cfg = SynthesisConfig(
                    length_scale=self.length_scale,
                    noise_scale=self.noise_scale,
                    noise_w_scale=self.noise_w_scale,
                )
            except Exception:
                try:
                    from piper.config import SynthesisConfig  # noqa: PLC0415

                    syn_cfg = SynthesisConfig(
                        length_scale=self.length_scale,
                        noise_scale=self.noise_scale,
                        noise_w_scale=self.noise_w_scale,
                    )
                except Exception:
                    syn_cfg = None
            for chunk in (
                self._voice.synthesize(cleaned, syn_config=syn_cfg)
                if syn_cfg is not None
                else self._voice.synthesize(cleaned)
            ):
                chunks.append(chunk.audio_int16_bytes)
        pcm = b"".join(chunks)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return SynthesisResult(
            pcm16=pcm,
            sample_rate=self.sample_rate,
            model=self.model_name,
            latency_ms=elapsed_ms,
            text=cleaned,
        )


class MockTTSBackend:
    """Deterministic local TTS backend for unit tests (generates silent PCM proportional to text length)."""

    def __init__(self, *, sample_rate: int = 22050, model_name: str = "mock-tts") -> None:
        self.sample_rate = sample_rate
        self.model_name = model_name
        self.calls: list[str] = []

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = " ".join((text or "").split())
        self.calls.append(cleaned)
        n_samples = max(1, int(self.sample_rate * min(5.0, 0.05 * len(cleaned))))
        return SynthesisResult(
            pcm16=b"\x00\x00" * n_samples,
            sample_rate=self.sample_rate,
            model=self.model_name,
            latency_ms=1.0,
            text=cleaned,
        )


class StreamingTTSSynthesizer:
    """Streams sentences (e.g. from SentenceChunker / TurnHandler) into TTS audio chunks immediately."""

    def __init__(self, backend: TTSBackend, *, fallback: TTSBackend | None = None) -> None:
        self.backend = backend
        self.fallback = fallback

    def synthesize_one(self, sentence: str, *, strict_local: bool = False) -> SynthesisResult | None:
        text = (sentence or "").strip()
        if not text:
            return None
        if strict_local and self.fallback is not None and getattr(self.backend, "is_cloud", False):
            return self.fallback.synthesize(text)
        try:
            res = self.backend.synthesize(text)
            if res.pcm16:
                return res
        except Exception:
            if self.fallback is not None:
                return self.fallback.synthesize(text)
            raise
        return None

    def stream_sentences(self, sentences: Iterable[str], *, strict_local: bool = False) -> Iterator[SynthesisResult]:
        for sentence in sentences:
            res = self.synthesize_one(sentence, strict_local=strict_local)
            if res is not None and res.pcm16:
                yield res


class ElevenLabsTTSBackend:
    """ElevenLabs streaming TTS backend gated by EgressGuard (never sends STRICT_LOCAL text)."""

    is_cloud = True

    def __init__(
        self,
        *,
        egress,
        voice_id: str | None = None,
        api_key: str | None = None,
        model_id: str = "eleven_flash_v2_5",
        sample_rate: int = 24000,
        timeout: int = 20,
    ) -> None:
        self.egress = egress
        self.voice_id = voice_id or os.environ.get("ELEVENLABS_VOICE_ID", "")
        self.api_key = api_key or os.environ.get("ELEVENLABS_API_KEY", "")
        self.model_id = model_id
        self.sample_rate = sample_rate
        self.timeout = timeout
        self.model_name = f"elevenlabs:{model_id}"

    def synthesize(
        self,
        text: str,
        *,
        data_classes: set[str] | frozenset[str] = frozenset(),
    ) -> SynthesisResult:
        import json  # noqa: PLC0415
        import urllib.request  # noqa: PLC0415

        cleaned = " ".join((text or "").split())
        if not cleaned:
            return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text="")

        payload = json.dumps(
            {
                "text": cleaned,
                "model_id": self.model_id,
                "language_code": "pl",
            }
        ).encode("utf-8")

        # Mandatory EgressGuard gate BEFORE touching the network
        self.egress.check_and_log(
            destination="elevenlabs",
            model=self.model_id,
            purpose="voice_tts",
            payload_bytes=len(payload),
            data_classes=data_classes,
        )
        if not self.api_key or not self.voice_id:
            raise RuntimeError("ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID must be configured")

        t0 = time.monotonic()
        url = (
            f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}/stream"
            f"?output_format=pcm_{self.sample_rate}"
        )
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "xi-api-key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/octet-stream",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            pcm = resp.read()
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return SynthesisResult(
            pcm16=pcm,
            sample_rate=self.sample_rate,
            model=self.model_name,
            latency_ms=elapsed_ms,
            text=cleaned,
        )


# ---------------------------------------------------------------------------
# Multi-Engine Offline Polish Backends: Supertonic-3, Pokka 1.0 Q8, Wilga
# ---------------------------------------------------------------------------

_ENGINE_CACHE_LOCK = threading.Lock()
_SUPERTONIC_RUNTIME_CACHE: dict[tuple[str, int], tuple[Any, threading.Lock]] = {}
_POKKA_RUNTIME_CACHE: dict[str, tuple[Any, threading.Lock]] = {}
_WILGA_RUNTIME_CACHE: dict[tuple[str, int], tuple[Any, threading.Lock]] = {}


def clear_tts_engine_caches() -> None:
    """Release cached heavy TTS runtimes (useful in tests or memory reclamation)."""
    with _ENGINE_CACHE_LOCK:
        _SUPERTONIC_RUNTIME_CACHE.clear()
        _POKKA_RUNTIME_CACHE.clear()
        _WILGA_RUNTIME_CACHE.clear()


class SupertonicTTSBackend:
    """Offline CPU Polish TTS backed by `Supertone/supertonic-3` ONNX (44.1 kHz, 10 styles M1–M5 / F1–F5)."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        voice: str = "M1",
        total_steps: int = 8,
        speed: float = DEFAULT_TTS_SPEED,
        lang: str = "pl",
        num_threads: int = 4,
    ) -> None:
        import supertonic  # noqa: PLC0415

        mdir = Path(model_dir)
        if not (mdir / "onnx").is_dir():
            raise FileNotFoundError(f"Supertonic-3 ONNX directory not found: {mdir / 'onnx'}")
        cache_key = (str(mdir.resolve()), int(num_threads))
        with _ENGINE_CACHE_LOCK:
            entry = _SUPERTONIC_RUNTIME_CACHE.get(cache_key)
            if entry is None:
                rt = supertonic.TTS(
                    model="supertonic-3",
                    model_dir=mdir,
                    auto_download=False,
                    intra_op_num_threads=int(num_threads),
                    inter_op_num_threads=1,
                )
                entry = (rt, threading.Lock())
                _SUPERTONIC_RUNTIME_CACHE[cache_key] = entry
        self._tts, self._lock = entry
        available = list(getattr(self._tts, "voice_style_names", []) or [])
        v_clean = _safe_id(voice) or "M1"
        if available and v_clean not in available:
            v_clean = "M1" if "M1" in available else available[0]
        self.voice = v_clean
        self._style = self._tts.get_voice_style(self.voice)
        self.total_steps = max(2, min(int(total_steps), 20))
        self.speed = normalize_tts_speed(speed)
        self.lang = (lang or "pl").strip().lower()
        self.sample_rate = int(getattr(self._tts, "sample_rate", 44100))
        self.model_name = f"supertonic-3:{self.voice}"

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text="")
        t0 = time.monotonic()
        with self._lock:
            wav, _dur = self._tts.synthesize(
                cleaned,
                voice_style=self._style,
                total_steps=self.total_steps,
                speed=self.speed,
                lang=self.lang,
            )
        pcm = float32_to_pcm16(wav)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return SynthesisResult(
            pcm16=pcm,
            sample_rate=self.sample_rate,
            model=self.model_name,
            latency_ms=elapsed_ms,
            text=cleaned,
        )


class PokkaTTSBackend:
    """Offline CPU Polish TTS backed by `bgub/pokka` Q8 native Rust SIMD engine (24 kHz, 25 langs incl. `pl`)."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        voice: str = "pl",
        lang: str = "pl",
        speed: float = DEFAULT_TTS_SPEED,
        temp: float = 0.25,
        seed: int = 470,
        num_threads: int = 4,
    ) -> None:
        from pokka import PokkaTTS  # noqa: PLC0415

        mdir = Path(model_dir)
        if not (mdir / "model.safetensors").is_file():
            raise FileNotFoundError(f"Pokka Q8 model bundle not found: {mdir / 'model.safetensors'}")
        # Keep Rust Rayon thread pool bounded inside Docker cpuset
        os.environ.setdefault("RAYON_NUM_THREADS", str(max(1, int(num_threads))))
        cache_key = str(mdir.resolve())
        with _ENGINE_CACHE_LOCK:
            entry = _POKKA_RUNTIME_CACHE.get(cache_key)
            if entry is None:
                rt = PokkaTTS.from_pretrained(mdir, backend="cpu")
                entry = (rt, threading.Lock())
                _POKKA_RUNTIME_CACHE[cache_key] = entry
        self._tts, self._lock = entry
        available = list(self._tts.list_voices()) if hasattr(self._tts, "list_voices") else []
        v_clean = _safe_id(voice) or "pl"
        if available and v_clean not in available:
            v_clean = "pl" if "pl" in available else available[0]
        self.voice = v_clean
        self.lang = (lang or "pl").strip().lower()
        self.speed = normalize_tts_speed(speed)
        self.temp = float(temp)
        self.seed = int(seed)
        self.sample_rate = int(getattr(self._tts, "SAMPLE_RATE", 24000))
        self.model_name = f"pokka:{self.voice}"

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text="")
        t0 = time.monotonic()
        with self._lock:
            wav, _info = self._tts.generate(
                cleaned,
                lang=self.lang,
                voice=self.voice,
                temp=self.temp,
                seed=self.seed,
            )
        pcm = float32_to_pcm16(wav)
        if abs(self.speed - 1.0) >= 0.01:
            pcm = time_stretch_pcm16_preserve_pitch(pcm, self.sample_rate, self.speed)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return SynthesisResult(
            pcm16=pcm,
            sample_rate=self.sample_rate,
            model=self.model_name,
            latency_ms=elapsed_ms,
            text=cleaned,
        )


class WilgaTTSBackend:
    """Offline CPU Polish TTS backed by `lion-ai/wilga` ONNX (24 kHz, 7 native Polish voices)."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        voice: str = "tomasz",
        speed: float = 1.0,
        num_threads: int = 4,
    ) -> None:
        import wilga  # noqa: PLC0415

        mdir = Path(model_dir)
        pl_dir = (mdir / "pl") if (mdir / "pl" / "model.onnx").is_file() else mdir
        if not (pl_dir / "model.onnx").is_file():
            raise FileNotFoundError(f"Wilga Polish ONNX model not found: {pl_dir / 'model.onnx'}")
        cache_key = (str(pl_dir.resolve()), int(num_threads))
        with _ENGINE_CACHE_LOCK:
            entry = _WILGA_RUNTIME_CACHE.get(cache_key)
            if entry is None:
                rt = wilga.Wilga(language="pl", model_dir=str(pl_dir), threads=int(num_threads))
                entry = (rt, threading.Lock())
                _WILGA_RUNTIME_CACHE[cache_key] = entry
        self._tts, self._lock = entry
        self._nothing_exc = getattr(wilga, "NothingToPronounce", ValueError)
        available = tuple(getattr(self._tts, "voices", ()) or ())
        v_clean = _safe_id(voice).lower() or "tomasz"
        if available and v_clean not in available:
            v_clean = "tomasz" if "tomasz" in available else available[0]
        self.voice = v_clean
        self.speed = normalize_tts_speed(speed)
        self.sample_rate = int(getattr(self._tts, "sample_rate", 24000))
        self.model_name = f"wilga:{self.voice}"

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text="")
        t0 = time.monotonic()
        with self._lock:
            try:
                wav = self._tts.speak(cleaned, voice=self.voice, speed=self.speed, pitch_shift=0.0)
            except self._nothing_exc:
                return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text=cleaned)
        pcm = float32_to_pcm16(wav)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        return SynthesisResult(
            pcm16=pcm,
            sample_rate=self.sample_rate,
            model=self.model_name,
            latency_ms=elapsed_ms,
            text=cleaned,
        )


def _pkg_installed(module_name: str) -> bool:
    import importlib.util  # noqa: PLC0415

    return importlib.util.find_spec(module_name) is not None


def discover_tts_engines(models_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """Inspect `/models/tts` and installed Python runtimes to list all 4 local TTS engines & their Polish voices."""
    tdir = resolve_tts_models_dir(models_dir)
    engines: list[dict[str, Any]] = []

    # 1. Piper VITS ONNX
    piper_voices: list[dict[str, str]] = []
    if tdir.is_dir():
        for p in sorted(tdir.glob("*.onnx")):
            vid = p.stem
            piper_voices.append({"id": vid, "label": _PIPER_VOICE_LABELS.get(vid, vid)})
    piper_pkg = _pkg_installed("piper_tts") or _pkg_installed("piper")
    engines.append(
        {
            **TTS_ENGINE_META["piper"],
            "installed": piper_pkg and len(piper_voices) > 0,
            "package_installed": piper_pkg,
            "weights_present": len(piper_voices) > 0,
            "voices": piper_voices,
        }
    )

    # 2. Wilga (lion-ai ONNX)
    wilga_dir = tdir / "wilga" / "pl"
    wilga_weights = (wilga_dir / "model.onnx").is_file() and (wilga_dir / "config.json").is_file()
    wilga_voice_ids: list[str] = ["tomasz", "kuba", "jerzy", "dorota", "marta", "zosia", "nela"]
    if wilga_weights:
        try:
            cfg = json.loads((wilga_dir / "config.json").read_text(encoding="utf-8"))
            cfg_v = list(cfg.get("voices") or [])
            if cfg_v:
                # Put male Alfred-like voices first, then female voices
                pref = ["tomasz", "kuba", "jerzy", "dorota", "marta", "zosia", "nela"]
                wilga_voice_ids = [v for v in pref if v in cfg_v] + [v for v in cfg_v if v not in pref]
        except Exception:
            pass
    wilga_pkg = _pkg_installed("wilga")
    engines.append(
        {
            **TTS_ENGINE_META["wilga"],
            "installed": wilga_pkg and wilga_weights,
            "package_installed": wilga_pkg,
            "weights_present": wilga_weights,
            "voices": [{"id": v, "label": _WILGA_VOICE_LABELS.get(v, v)} for v in wilga_voice_ids],
        }
    )

    # 3. Supertonic-3 (Supertone ONNX)
    st_dir = tdir / "supertonic-3"
    st_weights = (st_dir / "onnx" / "vocoder.onnx").is_file() and (st_dir / "voice_styles").is_dir()
    st_voice_ids: list[str] = ["M1", "M2", "M3", "M4", "M5", "F1", "F2", "F3", "F4", "F5"]
    if (st_dir / "voice_styles").is_dir():
        found = sorted(p.stem for p in (st_dir / "voice_styles").glob("*.json"))
        if found:
            st_voice_ids = [v for v in st_voice_ids if v in found] + [v for v in found if v not in st_voice_ids]
    st_pkg = _pkg_installed("supertonic")
    engines.append(
        {
            **TTS_ENGINE_META["supertonic-3"],
            "installed": st_pkg and st_weights,
            "package_installed": st_pkg,
            "weights_present": st_weights,
            "supports_steps": True,
            "default_steps": 8,
            "voices": [{"id": v, "label": _SUPERTONIC_VOICE_LABELS.get(v, v)} for v in st_voice_ids],
        }
    )

    # 4. Pokka 1.0 Q8 (bgub Rust SIMD)
    pk_dir = tdir / "pokka"
    pk_weights = (pk_dir / "model.safetensors").is_file() and (pk_dir / "voices" / "voices.json").is_file()
    pk_voices: list[dict[str, str]] = [{"id": vid, "label": lbl} for vid, lbl in _POKKA_CURATED_VOICES]
    if pk_weights:
        try:
            vj = json.loads((pk_dir / "voices" / "voices.json").read_text(encoding="utf-8"))
            vlist = vj.get("voices") if isinstance(vj, dict) else []
            avail_map = {str(item.get("id")): str(item.get("name") or item.get("id")) for item in vlist if isinstance(item, dict) and item.get("id")}
            if avail_map:
                curated_ids = {vid for vid, _ in _POKKA_CURATED_VOICES}
                pk_voices = [
                    {"id": vid, "label": lbl}
                    for vid, lbl in _POKKA_CURATED_VOICES
                    if vid in avail_map
                ]
                for vid in sorted(avail_map.keys()):
                    if vid not in curated_ids:
                        pk_voices.append({"id": vid, "label": f"{vid} — {avail_map[vid]}"})
        except Exception:
            pass
    pk_pkg = _pkg_installed("pokka")
    engines.append(
        {
            **TTS_ENGINE_META["pokka"],
            "installed": pk_pkg and pk_weights,
            "package_installed": pk_pkg,
            "weights_present": pk_weights,
            "voices": pk_voices,
        }
    )

    return engines


def default_tts_config(models_dir: str | Path | None = None) -> dict[str, Any]:
    """Read current global TTS configuration from environment (`ALFRED_TTS_ENGINE`, `ALFRED_TTS_VOICE`, `ALFRED_SUPERTONIC_STEPS`)."""
    raw_eng = os.environ.get("ALFRED_TTS_ENGINE", "piper").strip()
    try:
        engine = normalize_tts_engine(raw_eng)
    except ValueError:
        engine = "piper"

    raw_voice = os.environ.get("ALFRED_TTS_VOICE", "").strip()
    if not raw_voice:
        if engine == "piper":
            raw_voice = Path(os.environ.get("ALFRED_PIPER_VOICE", "pl_PL-darkman-medium").strip() or "pl_PL-darkman-medium").stem
        else:
            raw_voice = str(TTS_ENGINE_META[engine]["default_voice"])
    elif engine == "piper" and raw_voice.endswith(".onnx"):
        raw_voice = Path(raw_voice).stem

    try:
        steps = max(2, min(int(os.environ.get("ALFRED_SUPERTONIC_STEPS", "8") or "8"), 20))
    except ValueError:
        steps = 8

    speed = normalize_tts_speed(os.environ.get("ALFRED_TTS_SPEED", DEFAULT_TTS_SPEED))

    return {
        "engine": engine,
        "voice": raw_voice,
        "speed": speed,
        "supertonic_steps": steps,
        "models_dir": str(resolve_tts_models_dir(models_dir)),
    }


def create_tts_backend(
    *,
    engine: str | None = None,
    voice: str | None = None,
    speed: float | None = None,
    models_dir: str | Path | None = None,
    num_threads: int = 4,
    supertonic_steps: int | None = None,
    allow_fallback: bool = True,
) -> TTSBackend:
    """Build a local offline Polish TTS backend (`piper` | `wilga` | `supertonic-3` | `pokka`).

    When `allow_fallback=True` (default for production daemon), safely falls back to Piper -> MockTTSBackend
    if the requested model weights or runtime are missing so Alfred never fails to start.
    """
    cfg = default_tts_config(models_dir)
    eff_engine = normalize_tts_engine(engine if engine is not None else cfg["engine"])
    eff_voice = (voice or "").strip()
    if not eff_voice:
        eff_voice = cfg["voice"] if eff_engine == cfg["engine"] else str(TTS_ENGINE_META[eff_engine]["default_voice"])
    eff_steps = int(supertonic_steps) if supertonic_steps is not None else int(cfg["supertonic_steps"])
    eff_speed = normalize_tts_speed(speed if speed is not None else cfg["speed"])
    tdir = resolve_tts_models_dir(models_dir)

    def _build(eng: str, v: str) -> TTSBackend:
        if eng == "piper":
            v_clean = _safe_id(Path(v).stem) or "pl_PL-darkman-medium"
            model_path = tdir / f"{v_clean}.onnx"
            if not model_path.is_file():
                all_onnx = sorted(tdir.glob("*.onnx")) if tdir.is_dir() else []
                if not all_onnx:
                    raise FileNotFoundError(f"Brak modelu Piper ONNX w {tdir}")
                model_path = all_onnx[0]
            return PiperTTSBackend(model_path, speed=eff_speed, num_threads=num_threads)
        if eng == "wilga":
            return WilgaTTSBackend(tdir / "wilga", voice=v or "tomasz", speed=eff_speed, num_threads=num_threads)
        if eng == "supertonic-3":
            return SupertonicTTSBackend(
                tdir / "supertonic-3",
                voice=v or "M1",
                total_steps=eff_steps,
                speed=eff_speed,
                num_threads=num_threads,
            )
        if eng == "pokka":
            return PokkaTTSBackend(tdir / "pokka", voice=v or "pl", speed=eff_speed, num_threads=num_threads)
        raise ValueError(f"Unsupported TTS engine: {eng!r}")

    try:
        return _build(eff_engine, eff_voice)
    except Exception as exc:
        if not allow_fallback:
            raise
        log.warning("Could not initialize TTS engine %s (%s): %s; attempting Piper fallback", eff_engine, eff_voice, exc)
        if eff_engine != "piper":
            try:
                return _build("piper", os.environ.get("ALFRED_PIPER_VOICE", "pl_PL-darkman-medium"))
            except Exception as exc2:
                log.warning("Piper fallback also unavailable: %s; using MockTTSBackend", exc2)
        return MockTTSBackend()


def default_piper_model_path() -> Path:
    models_dir = resolve_tts_models_dir()
    voice = os.environ.get("ALFRED_PIPER_VOICE", "pl_PL-gosia-medium")
    return models_dir / f"{voice}.onnx"
