"""CLI runner for Alfred Unified AudioGateway (HTTP Push from Wyse & Admin UI + legacy TCP/RTSP pull
-> Parallel Biometrics & Dual-Pass Polish STT -> Redis Streams + TTS Downlink).

Example:
  PYTHONDONTWRITEBYTECODE=1 python3 -m audio.run_gateway \
    --backend hybrid --fast-model small --accurate-model large-v3-turbo \
    --http-host 0.0.0.0 --http-port 8095
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time

from orchestrator.storage import RedisL1Stream, RedisPrivacyStore, RedisTtsBus

from .gateway import AudioGateway, AudioGatewayHTTPServer, NodeSource
from .speaker_id import create_default_speaker_identifier
from .stt import (
    DualPassPolicy,
    DualPassTranscriber,
    FasterWhisperBackend,
    PolishGuardedSTTBackend,
    SherpaOnnxBackend,
    TinyAsrBackend,
    apply_thread_cpu_affinity,
    parse_cpu_list,
)
from .vad import AdaptiveEnergyVAD, SileroOnnxVAD

log = logging.getLogger("alfred.audio.run_gateway")


def parse_sources(specs: list[str]) -> list[NodeSource]:
    out: list[NodeSource] = []
    for raw in specs:
        parts = raw.split("=", 2)
        if len(parts) != 3:
            raise ValueError(f"Source must be node_id=zone=url, got: {raw!r}")
        out.append(NodeSource(node_id=parts[0].strip(), zone=parts[1].strip(), url=parts[2].strip()))
    return out


def _build_in_pinned_thread(cpu_spec: str, fn):
    """Run model construction inside a thread pinned to `cpu_spec` so CTranslate2/ORT thread pools inherit it."""
    if not cpu_spec:
        return fn()
    holder: dict = {}

    def _run() -> None:
        pinned = apply_thread_cpu_affinity(cpu_spec)
        if pinned:
            log.info("Initializing STT engine pinned to dedicated physical CPUs %s", pinned)
        try:
            holder["val"] = fn()
        except Exception as exc:
            holder["err"] = exc

    t = threading.Thread(target=_run, name=f"stt-init-{cpu_spec}", daemon=True)
    t.start()
    t.join()
    if "err" in holder:
        raise holder["err"]
    return holder.get("val")


def _build_accurate_stt(
    model_name: str,
    *,
    models_dir: str,
    acc_threads: int,
    acc_beam: int,
    acc_cpus: str,
):
    raw = (model_name or "").strip()
    if not raw or raw.lower() in ("none", "off", "disabled", "0"):
        return None
    norm = raw.lower()
    if norm.startswith(("sherpa-onnx:", "tinyasr:")):
        raw = raw.split(":", 1)[1].strip()
        norm = raw.lower()
    if norm.startswith("tinyasr"):
        ta_dir = os.path.join(models_dir, raw)
        if not os.path.isdir(ta_dir):
            ta_dir = os.path.join(models_dir, "tinyasr-pl-cs-sk")
        if os.path.isdir(ta_dir) and os.path.isfile(os.path.join(ta_dir, "pl-cs-sk.tzf")) and os.path.isfile(os.path.join(ta_dir, "libtinyasr.so")):
            return _build_in_pinned_thread(
                acc_cpus,
                lambda: TinyAsrBackend(
                    model_name=os.path.basename(ta_dir),
                    model_dir=ta_dir,
                    num_threads=acc_threads,
                    beam_size=max(2, acc_beam),
                ),
            )
        log.warning("TinyASR model/library not found in %s; falling back to canary-1b-v2", ta_dir)
        norm = "canary-1b-v2"
        raw = "canary-1b-v2"
    if norm.startswith("parakeet"):
        pk_dir = os.path.join(models_dir, raw)
        if not os.path.isdir(pk_dir):
            pk_dir = os.path.join(models_dir, "parakeet-tdt-0.6b-v3")
        req_files = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
        if os.path.isdir(pk_dir) and all(os.path.isfile(os.path.join(pk_dir, f)) for f in req_files):
            return _build_in_pinned_thread(
                acc_cpus,
                lambda: SherpaOnnxBackend(
                    model_name=os.path.basename(pk_dir),
                    model_dir=pk_dir,
                    model_type="transducer",
                    num_threads=acc_threads,
                ),
            )
    if norm.startswith("canary"):
        canary_dir = os.path.join(models_dir, raw)
        if not os.path.isdir(canary_dir):
            canary_dir = os.path.join(models_dir, "canary-1b-v2")
        req_files = ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt")
        if os.path.isdir(canary_dir) and all(os.path.isfile(os.path.join(canary_dir, f)) for f in req_files):
            return _build_in_pinned_thread(
                acc_cpus,
                lambda: SherpaOnnxBackend(
                    model_name=os.path.basename(canary_dir),
                    model_dir=canary_dir,
                    model_type="nemo_canary",
                    num_threads=acc_threads,
                ),
            )
        log.warning(
            "Canary ONNX model not found in %s; falling back to faster-whisper:large-v3-turbo",
            canary_dir,
        )
        raw = "large-v3-turbo"
    return _build_in_pinned_thread(
        acc_cpus,
        lambda: FasterWhisperBackend(
            raw,
            compute_type="int8",
            cpu_threads=acc_threads,
            beam_size=acc_beam,
            download_root=models_dir,
        ),
    )


def build_transcriber(args: argparse.Namespace) -> DualPassTranscriber:
    policy = DualPassPolicy(
        mode=args.refine_mode,
        min_refine_ms=args.min_refine_ms,
        confidence_threshold=args.confidence_threshold,
    )
    fast_cpus = (getattr(args, "fast_cpus", "") or "").strip()
    acc_cpus = (getattr(args, "accurate_cpus", "") or "").strip()
    fast_threads = int(args.fast_threads)
    acc_threads = int(args.accurate_threads)
    acc_beam = max(1, min(int(getattr(args, "accurate_beam", 2) or 2), 5))

    # Never oversubscribe the dedicated physical cores assigned to Pass 1 or Pass 2
    if fast_cpus:
        fc = parse_cpu_list(fast_cpus)
        if fc and fast_threads > len(fc):
            fast_threads = len(fc)
    if acc_cpus:
        ac = parse_cpu_list(acc_cpus)
        if ac and acc_threads > len(ac):
            acc_threads = len(ac)

    if args.backend == "hybrid":
        def _build_fast():
            parakeet = SherpaOnnxBackend(
                model_name="parakeet-tdt-0.6b-v3",
                model_dir=os.path.join(args.models_dir, "parakeet-tdt-0.6b-v3"),
                model_type="transducer",
                num_threads=fast_threads,
            )
            pl_guard_fb = FasterWhisperBackend(
                args.fast_model or "small",
                compute_type="int8",
                cpu_threads=fast_threads,
                beam_size=1,
                download_root=args.models_dir,
            )
            return PolishGuardedSTTBackend(primary=parakeet, fallback=pl_guard_fb)

        fast = _build_in_pinned_thread(fast_cpus, _build_fast)
        accurate = _build_accurate_stt(
            args.accurate_model,
            models_dir=args.models_dir,
            acc_threads=acc_threads,
            acc_beam=acc_beam,
            acc_cpus=acc_cpus,
        )
        return DualPassTranscriber(fast=fast, accurate=accurate, policy=policy)
    if args.backend == "faster-whisper":
        fast = _build_in_pinned_thread(
            fast_cpus,
            lambda: FasterWhisperBackend(
                args.fast_model,
                compute_type="int8",
                cpu_threads=fast_threads,
                beam_size=1,
                download_root=args.models_dir,
            ),
        )
        accurate = _build_accurate_stt(
            args.accurate_model,
            models_dir=args.models_dir,
            acc_threads=acc_threads,
            acc_beam=acc_beam,
            acc_cpus=acc_cpus,
        )
        return DualPassTranscriber(fast=fast, accurate=accurate, policy=policy)
    if args.backend == "sherpa-onnx":
        fm_low = str(args.fast_model or "").strip().lower()
        if fm_low.startswith("canary"):
            canary_dir = os.path.join(args.models_dir, "canary-1b-v2")
            fast = _build_in_pinned_thread(
                fast_cpus,
                lambda: SherpaOnnxBackend(
                    model_name="canary-1b-v2",
                    model_dir=canary_dir,
                    model_type="nemo_canary",
                    num_threads=fast_threads,
                ),
            )
        else:
            fast = _build_in_pinned_thread(
                fast_cpus,
                lambda: SherpaOnnxBackend(
                    model_name="parakeet-tdt-0.6b-v3",
                    model_dir=os.path.join(args.models_dir, "parakeet-tdt-0.6b-v3"),
                    model_type="transducer",
                    num_threads=fast_threads,
                ),
            )
        accurate = _build_accurate_stt(
            args.accurate_model or "canary-1b-v2",
            models_dir=args.models_dir,
            acc_threads=acc_threads,
            acc_beam=acc_beam,
            acc_cpus=acc_cpus,
        )
        return DualPassTranscriber(fast=fast, accurate=accurate, policy=policy)
    if args.backend == "tinyasr":
        ta_dir = os.path.join(args.models_dir, "tinyasr-pl-cs-sk")
        fast = _build_in_pinned_thread(
            fast_cpus,
            lambda: TinyAsrBackend(
                model_name="tinyasr-pl-cs-sk",
                model_dir=ta_dir,
                num_threads=fast_threads,
                beam_size=4,
            ),
        )
        accurate = _build_accurate_stt(
            args.accurate_model,
            models_dir=args.models_dir,
            acc_threads=acc_threads,
            acc_beam=acc_beam,
            acc_cpus=acc_cpus,
        )
        return DualPassTranscriber(fast=fast, accurate=accurate, policy=policy)
    raise ValueError(f"Unknown backend: {args.backend}")


def _load_env_file_overrides() -> None:
    env_file = os.environ.get("ALFRED_ENV_FILE", "").strip()
    if not env_file or not os.path.isfile(env_file):
        return
    mutable = {
        "ALFRED_AUDIO_SOURCES", "ALFRED_STT_BACKEND", "ALFRED_STT_FAST_MODEL",
        "ALFRED_STT_ACCURATE_MODEL", "ALFRED_STT_REFINE_MODE", "ALFRED_STT_GUARD_MODE",
        "ALFRED_STT_FAST_THREADS", "ALFRED_STT_ACCURATE_THREADS",
        "ALFRED_STT_ACCURATE_BEAM", "ALFRED_STT_FAST_CPUS", "ALFRED_STT_ACCURATE_CPUS",
        "ALFRED_SPEAKER_THREADS", "ALFRED_SPEAKER_THRESHOLD", "ALFRED_SPEAKER_MIN_MARGIN",
        "ALFRED_CLUSTER_THRESHOLD", "ALFRED_GATEWAY_TOKEN",
    }
    try:
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k, v = k.strip(), v.strip()
                if k in mutable:
                    os.environ[k] = v
    except Exception as exc:
        log.warning("Could not load env overrides from %s: %s", env_file, exc)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _load_env_file_overrides()
    parser = argparse.ArgumentParser(description="Alfred AudioGateway runner")
    parser.add_argument(
        "--backend",
        choices=("hybrid", "faster-whisper", "sherpa-onnx", "tinyasr"),
        default=os.environ.get("ALFRED_STT_BACKEND", "hybrid"),
    )
    parser.add_argument("--fast-model", default=os.environ.get("ALFRED_STT_FAST_MODEL", "small"))
    parser.add_argument("--accurate-model", default=os.environ.get("ALFRED_STT_ACCURATE_MODEL", "canary-1b-v2"))
    parser.add_argument("--fast-threads", type=int, default=int(os.environ.get("ALFRED_STT_FAST_THREADS", "2")))
    parser.add_argument("--accurate-threads", type=int, default=int(os.environ.get("ALFRED_STT_ACCURATE_THREADS", "4")))
    parser.add_argument("--accurate-beam", type=int, default=int(os.environ.get("ALFRED_STT_ACCURATE_BEAM", "2")))
    parser.add_argument("--fast-cpus", default=os.environ.get("ALFRED_STT_FAST_CPUS", ""))
    parser.add_argument("--accurate-cpus", default=os.environ.get("ALFRED_STT_ACCURATE_CPUS", ""))
    parser.add_argument("--speaker-threads", type=int, default=int(os.environ.get("ALFRED_SPEAKER_THREADS", "1")))
    parser.add_argument("--models-dir", default=os.environ.get("ALFRED_STT_MODELS_DIR", "/srv/models/stt"))
    parser.add_argument("--silero-onnx", default=os.environ.get("ALFRED_SILERO_ONNX", ""))
    parser.add_argument(
        "--refine-mode",
        choices=("always", "selective"),
        default=os.environ.get("ALFRED_STT_REFINE_MODE", "always"),
    )
    parser.add_argument("--min-refine-ms", type=int, default=800)
    parser.add_argument("--confidence-threshold", type=float, default=0.80)
    parser.add_argument("--redis-host", default=os.environ.get("ALFRED_REDIS_HOST", "127.0.0.1"))
    parser.add_argument("--redis-port", type=int, default=int(os.environ.get("ALFRED_REDIS_PORT", "6379")))
    parser.add_argument("--http-host", default=os.environ.get("ALFRED_GATEWAY_HTTP_HOST", "0.0.0.0"))
    parser.add_argument("--http-port", type=int, default=int(os.environ.get("ALFRED_GATEWAY_HTTP_PORT", "8095")))
    parser.add_argument("--auth-token", default=os.environ.get("ALFRED_GATEWAY_TOKEN", ""))
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        help="Optional legacy pull audio source as node_id=zone=url (e.g. cam-salon=salon=rtsp://...)",
    )
    args = parser.parse_args()

    env_sources = [s.strip() for s in os.environ.get("ALFRED_AUDIO_SOURCES", "").split(",") if s.strip()]
    sources = parse_sources(args.source or env_sources)

    transcriber = build_transcriber(args)
    l1_stream = RedisL1Stream(host=args.redis_host, port=args.redis_port, stream_key="stream:l1_transcripts")
    wake_stream = RedisL1Stream(host=args.redis_host, port=args.redis_port, stream_key="stream:wake_commands")
    privacy_store = RedisPrivacyStore(host=args.redis_host, port=args.redis_port)

    silero_path = args.silero_onnx or os.path.join(args.models_dir, "silero_vad.onnx")
    if silero_path and os.path.isfile(silero_path):
        log.info("Using Silero VAD v5 ONNX from %s", silero_path)
        vad_factory = lambda: SileroOnnxVAD(silero_path)  # noqa: E731
    else:
        log.warning("Silero VAD ONNX not found at %s; falling back to AdaptiveEnergyVAD", silero_path)
        vad_factory = lambda: AdaptiveEnergyVAD()  # noqa: E731

    speaker_identifier = None
    try:
        sid = _build_in_pinned_thread(
            args.fast_cpus,
            lambda: create_default_speaker_identifier(num_threads=args.speaker_threads),
        )
        if sid is not None:
            speaker_identifier = sid
            log.info("Speaker biometrics active in AudioGateway (%s, %d enrolled profiles)", sid.model_name, len(sid.profiles))
    except Exception as exc:
        log.warning("Speaker biometrics unavailable in AudioGateway: %s", exc)

    # Pin main + HTTP ingest handler threads strictly to Pass 1 CPUs so Pass 2 never stalls live requests
    if args.fast_cpus:
        pinned_main = apply_thread_cpu_affinity(args.fast_cpus)
        if pinned_main:
            log.info("AudioGateway HTTP ingest + Pass 1 threads pinned to dedicated CPUs: %s", pinned_main)

    gw = AudioGateway(
        sources=sources,
        transcriber=transcriber,
        l1_stream=l1_stream,
        wake_stream=wake_stream,
        vad_factory=vad_factory,
        privacy_check=privacy_store.is_private,
        speaker_identifier=speaker_identifier,
        redis_client=l1_stream._r,
        auth_token=args.auth_token,
        fast_cpus=args.fast_cpus,
        accurate_cpus=args.accurate_cpus,
    )
    gw.start()
    http_srv = AudioGatewayHTTPServer(gw, host=args.http_host, port=args.http_port)
    http_srv.start()
    tts_bus = RedisTtsBus(host=args.redis_host, port=args.redis_port)
    tts_stop = threading.Event()
    tts_thread = threading.Thread(
        target=tts_bus.listen,
        args=(lambda z, pcm, sr: gw.play_tts(z, pcm, sample_rate=sr),),
        kwargs={"stop_event": tts_stop},
        name="tts-playback-sub",
        daemon=True,
    )
    tts_thread.start()
    log.info(
        "Unified AudioGateway ready: HTTP Push http://%s:%d/v1/ingest, TTS downlink /v1/tts/stream, "
        "pull_sources=%d, backend=%s, dual_pass=%s, biometrics=%s",
        args.http_host,
        http_srv.bound_port,
        len(sources),
        args.backend,
        transcriber.accurate is not None,
        getattr(speaker_identifier, "model_name", "off"),
    )

    running = True

    def _stop(_sig, _frame) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    while running:
        time.sleep(0.5)
    tts_stop.set()
    tts_thread.join(timeout=2.0)
    http_srv.stop()
    gw.stop()
    log.info("AudioGateway stopped. stats=%s", gw.stats)
    sys.exit(0)


if __name__ == "__main__":
    main()
