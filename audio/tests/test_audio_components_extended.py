"""Extended component tests for audio/ modules:
protocol, vad, dedup, stt, speaker_id, edge_streamer reconnect & mute, gateway barge-in & privacy, archiver edge cases.
"""

from __future__ import annotations

import array
import math
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from audio.archiver import L1Archiver
from audio.dedup import MultiNodeDeduplicator
from audio.edge_streamer import CHUNK_BYTES, EdgeAudioServer, SAMPLE_RATE
from audio.gateway import AudioGateway, NodeSource
from audio.protocol import (
    FRAME_HEARTBEAT,
    FRAME_META,
    FRAME_PCM16,
    FRAME_SPEECH_END,
    FRAME_TTS_PLAY,
    FRAME_TTS_STOP,
    MAX_PAYLOAD_BYTES,
    decode_tts_play_payload,
    encode_frame,
    encode_heartbeat_frame,
    encode_meta_frame,
    encode_pcm_frame,
    encode_speech_end_frame,
    encode_tts_play_frame,
    encode_tts_stop_frame,
    read_frame,
)
from audio.speaker_id import SpeakerIdentifier, cosine_similarity
from audio.stt import (
    DualPassPolicy,
    DualPassTranscriber,
    MockSTTBackend,
    PolishHouseDictionary,
    TranscriptionResult,
    detect_wake_word,
    is_hallucination,
)
from audio.vad import AdaptiveEnergyVAD, SpeechSegmenter, UtteranceSegment, pcm16_rms, pcm16_zcr


def _tone(duration_ms: int, *, amp: int = 8000, freq_hz: float = 300.0) -> bytes:
    n = int(SAMPLE_RATE * duration_ms / 1000)
    return array.array("h", (int(amp * math.sin(2.0 * math.pi * freq_hz * i / SAMPLE_RATE)) for i in range(n))).tobytes()


def _high_freq_noise(duration_ms: int, *, amp: int = 5000) -> bytes:
    """Alternating sign wave (ZCR = 1.0, rejected by speech ZCR threshold)."""
    n = int(SAMPLE_RATE * duration_ms / 1000)
    return array.array("h", (amp if i % 2 == 0 else -amp for i in range(n))).tobytes()


def _silence(duration_ms: int) -> bytes:
    return b"\x00\x00" * int(SAMPLE_RATE * duration_ms / 1000)


class TestProtocolComponent(unittest.TestCase):
    def test_all_frame_types_round_trip_over_socketpair(self) -> None:
        s_tx, s_rx = socket.socketpair()
        try:
            s_tx.sendall(encode_meta_frame({"node_id": "wyse-1", "zone": "biuro", "muted": False}, ts_ms=1001))
            s_tx.sendall(encode_pcm_frame(b"\x01\x02\x03\x04", muted=False, local_wake=True, ts_ms=1002))
            s_tx.sendall(encode_frame(FRAME_HEARTBEAT, b"", ts_ms=1003))
            s_tx.sendall(encode_tts_play_frame(b"\x10\x20\x30\x40", sample_rate=24000, ts_ms=1004))
            s_tx.sendall(encode_tts_stop_frame(ts_ms=1005))

            f1 = read_frame(s_rx)
            self.assertEqual(f1.frame_type, FRAME_META)
            self.assertEqual(f1.decode_meta()["node_id"], "wyse-1")

            f2 = read_frame(s_rx)
            self.assertEqual(f2.frame_type, FRAME_PCM16)
            self.assertTrue(f2.local_wake)
            self.assertFalse(f2.is_muted)
            self.assertEqual(f2.payload, b"\x01\x02\x03\x04")

            f3 = read_frame(s_rx)
            self.assertEqual(f3.frame_type, FRAME_HEARTBEAT)
            self.assertEqual(f3.payload, b"")

            f4 = read_frame(s_rx)
            self.assertEqual(f4.frame_type, FRAME_TTS_PLAY)
            self.assertEqual(decode_tts_play_payload(f4.payload), (24000, b"\x10\x20\x30\x40"))

            f5 = read_frame(s_rx)
            self.assertEqual(f5.frame_type, FRAME_TTS_STOP)
        finally:
            s_tx.close()
            s_rx.close()

    def test_invalid_magic_payload_limit_and_truncated_eof(self) -> None:
        with self.assertRaises(ValueError):
            encode_frame(FRAME_PCM16, b"x" * (MAX_PAYLOAD_BYTES + 1))

        s_tx, s_rx = socket.socketpair()
        try:
            s_tx.sendall(b"NOPE" + b"\x00" * 16)
            with self.assertRaises(ValueError):
                read_frame(s_rx)
        finally:
            s_tx.close()
            s_rx.close()

        s_tx, s_rx = socket.socketpair()
        try:
            s_tx.sendall(b"ALFA\x01")
            s_tx.close()
            with self.assertRaises(EOFError):
                read_frame(s_rx)
        finally:
            s_rx.close()


class TestVadAndDedupComponents(unittest.TestCase):
    def test_rms_zcr_short_click_rejection_and_max_utterance_cap(self) -> None:
        self.assertGreater(pcm16_rms(_tone(30, amp=10000)), 6000)
        self.assertEqual(pcm16_rms(b""), 0.0)
        self.assertLess(pcm16_zcr(_tone(30, freq_hz=300.0)), 0.1)
        self.assertGreater(pcm16_zcr(_high_freq_noise(30)), 0.9)

        vad = AdaptiveEnergyVAD()
        # High-ZCR click/hiss must be rejected as non-speech
        self.assertFalse(vad.is_speech(_high_freq_noise(30)))

        # Short blip (< min_speech_ms=240) must NOT emit a segment
        seg = SpeechSegmenter(node_id="n1", zone="salon", vad=AdaptiveEnergyVAD(), min_speech_ms=240)
        ts = 1000
        emitted = []
        for f in [_silence(30)] * 5 + [_tone(30)] * 3 + [_silence(30)] * 12:
            out = seg.push(f, ts_ms=ts)
            if out:
                emitted.append(out)
            ts += 30
        self.assertEqual(emitted, [])

        # Long continuous speech must split automatically at max_utterance_ms
        seg2 = SpeechSegmenter(node_id="n1", zone="salon", vad=AdaptiveEnergyVAD(), max_utterance_ms=600)
        ts = 1000
        emitted2 = []
        for _ in range(30):  # 900 ms continuous speech
            out = seg2.push(_tone(30), ts_ms=ts)
            if out:
                emitted2.append(out)
            ts += 30
        self.assertGreaterEqual(len(emitted2), 1)
        self.assertLessEqual(emitted2[0].duration_ms, 660)

    def test_dedup_local_wake_priority_and_separate_rooms_preserved(self) -> None:
        dedup = MultiNodeDeduplicator(window_ms=200)
        # Same acoustic space (salon + kuchnia): local_wake wins over higher SNR
        loud_normal = UtteranceSegment("table", "salon", _tone(500), 1000, 1500, 9000.0, 28.0, local_wake=False)
        quieter_wake = UtteranceSegment("rtv", "kuchnia", _tone(500), 1020, 1520, 4000.0, 14.0, local_wake=True)
        # Separate closed room (biuro): must NOT be merged with salon!
        office_seg = UtteranceSegment("wyse", "biuro", _tone(500), 1010, 1510, 5000.0, 18.0, local_wake=False)

        dedup.submit(loud_normal)
        dedup.submit(quieter_wake)
        dedup.submit(office_seg)
        winners = dedup.flush_ready(now_ms=1900)
        self.assertEqual(len(winners), 2)
        node_ids = {w.node_id for w in winners}
        self.assertEqual(node_ids, {"rtv", "wyse"})


class TestSttAndSpeakerIdComponents(unittest.TestCase):
    def test_wake_word_variants_and_selective_dual_pass_policy(self) -> None:
        for phrase, expected_cmd in [
            ("Alfred, włącz światło.", "włącz światło."),
            ("Alfredzie, która godzina?", "która godzina?"),
            ("Hej Alfred: przypomnij o mleku", "przypomnij o mleku"),
            ("Słuchaj, Alfred jaka pogoda?", "jaka pogoda?"),
            ("Okej Alfred wyłącz TV", "wyłącz TV"),
        ]:
            is_w, cmd = detect_wake_word(phrase)
            self.assertTrue(is_w, phrase)
            self.assertEqual(cmd, expected_cmd)

        self.assertTrue(is_hallucination("Subskrybuj kanał"))
        self.assertTrue(is_hallucination("Tłumaczenie i korekta: Jan"))

        sel = DualPassPolicy(mode="selective", confidence_threshold=0.80)
        # High-confidence plain sentence without numbers -> no 2nd pass needed
        high_plain = TranscriptionResult("Ładna dzisiaj pogoda.", "m", 0.95, 50.0)
        self.assertFalse(sel.should_refine(high_plain, duration_ms=1500, is_wake=False))
        # Money/numbers -> ALWAYS refine in selective mode
        with_money = TranscriptionResult("Zapłaciłem dwieście złotych.", "m", 0.95, 50.0)
        self.assertTrue(sel.should_refine(with_money, duration_ms=1500, is_wake=False))
        # Low confidence -> refine
        low_conf = TranscriptionResult("Coś tam słabo słychać.", "m", 0.65, 50.0)
        self.assertTrue(sel.should_refine(low_conf, duration_ms=1500, is_wake=False))
        # Hallucination -> never refine
        hall = TranscriptionResult("Amara.org", "m", 0.40, 50.0, is_hallucination=True)
        self.assertFalse(sel.should_refine(hall, duration_ms=1500, is_wake=False))

    def test_speaker_identifier_multi_enroll_margin_and_persistence(self) -> None:
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [1.0, 0.0]), 1.0)
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0)

        vectors = {
            b"P1": [1.0, 0.0, 0.0],
            b"P2": [0.9, 0.2, 0.0],
            b"M1": [0.0, 1.0, 0.0],
            b"AMBIG": [0.71, 0.70, 0.0],  # high score to both, margin < 0.06 -> must return unknown!
        }
        sid = SpeakerIdentifier(extractor=lambda b: vectors[b], threshold=0.65, min_margin=0.08)
        sid.enroll("przemek", b"P1")
        sid.enroll("przemek", b"P2")  # running average + renorm
        sid.enroll("marta", b"M1")

        self.assertEqual(sid.identify(b"P1").person_id, "przemek")
        self.assertEqual(sid.identify(b"M1").person_id, "marta")
        amb = sid.identify(b"AMBIG")
        self.assertFalse(amb.confident)
        self.assertEqual(amb.person_id, "unknown")

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "profiles.json"
            sid.save_profiles(path)
            loaded = SpeakerIdentifier.load_profiles(path, extractor=lambda b: vectors[b], threshold=0.65, min_margin=0.08)
            self.assertEqual(loaded.identify(b"P1").person_id, "przemek")
            resolver = loaded.as_gateway_resolver()
            self.assertEqual(resolver(UtteranceSegment("n", "salon", b"M1", 0, 100, 1.0, 1.0)), "marta")


class TestGatewayResilienceAndArchiverEdgeCases(unittest.TestCase):
    def test_gateway_mute_private_mode_and_barge_in_stop_tts(self) -> None:
        barge_in_stopped = threading.Event()
        muted_flag = [True]

        def _src():
            # First 600ms while muted -> MUST NOT produce audio segments
            for _ in range(20):
                yield _tone(30)
                time.sleep(0.01)
            # Then unmute and speak wake word
            muted_flag[0] = False
            for _ in range(12):
                yield _silence(30)
                time.sleep(0.005)
            for _ in range(25):
                yield _tone(30)
                time.sleep(0.005)
            for _ in range(40):
                yield _silence(30)
                time.sleep(0.01)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-biuro",
            zone="biuro",
            source_factory=_src,
            is_muted_fn=lambda: muted_flag[0],
            on_tts_stop=barge_in_stopped.set,
        )
        edge.start()

        class _MemStream:
            def __init__(self) -> None:
                self.items: list[dict] = []

            def publish(self, **kw) -> str:
                self.items.append(kw)
                return f"{len(self.items)}-0"

            def publish_refined(self, **kw) -> str:
                self.items.append(kw)
                return f"{len(self.items)}-0"

        l1_s, wake_s = _MemStream(), _MemStream()
        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-biuro", zone="biuro")],
            transcriber=DualPassTranscriber(fast=MockSTTBackend("m", lambda _p: ("Alfred, stop!", 0.95))),
            l1_stream=l1_s,
            wake_stream=wake_s,
        )
        gw.start()
        try:
            self.assertTrue(barge_in_stopped.wait(timeout=4.0), "Wake word should trigger immediate barge-in stop_tts")
            self.assertEqual(len(wake_s.items), 1)
        finally:
            gw.stop()
            edge.stop()

        # Private mode drops non-wake background speech without calling STT
        fast_spy = MockSTTBackend("m", lambda _p: ("Zwykła rozmowa.", 0.9))
        gw_priv = AudioGateway(
            sources=[],
            transcriber=DualPassTranscriber(fast=fast_spy),
            l1_stream=_MemStream(),
            privacy_check=lambda z: z == "biuro",
        )
        self.assertIsNone(gw_priv.process_segment(UtteranceSegment("n", "biuro", _tone(600), 0, 600, 5000.0, 20.0)))
        self.assertEqual(fast_spy.calls, 0)
        self.assertEqual(gw_priv.stats["dropped_private"], 1)

    def test_archiver_handles_refinement_before_draft_and_partial_errors(self) -> None:
        class _Stream:
            def __init__(self) -> None:
                self.acked: list[str] = []
                self._batch = [
                    # Refinement arriving BEFORE draft for uid-1
                    ("1-0", {"event": "utterance_refined", "utterance_id": "uid-1", "zone": "salon", "speaker": "marta", "text": "Poprawiony tekst.", "stt_model": "large"}),
                    # Entry that causes PG error -> MUST NOT be acked!
                    ("2-0", {"event": "utterance_draft", "utterance_id": "BOOM", "zone": "salon", "speaker": "marta", "text": "Błąd"}),
                    # Valid draft -> MUST be acked
                    ("3-0", {"event": "utterance_draft", "utterance_id": "uid-2", "zone": "biuro", "speaker": "przemek", "text": "Normalny wpis."}),
                ]

            def read_batch(self, **_kw):
                out, self._batch = self._batch, []
                return out

            def ack(self, *ids: str) -> int:
                self.acked.extend(ids)
                return len(ids)

        class _PG:
            def __init__(self) -> None:
                self.rows: dict[str, dict] = {}

            def save_l1_utterance(self, **kw) -> int:
                uid = kw["external_utterance_id"]
                if uid == "BOOM":
                    raise RuntimeError("transient PG error")
                self.rows[uid] = {"text": kw["text"], "refined": None}
                return len(self.rows)

            def apply_l1_refinement(self, *, external_utterance_id: str, text_refined: str, **_kw) -> bool:
                if external_utterance_id not in self.rows:
                    return False
                self.rows[external_utterance_id]["refined"] = text_refined
                self.rows[external_utterance_id]["text"] = text_refined
                return True

        st = _Stream()
        pg = _PG()
        arch = L1Archiver(stream=st, pg=pg)  # type: ignore[arg-type]
        n = arch.process_batch()
        self.assertEqual(n, 2)
        self.assertEqual(st.acked, ["1-0", "3-0"])  # "2-0" NOT acked so Redis redelivers it!
        self.assertEqual(arch.stats["errors"], 1)
        self.assertEqual(pg.rows["uid-1"]["refined"], "Poprawiony tekst.")
        self.assertEqual(pg.rows["uid-2"]["text"], "Normalny wpis.")

    def test_edge_vad_suppresses_silence_sends_heartbeats_and_delivers_speech_burst(self) -> None:
        """Wyse Edge VAD suppresses silence frames over TCP, sends heartbeats, and flushes speech with FRAME_SPEECH_END."""
        def _src():
            # 25 frames of pure silence (~0.25s wall time) -> suppressed + triggers heartbeat
            for _ in range(25):
                yield _silence(30)
                time.sleep(0.01)
            # 15 frames of speech (450ms)
            for _ in range(15):
                yield _tone(30)
                time.sleep(0.005)
            # 25 frames of trailing silence -> first 5 frames post-roll, then FRAME_SPEECH_END, remaining 20 suppressed!
            for _ in range(25):
                yield _silence(30)
                time.sleep(0.01)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-vad-test",
            zone="biuro",
            source_factory=_src,
            vad_enabled=True,
            pre_roll_ms=150,   # 5 frames
            post_roll_ms=150,  # 5 frames
            heartbeat_interval_s=0.1,
        )
        edge.start()
        frames = []
        try:
            sock = socket.create_connection(("127.0.0.1", edge.bound_port), timeout=3.0)
            sock.settimeout(2.0)
            try:
                while True:
                    frames.append(read_frame(sock))
            except (EOFError, socket.timeout):
                pass
            finally:
                sock.close()
        finally:
            edge.stop()

        types = [f.frame_type for f in frames]
        self.assertEqual(types[0], FRAME_META)
        self.assertTrue(frames[0].decode_meta()["edge_vad"])
        self.assertIn(FRAME_HEARTBEAT, types)
        self.assertIn(FRAME_SPEECH_END, types)
        pcm_frames = [f for f in frames if f.frame_type == FRAME_PCM16]
        # 5 pre-roll + 15 speech + 5 post-roll = 25 sent out of 65 captured (40 silence frames suppressed!)
        self.assertEqual(len(pcm_frames), 25)
        self.assertEqual(edge.stats["frames_captured"], 65)
        self.assertEqual(edge.stats["frames_sent"], 25)
        self.assertEqual(edge.stats["frames_suppressed_silence"], 40)
        self.assertEqual(edge.stats["speech_bursts"], 1)
        self.assertGreaterEqual(edge.stats["heartbeats_sent"], 1)

    def test_edge_vad_allows_tts_downlink_during_silence_and_triggers_gateway_stt(self) -> None:
        """Even while Wyse suppresses 100% silence, TTS downlink plays immediately and subsequent speech triggers STT."""
        played_tts = threading.Event()
        allow_speech = threading.Event()

        def _src():
            # Stay completely silent until test verifies TTS downlink works during silence
            while not allow_speech.is_set():
                yield _silence(30)
                time.sleep(0.01)
            for _ in range(25):
                yield _tone(30)
                time.sleep(0.005)
            for _ in range(20):
                yield _silence(30)
                time.sleep(0.01)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-silent-tts",
            zone="biuro",
            source_factory=_src,
            vad_enabled=True,
            heartbeat_interval_s=0.15,
            on_tts_play=lambda _sr, _pcm: played_tts.set(),
        )
        edge.start()

        class _MemStream:
            def __init__(self) -> None:
                self.items: list[dict] = []

            def publish(self, **kw) -> str:
                self.items.append(kw)
                return f"{len(self.items)}-0"

            def publish_refined(self, **kw) -> str:
                self.items.append(kw)
                return f"{len(self.items)}-0"

        l1_s, wake_s = _MemStream(), _MemStream()
        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-silent-tts", zone="biuro")],
            transcriber=DualPassTranscriber(fast=MockSTTBackend("m", lambda _p: ("Alfred, która godzina?", 0.96))),
            l1_stream=l1_s,
            wake_stream=wake_s,
        )
        gw.start()
        try:
            # Wait for TCP pull connection to establish & drop silence frames past 10-frame pre-roll
            deadline = time.time() + 3.0
            while time.time() < deadline and edge.stats["frames_suppressed_silence"] < 15:
                time.sleep(0.02)
            self.assertEqual(edge.stats["frames_sent"], 0)
            # Downlink TTS MUST work during complete silence!
            self.assertTrue(gw.play_tts("biuro", b"\x01\x02" * 200, sample_rate=22050))
            self.assertTrue(played_tts.wait(timeout=2.0))
            # Now speak -> Edge VAD sends burst + FRAME_SPEECH_END -> Gateway publishes wake immediately!
            allow_speech.set()
            deadline = time.time() + 3.0
            while time.time() < deadline and not wake_s.items:
                time.sleep(0.02)
            self.assertEqual(len(wake_s.items), 1)
            self.assertGreater(edge.stats["frames_suppressed_silence"], 0)
        finally:
            allow_speech.set()
            gw.stop()
            edge.stop()


if __name__ == "__main__":
    unittest.main()
