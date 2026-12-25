"""Regression tests for production hardening fixes (DESIGN.md v2.101):
1. SentenceChunker Polish abbreviations & date ordinals (dr., ul., godz., 7. stycznia)
2. PostgresStore._tx() connection cleanup (no leaked TCP connections)
3. MemoryPipeline.process_chunk() REMOTE_AUDIENCE ~60s scrub + recent_lines cap
4. DreamingJob Fail-Safe Private on secret_cue, dedup, 90-day batching, error auditing
5. VoiceWorker Polish now_label & presence_label injection
6. HpsPresenceBridge -> RedisPrivacyStore cross-process private-mode sync
7. CalendarConnector per-feed error isolation
8. Live PostgresStore.recent_l2_summaries newest-first-then-chronological ordering + RedisPrivacyStore
"""

from __future__ import annotations

import json
import os
import unittest
import uuid
from unittest import mock

from orchestrator.connectors import CalendarConnector
from orchestrator.dreaming import DreamingJob
from orchestrator.hps_bridge import HpsPresenceBridge
from orchestrator.memory_pipeline import MAX_SESSION_RECENT_LINES, MemoryPipeline
from orchestrator.persons import default_household_registry
from orchestrator.privacy import CallSignals, HouseMode, L3Fact, PrivacyState, PresentPerson, resolve_privacy_state
from orchestrator.storage import PostgresStore, RedisPrivacyStore
from orchestrator.streaming import SentenceChunker
from orchestrator.turn_handler import TurnResult
from orchestrator.router import RouteTarget
from orchestrator.voice_worker import VoiceWorker


class TestProductionHardening(unittest.TestCase):
    def test_sentence_chunker_preserves_polish_abbreviations_and_dates(self) -> None:
        text = (
            "Romek ma wizytę u dr. Kaczmarka przy ul. Hallera 7. stycznia o godz. 16:30. "
            "Zabierz np. skierowanie i wyniki badań. Wszystko jasne?"
        )
        # Feed token-by-token (3-char deltas) to exercise real SSE streaming boundaries
        chunker = SentenceChunker(max_sentences=3)
        emitted: list[str] = []
        for i in range(0, len(text), 3):
            emitted.extend(chunker.feed(text[i : i + 3]))
        emitted.extend(chunker.flush())

        self.assertEqual(len(emitted), 3, f"Unexpected splits: {emitted}")
        self.assertIn("dr. Kaczmarka", emitted[0])
        self.assertIn("ul. Hallera", emitted[0])
        self.assertIn("7. stycznia", emitted[0])
        self.assertIn("godz. 16:30.", emitted[0])
        self.assertIn("np. skierowanie", emitted[1])
        self.assertEqual(emitted[2], "Wszystko jasne?")
        self.assertFalse(chunker.has_more)

    def test_postgres_store_tx_always_closes_connection(self) -> None:
        fake_conn = mock.MagicMock()
        fake_cur = mock.MagicMock()
        fake_conn.__enter__.return_value = fake_conn
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur

        pg = PostgresStore(dsn="postgresql://unused")
        pg._connect = lambda: fake_conn  # type: ignore[method-assign]

        with pg._tx() as cur:
            self.assertIs(cur, fake_cur)
        fake_conn.close.assert_called_once()

        fake_conn.reset_mock()
        with self.assertRaises(RuntimeError):
            with pg._tx():
                raise RuntimeError("boom")
        fake_conn.close.assert_called_once()

    def test_memory_pipeline_process_chunk_scrubs_on_remote_audience_and_caps_lines(self) -> None:
        scrubbed: list[tuple[str, str, int]] = []

        class _FakeCache:
            def append_utterance(self, *a, **kw): pass
            def forget_last(self, zone: str, *, seconds: int = 60):
                scrubbed.append(("redis", zone, seconds))
                return 1

        class _FakePG:
            def save_l1_utterance(self, **_kw): return 1
            def delete_l1_recent(self, zone: str, *, seconds: int = 60):
                scrubbed.append(("pg", zone, seconds))
                return 1

        pipe = MemoryPipeline(llm=mock.MagicMock(), pg=_FakePG(), l1_cache=_FakeCache())  # type: ignore[arg-type]

        # 1. REMOTE_AUDIENCE triggers 60s scrub even in process_chunk()
        remote_priv = resolve_privacy_state(
            [PresentPerson("przemek", "owner")],
            call_signals=CallSignals(one_sided_speech=True),
        )
        res = pipe.process_chunk(
            zone="biuro",
            utterances=[{"speaker": "przemek", "text": "Poufna rozmowa przez Teams"}],
            privacy=remote_priv,
        )
        self.assertFalse(res["recorded"])
        self.assertIn(("redis", "biuro", 60), scrubbed)
        self.assertIn(("pg", "biuro", 60), scrubbed)

        # 2. recent_lines capped cleanly at MAX_SESSION_RECENT_LINES
        ok_priv = resolve_privacy_state([PresentPerson("przemek", "owner")])
        for idx in range(MAX_SESSION_RECENT_LINES + 25):
            pipe.ingest_utterance(zone="salon", speaker="przemek", text=f"Zdanie {idx}", privacy=ok_priv, persist_l1=False)
        self.assertEqual(len(pipe.sessions["salon"].recent_lines), MAX_SESSION_RECENT_LINES)
        self.assertIn(f"Zdanie {MAX_SESSION_RECENT_LINES + 24}", pipe.sessions["salon"].recent_lines[-1])

    def test_dreaming_enforces_fail_safe_private_dedups_and_batches_weekly(self) -> None:
        calls: list[dict] = []

        class _FakeLLM:
            def run_skill(self, skill_name: str, inputs: dict):
                calls.append({"skill": skill_name, "inputs": dict(inputs)})
                if len(calls) == 1:
                    payload = {
                        "new_facts": [
                            {
                                "content": "Przemek planuje prezent niespodziankę dla Marty.",
                                "about": "przemek",
                                "category": "personal",
                                "scope": "HOUSEHOLD",
                                "secret_cue": "nie mów Marcie",
                            },
                            {
                                "content": "Romek chodzi na basen w soboty.",
                                "about": "Romek",
                                "category": "schedule",
                                "scope": "HOUSEHOLD",
                                "secret_cue": None,
                            },
                        ],
                        "updates": [],
                        "entity_merges": [],
                        "relations": [],
                    }
                else:
                    # Repeat the same fact in batch 2 -> must be deduplicated!
                    payload = {
                        "new_facts": [
                            {
                                "content": "Romek chodzi na basen w soboty",
                                "about": "Romek",
                                "category": "schedule",
                                "scope": "HOUSEHOLD",
                                "secret_cue": None,
                            }
                        ],
                        "updates": [],
                        "entity_merges": [],
                        "relations": [],
                    }
                return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}

        saved_facts: list[dict] = []
        jobs: list[dict] = []

        class _FakePG:
            def recent_l2_summaries(self, *, days: int = 90, limit: int = 400):
                return [
                    {"updated_at": f"2026-12-0{i}T10:00:00", "zone": "salon", "topic": f"T{i}", "summary": f"S{i}"}
                    for i in range(1, 6)
                ]
            def recent_l3_facts(self, *, days: int = 90, limit: int = 300):
                return []
            def list_kg_entities(self, *, limit: int = 200):
                return []
            def save_l3_fact_candidate(self, **kw) -> int:
                saved_facts.append(kw)
                return len(saved_facts)
            def set_l3_embedding(self, fid: int, vec: list[float]) -> None:
                pass
            def record_kb_job(self, **kw) -> int:
                jobs.append(kw)
                return len(jobs)

        job = DreamingJob(llm=_FakeLLM(), pg=_FakePG())  # type: ignore[arg-type]
        stats = job.run_weekly_deep(lookback_days=90, batch_size=2)
        self.assertEqual(stats["batches"], 3)
        self.assertEqual(len(calls), 3)
        # Only 2 unique facts saved (duplicate in batch 2/3 skipped)
        self.assertEqual(stats["new_facts"], 2)
        # Secret fact forced to PRIVATE:przemek despite LLM returning HOUSEHOLD
        secret_fact = next(f for f in saved_facts if "niespodziankę" in f["content"])
        self.assertEqual(secret_fact["scope"], "PRIVATE:przemek")
        self.assertEqual(jobs[-1]["status"], "done")

    def test_voice_worker_injects_polish_now_and_presence_labels(self) -> None:
        captured: dict[str, object] = {}

        class _FakeTurnHandler:
            def handle_turn(self, **kw):
                captured.update(kw)
                return TurnResult(route=RouteTarget.LOCAL_PRIVATE, backend="bocian", sentences=["Gotowe."])

        class _FakeTTS:
            def synthesize_one(self, _s, *, strict_local=False):
                return None

        vw = VoiceWorker(
            wake_stream=mock.MagicMock(),
            turn_handler=_FakeTurnHandler(),  # type: ignore[arg-type]
            tts=_FakeTTS(),  # type: ignore[arg-type]
            person_registry=default_household_registry(),
            privacy_provider=lambda _z: PrivacyState(
                mode=HouseMode.FAMILY,
                present_ids=frozenset({"przemek", "marta"}),
            ),
        )
        vw.handle_wake_event({"zone": "salon", "speaker": "przemek", "text": "Która godzina?"})
        self.assertTrue(str(captured["now_label"]).strip())
        self.assertRegex(str(captured["now_label"]), r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$")
        self.assertIn("Przemek", str(captured["presence_label"]))
        self.assertIn("Marta", str(captured["presence_label"]))
        self.assertIn("salon", str(captured["presence_label"]))

    def test_hps_private_mode_callback_and_calendar_error_isolation(self) -> None:
        events: list[tuple[str, bool]] = []
        hps = HpsPresenceBridge(on_private_change=lambda z, en: events.append((z, en)))
        hps.set_private_mode("sypialnia", True)
        hps.set_private_mode("sypialnia", False)
        self.assertEqual(events, [("sypialnia", True), ("sypialnia", False)])

        good_ics = (
            "BEGIN:VCALENDAR\nBEGIN:VEVENT\n"
            "DTSTART:20261226T100000\nSUMMARY:Basen z Romkiem\n"
            "END:VEVENT\nEND:VCALENDAR\n"
        )
        import datetime as dt

        def _fake_urlopen(url, timeout=15):
            if "broken" in url:
                raise OSError("timeout")
            cm = mock.MagicMock()
            cm.__enter__.return_value.read.return_value = good_ics.encode("utf-8")
            return cm

        conn = CalendarConnector(ics_urls=("http://broken.local/a.ics", "http://good.local/b.ics"))
        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            evs = conn.upcoming_events(days=3, now=dt.datetime(2026, 12, 25, 12, 0))
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].summary, "Basen z Romkiem")


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "Set ALFRED_LIVE_TESTS=1 for live Redis/PG hardening tests")
class TestLiveHardeningRedisPostgres(unittest.TestCase):
    def test_live_redis_privacy_store_and_newest_l2_ordering(self) -> None:
        zone = f"test_zone_{uuid.uuid4().hex[:6]}"
        store = RedisPrivacyStore()
        try:
            self.assertFalse(store.is_private(zone))
            store.set_private(zone, True)
            self.assertTrue(store.is_private(zone))
            self.assertIn(zone, store.list_private_zones())
            store.set_private(zone, False)
            self.assertFalse(store.is_private(zone))
        finally:
            store.set_private(zone, False)

        # Verify recent_l2_summaries(limit=2) returns the 2 NEWEST rows in chronological ASC order
        pg = PostgresStore()
        prefix = f"l2_ord_{uuid.uuid4().hex[:6]}"
        ids = [f"{prefix}_1", f"{prefix}_2", f"{prefix}_3"]
        try:
            for idx, sid in enumerate(ids, start=1):
                pg.upsert_l2_state(session_id=sid, zone="salon", state={"topic": f"Topic {idx}", "summary": f"S{idx}"})
                with pg._tx() as cur:
                    cur.execute(
                        "UPDATE memory_l2 SET updated_at = NOW() + (%s * INTERVAL '1 second') WHERE session_id = %s",
                        (idx * 10, sid),
                    )
            rows = pg.recent_l2_summaries(days=1, limit=2)
            got_ids = [r["session_id"] for r in rows]
            self.assertEqual(got_ids, [ids[1], ids[2]])
        finally:
            with pg._tx() as cur:
                cur.execute("DELETE FROM memory_l2 WHERE session_id = ANY(%s)", (ids,))


if __name__ == "__main__":
    unittest.main()
