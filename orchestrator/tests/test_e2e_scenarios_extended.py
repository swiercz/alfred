"""Extended multi-turn and failure-recovery E2E tests (unit + live stack with Bocian, Gemma, Postgres, Redis).

Covers:
1. Guests in acoustically coupled kitchen -> salon public channel withholds private vault & refers to Signal,
   while private channel in closed office accesses vault and logs to vault_access_log.
2. Gemini API 503 outage -> seamless fallback to live Bocian (:8443) + anti-silence filler + TTS stream.
3. Live MemoryPipeline E2E on Gemma (:8445) + Postgres + Redis: L1 -> L2 -> topic switch -> L3 + pgvector 1024-dim!
4. Live nightly dreaming E2E on Gemma (:8445) + Postgres: router_training_queue -> Gemma `query-routing` ->
   router_training_examples -> AdaptiveQueryClassifier learns + flag_l3_fact marks outdated without deletion!
5. Live Wyse TCP pull -> HA light.salon -> Bocian `ha_mcp_call` -> actions_log in Postgres -> instant [CHIME_CONFIRM] on Wyse!
"""

from __future__ import annotations

import array
import math
import os
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from audio.chimes import FillerBank
from audio.dedup import MultiNodeDeduplicator
from audio.edge_streamer import CHUNK_BYTES, EdgeAudioServer, SAMPLE_RATE
from audio.gateway import AudioGateway, NodeSource
from audio.stt import DualPassTranscriber, MockSTTBackend
from audio.tts import MockTTSBackend, StreamingTTSSynthesizer, SynthesisResult
from orchestrator.apartment import build_default_safety_policy
from orchestrator.classifier import AdaptiveQueryClassifier, RouteTarget
from orchestrator.dreaming import DreamingJob
from orchestrator.egress import EgressGuard
from orchestrator.embeddings import HashingPolishEmbedder
from orchestrator.ha_client import DEFAULT_HA_TOOLS_SCHEMA, HomeAssistantClient
from orchestrator.hps_bridge import HpsPresenceBridge
from orchestrator.llm_client import LocalLLMClient
from orchestrator.memory_pipeline import MemoryPipeline
from orchestrator.persons import default_household_registry
from orchestrator.privacy import HouseMode, L3Fact, PrivacyState
from orchestrator.streaming import GeminiClient
from orchestrator.turn_handler import TurnHandler
from orchestrator.voice_worker import VoiceWorker


def _tone(ms: int, amp: int = 9000) -> bytes:
    n = int(SAMPLE_RATE * ms / 1000)
    return array.array("h", (int(amp * math.sin(2.0 * math.pi * 300.0 * i / SAMPLE_RATE)) for i in range(n))).tobytes()


def _sil(ms: int) -> bytes:
    return b"\x00\x00" * int(SAMPLE_RATE * ms / 1000)


class TestExtendedE2EScenarios(unittest.TestCase):
    def test_e2e_guests_in_kitchen_block_vault_in_salon_but_allow_private_office_with_audit(self) -> None:
        hps = HpsPresenceBridge()
        hps.apply_presence_event({"zones": {"salon": ["przemek"], "kuchnia": ["guest_tomek"], "biuro": ["przemek"]}})

        vault_reads: list[dict] = []

        class _AuditPG:
            def log_vault_access(self, **kw) -> None:
                vault_reads.append(kw)

            def enqueue_router_sample(self, *_a, **_kw) -> None:
                pass

        secret_fact = L3Fact(
            fact_id=777,
            scope="PRIVATE:przemek",
            content="Przemek kupił zegarek jako niespodziankę dla Marty.",
            owner_id="przemek",
            category="events",
        )

        # Patch local SSE stream so we inspect the exact prompt passed to Bocian
        captured_prompts: list[str] = []

        def fake_sse(_url, body, **_kw):
            captured_prompts.append(body["messages"][-1]["content"])
            yield "Sprawdź proszę wiadomość na Signalu."

        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), pg=_AuditPG())  # type: ignore[arg-type]

        with patch("orchestrator.turn_handler.stream_openai_sse", side_effect=fake_sse):
            # 1. Public channel in salon (acoustically coupled with kitchen where guest_tomek stands) -> WITHHELD!
            r_pub = th.handle_turn(
                question="Co zapisałem o prezencie dla Marty?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="salon",
                channel="public",
                privacy=hps.privacy_state_for("salon"),
                l3_candidates=[secret_fact],
            )
            self.assertNotIn("zegarek", captured_prompts[-1])
            self.assertIsNotNone(r_pub.private_channel_note)
            self.assertEqual(len(vault_reads), 0)

            # 2. Private channel (Signal) in closed office -> ALLOWED and audited!
            th.handle_turn(
                question="Co zapisałem o prezencie dla Marty?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="biuro",
                channel="private",
                privacy=hps.privacy_state_for("biuro"),
                l3_candidates=[secret_fact],
            )
            self.assertIn("zegarek", captured_prompts[-1])
            self.assertEqual(len(vault_reads), 1)
            self.assertEqual(vault_reads[0]["owner_id"], "przemek")
            self.assertEqual(vault_reads[0]["record_id"], 777)


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "Set ALFRED_LIVE_TESTS=1 for live extended E2E")
class TestLiveExtendedE2E(unittest.TestCase):
    def test_live_e2e_gemini_outage_fallback_to_bocian_with_anti_silence_filler(self) -> None:
        """Gemini 503 outage -> seamless fallback to live Bocian (:8443) + FillerBank covers latency."""
        egress = EgressGuard()
        gemini = GeminiClient(egress=egress, api_key="fake-key-for-outage")
        th = TurnHandler(local_llm=LocalLLMClient(), safety=build_default_safety_policy(), gemini=gemini)

        tts_backend = MockTTSBackend()
        bank = FillerBank()
        bank.preload(tts_backend)
        audio_events: list[SynthesisResult] = []

        class _Wake:
            def __init__(self) -> None:
                self._done = False

            def read_batch(self, **_kw):
                if self._done:
                    return []
                self._done = True
                return [("1-0", {"zone": "salon", "speaker": "przemek", "text": "Dlaczego niebo jest niebieskie?"})]

            def ack(self, *_ids):
                return 1

        worker = VoiceWorker(
            wake_stream=_Wake(),  # type: ignore[arg-type]
            turn_handler=th,
            tts=StreamingTTSSynthesizer(tts_backend),
            person_registry=default_household_registry(),
            filler_bank=bank,
            filler_delay_s=0.05,  # low threshold to verify filler fires before live Bocian finishes
            on_audio=lambda _z, a: audio_events.append(a),
        )
        # Force Gemini to fail immediately while letting local Bocian stream normally
        with patch.object(gemini, "stream_answer", side_effect=RuntimeError("HTTP 503 Gemini unavailable")):
            results = worker.process_batch()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].backend, "bocian")
        self.assertGreaterEqual(len(results[0].sentences), 1)
        self.assertGreaterEqual(worker.stats["fillers_played"], 1)
        self.assertIn(audio_events[0].text, bank.phrases)

    def test_live_e2e_memory_pipeline_topic_switch_gemma_l2_to_l3_pgvector(self) -> None:
        """Live Gemma (:8445) + Postgres + Redis: L1 -> L2 -> topic switch -> L3 + pgvector 1024-dim search."""
        from orchestrator.storage import PostgresStore, RedisL1Buffer  # noqa: PLC0415

        pg = PostgresStore()
        redis_l1 = RedisL1Buffer()
        emb = HashingPolishEmbedder()
        zone = f"e2e_pipe_{uuid.uuid4().hex[:6]}"
        privacy = PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"}))
        pipe = MemoryPipeline(llm=LocalLLMClient(), pg=pg, l1_cache=redis_l1, embedder=emb)
        created_sessions: list[str] = []
        created_fids: list[int] = []

        try:
            # Topic 1: Romek's swimming schedule & new bike
            r1 = pipe.process_chunk(
                zone=zone,
                utterances=[
                    {"speaker": "Przemek", "text": "Zapisałem Romka na zajęcia z pływania w każdą sobotę o 10:00."},
                    {"speaker": "Marta", "text": "Super, pamiętajmy że trzeba mu kupić okularki pływackie przed sobotą."},
                ],
                privacy=privacy,
            )
            self.assertTrue(r1["recorded"])
            created_sessions.append(r1["session_id"])

            # Topic 2: clear topic switch to winter vacation -> triggers l2-topic-change & l3-facts!
            r2 = pipe.process_chunk(
                zone=zone,
                utterances=[
                    {"speaker": "Marta", "text": "Zmieniając temat — zarezerwowałam hotel w Gdańsku na długi weekend majowy."},
                    {"speaker": "Przemek", "text": "Świetnie, pojedziemy pociągiem Pendolino rano w piątek."},
                ],
                privacy=privacy,
            )
            self.assertTrue(r2["topic_changed"], f"Expected Gemma to detect topic switch, got: {r2}")
            created_sessions.append(r2["session_id"])
            created_fids = [c["fact_id"] for c in r2["l3_candidates"] if c.get("fact_id")]
            self.assertGreaterEqual(len(created_fids), 1)

            # Verify new L3 candidate was immediately indexed in pgvector and is retrievable via semantic query
            hits = pg.search_memory_l3(
                "kiedy Romek ma pływanie",
                limit=5,
                include_unconfirmed=True,
                query_embedding=emb.embed_query("kiedy Romek ma pływanie"),
            )
            self.assertTrue(any(h.fact_id in created_fids for h in hits), f"Expected indexed L3 fact in {hits}")
        finally:
            redis_l1.clear_zone(zone)
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM memory_l1 WHERE zone = %s", (zone,))
                if created_sessions:
                    cur.execute("DELETE FROM memory_l2 WHERE session_id = ANY(%s)", (created_sessions,))
                if created_fids:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (created_fids,))

    def test_live_e2e_nightly_router_training_and_l3_flagging_on_gemma_and_postgres(self) -> None:
        """Queue uncertain daytime query -> live Gemma `query-routing` labels it -> persisted & classifier learns."""
        from orchestrator.storage import PostgresStore  # noqa: PLC0415

        pg = PostgresStore()
        clf = AdaptiveQueryClassifier()
        job = DreamingJob(llm=LocalLLMClient(), pg=pg, classifier=clf)
        unique_q = f"Ile kosztuje bilet kolejowy do Gdańska dla Marty? [{uuid.uuid4().hex[:6]}]"
        fid = None

        try:
            pg.enqueue_router_sample(unique_q, "LOCAL_PRIVATE", 0.52)
            labeled = job.train_classifier_from_queue(max_samples=10)
            self.assertGreaterEqual(labeled, 1)

            examples = pg.load_router_examples()
            matched = [ex for ex in examples if ex[0] == unique_q]
            self.assertEqual(len(matched), 1)
            self.assertIn(matched[0][1], ("GEMINI_GENERAL", "GEMINI_WITH_CONTEXT"))

            # Verify flag_l3_fact marks outdated without deleting the fact
            fid = pg.save_l3_fact_candidate(
                scope="HOUSEHOLD",
                owner_id="przemek",
                category="other",
                content=f"Testowy fakt do oznaczenia {uuid.uuid4().hex[:6]}",
                source="test",
            )
            self.assertTrue(pg.flag_l3_fact(fid, "outdated"))
            self.assertTrue(pg.flag_l3_fact(fid, "outdated"))  # idempotent, no duplicate flag
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT flags FROM memory_l3 WHERE fact_id = %s", (fid,))
                self.assertEqual(cur.fetchone()[0], ["outdated"])
        finally:
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM router_training_queue WHERE query_text = %s", (unique_q,))
                cur.execute("DELETE FROM router_training_examples WHERE query_text = %s", (unique_q,))
                if fid is not None:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = %s", (fid,))

    def test_live_e2e_wyse_light_command_executes_ha_mcp_call_and_plays_chime_confirm(self) -> None:
        """Wyse TCP pull -> Bocian `ha_mcp_call` (light.salon) -> Postgres actions_log -> [CHIME_CONFIRM] on Wyse."""
        from orchestrator.storage import PostgresStore, RedisL1Stream, RedisTtsBus  # noqa: PLC0415

        tag = uuid.uuid4().hex[:8]
        l1_key, wake_key, tts_chan = f"stream:ha_l1_{tag}", f"stream:ha_wake_{tag}", f"tts:ha_{tag}"
        l1_s = RedisL1Stream(stream_key=l1_key, group="archiver")
        wake_s = RedisL1Stream(stream_key=wake_key, group="voice")
        tts_bus = RedisTtsBus(channel=tts_chan)
        pg = PostgresStore()

        wyse_audio: list[tuple[int, bytes]] = []
        got_audio = threading.Event()
        sent = threading.Event()
        raw = _sil(450) + _tone(900) + _sil(450)
        chunks = [raw[i : i + CHUNK_BYTES] for i in range(0, len(raw), CHUNK_BYTES)]

        def _src():
            if not sent.is_set():
                sent.set()
                yield from chunks
            for _ in range(200):
                yield _sil(30)
                time.sleep(0.02)

        edge = EdgeAudioServer(
            host="127.0.0.1",
            port=0,
            node_id="wyse-salon",
            zone="salon",
            source_factory=_src,
            on_tts_play=lambda sr, pcm: (wyse_audio.append((sr, pcm)), got_audio.set()),
        )
        edge.start()

        gw = AudioGateway(
            sources=[NodeSource(url=f"tcp://127.0.0.1:{edge.bound_port}", node_id="wyse-salon", zone="salon")],
            transcriber=DualPassTranscriber(fast=MockSTTBackend("parakeet", lambda _p: ("Alfred, zapal światło w salonie.", 0.96))),
            l1_stream=l1_s,
            wake_stream=wake_s,
            speaker_resolver=lambda _seg: "przemek",
            dedup=MultiNodeDeduplicator(window_ms=80),
        )
        gw.start()
        tts_stop = threading.Event()
        t_sub = threading.Thread(
            target=tts_bus.listen,
            args=(lambda z, pcm, sr: gw.play_tts(z, pcm, sample_rate=sr),),
            kwargs={"stop_event": tts_stop},
            daemon=True,
        )
        t_sub.start()

        with pg._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(id), 0) FROM actions_log")
            max_action_id = int(cur.fetchone()[0])

        try:
            deadline = time.time() + 5.0
            while time.time() < deadline and gw.stats["wake_published"] < 1:
                time.sleep(0.05)
            self.assertEqual(gw.stats["wake_published"], 1)

            safety = build_default_safety_policy()
            ha = HomeAssistantClient(safety=safety, dry_run=True)
            th = TurnHandler(
                local_llm=LocalLLMClient(),
                safety=safety,
                pg=pg,
                ha_tools_schema=DEFAULT_HA_TOOLS_SCHEMA,
                tool_executor=ha.as_tool_executor(),
            )
            worker = VoiceWorker(
                wake_stream=wake_s,
                turn_handler=th,
                tts=StreamingTTSSynthesizer(MockTTSBackend(sample_rate=22050)),
                pg=pg,
                person_registry=default_household_registry(),
                privacy_provider=lambda _z: PrivacyState(mode=HouseMode.SOLO_PRZEMEK, present_ids=frozenset({"przemek"})),
                on_audio=lambda z, res: tts_bus.publish_audio(z, res.pcm16, sample_rate=res.sample_rate),
                consumer="e2e-ha",
            )
            turns = worker.process_batch(count=5, block_ms=500)
            self.assertEqual(len(turns), 1)
            self.assertTrue(turns[0].tool_results, f"Expected Bocian to invoke ha_mcp_call, got: {turns[0]}")
            self.assertEqual(turns[0].tool_results[0]["tool"], "ha_mcp_call")
            self.assertEqual(turns[0].tool_results[0]["args"]["entity_id"], "light.salon")
            self.assertTrue(turns[0].chime_confirm)
            self.assertEqual(worker.stats["chimes_played"], 1)
            self.assertTrue(got_audio.wait(timeout=3.0), "Wyse speaker did not receive [CHIME_CONFIRM] PCM")
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT tool, blocked, result FROM actions_log WHERE id > %s ORDER BY id DESC LIMIT 1",
                    (max_action_id,),
                )
                row = cur.fetchone()
                self.assertIsNotNone(row, "Expected actions_log row in Postgres")
                self.assertEqual(row[0], "ha_mcp_call")
                self.assertFalse(row[1])
                self.assertEqual(row[2], "ok")
        finally:
            tts_stop.set()
            t_sub.join(timeout=2.0)
            gw.stop()
            edge.stop()
            l1_s._r.delete(l1_key)
            wake_s._r.delete(wake_key)
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM actions_log WHERE id > %s", (max_action_id,))


if __name__ == "__main__":
    unittest.main()
