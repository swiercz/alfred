"""AudioGateway: unified push & pull audio ingestion on Newton -> Biometrics + Dual-Pass STT -> Redis Streams.

Single unified pipeline for EVERY live audio source (Dell Wyse edge mics after local Edge VAD,
Admin Web Console browser mic after local Browser VAD, and legacy TCP pull / RTSP cameras):
- Parallel Pass 1 Fast Polish STT (`PolishGuardedSTTBackend`: Parakeet TDT 0.6B v3 + Whisper small PL-guard)
  and local Voice Biometrics (`CAM++_LM` ONNX with live `profiles.json` hot-reload) — zero added wall-clock latency.
- Background Pass 2 Accurate Polish STT (`faster-whisper:large-v3-turbo`, INT8, beam=3, language="pl")
  persisting refinements to Redis (`alfred:stt:refine:<job_id>`) AND `stream:l1_transcripts` (`utterance_refined`).
- HTTP Push API (`:8095`):
  - `POST /v1/ingest`           — unified push endpoint for Wyse edge nodes & Admin UI browser
  - `GET  /v1/refinements`      — poll Pass 2 accurate refinement status & text
  - `POST /v1/refinements/link` — attach L1 `external_utterance_id` to an in-flight/finished Pass 2 job
  - `GET  /v1/tts/stream`       — persistent binary ALFA downlink for Wyse speakers (TTS play + barge-in stop)
  - `GET  /health`              — live gateway status, active models, connected edge nodes & counters

STRICT_LOCAL invariant:
- Raw PCM audio never leaves Newton and is never persisted to disk by AudioGateway.
- AudioGateway writes ONLY to Redis Streams / Redis ephemeral keys (never blocks on PostgreSQL).
- A separate L1Archiver process persists transcripts permanently to PostgreSQL.
"""

from __future__ import annotations

import base64
import datetime as dt
import hmac
import io
import json
import logging
import os
import queue
import socket
import subprocess
import threading
import time
import uuid
import wave
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Protocol
from urllib.parse import parse_qs, urlparse

from .dedup import MultiNodeDeduplicator
from .edge_streamer import CHUNK_BYTES, SAMPLE_RATE
from .protocol import (
    FRAME_HEARTBEAT,
    FRAME_META,
    FRAME_PCM16,
    FRAME_SPEECH_END,
    encode_heartbeat_frame,
    encode_tts_play_frame,
    encode_tts_stop_frame,
    read_frame,
)
from .speaker_id import (
    DEFAULT_CLUSTER_THRESHOLD,
    DEFAULT_SPEAKER_MIN_MARGIN,
    DEFAULT_SPEAKER_THRESHOLD,
    SpeakerIdentifier,
    format_cluster_display_name,
    is_unknown_cluster_id,
)
from .stt import DualPassTranscriber, apply_thread_cpu_affinity, parse_wake_utterance
from .vad import FrameVAD, SpeechSegmenter, UtteranceSegment, pcm16_rms

log = logging.getLogger("alfred.audio.gateway")

REFINE_REDIS_PREFIX = "alfred:stt:refine:"
REFINE_REDIS_TTL_S = 600
BIOMETRICS_CONFIG_REDIS_KEY = "alfred:biometrics:config"
SHARED_ACOUSTIC_ZONES = frozenset({"salon", "kuchnia", "przedpokoj"})
DEFAULT_L1_MERGE_GAP_MS = 4000
MAX_MERGED_CHUNKS = 60
MAX_MERGED_DURATION_MS = 300_000


def _join_utterance_chunks(chunks: list[dict[str, Any]], *, fast_only: bool = False) -> str:
    parts: list[str] = []
    for ch in chunks:
        raw = ch.get("fast_text") if fast_only else (ch.get("refined_text") or ch.get("fast_text"))
        txt = str(raw or "").strip()
        if txt:
            parts.append(txt)
    return " ".join(parts)


@dataclass
class _ActiveL1Turn:
    utterance_id: str
    zone: str
    source_bucket: str
    speaker: str
    started_ts_ms: int
    last_end_ts_ms: int
    total_duration_ms: int
    chunks: list[dict[str, Any]]
    is_wake: bool = False
    is_stop: bool = False


class L1UtteranceCoalescer:
    """Groups consecutive speech chunks from the SAME speaker into ONE live-updating L1 utterance.

    A new L1 entry begins ONLY when:
    - silence gap between previous speech end and new speech start >= `merge_gap_ms` (default 4000 ms), OR
    - a different speaker starts talking (`speaker != active.speaker`), OR
    - the wake word ("Alfred") or stop command is spoken (or previous entry was wake/stop), OR
    - `coalesce=False` / `force_new=True` (e.g. one-shot push-to-talk or armed follow-up command).

    Shared 1:1 between physical home Wyse microphones and Admin UI continuous listening.
    """

    def __init__(self, *, merge_gap_ms: int | None = None, max_tracked_turns: int = 300) -> None:
        if merge_gap_ms is None:
            try:
                merge_gap_ms = int(os.environ.get("ALFRED_L1_MERGE_GAP_MS", str(DEFAULT_L1_MERGE_GAP_MS)))
            except ValueError:
                merge_gap_ms = DEFAULT_L1_MERGE_GAP_MS
        self.merge_gap_ms = max(0, int(merge_gap_ms))
        self.max_tracked_turns = max(32, int(max_tracked_turns))
        self._lock = threading.Lock()
        self._active: dict[tuple[str, str], _ActiveL1Turn] = {}
        self._turns_by_uid: dict[str, _ActiveL1Turn] = {}
        self._turn_order: list[str] = []

    @staticmethod
    def _bucket(source_type: str) -> str:
        return "admin" if (source_type or "").strip().lower() == "admin" else "home"

    def reset_zone(self, zone: str, source_type: str | None = None) -> None:
        z = (zone or "biuro").strip()
        with self._lock:
            if source_type is None:
                for k in [k for k in self._active if k[0] == z]:
                    self._active.pop(k, None)
            else:
                self._active.pop((z, self._bucket(source_type)), None)

    def ingest_chunk(
        self,
        *,
        zone: str,
        source_type: str,
        speaker: str,
        fast_text: str,
        start_ts_ms: int,
        end_ts_ms: int,
        duration_ms: int,
        is_wake: bool = False,
        is_stop: bool = False,
        coalesce: bool = True,
        force_new: bool = False,
        external_utterance_id: str | None = None,
    ) -> dict[str, Any]:
        z = (zone or "biuro").strip()
        bucket = self._bucket(source_type)
        key = (z, bucket)
        sp = (speaker or "unknown").strip().lower() or "unknown"
        txt = (fast_text or "").strip()
        dur = max(0, int(duration_ms))
        ext_uid = (external_utterance_id or "").strip()

        with self._lock:
            prev = self._active.get(key)
            gap_ms: int | None = None
            if prev is not None:
                gap_ms = max(0, int(start_ts_ms) - int(prev.last_end_ts_ms))

            reset_reason: str | None = None
            if not coalesce or force_new or ext_uid:
                reset_reason = "forced_new"
            elif is_wake or is_stop:
                reset_reason = "wake_word"
            elif prev is None:
                reset_reason = "first"
            elif prev.is_wake or prev.is_stop:
                reset_reason = "after_wake"
            elif prev.speaker != sp:
                reset_reason = "speaker_changed"
            elif gap_ms is not None and gap_ms >= self.merge_gap_ms:
                reset_reason = "gap_timeout"
            elif len(prev.chunks) >= MAX_MERGED_CHUNKS or (prev.total_duration_ms + dur) > MAX_MERGED_DURATION_MS:
                reset_reason = "max_turn_length"

            if reset_reason is None and prev is not None:
                chunk_idx = len(prev.chunks)
                prev.chunks.append({"fast_text": txt, "refined_text": None, "duration_ms": dur})
                prev.last_end_ts_ms = max(prev.last_end_ts_ms, int(end_ts_ms))
                prev.total_duration_ms += dur
                full_text = _join_utterance_chunks(prev.chunks, fast_only=False)
                full_fast = _join_utterance_chunks(prev.chunks, fast_only=True)
                return {
                    "utterance_id": prev.utterance_id,
                    "merged": True,
                    "chunk_index": chunk_idx,
                    "chunks_count": len(prev.chunks),
                    "chunk_text": txt,
                    "full_text": full_text,
                    "full_fast_text": full_fast,
                    "total_duration_ms": prev.total_duration_ms,
                    "started_ts_ms": prev.started_ts_ms,
                    "gap_ms": gap_ms,
                    "reset_reason": None,
                }

            uid = ext_uid or uuid.uuid4().hex
            turn = _ActiveL1Turn(
                utterance_id=uid,
                zone=z,
                source_bucket=bucket,
                speaker=sp,
                started_ts_ms=int(start_ts_ms),
                last_end_ts_ms=int(end_ts_ms),
                total_duration_ms=dur,
                chunks=[{"fast_text": txt, "refined_text": None, "duration_ms": dur}],
                is_wake=bool(is_wake),
                is_stop=bool(is_stop),
            )
            if coalesce:
                if is_wake or is_stop:
                    # Wake/stop command is its own isolated turn — never merge next ambient speech into it
                    self._active.pop(key, None)
                else:
                    self._active[key] = turn
            else:
                self._active.pop(key, None)

            self._turns_by_uid[uid] = turn
            self._turn_order.append(uid)
            while len(self._turn_order) > self.max_tracked_turns:
                old_uid = self._turn_order.pop(0)
                if old_uid != uid:
                    self._turns_by_uid.pop(old_uid, None)

            return {
                "utterance_id": uid,
                "merged": False,
                "chunk_index": 0,
                "chunks_count": 1,
                "chunk_text": txt,
                "full_text": txt,
                "full_fast_text": txt,
                "total_duration_ms": dur,
                "started_ts_ms": turn.started_ts_ms,
                "gap_ms": gap_ms,
                "reset_reason": reset_reason,
            }

    def apply_chunk_refinement(
        self,
        utterance_id: str,
        chunk_index: int,
        refined_text: str,
    ) -> tuple[str, str, bool]:
        """Update chunk #`chunk_index` with Pass-2 accurate text and return `(full_text, full_fast_text, changed)`."""
        uid = (utterance_id or "").strip()
        ref = (refined_text or "").strip()
        if not uid or not ref:
            return ref, ref, False
        with self._lock:
            turn = self._turns_by_uid.get(uid)
            if turn is None or chunk_index < 0 or chunk_index >= len(turn.chunks):
                return ref, ref, False
            prev_full = _join_utterance_chunks(turn.chunks, fast_only=False)
            turn.chunks[chunk_index]["refined_text"] = ref
            new_full = _join_utterance_chunks(turn.chunks, fast_only=False)
            full_fast = _join_utterance_chunks(turn.chunks, fast_only=True)
            return new_full, full_fast, (new_full.strip() != prev_full.strip())

    def get_full_texts(self, utterance_id: str, *, fallback_text: str = "") -> tuple[str, str]:
        """Return latest stitched `(full_text, full_fast_text)` for `utterance_id` without mutating chunks."""
        uid = (utterance_id or "").strip()
        if not uid:
            return fallback_text, fallback_text
        with self._lock:
            turn = self._turns_by_uid.get(uid)
            if turn is None or not turn.chunks:
                return fallback_text, fallback_text
            return (
                _join_utterance_chunks(turn.chunks, fast_only=False),
                _join_utterance_chunks(turn.chunks, fast_only=True),
            )


def decode_audio_to_pcm16(audio_bytes: bytes, *, fmt: str = "auto", timeout_s: float = 20.0) -> bytes:
    """Decode WAV / WebM / Opus / OGG / MP4 or pass-through raw 16 kHz mono s16le PCM16 in RAM (0 temp files)."""
    if not audio_bytes:
        return b""
    norm_fmt = (fmt or "auto").strip().lower()
    if norm_fmt in ("pcm16", "s16le", "raw"):
        return audio_bytes[: len(audio_bytes) - (len(audio_bytes) % 2)]
    if len(audio_bytes) >= 44 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == SAMPLE_RATE:
                    return wf.readframes(wf.getnframes())
        except Exception:
            pass
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-af",
            "highpass=f=80",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "pipe:1",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        pcm, err = proc.communicate(input=audio_bytes, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError("ffmpeg audio decode timed out")
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg audio decode failed ({proc.returncode}): {err.decode('utf-8', 'replace').strip()}")
    return pcm


@dataclass(frozen=True)
class NodeSource:
    url: str              # e.g. "tcp://172.23.0.15:8765" or "rtsp://user:pass@cam/stream"
    node_id: str
    zone: str
    default_speaker: str = "unknown"


class StreamPublisher(Protocol):
    def publish(
        self,
        *,
        zone: str,
        speaker: str,
        text: str,
        ts: float | None = None,
        utterance_id: str | None = None,
        event: str = "utterance_draft",
        stt_model: str | None = None,
        confidence: float | None = None,
        priority: str = "normal",
        node_id: str | None = None,
        duration_ms: int | None = None,
    ) -> str: ...

    def publish_refined(
        self,
        *,
        utterance_id: str,
        zone: str,
        speaker: str,
        text: str,
        stt_model: str,
        confidence: float | None = None,
        ts: float | None = None,
    ) -> str: ...


@dataclass(frozen=True)
class _RefineTask:
    refine_job_id: str
    utterance_id: str
    segment: UtteranceSegment
    speaker: str
    fast_text: str
    publish_l1: bool = True
    cluster_sample_id: str | None = None
    chunk_index: int = 0


class AudioGateway:
    """Unified push & pull AudioGateway: Biometrics + Dual-Pass Polish STT -> Redis Streams + TTS downlink."""

    def __init__(
        self,
        *,
        sources: list[NodeSource],
        transcriber: DualPassTranscriber,
        l1_stream: StreamPublisher,
        wake_stream: StreamPublisher | None = None,
        vad_factory: Callable[[], FrameVAD] | None = None,
        dedup: MultiNodeDeduplicator | None = None,
        privacy_check: Callable[[str], bool] | None = None,  # returns True if zone is in private mode
        speaker_resolver: Callable[[UtteranceSegment], str] | None = None,
        speaker_identifier: SpeakerIdentifier | None = None,
        redis_client: Any = None,
        auth_token: str = "",
        fast_cpus: str = "",
        accurate_cpus: str = "",
        refine_batch_max_s: float = 26.0,
        refine_batch_max_items: int = 8,
        reconnect_initial_s: float = 0.5,
        reconnect_max_s: float = 10.0,
        refine_queue_size: int = 128,
        l1_merge_gap_ms: int | None = None,
    ) -> None:
        self.sources = list(sources)
        self.transcriber = transcriber
        self.l1_stream = l1_stream
        self.wake_stream = wake_stream
        self.vad_factory = vad_factory
        self._dedup_explicit = dedup is not None
        if dedup is not None:
            self.dedup = dedup
        else:
            zone_counts: dict[str, int] = {}
            for s in self.sources:
                zone_counts[s.zone] = zone_counts.get(s.zone, 0) + 1
            passthrough = frozenset(z for z, cnt in zone_counts.items() if cnt == 1 and z not in SHARED_ACOUSTIC_ZONES)
            self.dedup = MultiNodeDeduplicator(window_ms=180, passthrough_zones=passthrough)
        self.privacy_check = privacy_check or (lambda _zone: False)
        self.speaker_resolver = speaker_resolver
        self.speaker_identifier = speaker_identifier
        self.redis_client = redis_client if redis_client is not None else getattr(l1_stream, "_r", None)
        self.auth_token = (auth_token or "").strip()
        self.fast_cpus = (fast_cpus or "").strip()
        self.accurate_cpus = (accurate_cpus or "").strip()
        self.refine_batch_max_s = max(5.0, min(float(refine_batch_max_s), 28.5))
        self.refine_batch_max_items = max(1, min(int(refine_batch_max_items), 12))
        self.reconnect_initial_s = reconnect_initial_s
        self.reconnect_max_s = reconnect_max_s

        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._refine_q: queue.Queue[_RefineTask | None] = queue.Queue(maxsize=refine_queue_size)
        self._refine_worker_lock = threading.Lock()
        self._refine_worker_started = False
        self._refine_state_lock = threading.Lock()
        self._refine_results: dict[str, dict[str, Any]] = {}
        self._refine_order: list[str] = []

        self._sockets_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._zone_sockets: dict[str, socket.socket] = {}
        self._tts_streams_lock = threading.Lock()
        self._tts_streams: dict[str, list[tuple[str, queue.Queue[bytes | None]]]] = {}

        self._zones_lock = threading.Lock()
        self._seen_zone_nodes: dict[str, set[str]] = {}
        for s in self.sources:
            self._seen_zone_nodes.setdefault(s.zone, set()).add(s.node_id)

        self._bio_cfg_last_sync: float = 0.0
        self.coalescer = L1UtteranceCoalescer(merge_gap_ms=l1_merge_gap_ms)
        self._stats_lock = threading.Lock()
        self.stats = {
            "ingested_total": 0,
            "ingested_edge": 0,
            "ingested_admin": 0,
            "ingested_pull": 0,
            "drafts_published": 0,
            "continuations_merged": 0,
            "refined_published": 0,
            "refined_batches": 0,
            "refined_packed_items": 0,
            "wake_published": 0,
            "dropped_hallucinations": 0,
            "dropped_private": 0,
            "refine_dropped_full": 0,
            "tts_frames_sent": 0,
        }

    def _ensure_refine_worker(self) -> None:
        if self.transcriber.accurate is None:
            return
        with self._refine_worker_lock:
            if self._refine_worker_started:
                return
            self._refine_worker_started = True
            t_ref = threading.Thread(target=self._refine_loop, name="stt-accurate", daemon=True)
            t_ref.start()
            self._threads.append(t_ref)

    def start(self) -> None:
        self._stop.clear()
        self._ensure_refine_worker()

        t_flush = threading.Thread(target=self._dedup_flush_loop, name="dedup-flush", daemon=True)
        t_flush.start()
        self._threads.append(t_flush)

        for src in self.sources:
            t = threading.Thread(target=self._pull_source_loop, args=(src,), name=f"pull-{src.node_id}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, *, drain_refine: bool = True, timeout: float = 5.0) -> None:
        self._stop.set()
        self._close_all_tts_subscribers()
        if drain_refine:
            for seg in self.dedup.flush_all():
                self.process_segment(seg)
            if self._refine_worker_started:
                self._refine_q.put(None)
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads.clear()
        with self._refine_worker_lock:
            self._refine_worker_started = False

    def _inc(self, key: str) -> None:
        with self._stats_lock:
            self.stats[key] = self.stats.get(key, 0) + 1

    def _dedup_flush_loop(self) -> None:
        while not self._stop.is_set():
            now_ms = int(time.time() * 1000)
            for seg in self.dedup.flush_ready(now_ms=now_ms):
                self.process_segment(seg)
            self._stop.wait(0.03)

    # ------------------------------------------------------------------
    # Downlink TTS delivery (HTTP Push subscribers + legacy TCP pull)
    # ------------------------------------------------------------------

    def register_tts_subscriber(self, zone: str, node_id: str) -> queue.Queue[bytes | None]:
        """Register an outbound push edge node's persistent TTS stream for `zone`."""
        z = (zone or "biuro").strip()
        nid = (node_id or "wyse").strip()
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        with self._tts_streams_lock:
            self._tts_streams.setdefault(z, []).append((nid, q))
        with self._zones_lock:
            self._seen_zone_nodes.setdefault(z, set()).add(nid)
        log.info("Edge TTS downlink connected: node=%s zone=%s", nid, z)
        return q

    def unregister_tts_subscriber(self, zone: str, q: queue.Queue[bytes | None]) -> None:
        z = (zone or "biuro").strip()
        with self._tts_streams_lock:
            subs = self._tts_streams.get(z)
            if not subs:
                return
            self._tts_streams[z] = [(nid, sq) for nid, sq in subs if sq is not q]
            if not self._tts_streams[z]:
                self._tts_streams.pop(z, None)

    def _close_all_tts_subscribers(self) -> None:
        with self._tts_streams_lock:
            all_subs = [sq for subs in self._tts_streams.values() for _nid, sq in subs]
            self._tts_streams.clear()
        for sq in all_subs:
            try:
                sq.put_nowait(None)
            except queue.Full:
                pass

    def connected_tts_nodes(self) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        with self._tts_streams_lock:
            for z, subs in sorted(self._tts_streams.items()):
                for nid, _sq in subs:
                    nodes.append({"zone": z, "node_id": nid, "transport": "http_push_stream"})
        with self._sockets_lock:
            for z in sorted(self._zone_sockets.keys()):
                nodes.append({"zone": z, "node_id": f"tcp:{z}", "transport": "tcp_pull"})
        return nodes

    def play_tts(self, zone: str, pcm16: bytes, *, sample_rate: int = 22050) -> bool:
        """Deliver TTS audio frame to ALL connected push-stream & legacy pull edge speakers in `zone`."""
        frame = encode_tts_play_frame(pcm16, sample_rate=sample_rate)
        delivered = False

        with self._tts_streams_lock:
            subs = list(self._tts_streams.get(zone, ()))
        for _nid, sq in subs:
            try:
                sq.put_nowait(frame)
                delivered = True
                self._inc("tts_frames_sent")
            except queue.Full:
                log.warning("TTS downlink queue full for zone=%s", zone)

        with self._sockets_lock:
            sock = self._zone_sockets.get(zone)
        if sock is not None:
            try:
                with self._send_lock:
                    sock.sendall(frame)
                delivered = True
                self._inc("tts_frames_sent")
            except OSError:
                pass
        return delivered

    def stop_tts(self, zone: str) -> bool:
        """Send immediate barge-in stop frame to ALL edge speakers in `zone`."""
        frame = encode_tts_stop_frame()
        delivered = False

        with self._tts_streams_lock:
            subs = list(self._tts_streams.get(zone, ()))
        for _nid, sq in subs:
            while True:
                try:
                    sq.get_nowait()
                except queue.Empty:
                    break
            try:
                sq.put_nowait(frame)
                delivered = True
            except queue.Full:
                pass

        with self._sockets_lock:
            sock = self._zone_sockets.get(zone)
        if sock is not None:
            try:
                with self._send_lock:
                    sock.sendall(frame)
                delivered = True
            except OSError:
                pass
        return delivered

    # ------------------------------------------------------------------
    # Legacy Pull & RTSP ingestion (feeds the exact same unified pipeline)
    # ------------------------------------------------------------------

    def _pull_source_loop(self, src: NodeSource) -> None:
        backoff = self.reconnect_initial_s
        parsed = urlparse(src.url)
        while not self._stop.is_set():
            try:
                if parsed.scheme == "tcp":
                    self._consume_tcp_source(src, parsed.hostname or "127.0.0.1", parsed.port or 8765)
                elif parsed.scheme == "rtsp":
                    self._consume_rtsp_source(src)
                else:
                    raise ValueError(f"Unsupported audio source scheme: {parsed.scheme}")
                backoff = self.reconnect_initial_s
            except Exception as exc:
                if self._stop.is_set():
                    break
                log.warning("Audio source %s (%s) disconnected: %s; retrying in %.1fs", src.node_id, src.url, exc, backoff)
                self._stop.wait(backoff)
                backoff = min(self.reconnect_max_s, backoff * 2.0)

    def _consume_tcp_source(self, src: NodeSource, host: str, port: int) -> None:
        segmenter = SpeechSegmenter(
            node_id=src.node_id,
            zone=src.zone,
            vad=self.vad_factory() if self.vad_factory else None,
        )
        sock = socket.create_connection((host, port), timeout=5.0)
        sock.settimeout(2.0)
        with self._sockets_lock:
            self._zone_sockets[src.zone] = sock
        try:
            while not self._stop.is_set():
                try:
                    frame = read_frame(sock)
                except socket.timeout:
                    continue
                except EOFError:
                    break
                if frame.frame_type == FRAME_META:
                    meta = frame.decode_meta()
                    if "zone" in meta:
                        new_zone = str(meta["zone"])
                        with self._sockets_lock:
                            self._zone_sockets.pop(segmenter.zone, None)
                            self._zone_sockets[new_zone] = sock
                        segmenter.zone = new_zone
                    if meta.get("edge_vad"):
                        log.info("Connected to edge-VAD node %s (zone=%s): silence suppressed on edge", src.node_id, segmenter.zone)
                    continue
                if frame.frame_type == FRAME_HEARTBEAT:
                    continue
                if frame.frame_type == FRAME_SPEECH_END:
                    flushed = segmenter.flush(end_ts_ms=frame.ts_ms)
                    if flushed is not None:
                        self._submit_segment(flushed)
                    continue
                if frame.frame_type != FRAME_PCM16:
                    continue
                if frame.is_muted or not frame.payload:
                    flushed = segmenter.flush(end_ts_ms=frame.ts_ms)
                    if flushed is not None:
                        self._submit_segment(flushed)
                    continue
                seg = segmenter.push(frame.payload, ts_ms=frame.ts_ms, local_wake=frame.local_wake)
                if seg is not None:
                    self._submit_segment(seg)
        finally:
            with self._sockets_lock:
                if self._zone_sockets.get(segmenter.zone) is sock:
                    self._zone_sockets.pop(segmenter.zone, None)
            flushed = segmenter.flush(end_ts_ms=int(time.time() * 1000))
            if flushed is not None:
                self._submit_segment(flushed)
            sock.close()

    def _consume_rtsp_source(self, src: NodeSource) -> None:
        """Pull audio track from an RTSP camera (Reolink/Tapo) via ffmpeg -> 16 kHz mono s16le."""
        segmenter = SpeechSegmenter(
            node_id=src.node_id,
            zone=src.zone,
            vad=self.vad_factory() if self.vad_factory else None,
        )
        proc = subprocess.Popen(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-rtsp_transport",
                "tcp",
                "-i",
                src.url,
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-f",
                "s16le",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        try:
            while not self._stop.is_set():
                chunk = proc.stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                ts_ms = int(time.time() * 1000)
                seg = segmenter.push(chunk, ts_ms=ts_ms)
                if seg is not None:
                    self._submit_segment(seg)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
            flushed = segmenter.flush(end_ts_ms=int(time.time() * 1000))
            if flushed is not None:
                self._submit_segment(flushed)

    def _submit_segment(self, seg: UtteranceSegment) -> None:
        winners = self.dedup.submit(seg)
        for win in winners:
            self.process_segment(win)

    # ------------------------------------------------------------------
    # Unified Core Pipeline: Biometrics + Pass 1 Fast STT + Pass 2 Accurate STT
    # ------------------------------------------------------------------

    def _sync_biometrics_config(self) -> None:
        if self.speaker_identifier is None or self.redis_client is None:
            return
        now = time.monotonic()
        if now - self._bio_cfg_last_sync < 2.0:
            return
        self._bio_cfg_last_sync = now
        try:
            raw = self.redis_client.get(BIOMETRICS_CONFIG_REDIS_KEY)
            if not raw:
                return
            data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
            if isinstance(data, dict):
                if "threshold" in data and data["threshold"] is not None:
                    self.speaker_identifier.threshold = float(data["threshold"])
                if "min_margin" in data and data["min_margin"] is not None:
                    self.speaker_identifier.min_margin = float(data["min_margin"])
                if "cluster_threshold" in data and data["cluster_threshold"] is not None:
                    self.speaker_identifier.cluster_threshold = float(data["cluster_threshold"])
        except Exception:
            pass

    def _identify_speaker_payload(
        self,
        pcm16: bytes,
        seg: UtteranceSegment,
        *,
        allow_cluster: bool = False,
        text_preview: str = "",
    ) -> tuple[dict[str, Any], list[float]]:
        if self.speaker_identifier is not None:
            self._sync_biometrics_config()
            bio, vec = self.speaker_identifier.identify_with_embedding(pcm16)
            if allow_cluster and vec and not bio.get("confident"):
                bio = self.speaker_identifier.apply_unknown_clustering(
                    bio, vec, pcm16, zone=seg.zone, text_preview=text_preview
                )
            return bio, vec
        if self.speaker_resolver is not None:
            t0 = time.monotonic()
            sp = str(self.speaker_resolver(seg) or "unknown").strip().lower()
            dt_ms = round((time.monotonic() - t0) * 1000, 1)
            is_cl = is_unknown_cluster_id(sp)
            conf = sp != "unknown" and not is_cl
            det_name = format_cluster_display_name(sp) if is_cl else (sp.capitalize() if conf else "Nieznany głos")
            return (
                {
                    "available": True,
                    "model": "custom-resolver",
                    "enrolled_count": 1 if conf else 0,
                    "enrolled_persons": [sp] if conf else [],
                    "detected_speaker": sp,
                    "detected_name": det_name,
                    "score": 1.0 if (conf or is_cl) else 0.0,
                    "margin": 1.0 if conf else 0.0,
                    "second_best": None,
                    "confident": conf,
                    "is_unknown_cluster": is_cl,
                    "cluster_id": sp if is_cl else None,
                    "threshold": DEFAULT_SPEAKER_THRESHOLD,
                    "min_margin": DEFAULT_SPEAKER_MIN_MARGIN,
                    "cluster_threshold": DEFAULT_CLUSTER_THRESHOLD,
                    "scores": {sp: 1.0} if conf else {},
                    "latency_ms": dt_ms,
                    "reason": "unknown_cluster_matched" if is_cl else ("matched" if conf else "unknown"),
                },
                [],
            )
        return (
            {
                "available": False,
                "model": None,
                "enrolled_count": 0,
                "enrolled_persons": [],
                "detected_speaker": "unknown",
                "detected_name": "Nieznany głos",
                "score": 0.0,
                "margin": 0.0,
                "second_best": None,
                "confident": False,
                "is_unknown_cluster": False,
                "threshold": DEFAULT_SPEAKER_THRESHOLD,
                "min_margin": DEFAULT_SPEAKER_MIN_MARGIN,
                "cluster_threshold": DEFAULT_CLUSTER_THRESHOLD,
                "scores": {},
                "latency_ms": 0.0,
                "reason": "model_unavailable",
            },
            [],
        )

    def _is_single_node_isolated_zone(self, zone: str) -> bool:
        if self._dedup_explicit:
            return zone in self.dedup.passthrough_zones
        if zone in SHARED_ACOUSTIC_ZONES:
            return False
        with self._zones_lock:
            nodes = self._seen_zone_nodes.get(zone)
            return nodes is None or len(nodes) <= 1

    def submit_pushed_utterance(
        self,
        pcm16: bytes,
        *,
        zone: str = "biuro",
        node_id: str = "push-node",
        source_type: str = "edge",
        duration_ms: int | None = None,
        start_ts_ms: int | None = None,
        end_ts_ms: int | None = None,
        rms: float | None = None,
        snr_db: float | None = None,
        local_wake: bool = False,
        speaker_override: str | None = None,
        publish_l1: bool = True,
        publish_wake: bool = True,
        respect_privacy: bool = True,
        private_mode_override: bool | None = None,
        enqueue_refine: bool = True,
        external_utterance_id: str | None = None,
        use_dedup: bool = False,
        coalesce: bool = True,
        force_new_utterance: bool = False,
    ) -> dict[str, Any]:
        """Accept a post-VAD utterance pushed over HTTP from either Wyse (`edge`) or Admin UI (`admin`)."""
        z = (zone or "biuro").strip()
        nid = (node_id or "push-node").strip()
        if source_type == "edge":
            with self._zones_lock:
                self._seen_zone_nodes.setdefault(z, set()).add(nid)

        if use_dedup and source_type == "edge" and not self._is_single_node_isolated_zone(z):
            now_ms = int(time.time() * 1000)
            audio_ms = duration_ms if duration_ms is not None else int(len(pcm16) / 32)
            eff_end = int(end_ts_ms) if end_ts_ms is not None else now_ms
            eff_start = int(start_ts_ms) if start_ts_ms is not None else max(0, eff_end - audio_ms)
            eff_rms = float(rms) if rms is not None else pcm16_rms(pcm16)
            eff_snr = float(snr_db) if snr_db is not None else (20.0 if eff_rms > 0 else 0.0)
            seg = UtteranceSegment(
                node_id=nid,
                zone=z,
                pcm=pcm16,
                start_ts_ms=eff_start,
                end_ts_ms=eff_end,
                rms=eff_rms,
                snr_db=eff_snr,
                local_wake=bool(local_wake),
            )
            winners = self.dedup.submit(seg)
            if not winners:
                return {
                    "ok": True,
                    "accepted": True,
                    "queued_for_dedup": True,
                    "source_type": source_type,
                    "node_id": nid,
                    "zone": z,
                    "audio_ms": audio_ms,
                }
            last_res: dict[str, Any] | None = None
            for win in winners:
                last_res = self.ingest_utterance(
                    win.pcm,
                    zone=win.zone,
                    node_id=win.node_id,
                    duration_ms=win.duration_ms,
                    start_ts_ms=win.start_ts_ms,
                    end_ts_ms=win.end_ts_ms,
                    rms=win.rms,
                    snr_db=win.snr_db,
                    local_wake=win.local_wake,
                    source_type=source_type,
                    speaker_override=speaker_override,
                    publish_l1=publish_l1,
                    publish_wake=publish_wake,
                    respect_privacy=respect_privacy,
                    private_mode_override=private_mode_override,
                    enqueue_refine=enqueue_refine,
                    external_utterance_id=external_utterance_id,
                    coalesce=coalesce,
                    force_new_utterance=force_new_utterance,
                )
            return last_res or {"ok": True, "accepted": True, "queued_for_dedup": False}

        return self.ingest_utterance(
            pcm16,
            zone=z,
            node_id=nid,
            duration_ms=duration_ms,
            start_ts_ms=start_ts_ms,
            end_ts_ms=end_ts_ms,
            rms=rms,
            snr_db=snr_db,
            local_wake=local_wake,
            source_type=source_type,
            speaker_override=speaker_override,
            publish_l1=publish_l1,
            publish_wake=publish_wake,
            respect_privacy=respect_privacy,
            private_mode_override=private_mode_override,
            enqueue_refine=enqueue_refine,
            external_utterance_id=external_utterance_id,
            coalesce=coalesce,
            force_new_utterance=force_new_utterance,
        )

    def ingest_utterance(
        self,
        pcm16: bytes,
        *,
        zone: str = "biuro",
        node_id: str = "push-node",
        duration_ms: int | None = None,
        start_ts_ms: int | None = None,
        end_ts_ms: int | None = None,
        rms: float | None = None,
        snr_db: float | None = None,
        local_wake: bool = False,
        source_type: str = "edge",
        speaker_override: str | None = None,
        publish_l1: bool = True,
        publish_wake: bool = True,
        respect_privacy: bool = True,
        private_mode_override: bool | None = None,
        enqueue_refine: bool = True,
        external_utterance_id: str | None = None,
        coalesce: bool = True,
        force_new_utterance: bool = False,
    ) -> dict[str, Any]:
        """THE SINGLE unified audio processing path for ALL sources (Wyse edge, Admin UI browser, TCP/RTSP pull)."""
        now_ms = int(time.time() * 1000)
        audio_ms = int(duration_ms) if duration_ms is not None else int(len(pcm16) / 32)
        eff_end = int(end_ts_ms) if end_ts_ms is not None else now_ms
        eff_start = int(start_ts_ms) if start_ts_ms is not None else max(0, eff_end - audio_ms)
        eff_rms = float(rms) if rms is not None else pcm16_rms(pcm16)
        eff_snr = float(snr_db) if snr_db is not None else (20.0 if eff_rms > 0 else 0.0)
        seg = UtteranceSegment(
            node_id=node_id,
            zone=zone,
            pcm=pcm16,
            start_ts_ms=eff_start,
            end_ts_ms=eff_end,
            rms=eff_rms,
            snr_db=eff_snr,
            local_wake=bool(local_wake),
        )

        self._inc("ingested_total")
        if source_type == "edge":
            self._inc("ingested_edge")
        elif source_type == "admin":
            self._inc("ingested_admin")
        else:
            self._inc("ingested_pull")

        is_private = bool(private_mode_override) if private_mode_override is not None else bool(self.privacy_check(zone))
        if respect_privacy and is_private and not local_wake:
            self._inc("dropped_private")
            self.coalescer.reset_zone(zone, source_type)
            return {
                "ok": True,
                "dropped": True,
                "drop_reason": "private_mode",
                "source_type": source_type,
                "node_id": node_id,
                "zone": zone,
                "utterance_id": None,
                "text": "",
                "confidence": 0.0,
                "model": "none",
                "language": "pl",
                "stt_ms": 0.0,
                "audio_ms": audio_ms,
                "speaker": "unknown",
                "biometrics": self._identify_speaker_payload(b"", seg)[0] if self.speaker_identifier else None,
                "is_wake": False,
                "wake_only": False,
                "is_stop": False,
                "command": "",
                "l1_published": False,
                "wake_published": False,
                "refine_job_id": None,
                "refine_pending": False,
                "refine_model": None,
            }

        if len(pcm16) < 640:
            bio_short, _ = self._identify_speaker_payload(pcm16, seg)
            return {
                "ok": True,
                "dropped": True,
                "drop_reason": "audio_too_short",
                "source_type": source_type,
                "node_id": node_id,
                "zone": zone,
                "utterance_id": None,
                "text": "",
                "confidence": 0.0,
                "model": "none",
                "language": "pl",
                "stt_ms": 0.0,
                "audio_ms": audio_ms,
                "speaker": "unknown",
                "biometrics": bio_short,
                "is_wake": False,
                "wake_only": False,
                "is_stop": False,
                "command": "",
                "l1_published": False,
                "wake_published": False,
                "refine_job_id": None,
                "refine_pending": False,
                "refine_model": None,
            }

        # Run Pass 1 Fast STT and local Voice Biometrics (ONNX embedding + known profiles) IN PARALLEL!
        # Unknown-speaker clustering (`Osoba#N`) commits ONLY after speech is validated non-hallucination & non-private!
        bio_holder: dict[str, Any] = {}

        def _run_bio() -> None:
            try:
                bio_res, bio_vec = self._identify_speaker_payload(pcm16, seg, allow_cluster=False)
                bio_holder["res"] = bio_res
                bio_holder["vec"] = bio_vec
            except Exception as exc:
                log.debug("Parallel speaker biometrics failed: %s", exc)
                bio_holder["res"] = {
                    "available": False,
                    "model": None,
                    "enrolled_count": 0,
                    "enrolled_persons": [],
                    "detected_speaker": "unknown",
                    "detected_name": "Nieznany głos",
                    "score": 0.0,
                    "margin": 0.0,
                    "confident": False,
                    "is_unknown_cluster": False,
                    "scores": {},
                    "latency_ms": 0.0,
                    "reason": "error",
                }
                bio_holder["vec"] = []

        bio_thread = threading.Thread(target=_run_bio, name="gw-speaker-bio", daemon=True)
        bio_thread.start()
        t_stt0 = time.monotonic()
        fast_res = self.transcriber.transcribe_fast(pcm16, language="pl")
        stt_ms = round((time.monotonic() - t_stt0) * 1000, 1)
        bio_thread.join(timeout=5.0)
        bio = bio_holder.get("res") or self._identify_speaker_payload(b"", seg)[0]
        bio_vec: list[float] = list(bio_holder.get("vec") or [])

        if fast_res.is_hallucination or not fast_res.text.strip():
            self._inc("dropped_hallucinations")
            return {
                "ok": True,
                "dropped": True,
                "drop_reason": "hallucination_or_empty",
                "source_type": source_type,
                "node_id": node_id,
                "zone": zone,
                "utterance_id": None,
                "text": "",
                "confidence": round(float(fast_res.confidence), 3),
                "model": fast_res.model,
                "language": "pl",
                "stt_ms": stt_ms,
                "audio_ms": audio_ms,
                "speaker": str(bio.get("detected_speaker") or "unknown"),
                "biometrics": bio,
                "is_wake": False,
                "wake_only": False,
                "is_stop": False,
                "command": "",
                "l1_published": False,
                "wake_published": False,
                "refine_job_id": None,
                "refine_pending": False,
                "refine_model": None,
            }

        parsed = parse_wake_utterance(fast_res.text, local_wake=bool(local_wake))
        if respect_privacy and is_private and not parsed.is_wake:
            self._inc("dropped_private")
            self.coalescer.reset_zone(zone, source_type)
            return {
                "ok": True,
                "dropped": True,
                "drop_reason": "private_mode",
                "source_type": source_type,
                "node_id": node_id,
                "zone": zone,
                "utterance_id": None,
                "text": "",
                "confidence": round(float(fast_res.confidence), 3),
                "model": fast_res.model,
                "language": "pl",
                "stt_ms": stt_ms,
                "audio_ms": audio_ms,
                "speaker": str(bio.get("detected_speaker") or "unknown"),
                "biometrics": bio,
                "is_wake": False,
                "wake_only": False,
                "is_stop": False,
                "command": "",
                "l1_published": False,
                "wake_published": False,
                "refine_job_id": None,
                "refine_pending": False,
                "refine_model": None,
            }

        # Commit continuous unknown-speaker clustering (`Osoba#N` + passive WAV sampling) ONLY on validated, non-private speech!
        if self.speaker_identifier is not None and bio_vec and not bio.get("confident"):
            try:
                bio = self.speaker_identifier.apply_unknown_clustering(
                    bio,
                    bio_vec,
                    pcm16,
                    zone=zone,
                    text_preview=fast_res.text,
                    allow_create=True,
                    allow_mutate=True,
                )
            except Exception as exc:
                log.warning("Unknown-speaker clustering failed: %s", exc)

        ov = (speaker_override or "").strip().lower()
        if ov and ov != "auto":
            speaker = ov
        else:
            speaker = str(bio.get("detected_speaker") or "unknown").strip().lower() or "unknown"

        coal = self.coalescer.ingest_chunk(
            zone=zone,
            source_type=source_type,
            speaker=speaker,
            fast_text=fast_res.text,
            start_ts_ms=eff_start,
            end_ts_ms=eff_end,
            duration_ms=audio_ms,
            is_wake=parsed.is_wake,
            is_stop=parsed.is_stop,
            coalesce=coalesce,
            force_new=force_new_utterance,
            external_utterance_id=external_utterance_id,
        )
        uid = str(coal["utterance_id"])
        merged = bool(coal["merged"])
        chunk_index = int(coal["chunk_index"])
        full_text = str(coal["full_text"])
        full_fast_text = str(coal["full_fast_text"])
        total_audio_ms = int(coal["total_duration_ms"])
        if merged:
            self._inc("continuations_merged")

        priority = "wake" if parsed.is_wake else "normal"
        ts_sec = seg.end_ts_ms / 1000.0
        l1_published = False
        wake_published = False

        if publish_l1:
            self.l1_stream.publish(
                zone=zone,
                speaker=speaker,
                text=full_text,
                ts=ts_sec,
                utterance_id=uid,
                event="utterance_append" if merged else "utterance_draft",
                stt_model=fast_res.model,
                confidence=fast_res.confidence,
                priority=priority,
                node_id=node_id,
                duration_ms=total_audio_ms,
            )
            self._inc("drafts_published")
            l1_published = True

        if parsed.is_wake and publish_wake:
            # Barge-in: immediately interrupt any ongoing TTS playback in this zone
            self.stop_tts(zone)
            if self.wake_stream is not None:
                cmd_text = parsed.command or parsed.raw_text
                self.wake_stream.publish(
                    zone=zone,
                    speaker=speaker,
                    text=cmd_text,
                    ts=ts_sec,
                    utterance_id=uid,
                    event="wake_command",
                    stt_model=fast_res.model,
                    confidence=fast_res.confidence,
                    priority="wake",
                    node_id=node_id,
                    duration_ms=audio_ms,
                )
                self._inc("wake_published")
                wake_published = True

        # Background Pass 2 Accurate STT (identical for Wyse edge, Admin UI browser, and pull!)
        refine_job_id: str | None = None
        refine_model: str | None = None
        if (
            enqueue_refine
            and self.transcriber.accurate is not None
            and self.transcriber.policy.should_refine(fast_res, duration_ms=audio_ms, is_wake=parsed.is_wake)
        ):
            self._ensure_refine_worker()
            cand_id = f"ref_{uuid.uuid4().hex[:10]}"
            acc_model_label = str(getattr(self.transcriber.accurate, "model_name", "accurate"))
            rec: dict[str, Any] = {
                "job_id": cand_id,
                "status": "pending",
                "utterance_id": uid,
                "chunk_index": chunk_index,
                "merged": merged,
                "fast_text": fast_res.text,
                "full_fast_text": full_fast_text,
                "text_refined": None,
                "full_text_refined": None,
                "changed": False,
                "model": acc_model_label,
                "confidence": None,
                "latency_ms": None,
                "zone": zone,
                "speaker": speaker,
                "source_type": source_type,
                "external_utterance_id": uid if l1_published else None,
                "publish_l1": bool(l1_published),
                "l1_applied": False,
                "ts": ts_sec,
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            }
            self._store_refine_record(rec)
            try:
                self._refine_q.put_nowait(
                    _RefineTask(
                        refine_job_id=cand_id,
                        utterance_id=uid,
                        segment=seg,
                        speaker=speaker,
                        fast_text=fast_res.text,
                        publish_l1=l1_published,
                        cluster_sample_id=bio.get("cluster_sample_id"),
                        chunk_index=chunk_index,
                    )
                )
                refine_job_id = cand_id
                refine_model = acc_model_label
            except queue.Full:
                self._inc("refine_dropped_full")
                with self._refine_state_lock:
                    self._refine_results.pop(cand_id, None)

        return {
            "ok": True,
            "dropped": False,
            "drop_reason": None,
            "source_type": source_type,
            "node_id": node_id,
            "zone": zone,
            "utterance_id": uid,
            "merged": merged,
            "chunk_index": chunk_index,
            "chunks_count": int(coal["chunks_count"]),
            "chunk_text": fast_res.text,
            "text": full_text,
            "text_fast": full_fast_text,
            "total_audio_ms": total_audio_ms,
            "merge_gap_ms": coal["gap_ms"],
            "merge_reset_reason": coal["reset_reason"],
            "confidence": round(float(fast_res.confidence), 3),
            "model": fast_res.model,
            "language": "pl",
            "fallback_used": "pl-guard" in str(fast_res.model).lower(),
            "stt_ms": stt_ms,
            "audio_ms": audio_ms,
            "speaker": speaker,
            "biometrics": bio,
            "is_wake": parsed.is_wake,
            "wake_only": parsed.wake_only,
            "is_stop": parsed.is_stop,
            "command": parsed.command,
            "l1_published": l1_published,
            "wake_published": wake_published,
            "refine_job_id": refine_job_id,
            "refine_pending": refine_job_id is not None,
            "refine_model": refine_model,
        }

    def process_segment(self, seg: UtteranceSegment) -> str | None:
        """Process a completed segment from dedup / pull / RTSP through the exact same unified pipeline."""
        res = self.ingest_utterance(
            seg.pcm,
            zone=seg.zone,
            node_id=seg.node_id,
            duration_ms=seg.duration_ms,
            start_ts_ms=seg.start_ts_ms,
            end_ts_ms=seg.end_ts_ms,
            rms=seg.rms,
            snr_db=seg.snr_db,
            local_wake=seg.local_wake,
            source_type="pull",
            publish_l1=True,
            publish_wake=True,
            respect_privacy=True,
        )
        if res.get("dropped"):
            return None
        return str(res.get("utterance_id") or "")

    # ------------------------------------------------------------------
    # Pass 2 Refinement state, Redis mirror, and late L1 linking
    # ------------------------------------------------------------------

    def _store_refine_record(self, rec: dict[str, Any]) -> None:
        jid = str(rec["job_id"])
        with self._refine_state_lock:
            is_new = jid not in self._refine_results
            self._refine_results[jid] = rec
            if is_new:
                self._refine_order.append(jid)
                while len(self._refine_order) > 300:
                    old = self._refine_order.pop(0)
                    self._refine_results.pop(old, None)
            snapshot = dict(rec)
        self._persist_refine_redis(jid, snapshot)

    def _persist_refine_redis(self, job_id: str, snapshot: dict[str, Any]) -> None:
        if self.redis_client is None:
            return
        try:
            self.redis_client.setex(
                f"{REFINE_REDIS_PREFIX}{job_id}",
                REFINE_REDIS_TTL_S,
                json.dumps(snapshot, ensure_ascii=False),
            )
        except Exception:
            pass

    def _publish_refinement_l1(self, rec: dict[str, Any]) -> bool:
        ext_uid = str(rec.get("external_utterance_id") or "").strip()
        latest_full, _ = self.coalescer.get_full_texts(ext_uid, fallback_text="")
        text_ref = str(latest_full or rec.get("full_text_refined") or rec.get("text_refined") or "").strip()
        if not ext_uid or not text_ref or rec.get("l1_applied"):
            return False
        self.l1_stream.publish_refined(
            utterance_id=ext_uid,
            zone=str(rec.get("zone") or "biuro"),
            speaker=str(rec.get("speaker") or "unknown"),
            text=text_ref,
            stt_model=str(rec.get("model") or "accurate"),
            confidence=rec.get("confidence"),
            ts=float(rec.get("ts") or time.time()),
        )
        self._inc("refined_published")
        rec["l1_applied"] = True
        self._persist_refine_redis(str(rec["job_id"]), dict(rec))
        return True

    def link_refinement_l1(
        self,
        job_id: str,
        *,
        external_utterance_id: str,
        speaker: str = "",
        zone: str = "",
    ) -> dict[str, Any]:
        """Attach an L1 `external_utterance_id` to an in-flight or already completed Pass 2 refinement job."""
        jid = (job_id or "").strip()
        uid = (external_utterance_id or "").strip()
        if not jid or not uid:
            return {"ok": False, "reason": "missing_ids"}
        ready_to_publish: dict[str, Any] | None = None
        with self._refine_state_lock:
            rec = self._refine_results.get(jid)
            if rec is None:
                return {"ok": False, "reason": "not_found"}
            rec["external_utterance_id"] = uid
            rec["publish_l1"] = True
            if speaker:
                rec["speaker"] = speaker
            if zone:
                rec["zone"] = zone
            if rec.get("status") == "done" and not rec.get("l1_applied"):
                ready_to_publish = rec
            snapshot = dict(rec)
        published_now = False
        if ready_to_publish is not None:
            try:
                published_now = self._publish_refinement_l1(ready_to_publish)
            except Exception as exc:
                log.warning("Late L1 refinement publish failed for %s: %s", jid, exc)
        else:
            self._persist_refine_redis(jid, snapshot)
        return {"ok": True, "job_id": jid, "external_utterance_id": uid, "published_now": published_now}

    def get_refinements(self, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        with self._refine_state_lock:
            for raw_id in job_ids[:50]:
                jid = raw_id.strip()
                if not jid:
                    continue
                rec = self._refine_results.get(jid)
                if rec is not None:
                    out[jid] = {
                        "job_id": rec["job_id"],
                        "status": rec["status"],
                        "utterance_id": rec.get("utterance_id"),
                        "chunk_index": int(rec.get("chunk_index", 0)),
                        "merged": bool(rec.get("merged", False)),
                        "fast_text": rec["fast_text"],
                        "full_fast_text": rec.get("full_fast_text") or rec["fast_text"],
                        "text_refined": rec["text_refined"],
                        "full_text_refined": rec.get("full_text_refined") or rec["text_refined"],
                        "changed": bool(rec.get("changed", False)),
                        "model": rec["model"],
                        "confidence": rec["confidence"],
                        "latency_ms": rec["latency_ms"],
                        "l1_applied": bool(rec.get("l1_applied", False)),
                    }
                else:
                    missing.append(jid)
        if missing and self.redis_client is not None:
            for jid in missing:
                try:
                    raw = self.redis_client.get(f"{REFINE_REDIS_PREFIX}{jid}")
                    if raw:
                        rec = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
                        if isinstance(rec, dict):
                            out[jid] = {
                                "job_id": rec.get("job_id", jid),
                                "status": rec.get("status", "unknown"),
                                "utterance_id": rec.get("utterance_id"),
                                "chunk_index": int(rec.get("chunk_index", 0)),
                                "merged": bool(rec.get("merged", False)),
                                "fast_text": rec.get("fast_text", ""),
                                "full_fast_text": rec.get("full_fast_text") or rec.get("fast_text", ""),
                                "text_refined": rec.get("text_refined"),
                                "full_text_refined": rec.get("full_text_refined") or rec.get("text_refined"),
                                "changed": bool(rec.get("changed", False)),
                                "model": rec.get("model"),
                                "confidence": rec.get("confidence"),
                                "latency_ms": rec.get("latency_ms"),
                                "l1_applied": bool(rec.get("l1_applied", False)),
                            }
                except Exception:
                    pass
        return out

    def _refine_loop(self) -> None:
        if self.accurate_cpus:
            pinned = apply_thread_cpu_affinity(self.accurate_cpus)
            if pinned:
                log.info("Pass 2 accurate STT worker pinned to dedicated CPUs: %s", pinned)
        carry: _RefineTask | None = None
        while True:
            if carry is not None:
                first: _RefineTask | None = carry
                carry = None
            else:
                first = self._refine_q.get()
            if first is None:
                self._refine_q.task_done()
                break

            # Coalesce multiple queued utterances ONLY when the Pass 2 backend supports 30s batch packing
            # (e.g. Whisper). Non-padded backends like Canary-1B-v2 refine each item immediately for lowest latency!
            batch: list[_RefineTask] = [first]
            total_s = first.segment.duration_ms / 1000.0
            saw_stop = False
            supports_batch = callable(getattr(self.transcriber.accurate, "transcribe_batch", None))
            while supports_batch and len(batch) < self.refine_batch_max_items and total_s < self.refine_batch_max_s:
                try:
                    nxt = self._refine_q.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    self._refine_q.task_done()
                    saw_stop = True
                    break
                nxt_s = nxt.segment.duration_ms / 1000.0
                # Include 0.8 s inter-utterance silence gap in window budget
                if total_s + 0.8 + nxt_s <= self.refine_batch_max_s:
                    batch.append(nxt)
                    total_s += 0.8 + nxt_s
                else:
                    carry = nxt
                    break

            try:
                t0 = time.monotonic()
                if len(batch) > 1:
                    acc_list = self.transcriber.transcribe_accurate_batch(
                        [t.segment.pcm for t in batch], language="pl"
                    )
                    self._inc("refined_batches")
                    with self._stats_lock:
                        self.stats["refined_packed_items"] = self.stats.get("refined_packed_items", 0) + len(batch)
                else:
                    acc_list = [self.transcriber.transcribe_accurate(batch[0].segment.pcm, language="pl")]
                    self._inc("refined_batches")
                batch_ms = (time.monotonic() - t0) * 1000.0
                amort_ms = round(batch_ms / max(1, len(batch)), 1)

                for task, acc in zip(batch, acc_list):
                    jid = task.refine_job_id
                    if acc is None:
                        with self._refine_state_lock:
                            rec = self._refine_results.get(jid)
                            if rec is not None:
                                rec["status"] = "skipped"
                                self._persist_refine_redis(jid, dict(rec))
                        continue

                    is_valid = (not acc.is_hallucination) and bool(acc.text.strip())
                    eff_text = acc.text if is_valid else task.fast_text
                    changed = eff_text.strip() != task.fast_text.strip()
                    if is_valid:
                        full_refined, full_fast, full_changed = self.coalescer.apply_chunk_refinement(
                            task.utterance_id,
                            task.chunk_index,
                            eff_text,
                        )
                        changed = changed or full_changed
                    else:
                        full_refined, full_fast = self.coalescer.get_full_texts(
                            task.utterance_id,
                            fallback_text=eff_text,
                        )
                    should_publish = False
                    rec_ref: dict[str, Any] | None = None
                    with self._refine_state_lock:
                        rec = self._refine_results.get(jid)
                        if rec is not None:
                            rec.update(
                                {
                                    "status": "done",
                                    "text_refined": eff_text,
                                    "full_text_refined": full_refined,
                                    "fast_text": task.fast_text,
                                    "full_fast_text": full_fast,
                                    "changed": changed,
                                    "model": acc.model,
                                    "confidence": round(float(acc.confidence), 3),
                                    "latency_ms": amort_ms,
                                    "batch_size": len(batch),
                                    "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                }
                            )
                            should_publish = bool(rec.get("publish_l1")) and is_valid
                            rec_ref = rec
                            snapshot = dict(rec)
                        else:
                            snapshot = {}
                    if should_publish and rec_ref is not None:
                        self._publish_refinement_l1(rec_ref)
                    elif snapshot:
                        self._persist_refine_redis(jid, snapshot)
                    if (
                        is_valid
                        and is_unknown_cluster_id(task.speaker)
                        and self.speaker_identifier is not None
                        and self.speaker_identifier.cluster_store is not None
                    ):
                        try:
                            self.speaker_identifier.cluster_store.update_text_preview(
                                task.speaker,
                                eff_text,
                                sample_id=task.cluster_sample_id,
                            )
                        except Exception:
                            pass
            except Exception as exc:
                log.warning("Accurate STT failed for batch (%d items): %s", len(batch), exc)
                for task in batch:
                    jid = task.refine_job_id
                    with self._refine_state_lock:
                        rec = self._refine_results.get(jid)
                        if rec is not None:
                            rec["status"] = "error"
                            rec["error"] = str(exc)[:160]
                            self._persist_refine_redis(jid, dict(rec))
            finally:
                for _ in batch:
                    self._refine_q.task_done()

            if saw_stop and carry is None:
                break

    def health_status(self) -> dict[str, Any]:
        sid = self.speaker_identifier
        if sid is not None:
            sid.reload_if_changed()
            self._sync_biometrics_config()
        with self._stats_lock:
            stats_copy = dict(self.stats)
        return {
            "status": "ok",
            "pipeline": "unified_audio_gateway",
            "fast_model": getattr(self.transcriber.fast, "model_name", "fast-stt"),
            "accurate_model": getattr(self.transcriber.accurate, "model_name", None) if self.transcriber.accurate else None,
            "dual_pass": self.transcriber.accurate is not None,
            "biometrics_available": sid is not None or self.speaker_resolver is not None,
            "biometrics_model": getattr(sid, "model_name", None) if sid is not None else None,
            "biometrics_enrolled_count": len(sid.profiles) if sid is not None else 0,
            "biometrics_unknown_clusters_count": (
                len(sid.cluster_store.list_clusters()) if (sid is not None and sid.cluster_store is not None) else 0
            ),
            "biometrics_cluster_threshold": round(float(sid.cluster_threshold), 3) if sid is not None else DEFAULT_CLUSTER_THRESHOLD,
            "pull_sources_count": len(self.sources),
            "l1_merge_gap_ms": self.coalescer.merge_gap_ms,
            "fast_cpus": self.fast_cpus or None,
            "accurate_cpus": self.accurate_cpus or None,
            "connected_tts_nodes": self.connected_tts_nodes(),
            "stats": stats_copy,
        }


# ---------------------------------------------------------------------------
# Unified Push HTTP + TTS Downlink Server (:8095)
# ---------------------------------------------------------------------------


class _GatewayThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class AudioGatewayHTTPServer:
    """HTTP Push ingest + refinement polling + persistent binary ALFA TTS downlink server for `AudioGateway`."""

    def __init__(
        self,
        gateway: AudioGateway,
        *,
        host: str = "0.0.0.0",
        port: int = 8095,
        tts_heartbeat_s: float = 10.0,
    ) -> None:
        self.gateway = gateway
        self.host = host
        self.port = int(port)
        self.tts_heartbeat_s = max(0.2, float(tts_heartbeat_s))
        self._stop = threading.Event()
        self._httpd: _GatewayThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.bound_port: int = self.port

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        gw = self.gateway
        stop_ev = self._stop
        hb_s = self.tts_heartbeat_s

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                log.debug("HTTP %s " + format, self.address_string(), *args)

            def _check_auth(self) -> bool:
                if not gw.auth_token:
                    return True
                hdr = (self.headers.get("Authorization") or "").strip()
                expected = f"Bearer {gw.auth_token}"
                if not hmac.compare_digest(hdr, expected):
                    self._send_json(401, {"error": "Unauthorized"})
                    return False
                return True

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _read_body(self, max_bytes: int = 16 * 1024 * 1024) -> bytes:
                clen = int(self.headers.get("Content-Length") or "0")
                if clen <= 0:
                    return b""
                if clen > max_bytes:
                    raise ValueError(f"Payload exceeds {max_bytes} bytes")
                return self.rfile.read(clen)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                qs = parse_qs(parsed.query)

                if path == "/health":
                    self._send_json(200, gw.health_status())
                    return

                if not self._check_auth():
                    return

                if path == "/v1/refinements":
                    raw_ids = (qs.get("ids") or [""])[0]
                    ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
                    self._send_json(200, {"jobs": gw.get_refinements(ids)})
                    return

                if path == "/v1/tts/stream":
                    zone = (qs.get("zone") or ["biuro"])[0].strip() or "biuro"
                    node_id = (qs.get("node_id") or [f"edge-{zone}"])[0].strip() or f"edge-{zone}"
                    q = gw.register_tts_subscriber(zone, node_id)
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("X-Accel-Buffering", "no")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        # Immediate initial heartbeat flushes HTTP headers so client confirms connection in 0 ms
                        self.wfile.write(encode_heartbeat_frame())
                        self.wfile.flush()
                        while not stop_ev.is_set():
                            try:
                                frame = q.get(timeout=hb_s)
                            except queue.Empty:
                                frame = encode_heartbeat_frame()
                            if frame is None:
                                break
                            self.wfile.write(frame)
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        gw.unregister_tts_subscriber(zone, q)
                    return

                self._send_json(404, {"error": f"Unknown path: {path}"})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                qs = parse_qs(parsed.query)

                try:
                    raw_body = self._read_body()
                except ValueError as exc:
                    self._send_json(413, {"error": str(exc)})
                    return

                if path == "/v1/ingest":
                    ctype = (self.headers.get("Content-Type") or "application/json").lower()
                    try:
                        if "application/json" in ctype:
                            data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                            audio_b64 = str(data.get("audio_b64") or "").strip()
                            if not audio_b64:
                                self._send_json(400, {"error": "audio_b64 is required"})
                                return
                            if "," in audio_b64 and audio_b64.lower().startswith("data:"):
                                audio_b64 = audio_b64.split(",", 1)[1]
                            raw_audio = base64.b64decode(audio_b64)
                            fmt = str(data.get("format") or "auto")
                            zone = str(data.get("zone") or "biuro")
                            node_id = str(data.get("node_id") or "push-node")
                            source_type = str(data.get("source_type") or "edge")
                            speaker_override = data.get("speaker_override")
                            local_wake = bool(data.get("local_wake", False))
                            publish_l1 = bool(data.get("publish_l1", True))
                            publish_wake = bool(data.get("publish_wake", source_type == "edge"))
                            respect_privacy = bool(data.get("respect_privacy", source_type == "edge"))
                            priv_ov = data.get("private_mode")
                            private_mode_override = None if priv_ov is None else bool(priv_ov)
                            enqueue_refine = bool(data.get("enqueue_refine", True))
                            ext_uid = data.get("external_utterance_id")
                            use_dedup = bool(data.get("use_dedup", source_type == "edge"))
                            coalesce = bool(data.get("coalesce", True))
                            force_new_utterance = bool(data.get("force_new_utterance", False))
                            start_ts_ms = data.get("start_ts_ms")
                            end_ts_ms = data.get("end_ts_ms")
                            rms = data.get("rms")
                            snr_db = data.get("snr_db")
                            duration_ms = data.get("duration_ms")
                        else:
                            raw_audio = raw_body
                            fmt = "pcm16" if "pcm" in ctype else "auto"
                            zone = (self.headers.get("X-Alfred-Zone") or (qs.get("zone") or ["biuro"])[0]).strip()
                            node_id = (self.headers.get("X-Alfred-Node") or (qs.get("node_id") or ["push-node"])[0]).strip()
                            source_type = (self.headers.get("X-Alfred-Source") or (qs.get("source_type") or ["edge"])[0]).strip()
                            speaker_override = self.headers.get("X-Alfred-Speaker")
                            local_wake = (self.headers.get("X-Alfred-Local-Wake") or "0") == "1"
                            publish_l1 = (self.headers.get("X-Alfred-Publish-L1") or "1") != "0"
                            publish_wake = (self.headers.get("X-Alfred-Publish-Wake") or ("1" if source_type == "edge" else "0")) != "0"
                            respect_privacy = source_type == "edge"
                            private_mode_override = None
                            enqueue_refine = True
                            ext_uid = None
                            use_dedup = source_type == "edge"
                            coalesce = (self.headers.get("X-Alfred-Coalesce") or "1") != "0"
                            force_new_utterance = (self.headers.get("X-Alfred-Force-New") or "0") == "1"
                            start_ts_ms = end_ts_ms = rms = snr_db = duration_ms = None

                        t_dec0 = time.monotonic()
                        pcm16 = decode_audio_to_pcm16(raw_audio, fmt=fmt)
                        decode_ms = round((time.monotonic() - t_dec0) * 1000, 1)

                        res = gw.submit_pushed_utterance(
                            pcm16,
                            zone=zone,
                            node_id=node_id,
                            source_type=source_type,
                            duration_ms=int(duration_ms) if duration_ms is not None else None,
                            start_ts_ms=int(start_ts_ms) if start_ts_ms is not None else None,
                            end_ts_ms=int(end_ts_ms) if end_ts_ms is not None else None,
                            rms=float(rms) if rms is not None else None,
                            snr_db=float(snr_db) if snr_db is not None else None,
                            local_wake=local_wake,
                            speaker_override=str(speaker_override) if speaker_override is not None else None,
                            publish_l1=publish_l1,
                            publish_wake=publish_wake,
                            respect_privacy=respect_privacy,
                            private_mode_override=private_mode_override,
                            enqueue_refine=enqueue_refine,
                            external_utterance_id=str(ext_uid) if ext_uid else None,
                            use_dedup=use_dedup,
                            coalesce=coalesce,
                            force_new_utterance=force_new_utterance,
                        )
                        res["decode_ms"] = decode_ms
                        status_code = 202 if res.get("queued_for_dedup") else 200
                        self._send_json(status_code, res)
                    except Exception as exc:
                        log.warning("POST /v1/ingest failed: %s", exc)
                        self._send_json(400, {"error": str(exc)})
                    return

                if path == "/v1/refinements/link":
                    try:
                        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                        res = gw.link_refinement_l1(
                            str(data.get("job_id") or ""),
                            external_utterance_id=str(data.get("external_utterance_id") or ""),
                            speaker=str(data.get("speaker") or ""),
                            zone=str(data.get("zone") or ""),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                self._send_json(404, {"error": f"Unknown path: {path}"})

        return _Handler

    def start(self) -> None:
        self._stop.clear()
        self._httpd = _GatewayThreadingHTTPServer((self.host, self.port), self._make_handler())
        self.bound_port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="audio-gw-http", daemon=True)
        self._thread.start()
        log.info("AudioGateway HTTP Push API listening on %s:%d", self.host, self.bound_port)

    def stop(self) -> None:
        self._stop.set()
        self.gateway._close_all_tts_subscribers()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
