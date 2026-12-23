"""Benchmark and live E2E test for Polish Dual-Pass STT (faster-whisper vs sherpa-onnx) and Piper TTS.

Runs inside the `audio-gateway` container (where faster-whisper, sherpa-onnx, piper-tts, onnxruntime are installed).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
import wave
from pathlib import Path

from audio.archiver import L1Archiver
from audio.dedup import MultiNodeDeduplicator
from audio.edge_streamer import EdgeAudioServer, SAMPLE_RATE, iter_wav_pcm
from audio.gateway import AudioGateway, NodeSource
from audio.stt import (
    DualPassPolicy,
    DualPassTranscriber,
    FasterWhisperBackend,
    SherpaOnnxBackend,
)
from audio.tts import PiperTTSBackend, StreamingTTSSynthesizer
from audio.vad import SileroOnnxVAD
from orchestrator.storage import PostgresStore, RedisL1Stream


def read_wav_pcm16(path: Path) -> tuple[bytes, float]:
    with wave.open(str(path), "rb") as wf:
        assert wf.getframerate() == 16000 and wf.getnchannels() == 1 and wf.getsampwidth() == 2
        pcm = wf.readframes(wf.getnframes())
        dur_s = wf.getnframes() / 16000.0
    return pcm, dur_s


def bench_tts(models_dir: Path) -> list[dict]:
    results = []
    sentences = [
        "Cześć Przemek, w salonie jest teraz dwadzieścia dwa stopnie i włączyłem delikatne światło przy stole.",
        "Jutro rano zapowiadają deszcz we Wrocławiu, więc warto wziąć parasol przed wyjściem do biura.",
    ]
    for voice in ("pl_PL-gosia-medium", "pl_PL-darkman-medium"):
        onnx = models_dir / f"{voice}.onnx"
        if not onnx.is_file():
            continue
        tts = PiperTTSBackend(onnx)
        synth = StreamingTTSSynthesizer(tts)
        t_load_done = time.monotonic()
        chunks = list(synth.stream_sentences(sentences))
        total_ms = (time.monotonic() - t_load_done) * 1000.0
        audio_ms = sum(c.duration_ms for c in chunks)
        rtf = (total_ms / audio_ms) if audio_ms else 0.0
        results.append(
            {
                "voice": voice,
                "sentences": len(chunks),
                "first_sentence_ms": round(chunks[0].latency_ms, 1) if chunks else 0.0,
                "total_synth_ms": round(total_ms, 1),
                "audio_duration_ms": audio_ms,
                "rtf": round(rtf, 4),
            }
        )
    return results


def bench_stt(wav_path: Path, stt_models_dir: Path, threads: int = 4) -> list[dict]:
    pcm, dur_s = read_wav_pcm16(wav_path)
    out = []

    for model_name, beam in (("small", 1), ("large-v3-turbo", 3)):
        t0 = time.monotonic()
        backend = FasterWhisperBackend(
            model_name,
            compute_type="int8",
            cpu_threads=threads,
            beam_size=beam,
            download_root=str(stt_models_dir),
        )
        load_s = time.monotonic() - t0
        res = backend.transcribe(pcm, language="pl")
        out.append(
            {
                "backend": backend.model_name,
                "audio_s": round(dur_s, 2),
                "load_s": round(load_s, 2),
                "transcribe_s": round(res.latency_ms / 1000.0, 2),
                "rtf": round((res.latency_ms / 1000.0) / dur_s, 3),
                "confidence": round(res.confidence, 3),
                "text": res.text,
            }
        )

    parakeet_dir = stt_models_dir / "parakeet-tdt-0.6b-v3"
    if parakeet_dir.is_dir():
        t0 = time.monotonic()
        backend = SherpaOnnxBackend(
            model_name="parakeet-tdt-0.6b-v3",
            model_dir=str(parakeet_dir),
            model_type="transducer",
            num_threads=threads,
        )
        load_s = time.monotonic() - t0
        res = backend.transcribe(pcm, language="pl")
        out.append(
            {
                "backend": backend.model_name,
                "audio_s": round(dur_s, 2),
                "load_s": round(load_s, 2),
                "transcribe_s": round(res.latency_ms / 1000.0, 2),
                "rtf": round((res.latency_ms / 1000.0) / dur_s, 3),
                "confidence": round(res.confidence, 3),
                "text": res.text,
            }
        )

    canary_dir = stt_models_dir / "canary-1b-v2"
    if canary_dir.is_dir():
        t0 = time.monotonic()
        backend = SherpaOnnxBackend(
            model_name="canary-1b-v2",
            model_dir=str(canary_dir),
            model_type="nemo_canary",
            num_threads=threads,
        )
        load_s = time.monotonic() - t0
        res = backend.transcribe(pcm, language="pl")
        out.append(
            {
                "backend": backend.model_name,
                "audio_s": round(dur_s, 2),
                "load_s": round(load_s, 2),
                "transcribe_s": round(res.latency_ms / 1000.0, 2),
                "rtf": round((res.latency_ms / 1000.0) / dur_s, 3),
                "confidence": round(res.confidence, 3),
                "text": res.text,
            }
        )
    return out


def run_live_e2e(wav_path: Path, stt_models_dir: Path, threads: int = 4) -> dict:
    """Full live E2E: EdgeAudioServer (WAV) <-TCP pull- AudioGateway (Silero VAD + Dual-Pass STT) -> Redis -> L1Archiver -> Postgres."""
    stream_key = f"stream:e2e_polish_{uuid.uuid4().hex[:8]}"
    l1_stream = RedisL1Stream(
        host=os.environ.get("ALFRED_REDIS_HOST", "redis"),
        port=int(os.environ.get("ALFRED_REDIS_PORT", "6379")),
        stream_key=stream_key,
        group="archiver",
    )
    pg = PostgresStore()

    sent_once = False

    def factory():
        nonlocal sent_once
        if sent_once:
            time.sleep(0.5)
            return iter(())
        sent_once = True
        return iter_wav_pcm(wav_path, realtime=False, loop=False)

    edge = EdgeAudioServer(host="127.0.0.1", port=0, node_id="wyse-e2e", zone="salon", source_factory=factory)
    edge.start()

    parakeet_dir = stt_models_dir / "parakeet-tdt-0.6b-v3"
    if parakeet_dir.is_dir():
        fast = SherpaOnnxBackend(
            model_name="parakeet-tdt-0.6b-v3",
            model_dir=str(parakeet_dir),
            model_type="transducer",
            num_threads=threads,
        )
    else:
        fast = FasterWhisperBackend("small", compute_type="int8", cpu_threads=threads, download_root=str(stt_models_dir))

    accurate = FasterWhisperBackend(
        "large-v3-turbo",
        compute_type="int8",
        cpu_threads=threads,
        beam_size=3,
        download_root=str(stt_models_dir),
    )
    silero_path = stt_models_dir / "silero_vad.onnx"
    vad_factory = (lambda: SileroOnnxVAD(str(silero_path))) if silero_path.is_file() else None

    gw = AudioGateway(
        sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-e2e", zone="salon")],
        transcriber=DualPassTranscriber(
            fast=fast,
            accurate=accurate,
            policy=DualPassPolicy(mode="always", min_refine_ms=500),
        ),
        l1_stream=l1_stream,
        vad_factory=vad_factory,
        dedup=MultiNodeDeduplicator(window_ms=100),
    )
    gw.start()
    try:
        deadline = time.time() + 120.0
        while time.time() < deadline and (gw.stats["drafts_published"] == 0 or gw.stats["refined_published"] < gw.stats["drafts_published"]):
            time.sleep(0.5)
    finally:
        gw.stop(drain_refine=True, timeout=60.0)
        edge.stop()

    archiver = L1Archiver(stream=l1_stream, pg=pg, consumer="e2e-archiver")
    total_archived = 0
    while True:
        n = archiver.process_batch(count=50, block_ms=200)
        if n == 0:
            break
        total_archived += n

    # Inspect archived rows & clean up
    rows_summary = []
    with pg._connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT external_utterance_id, text_fast, text_refined, stt_model_fast, stt_model_refined
            FROM memory_l1
            WHERE node_id = 'wyse-e2e'
            ORDER BY utterance_id ASC
            """
        )
        for r in cur.fetchall():
            rows_summary.append(
                {
                    "uid": r[0],
                    "fast": r[1],
                    "refined": r[2],
                    "model_fast": r[3],
                    "model_refined": r[4],
                }
            )
        cur.execute("DELETE FROM memory_l1 WHERE node_id = 'wyse-e2e'")
    l1_stream._r.delete(stream_key)

    return {
        "gateway_stats": gw.stats,
        "archiver_stats": archiver.stats,
        "archived_events": total_archived,
        "rows": rows_summary,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wav", required=True)
    parser.add_argument("--stt-dir", default="/models/stt")
    parser.add_argument("--tts-dir", default="/models/tts")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--skip-e2e", action="store_true")
    args = parser.parse_args()

    report = {
        "tts": bench_tts(Path(args.tts_dir)),
        "stt": bench_stt(Path(args.wav), Path(args.stt_dir), threads=args.threads),
    }
    if not args.skip_e2e:
        report["e2e"] = run_live_e2e(Path(args.wav), Path(args.stt_dir), threads=args.threads)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
