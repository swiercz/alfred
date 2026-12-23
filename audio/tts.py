"""Local Polish Text-to-Speech (Piper ONNX on CPU) with streaming sentence-by-sentence synthesis
and an ElevenLabs-ready backend interface gated by EgressGuard.

Best local Polish TTS on CPU (low latency, high naturalness):
- Piper VITS ONNX: `pl_PL-gosia-medium` (female, clear Polish diction) and `pl_PL-darkman-medium` (male).
- Typical latency on CPU: ~40–90 ms per sentence (RTF << 0.2), enabling real-time streaming from SentenceChunker.
"""

from __future__ import annotations

import io
import os
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Protocol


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
        length_scale: float = 1.0,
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
        self.length_scale = length_scale
        self.noise_scale = noise_scale
        self.noise_w_scale = noise_w_scale

    def synthesize(self, text: str) -> SynthesisResult:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return SynthesisResult(pcm16=b"", sample_rate=self.sample_rate, model=self.model_name, latency_ms=0.0, text="")
        t0 = time.monotonic()
        chunks: list[bytes] = []
        # piper-tts 1.3+ yields AudioChunk objects from .synthesize(); older versions use .synthesize_stream_raw()
        if hasattr(self._voice, "synthesize_stream_raw"):
            for raw in self._voice.synthesize_stream_raw(cleaned):
                chunks.append(raw)
        else:
            for chunk in self._voice.synthesize(cleaned):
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


def default_piper_model_path() -> Path:
    models_dir = Path(os.environ.get("ALFRED_TTS_MODELS_DIR", "/srv/models/tts"))
    voice = os.environ.get("ALFRED_PIPER_VOICE", "pl_PL-gosia-medium")
    return models_dir / f"{voice}.onnx"
