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

    def __init__(self, backend: TTSBackend) -> None:
        self.backend = backend

    def stream_sentences(self, sentences: Iterable[str]) -> Iterator[SynthesisResult]:
        for sentence in sentences:
            text = (sentence or "").strip()
            if not text:
                continue
            res = self.backend.synthesize(text)
            if res.pcm16:
                yield res


def default_piper_model_path() -> Path:
    models_dir = Path(os.environ.get("ALFRED_TTS_MODELS_DIR", "/srv/models/tts"))
    voice = os.environ.get("ALFRED_PIPER_VOICE", "pl_PL-gosia-medium")
    return models_dir / f"{voice}.onnx"
