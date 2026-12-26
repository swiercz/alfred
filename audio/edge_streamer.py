"""Lightweight edge audio streamer for Dell Wyse, Raspberry Pi, and Brix (Push-After-VAD + legacy Pull).

Pure Python standard library (zero pip dependencies required; optional onnxruntime for Silero VAD v5).

Default mode (`--mode push`, recommended):
- Captures ALSA microphone audio (16 kHz mono s16le) and runs local Edge VAD (Silero v5 / AdaptiveEnergyVAD).
- Silence is dropped 100% locally (0 bytes/s uplink during silence).
- On end-of-speech, pushes the completed utterance WAV via `POST http://<newton>:8095/v1/ingest` —
  the EXACT SAME unified AudioGateway endpoint used by the Admin UI browser!
- Receives speaker TTS playback and barge-in stop frames over an outbound persistent stream
  `GET http://<newton>:8095/v1/tts/stream?zone=<zone>&node_id=<node_id>` (zero open inbound ports on Wyse!).

Legacy mode (`--mode pull`):
- Exposes TCP ALFA server (`EdgeAudioServer`) for pull-based AudioGateway connections.

Usage on Wyse (push):
  python3 -m audio.edge_streamer --mode push --gateway-url http://172.23.0.7:8095 --node-id wyse-office --zone biuro
Usage for testing with a WAV file:
  python3 -m audio.edge_streamer --mode push --gateway-url http://127.0.0.1:8095 --node-id test --zone salon --wav sample.wav
"""

from __future__ import annotations

import argparse
import base64
import http.client
import io
import json
import logging
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterator

from .protocol import (
    FRAME_HEARTBEAT,
    FRAME_TTS_PLAY,
    FRAME_TTS_STOP,
    decode_tts_play_payload,
    encode_heartbeat_frame,
    encode_meta_frame,
    encode_pcm_frame,
    encode_speech_end_frame,
    read_frame,
    read_frame_from_stream,
)
from .vad import AdaptiveEnergyVAD, FrameVAD, SileroOnnxVAD, SpeechSegmenter, UtteranceSegment

log = logging.getLogger("alfred.audio.edge_streamer")

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # s16le
FRAME_MS = 30
CHUNK_BYTES = int(SAMPLE_RATE * SAMPLE_WIDTH * FRAME_MS / 1000)  # 960 bytes = 30 ms


def iter_wav_pcm(wav_path: str | Path, *, realtime: bool = False, loop: bool = False) -> Iterator[bytes]:
    """Yield 30 ms PCM16 16kHz mono chunks from a WAV file."""
    while True:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getframerate() != SAMPLE_RATE or wf.getnchannels() != CHANNELS or wf.getsampwidth() != SAMPLE_WIDTH:
                raise ValueError(
                    f"WAV must be 16kHz mono 16-bit PCM, got {wf.getframerate()}Hz "
                    f"{wf.getnchannels()}ch {wf.getsampwidth()*8}bit"
                )
            samples_per_chunk = CHUNK_BYTES // SAMPLE_WIDTH
            while True:
                data = wf.readframes(samples_per_chunk)
                if not data:
                    break
                if len(data) < CHUNK_BYTES:
                    data = data + b"\x00" * (CHUNK_BYTES - len(data))
                yield data
                if realtime:
                    time.sleep(FRAME_MS / 1000.0)
        if not loop:
            break


def iter_alsa_pcm(device: str = "default") -> Iterator[bytes]:
    """Capture 16kHz mono s16le PCM from ALSA via `arecord`."""
    proc = subprocess.Popen(
        [
            "arecord",
            "-q",
            "-D",
            device,
            "-f",
            "S16_LE",
            "-r",
            str(SAMPLE_RATE),
            "-c",
            str(CHANNELS),
            "-t",
            "raw",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    try:
        while True:
            chunk = proc.stdout.read(CHUNK_BYTES)
            if not chunk:
                break
            yield chunk
    finally:
        proc.terminate()
        proc.wait(timeout=3)


class EdgeAudioServer:
    """TCP pull-server running in Docker on Wyse / RPi / Brix with local Edge VAD silence gating.

    When `vad_enabled=True` (default):
    - Silence is NOT transmitted over VPN to Newton (only tiny 20-byte FRAME_HEARTBEAT keepalives).
    - Speech onset flushes a `pre_roll_ms` ring buffer so word starts ("Alfred...") are never clipped.
    - Speech offset transmits `post_roll_ms` trailing frames followed by `FRAME_SPEECH_END` for 0 ms STT flush.
    - Downlink TTS playback (`FRAME_TTS_PLAY` / `FRAME_TTS_STOP`) stays open 24/7 even during silence.
    """

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8765,
        node_id: str = "wyse-office",
        zone: str = "biuro",
        source_factory: Callable[[], Iterator[bytes]],
        is_muted_fn: Callable[[], bool] | None = None,
        alsa_playback_device: str = "default",
        on_tts_play: Callable[[int, bytes], None] | None = None,
        on_tts_stop: Callable[[], None] | None = None,
        vad_enabled: bool = True,
        vad_factory: Callable[[], FrameVAD] | None = None,
        pre_roll_ms: int = 300,
        post_roll_ms: int = 360,
        heartbeat_interval_s: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.node_id = node_id
        self.zone = zone
        self.source_factory = source_factory
        self.is_muted_fn = is_muted_fn or (lambda: False)
        self.alsa_playback_device = alsa_playback_device
        self.on_tts_play = on_tts_play
        self.on_tts_stop = on_tts_stop
        self.vad_enabled = bool(vad_enabled)
        self.vad_factory = vad_factory or AdaptiveEnergyVAD
        self.pre_roll_frames = max(1, int(pre_roll_ms) // FRAME_MS)
        self.post_roll_frames = max(1, int(post_roll_ms) // FRAME_MS)
        self.heartbeat_interval_s = max(0.05, float(heartbeat_interval_s))
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._aplay_lock = threading.Lock()
        self._aplay_proc: subprocess.Popen | None = None
        self._play_q: queue.Queue[tuple[int, bytes] | None] = queue.Queue(maxsize=64)
        self._play_thread: threading.Thread | None = None
        self.bound_port: int = port
        self.stats: dict[str, int] = {
            "frames_captured": 0,
            "frames_sent": 0,
            "frames_suppressed_silence": 0,
            "heartbeats_sent": 0,
            "speech_bursts": 0,
        }

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(4)
        srv.settimeout(0.5)
        self._sock = srv
        self.bound_port = int(srv.getsockname()[1])
        self._play_thread = threading.Thread(target=self._playback_loop, name=f"play-{self.node_id}", daemon=True)
        self._play_thread.start()
        self._thread = threading.Thread(target=self._serve_loop, name=f"edge-{self.node_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._clear_playback_queue()
        try:
            self._play_q.put_nowait(None)
        except queue.Full:
            pass
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._play_thread is not None:
            self._play_thread.join(timeout=2.0)

    def _serve_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                self._stream_to_client(conn)

    def _clear_playback_queue(self) -> None:
        while True:
            try:
                self._play_q.get_nowait()
            except queue.Empty:
                break
        with self._aplay_lock:
            self._stop_local_playback_locked()

    def _playback_loop(self) -> None:
        """Play queued TTS sentences sequentially (gapless) without cutting off previous sentences."""
        while not self._stop.is_set():
            item = self._play_q.get()
            if item is None:
                break
            sample_rate, pcm16 = item
            self._play_local_pcm(sample_rate, pcm16)

    def _play_local_pcm(self, sample_rate: int, pcm16: bytes) -> None:
        if self.on_tts_play is not None:
            self.on_tts_play(sample_rate, pcm16)
            return
        with self._aplay_lock:
            proc = subprocess.Popen(
                [
                    "aplay",
                    "-q",
                    "-D",
                    self.alsa_playback_device,
                    "-f",
                    "S16_LE",
                    "-r",
                    str(sample_rate),
                    "-c",
                    "1",
                    "-t",
                    "raw",
                ],
                stdin=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._aplay_proc = proc
        try:
            if proc.stdin is not None:
                proc.stdin.write(pcm16)
                proc.stdin.close()
            proc.wait(timeout=30)
        except Exception:
            with self._aplay_lock:
                self._stop_local_playback_locked()

    def _stop_local_playback_locked(self) -> None:
        if self._aplay_proc is not None and self._aplay_proc.poll() is None:
            try:
                self._aplay_proc.terminate()
            except OSError:
                pass
        self._aplay_proc = None

    def _recv_downlink_loop(self, conn: socket.socket, done: threading.Event) -> None:
        """Listen for Newton -> Edge speaker frames (FRAME_TTS_PLAY FIFO queue / FRAME_TTS_STOP barge-in)."""
        conn.settimeout(0.5)
        while not self._stop.is_set() and not done.is_set():
            try:
                frame = read_frame(conn)
            except socket.timeout:
                continue
            except (EOFError, OSError, ValueError):
                break
            if frame.frame_type == FRAME_TTS_STOP:
                self._clear_playback_queue()
                if self.on_tts_stop is not None:
                    self.on_tts_stop()
            elif frame.frame_type == FRAME_TTS_PLAY:
                sr, pcm = decode_tts_play_payload(frame.payload)
                try:
                    self._play_q.put_nowait((sr, pcm))
                except queue.Full:
                    pass

    def _stream_to_client(self, conn: socket.socket) -> None:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        done = threading.Event()
        rx_thread = threading.Thread(target=self._recv_downlink_loop, args=(conn, done), daemon=True)
        rx_thread.start()
        meta = {
            "node_id": self.node_id,
            "zone": self.zone,
            "sample_rate": SAMPLE_RATE,
            "channels": CHANNELS,
            "muted": bool(self.is_muted_fn()),
            "edge_vad": self.vad_enabled,
        }
        vad = self.vad_factory() if self.vad_enabled else None
        pre_roll: deque[tuple[bytes, int]] = deque(maxlen=self.pre_roll_frames)
        in_speech = False
        silence_run = 0
        last_tx_mono = time.monotonic()

        try:
            conn.sendall(encode_meta_frame(meta))
            last_ts_ms = int(time.time() * 1000) - FRAME_MS
            for chunk in self.source_factory():
                if self._stop.is_set():
                    break
                self.stats["frames_captured"] += 1
                now_ms = int(time.time() * 1000)
                ts_ms = now_ms if now_ms >= last_ts_ms + FRAME_MS else last_ts_ms + FRAME_MS
                last_ts_ms = ts_ms
                muted = bool(self.is_muted_fn())
                if muted:
                    # Physical/software mute: flush any active speech and transmit no audio content (DESIGN.md 3.2)
                    if in_speech:
                        conn.sendall(encode_speech_end_frame(ts_ms=ts_ms))
                        in_speech = False
                        silence_run = 0
                    pre_roll.clear()
                    conn.sendall(encode_pcm_frame(b"", muted=True, ts_ms=ts_ms))
                    last_tx_mono = time.monotonic()
                    time.sleep(FRAME_MS / 1000.0)
                    continue

                if vad is None:
                    conn.sendall(encode_pcm_frame(chunk, muted=False, ts_ms=ts_ms))
                    self.stats["frames_sent"] += 1
                    last_tx_mono = time.monotonic()
                    continue

                is_speech = vad.is_speech(chunk)
                if is_speech:
                    if not in_speech:
                        in_speech = True
                        silence_run = 0
                        self.stats["speech_bursts"] += 1
                        # Flush pre-roll ring buffer so word onset ("Alfred...") is never clipped
                        self.stats["frames_suppressed_silence"] = max(
                            0, self.stats["frames_suppressed_silence"] - len(pre_roll)
                        )
                        for pre_chunk, pre_ts in pre_roll:
                            conn.sendall(encode_pcm_frame(pre_chunk, muted=False, ts_ms=pre_ts))
                            self.stats["frames_sent"] += 1
                        pre_roll.clear()
                    else:
                        silence_run = 0
                    conn.sendall(encode_pcm_frame(chunk, muted=False, ts_ms=ts_ms))
                    self.stats["frames_sent"] += 1
                    last_tx_mono = time.monotonic()
                elif in_speech:
                    # Trailing silence post-roll while utterance closes cleanly
                    conn.sendall(encode_pcm_frame(chunk, muted=False, ts_ms=ts_ms))
                    self.stats["frames_sent"] += 1
                    last_tx_mono = time.monotonic()
                    silence_run += 1
                    if silence_run >= self.post_roll_frames:
                        conn.sendall(encode_speech_end_frame(ts_ms=ts_ms))
                        in_speech = False
                        silence_run = 0
                else:
                    # Pure silence: buffer locally for pre-roll and suppress VPN audio transmission!
                    pre_roll.append((chunk, ts_ms))
                    self.stats["frames_suppressed_silence"] += 1
                    now_mono = time.monotonic()
                    if now_mono - last_tx_mono >= self.heartbeat_interval_s:
                        conn.sendall(encode_heartbeat_frame(ts_ms=ts_ms))
                        self.stats["heartbeats_sent"] += 1
                        last_tx_mono = now_mono
            if in_speech:
                conn.sendall(encode_speech_end_frame(ts_ms=last_ts_ms))
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            done.set()
            rx_thread.join(timeout=1.0)


def pcm16_to_wav_bytes(pcm16: bytes, *, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Wrap raw 16 kHz mono s16le PCM16 into an in-memory WAV container (0 temp files)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


class EdgeAudioPushClient:
    """Push-After-VAD edge audio client for Dell Wyse / RPi / Brix (zero open inbound ports!).

    1. Captures 16 kHz mono PCM16 locally from ALSA (or WAV).
    2. Runs local Edge VAD (`SileroOnnxVAD` / `AdaptiveEnergyVAD` via `SpeechSegmenter`) —
       silence is NEVER transmitted over VPN (0 bytes/s uplink during silence!).
    3. Pushes each completed speech segment to Newton's unified `POST /v1/ingest` endpoint.
    4. Maintains an outbound persistent stream `GET /v1/tts/stream?zone=...` for gapless speaker
       TTS playback (`FRAME_TTS_PLAY`) and instant barge-in stop (`FRAME_TTS_STOP`).
    """

    def __init__(
        self,
        *,
        gateway_url: str,
        node_id: str = "wyse-office",
        zone: str = "biuro",
        source_factory: Callable[[], Iterator[bytes]],
        is_muted_fn: Callable[[], bool] | None = None,
        alsa_playback_device: str = "default",
        on_tts_play: Callable[[int, bytes], None] | None = None,
        on_tts_stop: Callable[[], None] | None = None,
        on_push_response: Callable[[dict[str, Any]], None] | None = None,
        vad_factory: Callable[[], FrameVAD] | None = None,
        pre_roll_ms: int = 300,
        post_roll_ms: int = 420,
        min_speech_ms: int = 240,
        max_utterance_ms: int = 15000,
        auth_token: str = "",
        enable_tts_downlink: bool = True,
        push_timeout_s: float = 15.0,
        reconnect_initial_s: float = 0.5,
        reconnect_max_s: float = 10.0,
        use_dedup: bool = True,
    ) -> None:
        self.gateway_url = gateway_url.rstrip("/")
        self.node_id = node_id
        self.zone = zone
        self.source_factory = source_factory
        self.is_muted_fn = is_muted_fn or (lambda: False)
        self.alsa_playback_device = alsa_playback_device
        self.on_tts_play = on_tts_play
        self.on_tts_stop = on_tts_stop
        self.on_push_response = on_push_response
        self.vad_factory = vad_factory or AdaptiveEnergyVAD
        self.pre_roll_ms = max(60, int(pre_roll_ms))
        self.post_roll_ms = max(90, int(post_roll_ms))
        self.min_speech_ms = max(60, int(min_speech_ms))
        self.max_utterance_ms = max(1000, int(max_utterance_ms))
        self.auth_token = (auth_token or "").strip()
        self.enable_tts_downlink = bool(enable_tts_downlink)
        self.push_timeout_s = max(2.0, float(push_timeout_s))
        self.reconnect_initial_s = max(0.1, float(reconnect_initial_s))
        self.reconnect_max_s = max(0.5, float(reconnect_max_s))
        self.use_dedup = bool(use_dedup)

        self._stop = threading.Event()
        self._push_q: queue.Queue[UtteranceSegment | None] = queue.Queue(maxsize=16)
        self._play_q: queue.Queue[tuple[int, bytes] | None] = queue.Queue(maxsize=64)
        self._aplay_lock = threading.Lock()
        self._aplay_proc: subprocess.Popen | None = None
        self._tts_conn_lock = threading.Lock()
        self._tts_conn: http.client.HTTPConnection | None = None
        self._threads: list[threading.Thread] = []
        self.tts_connected_event = threading.Event()
        self.stats: dict[str, int] = {
            "frames_captured": 0,
            "frames_suppressed_silence": 0,
            "segments_detected": 0,
            "segments_pushed": 0,
            "push_errors": 0,
            "push_dropped_full": 0,
            "tts_frames_received": 0,
            "tts_stops_received": 0,
        }

    def start(self) -> None:
        self._stop.clear()
        self._threads = []
        t_play = threading.Thread(target=self._playback_loop, name=f"push-play-{self.node_id}", daemon=True)
        t_push = threading.Thread(target=self._push_loop, name=f"push-tx-{self.node_id}", daemon=True)
        t_cap = threading.Thread(target=self._capture_loop, name=f"push-cap-{self.node_id}", daemon=True)
        for t in (t_play, t_push, t_cap):
            t.start()
            self._threads.append(t)
        if self.enable_tts_downlink:
            t_tts = threading.Thread(target=self._tts_downlink_loop, name=f"push-tts-{self.node_id}", daemon=True)
            t_tts.start()
            self._threads.append(t_tts)

    def stop(self, *, drain_push: bool = True, timeout: float = 3.0) -> None:
        self._stop.set()
        self._close_tts_conn()
        self._clear_playback_queue()
        if not drain_push:
            while True:
                try:
                    self._push_q.get_nowait()
                except queue.Empty:
                    break
        try:
            self._push_q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self._play_q.put_nowait(None)
        except queue.Full:
            pass
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads.clear()

    def _close_tts_conn(self) -> None:
        with self._tts_conn_lock:
            conn = self._tts_conn
            self._tts_conn = None
        if conn is not None:
            try:
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except Exception:
                pass

    def _clear_playback_queue(self) -> None:
        while True:
            try:
                self._play_q.get_nowait()
            except queue.Empty:
                break
        with self._aplay_lock:
            self._stop_local_playback_locked()

    def _stop_local_playback_locked(self) -> None:
        if self._aplay_proc is not None and self._aplay_proc.poll() is None:
            try:
                self._aplay_proc.terminate()
            except OSError:
                pass
        self._aplay_proc = None

    def _playback_loop(self) -> None:
        while not self._stop.is_set():
            item = self._play_q.get()
            if item is None:
                break
            sample_rate, pcm16 = item
            self._play_local_pcm(sample_rate, pcm16)

    def _play_local_pcm(self, sample_rate: int, pcm16: bytes) -> None:
        if self.on_tts_play is not None:
            self.on_tts_play(sample_rate, pcm16)
            return
        with self._aplay_lock:
            proc = subprocess.Popen(
                [
                    "aplay",
                    "-q",
                    "-D",
                    self.alsa_playback_device,
                    "-f",
                    "S16_LE",
                    "-r",
                    str(sample_rate),
                    "-c",
                    "1",
                    "-t",
                    "raw",
                ],
                stdin=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._aplay_proc = proc
        try:
            if proc.stdin is not None:
                proc.stdin.write(pcm16)
                proc.stdin.close()
            proc.wait(timeout=30)
        except Exception:
            with self._aplay_lock:
                self._stop_local_playback_locked()

    def _enqueue_segment(self, seg: UtteranceSegment) -> None:
        self.stats["segments_detected"] += 1
        try:
            self._push_q.put_nowait(seg)
        except queue.Full:
            self.stats["push_dropped_full"] += 1
            log.warning("Edge push queue full on %s; dropping oldest segment", self.node_id)

    def _capture_loop(self) -> None:
        segmenter = SpeechSegmenter(
            node_id=self.node_id,
            zone=self.zone,
            vad=self.vad_factory(),
            frame_ms=FRAME_MS,
            pre_roll_ms=self.pre_roll_ms,
            post_roll_ms=self.post_roll_ms,
            min_speech_ms=self.min_speech_ms,
            max_utterance_ms=self.max_utterance_ms,
        )
        last_ts_ms = int(time.time() * 1000) - FRAME_MS
        while not self._stop.is_set():
            produced_any = False
            try:
                for chunk in self.source_factory():
                    if self._stop.is_set():
                        break
                    produced_any = True
                    self.stats["frames_captured"] += 1
                    now_ms = int(time.time() * 1000)
                    ts_ms = now_ms if now_ms >= last_ts_ms + FRAME_MS else last_ts_ms + FRAME_MS
                    last_ts_ms = ts_ms

                    if bool(self.is_muted_fn()):
                        # Hardware/software mute: discard active buffer locally and transmit NOTHING
                        segmenter.flush(end_ts_ms=ts_ms)
                        self.stats["frames_suppressed_silence"] += 1
                        continue

                    was_active = bool(segmenter._active)
                    seg = segmenter.push(chunk, ts_ms=ts_ms)
                    if not was_active and not segmenter._active and seg is None:
                        self.stats["frames_suppressed_silence"] += 1
                    if seg is not None:
                        self._enqueue_segment(seg)

                flushed = segmenter.flush(end_ts_ms=last_ts_ms)
                if flushed is not None:
                    self._enqueue_segment(flushed)
            except Exception as exc:
                if self._stop.is_set():
                    break
                log.warning("Edge audio capture error on %s: %s; retrying in 0.5s", self.node_id, exc)
                self._stop.wait(0.5)
                continue
            if not produced_any:
                self._stop.wait(0.1)

    def _push_segment_once(self, seg: UtteranceSegment) -> dict[str, Any]:
        wav_bytes = pcm16_to_wav_bytes(seg.pcm, sample_rate=SAMPLE_RATE)
        payload = {
            "audio_b64": base64.b64encode(wav_bytes).decode("ascii"),
            "format": "wav",
            "zone": seg.zone,
            "node_id": seg.node_id,
            "source_type": "edge",
            "start_ts_ms": seg.start_ts_ms,
            "end_ts_ms": seg.end_ts_ms,
            "duration_ms": seg.duration_ms,
            "rms": round(float(seg.rms), 2),
            "snr_db": round(float(seg.snr_db), 2),
            "local_wake": bool(seg.local_wake),
            "publish_l1": True,
            "publish_wake": True,
            "use_dedup": self.use_dedup,
        }
        headers = {"Content-Type": "application/json"}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        req = urllib.request.Request(
            f"{self.gateway_url}/v1/ingest",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.push_timeout_s) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {"ok": True}

    def _push_loop(self) -> None:
        while True:
            seg = self._push_q.get()
            if seg is None:
                self._push_q.task_done()
                break
            try:
                for attempt in range(2):
                    try:
                        res = self._push_segment_once(seg)
                        self.stats["segments_pushed"] += 1
                        if self.on_push_response is not None:
                            self.on_push_response(res)
                        break
                    except Exception as exc:
                        self.stats["push_errors"] += 1
                        age_ms = int(time.time() * 1000) - seg.end_ts_ms
                        if attempt == 0 and age_ms < 5000 and not self._stop.is_set():
                            time.sleep(0.25)
                            continue
                        log.warning("Push to %s/v1/ingest failed (%s): %s", self.gateway_url, self.node_id, exc)
                        break
            finally:
                self._push_q.task_done()

    def _tts_downlink_loop(self) -> None:
        parsed = urllib.parse.urlparse(self.gateway_url)
        scheme = (parsed.scheme or "http").lower()
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if scheme == "https" else 80)
        base_path = parsed.path.rstrip("/")
        qs = urllib.parse.urlencode({"zone": self.zone, "node_id": self.node_id})
        req_path = f"{base_path}/v1/tts/stream?{qs}"

        backoff = self.reconnect_initial_s
        while not self._stop.is_set():
            conn: http.client.HTTPConnection | None = None
            try:
                if scheme == "https":
                    conn = http.client.HTTPSConnection(host, port, timeout=20.0)
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=20.0)
                with self._tts_conn_lock:
                    self._tts_conn = conn
                headers = {"Accept": "application/octet-stream"}
                if self.auth_token:
                    headers["Authorization"] = f"Bearer {self.auth_token}"
                conn.request("GET", req_path, headers=headers)
                resp = conn.getresponse()
                if resp.status != 200:
                    raise RuntimeError(f"TTS downlink HTTP {resp.status}")
                backoff = self.reconnect_initial_s
                self.tts_connected_event.set()
                while not self._stop.is_set():
                    try:
                        frame = read_frame_from_stream(resp)
                    except socket.timeout:
                        continue
                    if frame.frame_type == FRAME_HEARTBEAT:
                        continue
                    if frame.frame_type == FRAME_TTS_STOP:
                        self.stats["tts_stops_received"] += 1
                        self._clear_playback_queue()
                        if self.on_tts_stop is not None:
                            self.on_tts_stop()
                    elif frame.frame_type == FRAME_TTS_PLAY:
                        self.stats["tts_frames_received"] += 1
                        sr, pcm = decode_tts_play_payload(frame.payload)
                        try:
                            self._play_q.put_nowait((sr, pcm))
                        except queue.Full:
                            pass
            except Exception as exc:
                self.tts_connected_event.clear()
                if self._stop.is_set():
                    break
                log.warning("TTS downlink to %s disconnected (%s); retrying in %.1fs", self.gateway_url, exc, backoff)
                self._stop.wait(backoff)
                backoff = min(self.reconnect_max_s, backoff * 2.0)
            finally:
                self.tts_connected_event.clear()
                with self._tts_conn_lock:
                    if self._tts_conn is conn:
                        self._tts_conn = None
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass


def _build_edge_vad_factory(silero_onnx: str) -> Callable[[], FrameVAD]:
    if silero_onnx and os.path.isfile(silero_onnx):
        try:
            # Verify onnxruntime is available before selecting Silero VAD v5
            SileroOnnxVAD(silero_onnx)
            log.info("Edge VAD: using Silero VAD v5 ONNX from %s", silero_onnx)
            return lambda: SileroOnnxVAD(silero_onnx)
        except Exception as exc:
            log.warning("Could not initialize SileroOnnxVAD (%s); falling back to AdaptiveEnergyVAD", exc)
    log.info("Edge VAD: using AdaptiveEnergyVAD (silence gating active)")
    return AdaptiveEnergyVAD


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    env_gw = os.environ.get("ALFRED_GATEWAY_URL", "").strip()
    env_mode = os.environ.get("ALFRED_EDGE_MODE", "").strip().lower()
    default_mode = env_mode if env_mode in ("push", "pull") else ("push" if env_gw else "pull")

    parser = argparse.ArgumentParser(description="Alfred Edge Audio Node (Push-After-VAD or legacy Pull TCP)")
    parser.add_argument("--mode", choices=("push", "pull"), default=default_mode)
    parser.add_argument(
        "--gateway-url",
        default=env_gw or "http://172.23.0.7:8095",
        help="Newton AudioGateway HTTP Push URL (used in --mode push)",
    )
    parser.add_argument("--auth-token", default=os.environ.get("ALFRED_GATEWAY_TOKEN", ""))
    parser.add_argument("--host", default=os.environ.get("ALFRED_EDGE_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ALFRED_EDGE_PORT", "8765")))
    parser.add_argument("--node-id", default=os.environ.get("ALFRED_NODE_ID", "wyse-office"))
    parser.add_argument("--zone", default=os.environ.get("ALFRED_ZONE", "biuro"))
    parser.add_argument("--alsa-device", default=os.environ.get("ALFRED_ALSA_DEVICE", "default"))
    parser.add_argument("--alsa-playback-device", default=os.environ.get("ALFRED_ALSA_PLAYBACK_DEVICE", "default"))
    parser.add_argument("--silero-onnx", default=os.environ.get("ALFRED_SILERO_ONNX", "/models/silero_vad.onnx"))
    parser.add_argument(
        "--no-vad",
        action="store_true",
        default=os.environ.get("ALFRED_EDGE_VAD", "1").strip().lower() in ("0", "false", "no"),
        help="Disable local silence gating (pull mode only)",
    )
    parser.add_argument("--pre-roll-ms", type=int, default=int(os.environ.get("ALFRED_EDGE_PRE_ROLL_MS", "300")))
    parser.add_argument("--post-roll-ms", type=int, default=int(os.environ.get("ALFRED_EDGE_POST_ROLL_MS", "420")))
    parser.add_argument("--heartbeat-s", type=float, default=float(os.environ.get("ALFRED_EDGE_HEARTBEAT_S", "5.0")))
    parser.add_argument("--wav", default="", help="Optional 16kHz mono WAV file instead of ALSA")
    parser.add_argument("--loop", action="store_true", help="Loop WAV file continuously")
    args = parser.parse_args()

    if args.wav:
        factory = lambda: iter_wav_pcm(args.wav, realtime=True, loop=args.loop)
    else:
        factory = lambda: iter_alsa_pcm(args.alsa_device)

    vad_enabled = not args.no_vad
    vad_factory = _build_edge_vad_factory(args.silero_onnx) if vad_enabled else AdaptiveEnergyVAD

    if args.mode == "push":
        client = EdgeAudioPushClient(
            gateway_url=args.gateway_url,
            node_id=args.node_id,
            zone=args.zone,
            source_factory=factory,
            alsa_playback_device=args.alsa_playback_device,
            vad_factory=vad_factory,
            pre_roll_ms=args.pre_roll_ms,
            post_roll_ms=args.post_roll_ms,
            auth_token=args.auth_token,
        )
        client.start()
        log.info(
            "EdgeAudioPushClient started (node=%s, zone=%s -> %s/v1/ingest + /v1/tts/stream)",
            args.node_id, args.zone, args.gateway_url.rstrip("/"),
        )
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            client.stop()
        return

    server = EdgeAudioServer(
        host=args.host,
        port=args.port,
        node_id=args.node_id,
        zone=args.zone,
        source_factory=factory,
        alsa_playback_device=args.alsa_playback_device,
        vad_enabled=vad_enabled,
        vad_factory=vad_factory,
        pre_roll_ms=args.pre_roll_ms,
        post_roll_ms=args.post_roll_ms,
        heartbeat_interval_s=args.heartbeat_s,
    )
    server.start()
    log.info(
        "EdgeAudioServer (legacy pull) listening on %s:%d (node=%s, zone=%s, edge_vad=%s)",
        args.host, server.bound_port, args.node_id, args.zone, vad_enabled,
    )
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
