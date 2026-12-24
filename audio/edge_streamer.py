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
import os
import queue
import socket
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Iterator

from .protocol import (
    FRAME_TTS_PLAY,
    FRAME_TTS_STOP,
    decode_tts_play_payload,
    encode_meta_frame,
    encode_pcm_frame,
    read_frame,
)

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
    """TCP pull-server running on Wyse / RPi / Brix. Newton connects here to pull PCM frames."""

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
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._aplay_lock = threading.Lock()
        self._aplay_proc: subprocess.Popen | None = None
        self._play_q: queue.Queue[tuple[int, bytes] | None] = queue.Queue(maxsize=64)
        self._play_thread: threading.Thread | None = None
        self.bound_port: int = port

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
        }
        try:
            conn.sendall(encode_meta_frame(meta))
            last_ts_ms = int(time.time() * 1000) - FRAME_MS
            for chunk in self.source_factory():
                if self._stop.is_set():
                    break
                now_ms = int(time.time() * 1000)
                ts_ms = now_ms if now_ms >= last_ts_ms + FRAME_MS else last_ts_ms + FRAME_MS
                last_ts_ms = ts_ms
                muted = bool(self.is_muted_fn())
                if muted:
                    # Physical/software mute: do not transmit audio content (DESIGN.md 3.2)
                    conn.sendall(encode_pcm_frame(b"", muted=True, ts_ms=ts_ms))
                    time.sleep(FRAME_MS / 1000.0)
                    continue
                conn.sendall(encode_pcm_frame(chunk, muted=False, ts_ms=ts_ms))
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            done.set()
            rx_thread.join(timeout=1.0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Alfred Edge Audio Pull-Server (Wyse/RPi/Brix)")
    parser.add_argument("--host", default=os.environ.get("ALFRED_EDGE_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ALFRED_EDGE_PORT", "8765")))
    parser.add_argument("--node-id", default=os.environ.get("ALFRED_NODE_ID", "wyse-office"))
    parser.add_argument("--zone", default=os.environ.get("ALFRED_ZONE", "biuro"))
    parser.add_argument("--alsa-device", default="default")
    parser.add_argument("--wav", default="", help="Optional 16kHz mono WAV file instead of ALSA")
    parser.add_argument("--loop", action="store_true", help="Loop WAV file continuously")
    args = parser.parse_args()

    if args.wav:
        factory = lambda: iter_wav_pcm(args.wav, realtime=True, loop=args.loop)
    else:
        factory = lambda: iter_alsa_pcm(args.alsa_device)

    server = EdgeAudioServer(
        host=args.host,
        port=args.port,
        node_id=args.node_id,
        zone=args.zone,
        source_factory=factory,
    )
    server.start()
    print(f"EdgeAudioServer listening on {args.host}:{server.bound_port} (node={args.node_id}, zone={args.zone})")
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
