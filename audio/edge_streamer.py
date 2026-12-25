"""Lightweight TCP audio streamer for edge nodes (Dell Wyse, Raspberry Pi, Brix).

Pure Python standard library (zero pip dependencies on the edge node).
The edge node exposes a TCP server; Newton's AudioGateway connects to it (pull model).

Usage on Wyse:
  python3 -m audio.edge_streamer --host 0.0.0.0 --port 8765 --node-id office --zone biuro --alsa-device default
Usage for testing with a WAV file:
  python3 -m audio.edge_streamer --host 127.0.0.1 --port 8765 --node-id test --zone salon --wav sample.wav
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import socket
import subprocess
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Callable, Iterator

from .protocol import (
    FRAME_TTS_PLAY,
    FRAME_TTS_STOP,
    decode_tts_play_payload,
    encode_heartbeat_frame,
    encode_meta_frame,
    encode_pcm_frame,
    encode_speech_end_frame,
    read_frame,
)
from .vad import AdaptiveEnergyVAD, FrameVAD, SileroOnnxVAD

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
    parser = argparse.ArgumentParser(description="Alfred Edge Audio Pull-Server (Wyse/RPi/Brix in Docker)")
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
        help="Disable local silence gating and stream continuous PCM",
    )
    parser.add_argument("--pre-roll-ms", type=int, default=int(os.environ.get("ALFRED_EDGE_PRE_ROLL_MS", "300")))
    parser.add_argument("--post-roll-ms", type=int, default=int(os.environ.get("ALFRED_EDGE_POST_ROLL_MS", "360")))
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
        "EdgeAudioServer listening on %s:%d (node=%s, zone=%s, edge_vad=%s)",
        args.host, server.bound_port, args.node_id, args.zone, vad_enabled,
    )
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
