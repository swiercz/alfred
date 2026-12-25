"""AudioGateway: pull-based audio ingestion on Newton -> VAD -> Dedup -> Dual-Pass STT -> Redis Streams.

STRICT_LOCAL invariant:
- Raw PCM audio never leaves Newton and is never persisted to disk by AudioGateway.
- AudioGateway writes ONLY to Redis Streams (never blocks on PostgreSQL).
- A separate L1Archiver process persists transcripts permanently to PostgreSQL.
"""

from __future__ import annotations

import logging
import queue
import socket
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Protocol
from urllib.parse import urlparse

from .dedup import MultiNodeDeduplicator
from .edge_streamer import CHUNK_BYTES, FRAME_MS, SAMPLE_RATE
from .protocol import (
    FRAME_HEARTBEAT,
    FRAME_META,
    FRAME_PCM16,
    FRAME_SPEECH_END,
    encode_tts_play_frame,
    encode_tts_stop_frame,
    read_frame,
)
from .stt import DualPassTranscriber, detect_wake_word
from .vad import FrameVAD, SpeechSegmenter, UtteranceSegment

log = logging.getLogger("alfred.audio.gateway")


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
    utterance_id: str
    segment: UtteranceSegment
    speaker: str
    fast_text: str


class AudioGateway:
    """Connects (pull) to edge audio nodes, segments speech, runs dual-pass STT, publishes to Redis only."""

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
        reconnect_initial_s: float = 0.5,
        reconnect_max_s: float = 10.0,
        refine_queue_size: int = 128,
    ) -> None:
        self.sources = list(sources)
        self.transcriber = transcriber
        self.l1_stream = l1_stream
        self.wake_stream = wake_stream
        self.vad_factory = vad_factory
        if dedup is not None:
            self.dedup = dedup
        else:
            # Zones with only one configured source outside shared acoustic rooms get 0 ms passthrough
            zone_counts: dict[str, int] = {}
            for s in self.sources:
                zone_counts[s.zone] = zone_counts.get(s.zone, 0) + 1
            shared = frozenset({"salon", "kuchnia", "przedpokoj"})
            passthrough = frozenset(z for z, cnt in zone_counts.items() if cnt == 1 and z not in shared)
            self.dedup = MultiNodeDeduplicator(window_ms=180, passthrough_zones=passthrough)
        self.privacy_check = privacy_check or (lambda _zone: False)
        self.speaker_resolver = speaker_resolver
        self.reconnect_initial_s = reconnect_initial_s
        self.reconnect_max_s = reconnect_max_s

        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._refine_q: queue.Queue[_RefineTask | None] = queue.Queue(maxsize=refine_queue_size)
        self._sockets_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._zone_sockets: dict[str, socket.socket] = {}
        self._stats_lock = threading.Lock()
        self.stats = {
            "drafts_published": 0,
            "refined_published": 0,
            "wake_published": 0,
            "dropped_hallucinations": 0,
            "dropped_private": 0,
            "refine_dropped_full": 0,
        }

    def start(self) -> None:
        self._stop.clear()
        if self.transcriber.accurate is not None:
            t_ref = threading.Thread(target=self._refine_loop, name="stt-accurate", daemon=True)
            t_ref.start()
            self._threads.append(t_ref)

        t_flush = threading.Thread(target=self._dedup_flush_loop, name="dedup-flush", daemon=True)
        t_flush.start()
        self._threads.append(t_flush)

        for src in self.sources:
            t = threading.Thread(target=self._pull_source_loop, args=(src,), name=f"pull-{src.node_id}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, *, drain_refine: bool = True, timeout: float = 5.0) -> None:
        self._stop.set()
        if drain_refine:
            # Flush any remaining pending segments from dedup before draining refine queue
            for seg in self.dedup.flush_all():
                self.process_segment(seg)
            self._refine_q.put(None)
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads.clear()

    def _inc(self, key: str) -> None:
        with self._stats_lock:
            self.stats[key] = self.stats.get(key, 0) + 1

    def _dedup_flush_loop(self) -> None:
        while not self._stop.is_set():
            now_ms = int(time.time() * 1000)
            for seg in self.dedup.flush_ready(now_ms=now_ms):
                self.process_segment(seg)
            self._stop.wait(0.03)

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

    def play_tts(self, zone: str, pcm16: bytes, *, sample_rate: int = 22050) -> bool:
        """Send TTS audio downlink over the active TCP connection to the edge node in `zone`."""
        with self._sockets_lock:
            sock = self._zone_sockets.get(zone)
        if sock is None:
            return False
        frame = encode_tts_play_frame(pcm16, sample_rate=sample_rate)
        try:
            with self._send_lock:
                sock.sendall(frame)
            return True
        except OSError:
            return False

    def stop_tts(self, zone: str) -> bool:
        """Send immediate barge-in stop frame to the edge node speaker in `zone`."""
        with self._sockets_lock:
            sock = self._zone_sockets.get(zone)
        if sock is None:
            return False
        frame = encode_tts_stop_frame()
        try:
            with self._send_lock:
                sock.sendall(frame)
            return True
        except OSError:
            return False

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

    def process_segment(self, seg: UtteranceSegment) -> str | None:
        """Run fast STT on a winning segment, publish draft to Redis, and enqueue accurate 2nd pass."""
        is_private = self.privacy_check(seg.zone)
        if is_private and not seg.local_wake:
            # In private mode, continuous listening is paused — only wake-word is allowed (DESIGN.md 1.2)
            self._inc("dropped_private")
            return None

        fast_res = self.transcriber.transcribe_fast(seg.pcm, language="pl")
        if fast_res.is_hallucination or not fast_res.text.strip():
            self._inc("dropped_hallucinations")
            return None

        is_wake, cmd_text = detect_wake_word(fast_res.text, local_wake=seg.local_wake)
        if is_private and not is_wake:
            self._inc("dropped_private")
            return None

        speaker = self.speaker_resolver(seg) if self.speaker_resolver else "unknown"
        uid = uuid.uuid4().hex
        priority = "wake" if is_wake else "normal"
        ts_sec = seg.end_ts_ms / 1000.0

        # Publish immediately to Redis Streams (never blocks on PostgreSQL)
        self.l1_stream.publish(
            zone=seg.zone,
            speaker=speaker,
            text=fast_res.text,
            ts=ts_sec,
            utterance_id=uid,
            event="utterance_draft",
            stt_model=fast_res.model,
            confidence=fast_res.confidence,
            priority=priority,
            node_id=seg.node_id,
            duration_ms=seg.duration_ms,
        )
        self._inc("drafts_published")

        if is_wake:
            # Barge-in: immediately interrupt any ongoing TTS playback in this zone
            self.stop_tts(seg.zone)
        if is_wake and self.wake_stream is not None:
            self.wake_stream.publish(
                zone=seg.zone,
                speaker=speaker,
                text=cmd_text,
                ts=ts_sec,
                utterance_id=uid,
                event="wake_command",
                stt_model=fast_res.model,
                confidence=fast_res.confidence,
                priority="wake",
                node_id=seg.node_id,
                duration_ms=seg.duration_ms,
            )
            self._inc("wake_published")

        # Enqueue background 2nd pass (accurate STT) without blocking fast path
        if self.transcriber.accurate is not None and self.transcriber.policy.should_refine(
            fast_res, duration_ms=seg.duration_ms, is_wake=is_wake
        ):
            try:
                self._refine_q.put_nowait(
                    _RefineTask(utterance_id=uid, segment=seg, speaker=speaker, fast_text=fast_res.text)
                )
            except queue.Full:
                self._inc("refine_dropped_full")

        return uid

    def _refine_loop(self) -> None:
        while True:
            task = self._refine_q.get()
            if task is None:
                self._refine_q.task_done()
                break
            try:
                acc = self.transcriber.transcribe_accurate(task.segment.pcm, language="pl")
                if acc is not None and not acc.is_hallucination and acc.text.strip():
                    self.l1_stream.publish_refined(
                        utterance_id=task.utterance_id,
                        zone=task.segment.zone,
                        speaker=task.speaker,
                        text=acc.text,
                        stt_model=acc.model,
                        confidence=acc.confidence,
                        ts=task.segment.end_ts_ms / 1000.0,
                    )
                    self._inc("refined_published")
            except Exception as exc:
                log.warning("Accurate STT failed for %s: %s", task.utterance_id, exc)
            finally:
                self._refine_q.task_done()
