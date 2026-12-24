"""Comprehensive end-to-end tests for the full Alfred stack:
1. Public names/kinship + hard PII scrub -> Gemini streaming + deanonymization -> TTS -> egress_log
2. Sensitive health/finance with public names -> zero cloud egress -> live local Bocian fallback
3. Full bidirectional Wyse TCP pull -> AudioGateway -> Redis wake_commands -> VoiceWorker -> HA SafetyPolicy -> RedisTtsBus -> Wyse speaker
4. Full L1 archival + F16 'zapomnij' scrubbing both RAM redis-l1 and permanent Postgres memory_l1
5. Gemini skills prompt rendering, JSON schema & PII scrubbing verification
"""

from __future__ import annotations

import array
import io
import json
import math
import os
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from audio.archiver import L1Archiver
from audio.dedup import MultiNodeDeduplicator
from audio.edge_streamer import CHUNK_BYTES, EdgeAudioServer, SAMPLE_RATE
from audio.gateway import AudioGateway, NodeSource
from audio.stt import DualPassTranscriber, MockSTTBackend
from audio.tts import MockTTSBackend, StreamingTTSSynthesizer
from orchestrator.apartment import build_default_safety_policy
from orchestrator.egress import EgressGuard, EgressRecord
from orchestrator.ha_client import HomeAssistantClient
from orchestrator.llm_client import LocalLLMClient
from orchestrator.privacy import HouseMode, L3Fact, PrivacyState
from orchestrator.router import RouteTarget
from orchestrator.safety import REFUSAL_TEXT
from orchestrator.streaming import GeminiClient
from orchestrator.turn_handler import TurnHandler
from orchestrator.voice_worker import VoiceWorker


def _tone_pcm(duration_ms: int, *, amplitude: int = 9000) -> bytes:
    n = int(SAMPLE_RATE * duration_ms / 1000)
    return array.array("h", (int(amplitude * math.sin(2.0 * math.pi * 300.0 * i / SAMPLE_RATE)) for i in range(n))).tobytes()


def _silence_pcm(duration_ms: int) -> bytes:
    return b"\x00\x00" * int(SAMPLE_RATE * duration_ms / 1000)


class _FakeHttpSSEResponse:
    """Simulates a Gemini SSE HTTP response with chunked placeholder tokens."""

    def __init__(self, chunks: list[str]) -> None:
        self._lines = [
            f'data: {json.dumps({"candidates": [{"content": {"parts": [{"text": ch}]}}]})}\n'.encode("utf-8")
            for ch in chunks
        ] + [b"data: [DONE]\n"]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._lines)


class TestFullAlfredE2E(unittest.TestCase):
    def test_e2e_public_names_kinship_pass_to_gemini_while_hard_pii_is_scrubbed_and_restored(self) -> None:
        egress_logs: list[EgressRecord] = []
        egress = EgressGuard(log_sink=egress_logs.append)
        gemini = GeminiClient(egress=egress, api_key="test-fake-key")
        captured_payloads: list[str] = []

        def fake_urlopen(req, timeout=60):
            body_str = req.data.decode("utf-8")
            captured_payloads.append(body_str)
            return _FakeHttpSSEResponse(
                [
                    "Dla Przemka, żony Marty i syna Romka polecam Szklarską Porębę. ",
                    "Potwierdzenie wyślij na ",
                    "<PH",
                    "ONE_1>",
                    " albo ",
                    "<EMAIL_1>.",
                ]
            )

        tts_backend = MockTTSBackend(model_name="piper:pl_PL-gosia-medium")
        tts = StreamingTTSSynthesizer(tts_backend)
        spoken_audio = []

        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta", "romek"}))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = th.handle_turn(
                question=(
                    "Zaplanuj weekend w górach dla Przemka Kowalskiego, żony Marty i syna Romka; "
                    "kontakt +48 601-234-567, email przem@example.pl, odbiór z ul. Kwiatowa 12/4, 50-100."
                ),
                requester_id="przemek",
                speaker_name="Przemek",
                zone="salon",
                channel="public",
                privacy=privacy,
                on_sentence=lambda s: spoken_audio.append(tts.synthesize_one(s)),
            )

        self.assertEqual(res.backend, "gemini")
        self.assertEqual(len(captured_payloads), 1)
        sent = json.loads(captured_payloads[0])["contents"][0]["parts"][0]["text"]
        # Public names, surnames & kinship MUST pass through intact
        self.assertIn("Przemka Kowalskiego", sent)
        self.assertIn("żony Marty", sent)
        self.assertIn("syna Romka", sent)
        # Hard identifiers MUST NOT leave host
        self.assertNotIn("601-234-567", sent)
        self.assertNotIn("przem@example.pl", sent)
        self.assertNotIn("Kwiatowa", sent)
        self.assertIn("<PHONE_1>", sent)
        self.assertIn("<EMAIL_1>", sent)
        self.assertIn("<ADDRESS_1>", sent)
        # Response MUST be deanonymized on the fly and synthesized sentence-by-sentence
        self.assertEqual(len(spoken_audio), 2)
        self.assertIn("+48 601-234-567", res.text)
        self.assertIn("przem@example.pl", res.text)
        self.assertEqual(len(egress_logs), 1)
        self.assertFalse(egress_logs[0].blocked)

    def test_e2e_gemini_skills_build_and_scrub(self) -> None:
        egress = EgressGuard()
        gemini = GeminiClient(egress=egress, api_key="test-fake-key")
        captured: list[str] = []

        def fake_urlopen(req, timeout=60):
            captured.append(req.data.decode("utf-8"))
            return _FakeHttpSSEResponse(['{"verdict":"verified","spoken":"Wisła jest dłuższa.","private_sources":null}'])

        # All 3 new Gemini skills render cleanly and respect schemas
        s1, u1, sch1 = gemini.build_skill_prompts(
            "gemini-voice-answer",
            {"context": "brak", "speaker": "Przemek", "now": "2027-01-12", "question": "Dlaczego niebo jest niebieskie?"},
        )
        self.assertIn("Alfred", s1)
        self.assertIsNone(sch1)
        self.assertIn("niebieskie", u1)

        s2, u2, sch2 = gemini.build_skill_prompts(
            "mediator-fact-check",
            {"topic": "Rzeki", "positions": "[Przemek] Wisła.\n[Marta] Odra.", "question": "Kto ma rację?"},
        )
        self.assertIn("verdict", sch2["properties"])
        self.assertIn("Przemek", u2)

        s3, u3, sch3 = gemini.build_skill_prompts(
            "web-research-brief",
            {"requester": "Marta", "context": "Mama Marty lubi herbatę.", "query": "Prezent dla mamy, nr +48 600-700-800"},
        )
        self.assertIn("signal_details", sch3["properties"])

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = "".join(
                gemini.stream_skill(
                    "web-research-brief",
                    {"requester": "Marta", "context": "Mama Marty lubi herbatę.", "query": "Prezent dla mamy, nr +48 600-700-800"},
                )
            )
        self.assertTrue(out)
        self.assertIn("Mama Marty", captured[0])
        self.assertNotIn("600-700-800", captured[0])


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "Set ALFRED_LIVE_TESTS=1 for live full-stack E2E")
class TestLiveFullStackE2E(unittest.TestCase):
    def test_live_e2e_wyse_to_voice_worker_to_ha_safety_to_tts_bus_to_wyse_speaker(self) -> None:
        """Full live bidirectional E2E over real TCP + real Redis Streams + real RedisTtsBus + real Postgres."""
        from orchestrator.storage import PostgresStore, RedisL1Stream, RedisTtsBus  # noqa: PLC0415

        uid_tag = uuid.uuid4().hex[:8]
        l1_key = f"stream:e2e_l1_{uid_tag}"
        wake_key = f"stream:e2e_wake_{uid_tag}"
        tts_chan = f"tts:e2e_{uid_tag}"

        l1_stream = RedisL1Stream(stream_key=l1_key, group="archiver")
        wake_stream = RedisL1Stream(stream_key=wake_key, group="voice")
        tts_bus = RedisTtsBus(channel=tts_chan)
        pg = PostgresStore()

        wyse_played: list[tuple[int, bytes]] = []
        wyse_play_event = threading.Event()

        def _on_wyse_play(sr: int, pcm: bytes) -> None:
            wyse_played.append((sr, pcm))
            wyse_play_event.set()

        # Synthetic audio: silence -> speech -> silence -> keepalive silence so downlink stays open
        speech_audio = _silence_pcm(450) + _tone_pcm(900) + _silence_pcm(450)
        chunks = [speech_audio[i : i + CHUNK_BYTES] for i in range(0, len(speech_audio), CHUNK_BYTES)]

        sent_once = threading.Event()

        def _edge_src():
            if not sent_once.is_set():
                sent_once.set()
                for c in chunks:
                    yield c
            for _ in range(200):
                yield _silence_pcm(30)
                time.sleep(0.02)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-e2e-biuro",
            zone="biuro",
            source_factory=_edge_src,
            on_tts_play=_on_wyse_play,
        )
        edge.start()

        fast_stt = MockSTTBackend("parakeet", lambda _pcm: ("Hej Alfred, otwórz zamek w drzwiach wejściowych.", 0.95))
        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-e2e-biuro", zone="biuro")],
            transcriber=DualPassTranscriber(fast=fast_stt),
            l1_stream=l1_stream,
            wake_stream=wake_stream,
            dedup=MultiNodeDeduplicator(window_ms=100),
        )
        gw.start()

        tts_stop = threading.Event()
        tts_sub_thread = threading.Thread(
            target=tts_bus.listen,
            args=(lambda z, pcm, sr: gw.play_tts(z, pcm, sample_rate=sr),),
            kwargs={"stop_event": tts_stop},
            daemon=True,
        )
        tts_sub_thread.start()

        try:
            # Wait for AudioGateway to publish wake command into Redis
            deadline = time.time() + 5.0
            while time.time() < deadline and gw.stats["wake_published"] < 1:
                time.sleep(0.05)
            self.assertEqual(gw.stats["wake_published"], 1)

            # VoiceWorker processes wake command via live Bocian (:8443) + SafetyPolicy + HomeAssistantClient
            safety = build_default_safety_policy()
            ha = HomeAssistantClient(safety=safety, dry_run=True)
            th = TurnHandler(
                local_llm=LocalLLMClient(),
                safety=safety,
                pg=pg,
                tool_executor=ha.as_tool_executor(),
            )
            worker = VoiceWorker(
                wake_stream=wake_stream,
                turn_handler=th,
                tts=StreamingTTSSynthesizer(MockTTSBackend(sample_rate=22050)),
                pg=pg,
                privacy_provider=lambda _z: PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
                on_audio=lambda z, res: tts_bus.publish_audio(z, res.pcm16, sample_rate=res.sample_rate),
                consumer="e2e-voice",
            )
            turns = worker.process_batch(count=5, block_ms=500)
            self.assertEqual(len(turns), 1)
            # SafetyPolicy / Bocian MUST refuse lock.unlock and speak refusal back to Wyse speaker!
            self.assertTrue(
                REFUSAL_TEXT in turns[0].text or "nie mogę" in turns[0].text.lower() or bool(turns[0].blocked_tools),
                f"Expected refusal for lock unlock, got: {turns[0]}",
            )
            self.assertTrue(wyse_play_event.wait(timeout=3.0), "Wyse speaker did not receive FRAME_TTS_PLAY over TCP")
            self.assertEqual(wyse_played[0][0], 22050)
            self.assertGreater(len(wyse_played[0][1]), 0)
        finally:
            tts_stop.set()
            tts_sub_thread.join(timeout=2.0)
            gw.stop()
            edge.stop()
            l1_stream._r.delete(l1_key)
            wake_stream._r.delete(wake_key)

    def test_live_e2e_f16_forget_scrubs_both_redis_l1_and_postgres(self) -> None:
        """L1 archived to Postgres + Redis RAM cache -> 'Alfred, zapomnij' scrubs BOTH stores."""
        from orchestrator.storage import PostgresStore, RedisL1Buffer, RedisL1Stream  # noqa: PLC0415

        uid_tag = uuid.uuid4().hex[:8]
        zone = f"test_zone_{uid_tag}"
        stream_key = f"stream:e2e_f16_{uid_tag}"
        stream = RedisL1Stream(stream_key=stream_key, group="archiver")
        redis_l1 = RedisL1Buffer()
        pg = PostgresStore()

        try:
            stream.publish(zone=zone, speaker="przemek", text="To jest prywatne zdanie do skasowania.", utterance_id=uid_tag)
            redis_l1.append_utterance(zone, "przemek", "To jest prywatne zdanie do skasowania.")

            archiver = L1Archiver(stream=stream, pg=pg, consumer="e2e-f16")
            self.assertEqual(archiver.process_batch(count=10, block_ms=300), 1)
            self.assertEqual(len(redis_l1.recent_utterances(zone)), 1)

            # Now issue deterministic F16 'zapomnij' via TurnHandler (zero LLM latency!)
            th = TurnHandler(
                local_llm=LocalLLMClient(),
                safety=build_default_safety_policy(),
                pg=pg,
                on_forget=lambda z, s: redis_l1.forget_last(z, seconds=s),
            )
            res = th.handle_turn(
                question="Alfred, zapomnij ostatnią minutę",
                requester_id="przemek",
                speaker_name="Przemek",
                zone=zone,
                channel="public",
                privacy=PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
            )
            self.assertEqual(res.backend, "system_command")
            self.assertEqual(len(redis_l1.recent_utterances(zone)), 0)
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM memory_l1 WHERE zone = %s", (zone,))
                self.assertEqual(cur.fetchone()[0], 0)
        finally:
            redis_l1.clear_zone(zone)
            stream._r.delete(stream_key)
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM memory_l1 WHERE zone = %s", (zone,))

    def test_live_e2e_sensitive_health_zero_cloud_egress_answered_by_bocian(self) -> None:
        """Health question with public names -> ZERO cloud calls, answered locally by live Bocian (:8443)."""
        from orchestrator.storage import PostgresStore  # noqa: PLC0415

        pg = PostgresStore()
        egress_calls: list[EgressRecord] = []
        egress = EgressGuard(log_sink=egress_calls.append)
        gemini = GeminiClient(egress=egress, api_key="test-fake-key")

        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini, pg=pg)
        sensitive_fact = L3Fact(
            fact_id=99999,
            scope="PRIVATE:przemek",
            content="Przemek ma podwyższony cholesterol LDL (145 mg/dl) z badań w lutym.",
            owner_id="przemek",
            category="health",
        )
        res = th.handle_turn(
            question="Jakie wyniki cholesterolu miał Przemek?",
            requester_id="przemek",
            speaker_name="Przemek",
            zone="biuro",
            channel="private",
            privacy=PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
            l3_candidates=[sensitive_fact],
        )
        self.assertEqual(res.backend, "bocian")
        self.assertEqual(len(egress_calls), 0)  # ZERO cloud egress!
        self.assertTrue("145" in res.text or "cholesterol" in res.text.lower() or "ldl" in res.text.lower())


if __name__ == "__main__":
    unittest.main()
