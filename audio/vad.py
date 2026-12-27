"""Voice Activity Detection (VAD) and utterance segmentation with pre/post-roll buffers.

Supports:
- SileroVAD (when onnxruntime + silero_vad.onnx are available — recommended in production)
- AdaptiveEnergyVAD (zero-dependency pure Python fallback using RMS + noise floor + ZCR)
"""

from __future__ import annotations

import array
import math
from collections import deque
from dataclasses import dataclass
from typing import Protocol


SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2


def pcm16_rms(pcm: bytes) -> float:
    """Compute root-mean-square amplitude (0..32768) of s16le mono PCM."""
    if len(pcm) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if not samples:
        return 0.0
    acc = sum(s * s for s in samples)
    return math.sqrt(acc / len(samples))


def pcm16_zcr(pcm: bytes) -> float:
    """Compute zero-crossing rate (0..1) of s16le mono PCM."""
    if len(pcm) < 4:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if len(samples) < 2:
        return 0.0
    crossings = 0
    prev = samples[0]
    for s in samples[1:]:
        if (prev >= 0 > s) or (prev < 0 <= s):
            crossings += 1
        prev = s
    return crossings / (len(samples) - 1)


class FrameVAD(Protocol):
    def is_speech(self, pcm: bytes) -> bool: ...


class AdaptiveEnergyVAD:
    """Zero-dependency adaptive energy + ZCR VAD for 16 kHz PCM16 frames."""

    def __init__(
        self,
        *,
        min_rms: float = 350.0,
        snr_ratio: float = 2.2,
        max_zcr: float = 0.45,
        noise_alpha: float = 0.96,
    ) -> None:
        self.min_rms = min_rms
        self.snr_ratio = snr_ratio
        self.max_zcr = max_zcr
        self.noise_alpha = noise_alpha
        self.noise_floor = min_rms * 0.5

    def is_speech(self, pcm: bytes) -> bool:
        rms = pcm16_rms(pcm)
        zcr = pcm16_zcr(pcm)
        threshold = max(self.min_rms, self.noise_floor * self.snr_ratio)
        speech = rms >= threshold and zcr <= self.max_zcr
        if not speech:
            self.noise_floor = self.noise_alpha * self.noise_floor + (1.0 - self.noise_alpha) * rms
        return speech


class SileroOnnxVAD:
    """Silero VAD v5 via onnxruntime (exact 512-sample window + 64-sample context at 16 kHz)."""

    def __init__(self, model_path: str, *, threshold: float = 0.45, sample_rate: int = SAMPLE_RATE) -> None:
        import numpy as np  # noqa: PLC0415
        import onnxruntime as ort  # noqa: PLC0415

        self._np = np
        self.threshold = threshold
        self.sample_rate = sample_rate
        self._win = 512 if sample_rate == 16000 else 256
        self._ctx_len = 64 if sample_rate == 16000 else 32
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self) -> None:
        np = self._np
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, self._ctx_len), dtype=np.float32)
        self._buf = np.zeros((0,), dtype=np.float32)
        self._last_prob = 0.0

    def is_speech(self, pcm: bytes) -> bool:
        np = self._np
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        self._buf = np.concatenate((self._buf, audio))
        max_prob = self._last_prob
        ran = False
        while len(self._buf) >= self._win:
            chunk = self._buf[: self._win][np.newaxis, :]
            self._buf = self._buf[self._win :]
            inp = np.concatenate((self._context, chunk), axis=1)
            out, self._state = self._sess.run(
                None,
                {
                    "input": inp,
                    "state": self._state,
                    "sr": np.array(self.sample_rate, dtype=np.int64),
                },
            )
            self._context = inp[:, -self._ctx_len :]
            prob = float(out[0][0])
            self._last_prob = prob
            if not ran or prob > max_prob:
                max_prob = prob
            ran = True
        return max_prob >= self.threshold


@dataclass(frozen=True)
class UtteranceSegment:
    node_id: str
    zone: str
    pcm: bytes
    start_ts_ms: int
    end_ts_ms: int
    rms: float
    snr_db: float
    local_wake: bool = False

    @property
    def duration_ms(self) -> int:
        return int(len(self.pcm) / (SAMPLE_RATE * SAMPLE_WIDTH) * 1000)


class SpeechSegmenter:
    """Segments a continuous PCM16 stream into utterances with 0.25s pre-roll and 0.30s post-roll."""

    def __init__(
        self,
        *,
        node_id: str,
        zone: str,
        vad: FrameVAD | None = None,
        frame_ms: int = 30,
        pre_roll_ms: int = 250,
        post_roll_ms: int = 300,
        min_speech_ms: int = 240,
        max_utterance_ms: int = 15000,
    ) -> None:
        self.node_id = node_id
        self.zone = zone
        self.vad = vad or AdaptiveEnergyVAD()
        self.frame_ms = frame_ms
        self.pre_roll_frames = max(1, pre_roll_ms // frame_ms)
        self.post_roll_frames = max(1, post_roll_ms // frame_ms)
        self.min_speech_frames = max(1, min_speech_ms // frame_ms)
        self.max_frames = max(10, max_utterance_ms // frame_ms)

        self._pre_roll: deque[tuple[bytes, int]] = deque(maxlen=self.pre_roll_frames)
        self._active: list[bytes] = []
        self._start_ts_ms: int = 0
        self._last_speech_ts_ms: int = 0
        self._speech_frames: int = 0
        self._silence_frames: int = 0
        self._local_wake: bool = False
        self._noise_rms: float = 150.0

    def push(self, pcm: bytes, *, ts_ms: int, local_wake: bool = False) -> UtteranceSegment | None:
        """Feed one PCM frame; returns a completed UtteranceSegment when speech ends (or max length reached)."""
        if not pcm:
            return None
        speech = self.vad.is_speech(pcm)
        if not speech and not self._active:
            rms = pcm16_rms(pcm)
            self._noise_rms = 0.95 * self._noise_rms + 0.05 * max(rms, 1.0)
            self._pre_roll.append((pcm, ts_ms))
            return None

        if speech:
            if not self._active:
                self._start_ts_ms = ts_ms
                self._active = [p for p, _ in self._pre_roll]
                self._pre_roll.clear()
                self._speech_frames = 0
                self._silence_frames = 0
                self._local_wake = False
            self._active.append(pcm)
            self._speech_frames += 1
            self._last_speech_ts_ms = ts_ms + self.frame_ms
            self._silence_frames = 0
            if local_wake:
                self._local_wake = True
        else:
            # In-flight utterance, trailing silence (post-roll)
            self._active.append(pcm)
            self._silence_frames += 1

        if len(self._active) >= self.max_frames or self._silence_frames >= self.post_roll_frames:
            return self.flush(end_ts_ms=self._last_speech_ts_ms or ts_ms)
        return None

    def flush(self, *, end_ts_ms: int) -> UtteranceSegment | None:
        if not self._active:
            return None
        frames = self._active
        speech_frames = self._speech_frames
        start_ts = self._start_ts_ms
        eff_end_ts = self._last_speech_ts_ms or end_ts_ms
        local_wake = self._local_wake

        self._active = []
        self._speech_frames = 0
        self._last_speech_ts_ms = 0
        self._silence_frames = 0
        self._local_wake = False

        if speech_frames < self.min_speech_frames:
            return None
        pcm = b"".join(frames)
        rms = pcm16_rms(pcm)
        snr_db = 20.0 * math.log10(max(rms, 1.0) / max(self._noise_rms, 1.0))
        return UtteranceSegment(
            node_id=self.node_id,
            zone=self.zone,
            pcm=pcm,
            start_ts_ms=start_ts,
            end_ts_ms=eff_end_ts,
            rms=rms,
            snr_db=snr_db,
            local_wake=local_wake,
        )
