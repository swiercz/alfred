"""Binary framing protocol (ALFA) for Alfred edge audio nodes (Wyse/RPi/Brix) <-> Newton AudioGateway.

Used in two transports:
1. Push model (default): Edge node runs local VAD, pushes speech utterances via HTTP `POST /v1/ingest`,
   and receives speaker downlink (`FRAME_TTS_PLAY`, `FRAME_TTS_STOP`, `FRAME_HEARTBEAT`) over a
   persistent outbound HTTP stream `GET /v1/tts/stream?zone=...`.
2. Legacy pull model: Edge node listens on TCP (e.g. :8765); Newton connects and reads/writes ALFA frames.
"""

from __future__ import annotations

import json
import socket
import struct
import time
from dataclasses import dataclass
from typing import Any

MAGIC = b"ALFA"
HEADER_STRUCT = struct.Struct("!4sBBHQ I")  # magic(4), frame_type(1), flags(1), reserved(2), ts_ms(8), length(4) = 20B
HEADER_SIZE = HEADER_STRUCT.size

FRAME_PCM16 = 0x01      # Edge -> Newton: 16 kHz, mono, signed 16-bit little-endian PCM
FRAME_META = 0x02       # Edge -> Newton: UTF-8 JSON metadata (node_id, zone, muted, edge_vad, doa_deg)
FRAME_HEARTBEAT = 0x03  # Bidirectional keepalive with empty payload (sent during silence by Edge VAD)
FRAME_TTS_PLAY = 0x04   # Newton -> Edge: 4-byte uint32 sample_rate + raw s16le mono PCM16
FRAME_TTS_STOP = 0x05   # Newton -> Edge: immediately stop speaker playback (barge-in)
FRAME_SPEECH_END = 0x06 # Edge -> Newton: Edge VAD detected end of utterance (triggers immediate STT flush)

FLAG_MUTED = 0x01
FLAG_WAKE_LOCAL = 0x02  # Edge node (e.g. Wyse in remote call mode) detected local wake word

MAX_PAYLOAD_BYTES = 1024 * 1024  # 1 MiB safety cap per frame


@dataclass(frozen=True)
class AudioFrame:
    frame_type: int
    flags: int
    ts_ms: int
    payload: bytes

    @property
    def is_muted(self) -> bool:
        return bool(self.flags & FLAG_MUTED)

    @property
    def local_wake(self) -> bool:
        return bool(self.flags & FLAG_WAKE_LOCAL)

    def decode_meta(self) -> dict[str, Any]:
        if self.frame_type != FRAME_META:
            raise ValueError(f"Expected FRAME_META, got {self.frame_type}")
        return dict(json.loads(self.payload.decode("utf-8")))


def encode_frame(
    frame_type: int,
    payload: bytes = b"",
    *,
    flags: int = 0,
    ts_ms: int | None = None,
) -> bytes:
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"Payload too large: {len(payload)} bytes")
    ts = int(time.time() * 1000) if ts_ms is None else int(ts_ms)
    header = HEADER_STRUCT.pack(MAGIC, frame_type, flags, 0, ts, len(payload))
    return header + payload


def encode_pcm_frame(pcm: bytes, *, muted: bool = False, local_wake: bool = False, ts_ms: int | None = None) -> bytes:
    flags = (FLAG_MUTED if muted else 0) | (FLAG_WAKE_LOCAL if local_wake else 0)
    return encode_frame(FRAME_PCM16, pcm, flags=flags, ts_ms=ts_ms)


def encode_meta_frame(meta: dict[str, Any], *, ts_ms: int | None = None) -> bytes:
    payload = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encode_frame(FRAME_META, payload, ts_ms=ts_ms)


def encode_tts_play_frame(pcm16: bytes, *, sample_rate: int = 22050, ts_ms: int | None = None) -> bytes:
    """Encode a Newton -> Edge speaker playback frame: 4-byte big-endian sample_rate + PCM16."""
    payload = struct.pack("!I", int(sample_rate)) + pcm16
    return encode_frame(FRAME_TTS_PLAY, payload, ts_ms=ts_ms)


def decode_tts_play_payload(payload: bytes) -> tuple[int, bytes]:
    if len(payload) < 4:
        raise ValueError("FRAME_TTS_PLAY payload too short")
    (sample_rate,) = struct.unpack("!I", payload[:4])
    return int(sample_rate), payload[4:]


def encode_tts_stop_frame(*, ts_ms: int | None = None) -> bytes:
    """Encode a Newton -> Edge barge-in stop frame."""
    return encode_frame(FRAME_TTS_STOP, b"", ts_ms=ts_ms)


def encode_heartbeat_frame(*, ts_ms: int | None = None) -> bytes:
    """Encode a tiny 20-byte keepalive frame (sent during silence when Edge VAD is active)."""
    return encode_frame(FRAME_HEARTBEAT, b"", ts_ms=ts_ms)


def encode_speech_end_frame(*, ts_ms: int | None = None) -> bytes:
    """Encode an Edge -> Newton utterance boundary frame so AudioGateway flushes STT immediately."""
    return encode_frame(FRAME_SPEECH_END, b"", ts_ms=ts_ms)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("Socket closed while reading frame")
        buf.extend(chunk)
    return bytes(buf)


def read_frame(sock: socket.socket) -> AudioFrame:
    """Read one ALFA frame from a blocking TCP socket."""
    raw_hdr = _recv_exact(sock, HEADER_SIZE)
    magic, frame_type, flags, _reserved, ts_ms, length = HEADER_STRUCT.unpack(raw_hdr)
    if magic != MAGIC:
        raise ValueError(f"Invalid ALFA magic: {magic!r}")
    if length > MAX_PAYLOAD_BYTES:
        raise ValueError(f"Frame payload exceeds limit: {length}")
    payload = _recv_exact(sock, length) if length else b""
    return AudioFrame(frame_type=frame_type, flags=flags, ts_ms=ts_ms, payload=payload)


def _read_exact_stream(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError("Stream closed while reading frame")
        buf.extend(chunk)
    return bytes(buf)


def read_frame_from_stream(stream: Any) -> AudioFrame:
    """Read one ALFA frame from a binary file-like stream (e.g. HTTPResponse for push TTS downlink)."""
    raw_hdr = _read_exact_stream(stream, HEADER_SIZE)
    magic, frame_type, flags, _reserved, ts_ms, length = HEADER_STRUCT.unpack(raw_hdr)
    if magic != MAGIC:
        raise ValueError(f"Invalid ALFA magic: {magic!r}")
    if length > MAX_PAYLOAD_BYTES:
        raise ValueError(f"Frame payload exceeds limit: {length}")
    payload = _read_exact_stream(stream, length) if length else b""
    return AudioFrame(frame_type=frame_type, flags=flags, ts_ms=ts_ms, payload=payload)
