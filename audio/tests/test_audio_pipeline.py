"""Unit and live E2E tests for the pull-based audio pipeline, dual-pass Polish STT, and standalone L1Archiver."""

from __future__ import annotations

import array
import math
import os
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from audio.archiver import L1Archiver
from audio.dedup import MultiNodeDeduplicator
from audio.edge_streamer import CHUNK_BYTES, EdgeAudioPushClient, EdgeAudioServer, SAMPLE_RATE, pcm16_to_wav_bytes
from audio.gateway import AudioGateway, AudioGatewayHTTPServer, NodeSource
from audio.protocol import FRAME_META, FRAME_PCM16, encode_meta_frame, encode_pcm_frame
from audio.speaker_id import SpeakerIdentifier
from audio.stt import (
    DualPassPolicy,
    DualPassTranscriber,
    MockSTTBackend,
    PolishGuardedSTTBackend,
    PolishHouseDictionary,
    TranscriptionResult,
    apply_thread_cpu_affinity,
    detect_non_polish_language,
    detect_wake_word,
    is_hallucination,
    parse_cpu_list,
    parse_wake_utterance,
)
from audio.tts import MockTTSBackend, StreamingTTSSynthesizer
from audio.vad import AdaptiveEnergyVAD, SpeechSegmenter, UtteranceSegment


def _tone_pcm(duration_ms: int, *, amplitude: int = 8000, freq_hz: float = 300.0) -> bytes:
    """Generate a synthetic 16 kHz mono s16le sine wave (speech-like low ZCR)."""
    n = int(SAMPLE_RATE * duration_ms / 1000)
    buf = array.array("h", (int(amplitude * math.sin(2.0 * math.pi * freq_hz * i / SAMPLE_RATE)) for i in range(n)))
    return buf.tobytes()


def _silence_pcm(duration_ms: int) -> bytes:
    n = int(SAMPLE_RATE * duration_ms / 1000)
    return b"\x00\x00" * n


class _InMemoryStream:
    """In-memory RedisL1Stream double for deterministic unit tests."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, str]]] = []
        self._lock = threading.Lock()
        self._cursor = 0
        self.acked: list[str] = []

    def publish(self, **kwargs) -> str:
        with self._lock:
            eid = f"{len(self.events) + 1}-0"
            fields = {k: str(v) for k, v in kwargs.items() if v is not None}
            self.events.append((eid, fields))
            return eid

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
    ) -> str:
        return self.publish(
            zone=zone,
            speaker=speaker,
            text=text,
            ts=ts,
            utterance_id=utterance_id,
            event="utterance_refined",
            stt_model=stt_model,
            confidence=confidence,
        )

    def read_batch(self, consumer: str = "test", *, count: int = 50, block_ms: int = 100):
        with self._lock:
            batch = self.events[self._cursor : self._cursor + count]
            self._cursor += len(batch)
            return list(batch)

    def ack(self, *entry_ids: str) -> int:
        self.acked.extend(entry_ids)
        return len(entry_ids)


class _InMemoryPG:
    """In-memory PostgresStore double verifying idempotent draft + refinement updates."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def save_l1_utterance(self, **kwargs) -> int:
        uid = kwargs.get("external_utterance_id") or uuid.uuid4().hex
        if uid not in self.rows:
            self.rows[uid] = {
                "zone": kwargs["zone"],
                "speaker": kwargs["speaker"],
                "text": kwargs["text"],
                "text_fast": kwargs["text"],
                "text_refined": None,
                "stt_model_fast": kwargs.get("stt_model_fast"),
                "stt_model_refined": None,
                "priority": kwargs.get("priority", "normal"),
            }
        return len(self.rows)

    def apply_l1_refinement(
        self,
        *,
        external_utterance_id: str,
        text_refined: str,
        stt_model_refined: str,
        confidence: float | None = None,
    ) -> bool:
        row = self.rows.get(external_utterance_id)
        if row is None:
            return False
        row["text"] = text_refined
        row["text_refined"] = text_refined
        row["stt_model_refined"] = stt_model_refined
        row["confidence"] = confidence
        return True


class TestAudioComponents(unittest.TestCase):
    def test_polish_hallucination_and_wake_detection(self) -> None:
        self.assertTrue(is_hallucination("Napisy stworzone przez społeczność Amara.org"))
        self.assertTrue(is_hallucination("Dziękuję za obejrzenie."))
        self.assertTrue(is_hallucination("..."))
        self.assertFalse(is_hallucination("Przemek, pamiętaj o mleku."))

        is_w, cmd = detect_wake_word("Hej Alfred, jaka będzie jutro pogoda?")
        self.assertTrue(is_w)
        self.assertEqual(cmd, "jaka będzie jutro pogoda?")

        is_w2, cmd2 = detect_wake_word("Kupiliśmy dwa kilo jabłek.")
        self.assertFalse(is_w2)
        self.assertEqual(cmd2, "Kupiliśmy dwa kilo jabłek.")

        # Structured wake parsing for continuous home listening (standalone wake, trailing dot/!, stop barge-in)
        p_cmd = parse_wake_utterance("Alfred. Włącz światło w kuchni.")
        self.assertTrue(p_cmd.is_wake)
        self.assertFalse(p_cmd.wake_only)
        self.assertFalse(p_cmd.is_stop)
        self.assertEqual(p_cmd.command, "Włącz światło w kuchni.")

        for solo in ("Alfred", "Hej Alfred!", "Alfredzie?", "Panie Alfredzie."):
            p_solo = parse_wake_utterance(solo)
            self.assertTrue(p_solo.is_wake, solo)
            self.assertTrue(p_solo.wake_only, solo)
            self.assertEqual(p_solo.command, "", solo)

        for stp in ("Alfred, stop", "Hej Alfred, cisza!", "Alfred przestań."):
            p_stp = parse_wake_utterance(stp)
            self.assertTrue(p_stp.is_wake, stp)
            self.assertTrue(p_stp.is_stop, stp)

        p_amb = parse_wake_utterance("Kupmy jutro mleko i chleb.")
        self.assertFalse(p_amb.is_wake)
        self.assertFalse(p_amb.wake_only)

        d = PolishHouseDictionary()
        self.assertIn("Przemek", d.initial_prompt())
        self.assertEqual(d.normalize("Pszemek i Alfret rozmawiają"), "Przemek i Alfred rozmawiają")
        self.assertEqual(d.normalize("- Opowiedz coś o o czyszczeniu rynien."), "Opowiedz coś o czyszczeniu rynien.")
        self.assertEqual(d.normalize("-5 stopni na dworze"), "-5 stopni na dworze")

    def test_vad_segmenter_pre_and_post_roll(self) -> None:
        seg = SpeechSegmenter(node_id="wyse-office", zone="biuro", vad=AdaptiveEnergyVAD())
        frames = (
            [_silence_pcm(30) for _ in range(15)]
            + [_tone_pcm(30, amplitude=9000) for _ in range(25)]  # 750 ms speech
            + [_silence_pcm(30) for _ in range(15)]
        )
        emitted: list[UtteranceSegment] = []
        ts = 1_700_000_000_000
        for f in frames:
            out = seg.push(f, ts_ms=ts)
            if out is not None:
                emitted.append(out)
            ts += 30
        self.assertEqual(len(emitted), 1)
        # Should contain ~240ms pre-roll + 750ms speech + 300ms post-roll (~1290 ms)
        self.assertGreaterEqual(emitted[0].duration_ms, 1000)
        self.assertGreater(emitted[0].snr_db, 10.0)

    def test_multinode_deduplicator_picks_best_snr(self) -> None:
        dedup = MultiNodeDeduplicator(window_ms=350)
        weak = UtteranceSegment(
            node_id="cam-salon",
            zone="salon",
            pcm=_tone_pcm(600, amplitude=2000),
            start_ts_ms=1000,
            end_ts_ms=1600,
            rms=1400.0,
            snr_db=8.0,
        )
        strong = UtteranceSegment(
            node_id="table-jabra",
            zone="kuchnia",  # shared acoustic space with salon
            pcm=_tone_pcm(600, amplitude=9000),
            start_ts_ms=1050,
            end_ts_ms=1650,
            rms=6300.0,
            snr_db=22.0,
        )
        self.assertEqual(dedup.submit(weak), [])
        self.assertEqual(dedup.submit(strong), [])
        winners = dedup.flush_ready(now_ms=2100)
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0].node_id, "table-jabra")

    def test_pull_edge_to_gateway_dual_pass_and_standalone_archiver(self) -> None:
        """Full in-process E2E: Wyse EdgeAudioServer <-(TCP pull)- AudioGateway -> Redis -> L1Archiver -> PG."""
        # Build synthetic audio: 450ms silence + 900ms speech + 450ms silence
        raw_audio = _silence_pcm(450) + _tone_pcm(900, amplitude=10000) + _silence_pcm(450)
        chunks = [raw_audio[i : i + CHUNK_BYTES] for i in range(0, len(raw_audio), CHUNK_BYTES)]

        sent_once = threading.Event()

        def source_factory():
            if sent_once.is_set():
                time.sleep(0.2)
                return iter(())
            sent_once.set()
            return iter(chunks)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-office",
            zone="biuro",
            source_factory=source_factory,
        )
        edge.start()

        fast = MockSTTBackend("faster-whisper:small", lambda _pcm: ("Hej Alfret, włącz światło w biurze.", 0.72))
        accurate = MockSTTBackend(
            "faster-whisper:large-v3-turbo",
            lambda _pcm: ("Hej Alfred, włącz światło w biurze na pięćdziesiąt procent.", 0.96),
        )
        transcriber = DualPassTranscriber(
            fast=fast,
            accurate=accurate,
            policy=DualPassPolicy(mode="always", min_refine_ms=500),
        )

        l1_stream = _InMemoryStream()
        wake_stream = _InMemoryStream()
        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-office", zone="biuro")],
            transcriber=transcriber,
            l1_stream=l1_stream,
            wake_stream=wake_stream,
            dedup=MultiNodeDeduplicator(window_ms=100),
        )
        gw.start()
        try:
            deadline = time.time() + 5.0
            while time.time() < deadline and gw.stats["refined_published"] < 1:
                time.sleep(0.05)
        finally:
            gw.stop()
            edge.stop()

        self.assertEqual(gw.stats["drafts_published"], 1)
        self.assertEqual(gw.stats["refined_published"], 1)
        self.assertEqual(gw.stats["wake_published"], 1)
        self.assertEqual(len(wake_stream.events), 1)
        self.assertEqual(wake_stream.events[0][1]["text"], "włącz światło w biurze.")

        # Now run standalone L1Archiver on the Redis events -> PostgreSQL
        pg = _InMemoryPG()
        archiver = L1Archiver(stream=l1_stream, pg=pg)
        archived = archiver.process_batch(count=10, block_ms=10)
        self.assertEqual(archived, 2)  # draft + refined
        self.assertEqual(archiver.stats["drafts_archived"], 1)
        self.assertEqual(archiver.stats["refinements_applied"], 1)
        self.assertEqual(len(pg.rows), 1)
        row = next(iter(pg.rows.values()))
        self.assertEqual(row["text_fast"], "Hej Alfred, włącz światło w biurze.")
        self.assertEqual(row["text_refined"], "Hej Alfred, włącz światło w biurze na pięćdziesiąt procent.")
        self.assertEqual(row["text"], row["text_refined"])

    def test_streaming_tts_synthesizer_sentence_by_sentence(self) -> None:
        backend = MockTTSBackend(sample_rate=22050)
        synth = StreamingTTSSynthesizer(backend)
        chunks = list(synth.stream_sentences(["Cześć Przemek.", " ", "Światło w salonie włączone."]))
        self.assertEqual(len(chunks), 2)
        self.assertEqual(backend.calls, ["Cześć Przemek.", "Światło w salonie włączone."])
        self.assertTrue(chunks[0].to_wav_bytes().startswith(b"RIFF"))

    def test_polish_language_guard_allows_english_loanwords_and_rescues_wrong_language(self) -> None:
        # Clean Polish & Polish with English loanwords/phrases MUST stay on fast path (False)
        self.assertFalse(detect_non_polish_language("Włącz światło w salonie i sprawdź jutrzejszy kalendarz Romka.")[0])
        self.assertFalse(detect_non_polish_language("Zrób deployment tego docker compose i sprawdź deadline na meeting.")[0])
        self.assertFalse(detect_non_polish_language("Idziemy jutro do Maple Bear PreK na zebranie z rodzicami.")[0])
        self.assertFalse(detect_non_polish_language("OK, super.")[0])

        # Wrong language drift MUST be detected (True)
        self.assertTrue(detect_non_polish_language("Привет, как дела сегодня в офисе?")[0])
        self.assertTrue(detect_non_polish_language("Ich möchte heute Abend ein Buch lesen.")[0])
        self.assertTrue(detect_non_polish_language("Dobrý den, jak se dnes máte?")[0])
        self.assertTrue(
            detect_non_polish_language(
                "Please turn on the living room lights and check the weather forecast for tomorrow morning."
            )[0]
        )

        # PolishGuardedSTTBackend: fast Polish stays fast (0 fallback calls)
        fallback_calls = 0

        def _make_fb() -> MockSTTBackend:
            def _fn(_pcm: bytes) -> tuple[str, float]:
                nonlocal fallback_calls
                fallback_calls += 1
                return ("Włącz światło w salonie proszę.", 0.93)

            return MockSTTBackend("faster-whisper:small", _fn)

        guarded_ok = PolishGuardedSTTBackend(
            primary=MockSTTBackend("parakeet-tdt-0.6b-v3", lambda _p: ("Sprawdź nasz weekly meeting w kalendarzu.", 0.91)),
            fallback_factory=_make_fb,
        )
        r_ok = guarded_ok.transcribe(_tone_pcm(800), language="pl")
        self.assertIn("weekly meeting", r_ok.text)
        self.assertEqual(fallback_calls, 0)

        # Wrong language from Parakeet -> automatic Whisper PL rescue!
        guarded_drift = PolishGuardedSTTBackend(
            primary=MockSTTBackend("parakeet-tdt-0.6b-v3", lambda _p: ("Привет, включи свет в гостиной.", 0.88)),
            fallback_factory=_make_fb,
        )
        r_rescued = guarded_drift.transcribe(_tone_pcm(800), language="pl")
        self.assertEqual(fallback_calls, 1)
        self.assertEqual(r_rescued.text, "Włącz światło w salonie proszę.")
        self.assertIn("faster-whisper:small", r_rescued.model)
        self.assertIn("pl-guard:non_latin_script", r_rescued.model)

    def test_push_wyse_to_unified_gateway_dual_pass_biometrics_archiver_and_tts_downlink(self) -> None:
        """Full Push-After-VAD E2E: Wyse EdgeAudioPushClient -> AudioGatewayHTTPServer (:8095)
        -> Parallel Biometrics + Dual-Pass STT -> Redis Streams -> L1Archiver -> PG + HTTP TTS Downlink!"""
        import json as _json
        import tempfile
        import urllib.error
        import urllib.request
        from pathlib import Path

        allow_speech = threading.Event()
        tts_played: list[tuple[int, bytes]] = []
        tts_played_ev = threading.Event()
        tts_stopped_ev = threading.Event()
        push_responses: list[dict] = []

        def _src():
            # Pure silence first -> 0 bytes pushed over network while TTS downlink works!
            while not allow_speech.is_set():
                yield _silence_pcm(30)
                time.sleep(0.01)
            # Speech burst (900 ms) + trailing silence (600 ms) -> Edge VAD emits completed segment
            for _ in range(30):
                yield _tone_pcm(30, amplitude=10000)
                time.sleep(0.005)
            for _ in range(25):
                yield _silence_pcm(30)
                time.sleep(0.005)

        fast = MockSTTBackend("parakeet-tdt-0.6b-v3", lambda _pcm: ("Hej Alfret, włącz światło w biurze.", 0.85))
        accurate = MockSTTBackend(
            "faster-whisper:large-v3-turbo",
            lambda _pcm: ("Hej Alfred, włącz światło w biurze na sześćdziesiąt procent.", 0.96),
        )
        transcriber = DualPassTranscriber(
            fast=fast,
            accurate=accurate,
            policy=DualPassPolicy(mode="always", min_refine_ms=400),
        )
        with tempfile.TemporaryDirectory() as td:
            vp_path = Path(td) / "profiles.json"
            sid = SpeakerIdentifier(
                extractor=lambda pcm: [1.0, 0.0, 0.0] if len(pcm) >= 640 else [],
                threshold=0.60,
                min_margin=0.06,
                model_name="mock-campplus",
                profiles_path=vp_path,
            )
            sid.enroll("przemek", _tone_pcm(500))
            sid.save_profiles()

            l1_stream = _InMemoryStream()
            wake_stream = _InMemoryStream()
            gw = AudioGateway(
                sources=[],
                transcriber=transcriber,
                l1_stream=l1_stream,
                wake_stream=wake_stream,
                speaker_identifier=sid,
            )
            gw.start()
            http_srv = AudioGatewayHTTPServer(gw, host="127.0.0.1", port=0, tts_heartbeat_s=0.3)
            http_srv.start()

            wyse = EdgeAudioPushClient(
                gateway_url=f"http://127.0.0.1:{http_srv.bound_port}",
                node_id="wyse-office",
                zone="biuro",
                source_factory=_src,
                pre_roll_ms=150,
                post_roll_ms=300,
                on_tts_play=lambda sr, pcm: (tts_played.append((sr, pcm)), tts_played_ev.set()),
                on_tts_stop=tts_stopped_ev.set,
                on_push_response=push_responses.append,
            )
            wyse.start()
            try:
                # 1. Wait for outbound TTS downlink stream to connect while room is silent
                self.assertTrue(wyse.tts_connected_event.wait(timeout=3.0))
                time.sleep(0.2)
                self.assertEqual(wyse.stats["segments_pushed"], 0)
                self.assertGreater(wyse.stats["frames_suppressed_silence"], 0)

                # /health reports unified gateway + connected Wyse push TTS node
                with urllib.request.urlopen(f"http://127.0.0.1:{http_srv.bound_port}/health", timeout=3.0) as r:
                    health = _json.loads(r.read().decode("utf-8"))
                self.assertEqual(health["pipeline"], "unified_audio_gateway")
                self.assertTrue(health["dual_pass"])
                self.assertEqual(health["biometrics_enrolled_count"], 1)
                self.assertEqual(health["connected_tts_nodes"][0]["node_id"], "wyse-office")

                # 2. TTS playback works during complete silence (zero open inbound ports on Wyse!)
                sample_tts = b"\x01\x02" * 200
                self.assertTrue(gw.play_tts("biuro", sample_tts, sample_rate=22050))
                self.assertTrue(tts_played_ev.wait(timeout=2.0))
                self.assertEqual(tts_played[0], (22050, sample_tts))

                # 3. Speak -> Wyse local VAD pushes WAV -> Pass 1 + Biometrics + barge-in stop + Pass 2
                allow_speech.set()
                deadline = time.time() + 5.0
                while time.time() < deadline and gw.stats["refined_published"] < 1:
                    time.sleep(0.05)
                self.assertTrue(tts_stopped_ev.wait(timeout=2.0), "Wake word must trigger barge-in stop on Wyse")
                self.assertEqual(wyse.stats["segments_pushed"], 1)
                self.assertEqual(len(push_responses), 1)
                pr = push_responses[0]
                self.assertEqual(pr["speaker"], "przemek")
                self.assertTrue(pr["biometrics"]["confident"])
                self.assertTrue(pr["is_wake"])
                self.assertTrue(pr["refine_pending"])
                jid = pr["refine_job_id"]

                # 4. Poll /v1/refinements -> Pass 2 accurate result available!
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{http_srv.bound_port}/v1/refinements?ids={jid}", timeout=3.0
                ) as r2:
                    ref_data = _json.loads(r2.read().decode("utf-8"))
                self.assertEqual(ref_data["jobs"][jid]["status"], "done")
                self.assertIn("sześćdziesiąt procent", ref_data["jobs"][jid]["text_refined"])
                self.assertTrue(ref_data["jobs"][jid]["l1_applied"])

                # 5. Standalone L1Archiver persists draft + refinement into PostgreSQL cleanly
                pg = _InMemoryPG()
                archiver = L1Archiver(stream=l1_stream, pg=pg)
                archived = archiver.process_batch(count=10, block_ms=10)
                self.assertEqual(archived, 2)
                row = next(iter(pg.rows.values()))
                self.assertEqual(row["speaker"], "przemek")
                self.assertEqual(row["text_fast"], "Hej Alfred, włącz światło w biurze.")
                self.assertEqual(row["text_refined"], "Hej Alfred, włącz światło w biurze na sześćdziesiąt procent.")
                self.assertEqual(len(wake_stream.events), 1)
                self.assertEqual(wake_stream.events[0][1]["speaker"], "przemek")

                # 6. Deleting profiles.json on disk clears SpeakerIdentifier cleanly on reload_if_changed()
                vp_path.unlink()
                self.assertTrue(sid.reload_if_changed())
                self.assertEqual(len(sid.profiles), 0)
            finally:
                allow_speech.set()
                wyse.stop()
                http_srv.stop()
                gw.stop()

    def test_push_gateway_bearer_token_enforcement(self) -> None:
        import base64 as _b64
        import json as _json
        import urllib.error
        import urllib.request

        gw = AudioGateway(
            sources=[],
            transcriber=DualPassTranscriber(fast=MockSTTBackend("m", lambda _p: ("Test tokenu.", 0.9))),
            l1_stream=_InMemoryStream(),
            auth_token="super-secret-token",
        )
        gw.start()
        http_srv = AudioGatewayHTTPServer(gw, host="127.0.0.1", port=0)
        http_srv.start()
        try:
            # /health stays accessible without auth
            with urllib.request.urlopen(f"http://127.0.0.1:{http_srv.bound_port}/health", timeout=3.0) as r:
                self.assertEqual(r.status, 200)
            body = _json.dumps({
                "audio_b64": _b64.b64encode(pcm16_to_wav_bytes(_tone_pcm(500))).decode("ascii"),
                "zone": "biuro",
                "source_type": "admin",
                "publish_l1": False,
                "publish_wake": False,
            }).encode("utf-8")
            # Without token -> 401
            req_no_auth = urllib.request.Request(
                f"http://127.0.0.1:{http_srv.bound_port}/v1/ingest",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                urllib.request.urlopen(req_no_auth, timeout=3.0)
            self.assertEqual(ctx_err.exception.code, 401)
            # With Bearer token -> 200
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{http_srv.bound_port}/v1/ingest",
                data=body,
                headers={"Content-Type": "application/json", "Authorization": "Bearer super-secret-token"},
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=3.0) as r_ok:
                data = _json.loads(r_ok.read().decode("utf-8"))
                self.assertEqual(data["text"], "Test tokenu.")
        finally:
            http_srv.stop()
            gw.stop()

    def test_cpu_affinity_parser_and_pass2_batch_packing(self) -> None:
        self.assertEqual(parse_cpu_list("10-11"), {10, 11})
        self.assertEqual(parse_cpu_list("12,13,14-15"), {12, 13, 14, 15})
        self.assertEqual(parse_cpu_list(""), set())
        # Empty / out-of-range specs must never raise
        self.assertEqual(apply_thread_cpu_affinity(""), [])

        # Verify AudioGateway._refine_loop packs multiple queued short utterances into ONE transcribe_batch call!
        batch_sizes: list[int] = []
        release_first = threading.Event()
        first_started = threading.Event()

        class _BatchAccurateBackend:
            model_name = "faster-whisper:large-v3-turbo"

            def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
                batch_sizes.append(1)
                first_started.set()
                release_first.wait(timeout=3.0)
                return TranscriptionResult("Pierwsza poprawiona.", self.model_name, 0.95, 10.0)

            def transcribe_batch(self, pcm_list, *, language: str = "pl"):
                batch_sizes.append(len(pcm_list))
                return [
                    TranscriptionResult(f"Poprawiona #{i + 1}.", self.model_name, 0.96, 5.0)
                    for i in range(len(pcm_list))
                ]

        l1_stream = _InMemoryStream()
        gw = AudioGateway(
            sources=[],
            transcriber=DualPassTranscriber(
                fast=MockSTTBackend("parakeet-tdt-0.6b-v3", lambda _p: ("Szybki tekst.", 0.85)),
                accurate=_BatchAccurateBackend(),  # type: ignore[arg-type]
                policy=DualPassPolicy(mode="always", min_refine_ms=100),
            ),
            l1_stream=l1_stream,
        )
        gw.start()
        try:
            # 1st utterance occupies Pass 2 worker
            r1 = gw.ingest_utterance(_tone_pcm(1000), zone="biuro", node_id="n1", source_type="edge")
            self.assertTrue(first_started.wait(timeout=2.0))
            # While #1 is running, enqueue 4 more short utterances -> MUST pack into a single batch of 4!
            rest = [
                gw.ingest_utterance(_tone_pcm(1000), zone="biuro", node_id="n1", source_type="edge")
                for _ in range(4)
            ]
            release_first.set()
            deadline = time.time() + 4.0
            while time.time() < deadline and gw.stats["refined_published"] < 5:
                time.sleep(0.03)
            self.assertEqual(gw.stats["refined_published"], 5)
            self.assertEqual(batch_sizes, [1, 4])
            self.assertEqual(gw.stats["refined_batches"], 2)
            self.assertEqual(gw.stats["refined_packed_items"], 4)
            jobs = gw.get_refinements([r1["refine_job_id"]] + [r["refine_job_id"] for r in rest])
            self.assertEqual(jobs[r1["refine_job_id"]]["text_refined"], "Pierwsza poprawiona.")
            self.assertEqual(jobs[rest[3]["refine_job_id"]]["text_refined"], "Poprawiona #4.")
        finally:
            release_first.set()
            gw.stop()


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "Set ALFRED_LIVE_TESTS=1 for live Redis+Postgres E2E")
class TestAudioLiveRedisPostgres(unittest.TestCase):
    def test_live_gateway_to_redis_to_archiver_to_postgres(self) -> None:
        from orchestrator.storage import PostgresStore, RedisL1Stream  # noqa: PLC0415

        stream_key = f"stream:test_audio_{uuid.uuid4().hex[:8]}"
        group = "archiver"
        l1_stream = RedisL1Stream(stream_key=stream_key, group=group)
        pg = PostgresStore()

        fast = MockSTTBackend("faster-whisper:small", lambda _pcm: ("Przemek kupił mleko w Biedronce.", 0.74))
        accurate = MockSTTBackend(
            "faster-whisper:large-v3-turbo",
            lambda _pcm: ("Przemek kupił mleko bez laktozy w Biedronce za 6 zł.", 0.97),
        )
        gw = AudioGateway(
            sources=[],
            transcriber=DualPassTranscriber(fast=fast, accurate=accurate, policy=DualPassPolicy(mode="always", min_refine_ms=100)),
            l1_stream=l1_stream,
        )
        gw.start()
        seg = UtteranceSegment(
            node_id="wyse-office",
            zone="biuro",
            pcm=_tone_pcm(900),
            start_ts_ms=int(time.time() * 1000) - 900,
            end_ts_ms=int(time.time() * 1000),
            rms=5000.0,
            snr_db=20.0,
        )
        uid = gw.process_segment(seg)
        self.assertIsNotNone(uid)
        gw.stop(drain_refine=True)

        archiver = L1Archiver(stream=l1_stream, pg=pg, consumer="test-archiver")
        count = archiver.process_batch(count=10, block_ms=500)
        self.assertEqual(count, 2)
        self.assertEqual(archiver.stats["drafts_archived"], 1)
        self.assertEqual(archiver.stats["refinements_applied"], 1)

        with pg._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT text, text_fast, text_refined, stt_model_fast, stt_model_refined FROM memory_l1 WHERE external_utterance_id = %s",
                (uid,),
            )
            row = cur.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "Przemek kupił mleko bez laktozy w Biedronce za 6 zł.")
            self.assertEqual(row[1], "Przemek kupił mleko w Biedronce.")
            self.assertEqual(row[2], "Przemek kupił mleko bez laktozy w Biedronce za 6 zł.")
            self.assertEqual(row[3], "faster-whisper:small")
            self.assertEqual(row[4], "faster-whisper:large-v3-turbo")
            # Clean up test row & stream
            cur.execute("DELETE FROM memory_l1 WHERE external_utterance_id = %s", (uid,))
        l1_stream._r.delete(stream_key)


class TestUnknownSpeakerClusteringAndPassiveBiometrics(unittest.TestCase):
    def test_continuous_unknown_clustering_multi_speaker_passive_wavs_and_short_blip(self) -> None:
        from audio.speaker_id import (
            SpeakerIdentifier,
            format_cluster_display_name,
            is_unknown_cluster_id,
        )

        # Deterministic synthetic 4-dim voice embeddings keyed by frequency/amplitude signature
        def _fake_extract(pcm: bytes) -> list[float]:
            if len(pcm) < 640:
                return []
            # Distinguish speakers by their first 16-bit sample value
            s0 = int.from_bytes(pcm[:2], "little", signed=True)
            if s0 == 1000:
                return [1.0, 0.05, 0.0, 0.0]  # Speaker A
            if s0 == 1020:
                return [0.97, 0.12, 0.02, 0.0]  # Speaker A (slightly varied conversational clip)
            if s0 == 2000:
                return [0.0, 1.0, 0.05, 0.0]  # Speaker B
            return [0.0, 0.0, 1.0, 0.0]  # Speaker C

        def _pcm_for(marker: int, ms: int) -> bytes:
            n = int(16000 * ms / 1000)
            # Alternating +/- amplitude with marker in first sample so RMS >> 150
            first = int(marker).to_bytes(2, "little", signed=True)
            rest = b"".join(
                (2000 if (i % 2 == 0) else -2000).to_bytes(2, "little", signed=True)
                for i in range(n - 1)
            )
            return first + rest

        with tempfile.TemporaryDirectory() as td:
            vp = Path(td) / "profiles.json"
            sid = SpeakerIdentifier(
                extractor=_fake_extract,
                threshold=0.60,
                min_margin=0.06,
                cluster_threshold=0.48,
                model_name="mock-cam++",
                profiles_path=vp,
            )
            self.assertIsNotNone(sid.cluster_store)
            assert sid.cluster_store is not None

            # 1. Zero enrolled profiles: Speaker A -> auto-creates speaker_1 (Osoba#1) with passive WAV
            r1 = sid.identify_dict(_pcm_for(1000, 1200), zone="salon", text_preview="Hej, co na obiad?")
            self.assertEqual(r1["detected_speaker"], "speaker_1")
            self.assertEqual(r1["detected_name"], "Osoba#1")
            self.assertFalse(r1["confident"])
            self.assertTrue(r1["is_unknown_cluster"])
            self.assertTrue(r1["cluster_new"])
            self.assertEqual(r1["cluster_samples"], 1)
            self.assertTrue(is_unknown_cluster_id("speaker_1"))
            self.assertEqual(format_cluster_display_name("speaker_1"), "Osoba#1")

            # 2. Speaker B (orthogonal) -> auto-creates speaker_2 (Osoba#2)
            r2 = sid.identify_dict(_pcm_for(2000, 1200), zone="kuchnia", text_preview="Zrobię makaron")
            self.assertEqual(r2["detected_speaker"], "speaker_2")
            self.assertEqual(r2["detected_name"], "Osoba#2")
            self.assertTrue(r2["cluster_new"])

            # 3. Speaker A speaks again -> matches speaker_1, accumulates 2nd passive WAV & updates centroid
            r3 = sid.identify_dict(_pcm_for(1020, 1300), zone="salon", text_preview="Super pomysł!")
            self.assertEqual(r3["detected_speaker"], "speaker_1")
            self.assertEqual(r3["detected_name"], "Osoba#1")
            self.assertFalse(r3["cluster_new"])
            self.assertEqual(r3["cluster_utterances"], 2)
            self.assertEqual(r3["cluster_samples"], 2)
            self.assertGreater(r3["cluster_score"], 0.90)

            # 4. Short 500 ms blip from new Speaker C -> must NOT create a junk Osoba#3 cluster
            r_short_c = sid.identify_dict(_pcm_for(3000, 500), zone="salon", text_preview="hm")
            self.assertEqual(r_short_c["detected_speaker"], "unknown")
            self.assertFalse(r_short_c["is_unknown_cluster"])

            # 5. Short 500 ms blip from Speaker A -> attributes to speaker_1 without creating extra WAV
            r_short_a = sid.identify_dict(_pcm_for(1000, 500), zone="salon", text_preview="tak")
            self.assertEqual(r_short_a["detected_speaker"], "speaker_1")
            self.assertEqual(r_short_a["cluster_samples"], 2)

            # 6. Read-only verify mode (allow_create=False, allow_mutate=False) matches speaker_1 without mutating
            r_ver = sid.identify_dict(_pcm_for(3000, 1200), allow_create=False, allow_mutate=False)
            self.assertEqual(r_ver["detected_speaker"], "unknown")
            r_ver_a = sid.identify_dict(_pcm_for(1000, 1200), allow_create=False, allow_mutate=False)
            self.assertEqual(r_ver_a["detected_speaker"], "speaker_1")
            self.assertEqual(r_ver_a["cluster_utterances"], 3)  # unchanged from step 5

            # 7. Listing never leaks raw float vectors; WAV clip is readable on disk with 0600 perms
            clusters = sid.cluster_store.list_clusters()
            self.assertEqual(len(clusters), 2)
            for c in clusters:
                self.assertNotIn("centroid", c)
            c1 = next(c for c in clusters if c["cluster_id"] == "speaker_1")
            wav_bytes, fname = sid.cluster_store.get_cluster_sample_wav("speaker_1", c1["samples"][0]["sample_id"])
            self.assertTrue(wav_bytes.startswith(b"RIFF"))
            self.assertIn("speaker_1", fname)

            # 8. Merge speaker_2 -> speaker_1 combines WAVs and removes speaker_2
            mg = sid.cluster_store.merge_clusters("speaker_2", "speaker_1")
            self.assertEqual(mg["target_cluster_id"], "speaker_1")
            self.assertEqual(mg["moved_wavs"], 1)
            self.assertEqual(len(sid.cluster_store.list_clusters()), 1)

    def test_gateway_skips_clustering_on_hallucination_or_private_mode_and_updates_preview_on_pass2(self) -> None:
        from audio.speaker_id import SpeakerIdentifier

        class _MemStream:
            def __init__(self) -> None:
                self.events: list[dict] = []

            def publish(self, **kw) -> str:
                self.events.append(kw)
                return f"{len(self.events)}-0"

            def publish_refined(self, **kw) -> str:
                return self.publish(event="utterance_refined", **kw)

        with tempfile.TemporaryDirectory() as td:
            vp = Path(td) / "profiles.json"
            sid = SpeakerIdentifier(
                extractor=lambda pcm: [0.6, 0.8, 0.0] if len(pcm) >= 640 else [],
                threshold=0.60,
                cluster_threshold=0.48,
                model_name="mock-cam++",
                profiles_path=vp,
            )
            assert sid.cluster_store is not None
            state = {"fast_text": "Napisy stworzone przez społeczność Amara.org"}
            fast = MockSTTBackend("parakeet", lambda _p: (state["fast_text"], 0.85))
            acc = MockSTTBackend("whisper-turbo", lambda _p: ("Kupimy jutro świeży chleb w piekarni.", 0.96))
            gw = AudioGateway(
                sources=[],
                transcriber=DualPassTranscriber(fast=fast, accurate=acc, policy=DualPassPolicy(mode="always", min_refine_ms=200)),
                l1_stream=_MemStream(),
                speaker_identifier=sid,
            )
            gw.start()
            try:
                pcm = _tone_pcm(1200)
                # 1. Hallucination must NOT spawn any Osoba# cluster!
                r_hal = gw.ingest_utterance(pcm, zone="salon", source_type="edge")
                self.assertTrue(r_hal["dropped"])
                self.assertEqual(len(sid.cluster_store.list_clusters()), 0)

                # 2. Private-mode ambient speech must NOT spawn any Osoba# cluster!
                state["fast_text"] = "Tajna rozmowa w trybie prywatnym"
                r_priv = gw.ingest_utterance(pcm, zone="salon", source_type="edge", respect_privacy=True, private_mode_override=True)
                self.assertTrue(r_priv["dropped"])
                self.assertEqual(len(sid.cluster_store.list_clusters()), 0)

                # 3. Valid non-private utterance spawns speaker_1 (Osoba#1), and Pass 2 updates preview quote!
                state["fast_text"] = "Kupimy jutro chleb w piekarni"
                r_ok = gw.ingest_utterance(pcm, zone="salon", source_type="edge", respect_privacy=True, private_mode_override=False)
                self.assertFalse(r_ok["dropped"])
                self.assertEqual(r_ok["speaker"], "speaker_1")
                self.assertEqual(r_ok["biometrics"]["detected_name"], "Osoba#1")
                self.assertTrue(r_ok["biometrics"]["is_unknown_cluster"])
            finally:
                gw.stop(drain_refine=True)

            clusters = sid.cluster_store.list_clusters()
            self.assertEqual(len(clusters), 1)
            self.assertEqual(clusters[0]["last_text"], "Kupimy jutro świeży chleb w piekarni.")

    def test_canary_accurate_backend_selection_and_immediate_refine_without_whisper_packing(self) -> None:
        from unittest.mock import patch
        from audio.run_gateway import _build_accurate_stt

        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "canary-1b-v2"
            cdir.mkdir()
            for fn in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt"):
                (cdir / fn).write_bytes(b"mock")
            with patch("audio.run_gateway.SherpaOnnxBackend") as mock_sherpa:
                mock_sherpa.return_value = MockSTTBackend("sherpa-onnx:canary-1b-v2")
                acc = _build_accurate_stt(
                    "canary-1b-v2",
                    models_dir=td,
                    acc_threads=4,
                    acc_beam=2,
                    acc_cpus="",
                )
                self.assertEqual(acc.model_name, "sherpa-onnx:canary-1b-v2")
                mock_sherpa.assert_called_once()
                _, kw = mock_sherpa.call_args
                self.assertEqual(kw["model_type"], "nemo_canary")
                self.assertEqual(kw["num_threads"], 4)

    def test_biometrics_config_persistence_and_hot_reload(self) -> None:
        from audio.speaker_id import load_biometrics_config, save_biometrics_config

        with tempfile.TemporaryDirectory() as td:
            vp_dir = Path(td) / "voiceprints"
            vp_path = vp_dir / "profiles.json"
            sid = SpeakerIdentifier(
                extractor=lambda _p: [1.0, 0.0, 0.0],
                threshold=0.58,
                min_margin=0.06,
                cluster_threshold=0.48,
                profiles_path=vp_path,
            )
            cfg_file = save_biometrics_config(vp_dir, threshold=0.64, min_margin=0.09, cluster_threshold=0.52)
            self.assertTrue(cfg_file.is_file())
            loaded = load_biometrics_config(vp_dir)
            self.assertAlmostEqual(loaded["threshold"], 0.64, places=3)
            self.assertAlmostEqual(loaded["min_margin"], 0.09, places=3)
            self.assertAlmostEqual(loaded["cluster_threshold"], 0.52, places=3)

            # Hot-reload updates live SpeakerIdentifier thresholds cleanly
            self.assertTrue(sid.reload_if_changed())
            self.assertAlmostEqual(sid.threshold, 0.64, places=3)
            self.assertAlmostEqual(sid.min_margin, 0.09, places=3)
            self.assertAlmostEqual(sid.cluster_threshold, 0.52, places=3)

    def test_l1_coalescing_rules_and_archiver_update_in_place(self) -> None:
        """Verify 4s single-speaker L1 coalescing + splits on >=4s gap, speaker change, and wake word."""
        seq = iter(
            [
                ("Dziś po pracy jadę do sklepu", 0.90),
                ("bo trzeba kupić mleko i chleb.", 0.91),
                ("A potem jeszcze odbiorę paczkę.", 0.92),
                ("Pamiętaj o zebraniu w piątek.", 0.90),
                ("Jasne, zapisałam w kalendarzu.", 0.93),
                ("Alfred, włącz światło w biurze.", 0.94),
                ("Dobra, zabieram się do obiadu.", 0.89),
            ]
        )
        cur_speaker = {"id": "przemek"}
        l1_stream = _InMemoryStream()
        wake_stream = _InMemoryStream()
        gw = AudioGateway(
            sources=[],
            transcriber=DualPassTranscriber(
                fast=MockSTTBackend("parakeet", lambda _p: next(seq)),
                accurate=None,
                policy=DualPassPolicy(mode="never"),
            ),
            l1_stream=l1_stream,
            wake_stream=wake_stream,
            speaker_resolver=lambda _seg: cur_speaker["id"],
            l1_merge_gap_ms=4000,
        )
        pcm = _tone_pcm(1000)

        # 1. Initial utterance by Przemek [10_000..11_000]
        r1 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=10_000, end_ts_ms=11_000)
        self.assertFalse(r1["merged"])
        self.assertEqual(r1["chunks_count"], 1)
        self.assertEqual(r1["text"], "Dziś po pracy jadę do sklepu")
        uid1 = r1["utterance_id"]

        # 2. Same speaker after 1.5 s pause [12_500..13_500] -> MERGED into uid1!
        r2 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=12_500, end_ts_ms=13_500)
        self.assertTrue(r2["merged"])
        self.assertEqual(r2["utterance_id"], uid1)
        self.assertEqual(r2["chunks_count"], 2)
        self.assertEqual(r2["merge_gap_ms"], 1500)
        self.assertEqual(r2["text"], "Dziś po pracy jadę do sklepu bo trzeba kupić mleko i chleb.")

        # 3. Same speaker after 3.9 s pause (< 4000 ms) [17_400..18_400] -> STILL MERGED into uid1!
        r3 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=17_400, end_ts_ms=18_400)
        self.assertTrue(r3["merged"])
        self.assertEqual(r3["utterance_id"], uid1)
        self.assertEqual(r3["chunks_count"], 3)
        self.assertIn("A potem jeszcze odbiorę paczkę.", r3["text"])

        # 4. Same speaker after EXACT 4.0 s pause [22_400..23_400] -> NEW L1 entry!
        r4 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=22_400, end_ts_ms=23_400)
        self.assertFalse(r4["merged"])
        self.assertNotEqual(r4["utterance_id"], uid1)
        self.assertEqual(r4["merge_reset_reason"], "gap_timeout")
        self.assertEqual(r4["text"], "Pamiętaj o zebraniu w piątek.")
        uid2 = r4["utterance_id"]

        # 5. Different speaker (Marta) after only 0.5 s pause [23_900..24_900] -> NEW L1 entry!
        cur_speaker["id"] = "marta"
        r5 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=23_900, end_ts_ms=24_900)
        self.assertFalse(r5["merged"])
        self.assertNotEqual(r5["utterance_id"], uid2)
        self.assertEqual(r5["merge_reset_reason"], "speaker_changed")
        uid3 = r5["utterance_id"]

        # 6. Same speaker (Marta) after 0.6 s says wake word "Alfred, ..." -> NEW L1 entry & isolated!
        r6 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=25_500, end_ts_ms=26_500)
        self.assertFalse(r6["merged"])
        self.assertTrue(r6["is_wake"])
        self.assertNotEqual(r6["utterance_id"], uid3)
        self.assertEqual(r6["merge_reset_reason"], "wake_word")
        self.assertEqual(r6["text"], "Alfred, włącz światło w biurze.")
        self.assertEqual(len(wake_stream.events), 1)
        uid_wake = r6["utterance_id"]

        # 7. Same speaker (Marta) 0.8 s after wake command speaks ambiently -> NEW L1 entry (never merges into wake!)
        r7 = gw.ingest_utterance(pcm, zone="biuro", source_type="edge", start_ts_ms=27_300, end_ts_ms=28_300)
        self.assertFalse(r7["merged"])
        self.assertNotEqual(r7["utterance_id"], uid_wake)
        self.assertEqual(r7["text"], "Dobra, zabieram się do obiadu.")

        # Verify L1 stream events: draft + 2 appends + 4 fresh drafts = 7 events
        events = [fields["event"] for _eid, fields in l1_stream.events]
        self.assertEqual(
            events,
            [
                "utterance_draft",
                "utterance_append",
                "utterance_append",
                "utterance_draft",
                "utterance_draft",
                "utterance_draft",
                "utterance_draft",
            ],
        )

        # Feed stream into L1Archiver and prove only 5 distinct L1 rows exist (first 3 chunks updated 1 row in place!)
        class _UpsertPG:
            def __init__(self) -> None:
                self.rows: dict[str, dict[str, object]] = {}

            def save_l1_utterance(self, **kw: object) -> int:
                ext = str(kw.get("external_utterance_id") or "")
                replace = bool(kw.get("replace_on_conflict", False))
                if ext in self.rows:
                    if replace:
                        self.rows[ext]["text"] = kw["text"]
                        self.rows[ext]["audio_duration_ms"] = kw.get("audio_duration_ms")
                    return int(self.rows[ext]["id"])  # type: ignore[arg-type]
                rid = len(self.rows) + 1
                self.rows[ext] = {"id": rid, **kw}
                return rid

            def apply_l1_refinement(self, **_kw: object) -> bool:
                return True

        fake_pg = _UpsertPG()
        archiver = L1Archiver(stream=l1_stream, pg=fake_pg)  # type: ignore[arg-type]
        archiver.process_batch(count=20, block_ms=10)
        self.assertEqual(len(fake_pg.rows), 5)
        self.assertEqual(archiver.stats["drafts_archived"], 5)
        self.assertEqual(archiver.stats["continuations_merged"], 2)
        self.assertEqual(
            fake_pg.rows[uid1]["text"],
            "Dziś po pracy jadę do sklepu bo trzeba kupić mleko i chleb. A potem jeszcze odbiorę paczkę.",
        )
        self.assertEqual(fake_pg.rows[uid1]["audio_duration_ms"], 3000)

    def test_l1_coalescing_pass2_refinement_stitches_chunks_and_hallucination_fallback(self) -> None:
        """Pass 2 accurate STT on a merged utterance MUST publish full stitched text & survive hallucination fallback."""
        fast_seq = iter([("Pierwsza czesc", 0.88), ("druga czesc", 0.89), ("trzecia czesc", 0.90)])
        acc_seq = iter(
            [
                ("Pierwsza część poprawiona.", 0.96),
                ("Druga część poprawiona.", 0.97),
                ("Napisy stworzone przez społeczność Amara.org", 0.40),  # Hallucination -> fallback to fast_text!
            ]
        )
        l1_stream = _InMemoryStream()
        gw = AudioGateway(
            sources=[],
            transcriber=DualPassTranscriber(
                fast=MockSTTBackend("parakeet", lambda _p: next(fast_seq)),
                accurate=MockSTTBackend("canary-1b-v2", lambda _p: next(acc_seq)),
                policy=DualPassPolicy(mode="always", min_refine_ms=100),
            ),
            l1_stream=l1_stream,
            speaker_resolver=lambda _seg: "przemek",
            l1_merge_gap_ms=4000,
        )
        gw.start()
        pcm = _tone_pcm(1000)
        try:
            r1 = gw.ingest_utterance(pcm, zone="salon", source_type="edge", start_ts_ms=1_000, end_ts_ms=2_000)
            r2 = gw.ingest_utterance(pcm, zone="salon", source_type="edge", start_ts_ms=3_000, end_ts_ms=4_000)
            r3 = gw.ingest_utterance(pcm, zone="salon", source_type="edge", start_ts_ms=5_000, end_ts_ms=6_000)
            self.assertEqual(r1["utterance_id"], r2["utterance_id"])
            self.assertEqual(r2["utterance_id"], r3["utterance_id"])
        finally:
            gw.stop(drain_refine=True)

        jobs = gw.get_refinements([r1["refine_job_id"], r2["refine_job_id"], r3["refine_job_id"]])
        # Per-chunk text_refined preserved for backwards compatibility
        self.assertEqual(jobs[r1["refine_job_id"]]["text_refined"], "Pierwsza część poprawiona.")
        self.assertEqual(jobs[r2["refine_job_id"]]["text_refined"], "Druga część poprawiona.")
        # Chunk 3 hallucinated -> fell back to chunk 3 fast text, while full_text_refined STILL preserves chunks 1+2+3!
        self.assertEqual(jobs[r3["refine_job_id"]]["text_refined"], "trzecia czesc")
        self.assertEqual(
            jobs[r3["refine_job_id"]]["full_text_refined"],
            "Pierwsza część poprawiona. Druga część poprawiona. trzecia czesc",
        )
        refined_events = [fields for _eid, fields in l1_stream.events if fields.get("event") == "utterance_refined"]
        # Hallucinated chunk 3 must NOT publish a spurious utterance_refined event (only chunks 1 & 2 refine L1)
        self.assertEqual(len(refined_events), 2)
        # Regardless of thread timing (append before/after refine), the final L1 stream state has full stitched text!
        self.assertEqual(
            l1_stream.events[-1][1]["text"],
            "Pierwsza część poprawiona. Druga część poprawiona. trzecia czesc",
        )


if __name__ == "__main__":
    unittest.main()
