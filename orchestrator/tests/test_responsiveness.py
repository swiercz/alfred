"""Tests for zero-silence responsiveness upgrades:
1. Pre-cached FillerBank fires on slow LLM (> filler_delay_s) and stays silent on fast LLM
2. Instant [CHIME_CONFIRM] for HA actions + ha_mcp_call & update_shopping_list executor wiring
3. `---SIGNAL---` split in SentenceChunker -> TTS speaks summary only, SignalConnector gets details
4. Gapless FIFO playback queue on EdgeAudioServer (sentence #2 never cuts off sentence #1)
5. 0 ms dedup passthrough for single-node isolated zones
6. Resident-Only Wake Authorization via PersonRegistry in VoiceWorker
"""

from __future__ import annotations

import threading
import time
import unittest

from audio.chimes import FillerBank, make_chime_ack, make_chime_confirm, make_chime_error
from audio.dedup import MultiNodeDeduplicator
from audio.edge_streamer import CHUNK_BYTES, EdgeAudioServer
from audio.gateway import AudioGateway, NodeSource
from audio.stt import DualPassTranscriber, MockSTTBackend
from audio.tts import MockTTSBackend, StreamingTTSSynthesizer, SynthesisResult
from audio.vad import UtteranceSegment
from orchestrator.apartment import build_default_safety_policy
from orchestrator.connectors import SignalConnector
from orchestrator.ha_client import DEFAULT_HA_TOOLS_SCHEMA, HomeAssistantClient
from orchestrator.persons import default_household_registry
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.router import RouteTarget
from orchestrator.streaming import SentenceChunker
from orchestrator.turn_handler import TurnResult
from orchestrator.voice_worker import VoiceWorker


class _OneShotWakeStream:
    def __init__(self, event: dict[str, str]) -> None:
        self._event = event
        self._sent = False
        self.acked: list[str] = []

    def read_batch(self, consumer: str = "w", *, count: int = 10, block_ms: int = 100):
        if self._sent:
            return []
        self._sent = True
        return [("1-0", self._event)]

    def ack(self, *ids: str) -> int:
        self.acked.extend(ids)
        return len(ids)


class TestResponsivenessAndNoSilence(unittest.TestCase):
    def test_chimes_and_filler_bank_preload(self) -> None:
        self.assertGreater(len(make_chime_ack().pcm16), 1000)
        self.assertGreater(len(make_chime_confirm().pcm16), 1000)
        self.assertGreater(len(make_chime_error().pcm16), 1000)

        bank = FillerBank()
        tts_backend = MockTTSBackend()
        self.assertEqual(bank.preload(tts_backend), 3)
        f1 = bank.next_filler()
        f2 = bank.next_filler()
        self.assertIsNotNone(f1)
        self.assertIsNotNone(f2)
        self.assertNotEqual(f1.text, f2.text)

    def test_anti_silence_filler_fires_when_llm_slow_and_cancels_when_fast(self) -> None:
        tts_backend = MockTTSBackend()
        bank = FillerBank()
        bank.preload(tts_backend)
        tts = StreamingTTSSynthesizer(tts_backend)

        # Case A: slow LLM (220 ms) with 60 ms filler threshold -> filler plays FIRST, then answer
        class _SlowTH:
            def handle_turn(self, **kwargs) -> TurnResult:
                time.sleep(0.22)
                cb = kwargs["on_sentence"]
                cb("We Wrocławiu świeci słońce.")
                return TurnResult(route=RouteTarget.GEMINI_GENERAL, backend="gemini", sentences=["We Wrocławiu świeci słońce."])

        emitted_slow: list[SynthesisResult] = []
        w_slow = VoiceWorker(
            wake_stream=_OneShotWakeStream({"zone": "salon", "speaker": "przemek", "text": "Pogoda?"}),  # type: ignore[arg-type]
            turn_handler=_SlowTH(),  # type: ignore[arg-type]
            tts=tts,
            filler_bank=bank,
            filler_delay_s=0.06,
            on_audio=lambda _z, a: emitted_slow.append(a),
        )
        w_slow.process_batch()
        self.assertEqual(w_slow.stats["fillers_played"], 1)
        self.assertEqual(len(emitted_slow), 2)
        self.assertIn(emitted_slow[0].text, bank.phrases)
        self.assertEqual(emitted_slow[1].text, "We Wrocławiu świeci słońce.")

        # Case B: fast LLM (0 ms) with 250 ms filler threshold -> NO filler played
        class _FastTH:
            def handle_turn(self, **kwargs) -> TurnResult:
                cb = kwargs["on_sentence"]
                cb("Zapomniałem ostatnią minutę.")
                return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="system_command", sentences=["Zapomniałem ostatnią minutę."])

        emitted_fast: list[SynthesisResult] = []
        w_fast = VoiceWorker(
            wake_stream=_OneShotWakeStream({"zone": "salon", "speaker": "przemek", "text": "Zapomnij"}),  # type: ignore[arg-type]
            turn_handler=_FastTH(),  # type: ignore[arg-type]
            tts=tts,
            filler_bank=bank,
            filler_delay_s=0.25,
            on_audio=lambda _z, a: emitted_fast.append(a),
        )
        w_fast.process_batch()
        self.assertEqual(w_fast.stats["fillers_played"], 0)
        self.assertEqual(len(emitted_fast), 1)

    def test_sentence_chunker_splits_signal_details_and_voice_worker_sends_to_signal(self) -> None:
        chunker = SentenceChunker(max_sentences=3)
        tokens = [
            "Polecam trzy hotele w Szklarskiej. ",
            "Szczegóły wysłałem na Signal.\n---SIG",
            "NAL---\n1. Hotel A - 400 zł\n2. Hotel B - 520 zł",
        ]
        spoken: list[str] = []
        for t in tokens:
            spoken.extend(chunker.feed(t))
        spoken.extend(chunker.flush())

        self.assertEqual(spoken, ["Polecam trzy hotele w Szklarskiej.", "Szczegóły wysłałem na Signal."])
        self.assertIn("Hotel A", chunker.signal_tail)
        self.assertIn("Hotel B", chunker.signal_tail)

        # Verify VoiceWorker delivers signal_details via SignalConnector and plays chime_confirm for HA
        sent_signals: list[tuple[str, str]] = []

        class _CaptureSignal(SignalConnector):
            def send_message(self, recipient: str, message: str):
                sent_signals.append((recipient, message))
                return {"status": "ok"}

        class _ChimeAndSignalTH:
            def handle_turn(self, **kwargs) -> TurnResult:
                return TurnResult(
                    route=RouteTarget.LOCAL_HA,
                    backend="bocian",
                    sentences=[],
                    chime_confirm=True,
                    signal_details="1. Hotel A\n2. Hotel B",
                )

        audio_out: list[SynthesisResult] = []
        worker = VoiceWorker(
            wake_stream=_OneShotWakeStream({"zone": "salon", "speaker": "przemek", "text": "Zapal światło"}),  # type: ignore[arg-type]
            turn_handler=_ChimeAndSignalTH(),  # type: ignore[arg-type]
            tts=StreamingTTSSynthesizer(MockTTSBackend()),
            person_registry=default_household_registry(),
            signal_connector=_CaptureSignal(),
            on_audio=lambda _z, a: audio_out.append(a),
        )
        worker.process_batch()
        self.assertEqual(worker.stats["chimes_played"], 1)
        self.assertEqual(audio_out[0].model, "chime:confirm")
        self.assertEqual(worker.stats["signal_sent"], 1)
        self.assertIn("Hotel A", sent_signals[0][1])

    def test_ha_mcp_call_and_shopping_list_tool_executor(self) -> None:
        self.assertEqual(len(DEFAULT_HA_TOOLS_SCHEMA), 3)
        shopping_log: list[tuple[str, str, bool]] = []
        ha = HomeAssistantClient(
            safety=build_default_safety_policy(),
            dry_run=True,
            on_shopping_list=lambda a, i, p: shopping_log.append((a, i, p)) or {"status": "ok"},
        )
        ex = ha.as_tool_executor()
        r1 = ex("ha_mcp_call", {"domain": "light", "service": "turn_on", "entity_id": "light.salon"})
        self.assertEqual(r1["status"], "dry_run")
        r2 = ex("update_shopping_list", {"action": "add", "item": "mleko", "private": False})
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(shopping_log, [("add", "mleko", False)])

    def test_resident_only_wake_authorization_blocks_child_and_unknown(self) -> None:
        called = []

        class _SpyTH:
            def handle_turn(self, **kwargs) -> TurnResult:
                called.append(kwargs["requester_id"])
                return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="bocian", sentences=["Ok."])

        reg = default_household_registry()
        for denied_speaker in ("romek", "unknown", "stranger_1"):
            w = VoiceWorker(
                wake_stream=_OneShotWakeStream({"zone": "salon", "speaker": denied_speaker, "text": "Włącz TV"}),  # type: ignore[arg-type]
                turn_handler=_SpyTH(),  # type: ignore[arg-type]
                tts=StreamingTTSSynthesizer(MockTTSBackend()),
                person_registry=reg,
            )
            self.assertEqual(w.process_batch(), [])
            self.assertEqual(w.stats["wake_denied"], 1)
        self.assertEqual(called, [])

    def test_zero_ms_dedup_passthrough_and_gapless_edge_fifo_playback(self) -> None:
        # Single isolated zone 'biuro' bypasses dedup window completely (0 ms wait!)
        dedup = MultiNodeDeduplicator(window_ms=180, passthrough_zones=frozenset({"biuro"}))
        seg = UtteranceSegment("wyse-biuro", "biuro", b"\x01\x00" * 1600, 1000, 1100, 5000.0, 20.0)
        self.assertEqual(dedup.submit(seg), [seg])

        # Gapless FIFO playback on EdgeAudioServer preserves all 3 consecutive sentences in exact order
        played_order: list[bytes] = []
        done_3 = threading.Event()

        def _on_play(_sr: int, pcm: bytes) -> None:
            time.sleep(0.03)  # simulate speaker playback time
            played_order.append(pcm)
            if len(played_order) >= 3:
                done_3.set()

        def _src():
            for _ in range(150):
                yield b"\x00" * CHUNK_BYTES
                time.sleep(0.015)

        edge = EdgeAudioServer(host="127.0.0.1", port=0, node_id="wyse-biuro", zone="biuro", source_factory=_src, on_tts_play=_on_play)
        edge.start()

        class _Noop:
            def publish(self, **_kw):
                return "1-0"

            def publish_refined(self, **_kw):
                return "2-0"

        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-biuro", zone="biuro")],
            transcriber=DualPassTranscriber(fast=MockSTTBackend("m")),
            l1_stream=_Noop(),
        )
        gw.start()
        try:
            deadline = time.time() + 3.0
            while time.time() < deadline and not gw.play_tts("biuro", b"SENT1", sample_rate=22050):
                time.sleep(0.03)
            self.assertTrue(gw.play_tts("biuro", b"SENT2", sample_rate=22050))
            self.assertTrue(gw.play_tts("biuro", b"SENT3", sample_rate=22050))
            self.assertTrue(done_3.wait(timeout=3.0))
            self.assertEqual(played_order, [b"SENT1", b"SENT2", b"SENT3"])
        finally:
            gw.stop()
            edge.stop()


if __name__ == "__main__":
    unittest.main()
