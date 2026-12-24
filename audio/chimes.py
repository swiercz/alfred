"""Zero-latency in-RAM chimes and pre-synthesized Polish fillers (eliminates awkward silence).

- `make_chime_ack()` / `make_chime_confirm()` / `make_chime_error()`: gentle sine-wave PCM16 chimes
  generated purely in memory (zero disk/TTS latency).
- `FillerBank`: pre-synthesizes short Polish fillers ("Już sprawdzam.", "Chwileczkę.", "Moment.") once
  at startup via the local TTS backend so they can be played instantaneously if LLM TTFT > 750 ms.
"""

from __future__ import annotations

import array
import math
from dataclasses import dataclass, field

from .tts import SynthesisResult, TTSBackend

DEFAULT_FILLER_PHRASES: tuple[str, ...] = (
    "Już sprawdzam.",
    "Chwileczkę.",
    "Moment.",
)


def _tone_pcm16(
    freqs_ms: list[tuple[float, int]],
    *,
    sample_rate: int = 22050,
    amplitude: float = 0.18,
) -> bytes:
    """Synthesize a soft multi-note chime with smooth fade-in/fade-out envelope (s16le mono)."""
    out = array.array("h")
    max_amp = int(32767 * max(0.01, min(0.9, amplitude)))
    for freq_hz, dur_ms in freqs_ms:
        n = max(1, int(sample_rate * dur_ms / 1000))
        fade = max(1, min(n // 5, int(sample_rate * 0.015)))
        for i in range(n):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i >= n - fade:
                env = (n - 1 - i) / fade
            val = math.sin(2.0 * math.pi * freq_hz * i / sample_rate)
            out.append(int(max_amp * env * val))
    return out.tobytes()


def make_chime_ack(*, sample_rate: int = 22050) -> SynthesisResult:
    """Subtle rising two-note wake acknowledgement (~120 ms)."""
    pcm = _tone_pcm16([(523.25, 55), (659.25, 65)], sample_rate=sample_rate, amplitude=0.16)
    return SynthesisResult(pcm16=pcm, sample_rate=sample_rate, model="chime:ack", latency_ms=0.0, text="[CHIME_ACK]")


def make_chime_confirm(*, sample_rate: int = 22050) -> SynthesisResult:
    """Pleasant two-note HA action confirmation (~180 ms, [CHIME_CONFIRM] in DESIGN.md 1.1)."""
    pcm = _tone_pcm16([(587.33, 75), (880.0, 105)], sample_rate=sample_rate, amplitude=0.18)
    return SynthesisResult(
        pcm16=pcm, sample_rate=sample_rate, model="chime:confirm", latency_ms=0.0, text="[CHIME_CONFIRM]"
    )


def make_chime_error(*, sample_rate: int = 22050) -> SynthesisResult:
    """Soft descending tone for errors or blocked actions (~180 ms)."""
    pcm = _tone_pcm16([(440.0, 80), (329.63, 100)], sample_rate=sample_rate, amplitude=0.16)
    return SynthesisResult(pcm16=pcm, sample_rate=sample_rate, model="chime:error", latency_ms=0.0, text="[CHIME_ERROR]")


@dataclass
class FillerBank:
    """Pre-cached in-RAM spoken fillers for zero-latency playback when LLM response exceeds threshold."""

    phrases: tuple[str, ...] = DEFAULT_FILLER_PHRASES
    _cached: list[SynthesisResult] = field(default_factory=list)
    _idx: int = 0

    def preload(self, backend: TTSBackend) -> int:
        """Synthesize all fillers once into RAM."""
        self._cached = []
        for phrase in self.phrases:
            res = backend.synthesize(phrase)
            if res.pcm16:
                self._cached.append(res)
        return len(self._cached)

    def next_filler(self) -> SynthesisResult | None:
        if not self._cached:
            return None
        res = self._cached[self._idx % len(self._cached)]
        self._idx += 1
        return res
