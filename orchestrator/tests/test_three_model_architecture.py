"""Unit and live E2E tests for the 3-model Alfred architecture:
- Bocian S 1.01 (Node 1, 24/7): interactive voice responses & HA control
- Gemma-4-12B (Node 0, 24/7): L1->L2, hourly L3 + pgvector embeddings, nightly router training, vision OCR
- Qwen3.8-Flash-Next (profile: night, Sunday 03:30): deep 90-day weekly dreaming (with Gemma fallback)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import unittest
import uuid

from orchestrator.dreaming import DreamingJob
from orchestrator.embeddings import HashingPolishEmbedder, create_default_embedder, default_embedder_paths
from orchestrator.ha_client import DEFAULT_HA_TOOLS_SCHEMA
from orchestrator.llm_client import LocalLLMClient
from orchestrator.privacy import HouseMode, PrivacyState
from orchestrator.safety import SafetyPolicy
from orchestrator.scheduler import CronSchedule
from orchestrator.turn_handler import TurnHandler


class TestThreeModelRoutingAndSchedule(unittest.TestCase):
    def test_all_skills_route_to_intended_model_slot(self) -> None:
        from orchestrator.llm_client import prompt_loader  # noqa: PLC0415

        client = LocalLLMClient(
            continuous_url="http://bocian:8080",
            vision_url="http://gemma:8080",
            weekly_url="http://qwen-flash:8080",
        )
        bocian_skills = {
            "by-the-way",
            "house-control",
            "morning-briefing",
            "relative-date",
            "wingman-hint",
        }
        gemma_and_night_skills = {
            "l2-topic-change",
            "l2-update",
            "l3-facts",
            "knowledge-consolidation",
            "message-digest",
            "needs-action-today",
            "query-routing",
            "receipt-reading",
            "voice-note",
            "weekly-dreaming",
        }

        for sk in sorted(bocian_skills | gemma_and_night_skills):
            skill_obj = prompt_loader.load_skill(sk)
            if skill_obj.meta["output"] == "tool_calls":
                inp = {
                    "facts": "brak",
                    "speaker": "Przemek",
                    "now": "2027-04-06 10:00",
                    "presence": "Przemek",
                    "house_mode": "SOLO_PRZEMEK",
                    "mode_rules": "",
                    "question": "Włącz światło",
                }
            else:
                inp = {k: "test" for k in skill_obj.meta.get("inputs", [])}
            slot, _body = client.build_skill_request(sk, inp)
            expected = "night" if sk in gemma_and_night_skills else "continuous"
            self.assertEqual(slot, expected, f"{sk} should route to {expected}")

    def test_cron_schedule_hourly_nightly_and_sunday_weekly(self) -> None:
        sched = CronSchedule()
        # Regular daytime hour at XX:05 -> hourly_l3
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 6, 10, 5)), ["hourly_l3"])
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 6, 10, 5)), [])  # idempotent within hour
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 6, 11, 5)), ["hourly_l3"])

        # Nightly hour 03:00 -> nightly; 03:05 skips hourly_l3 so it never collides with nightly/weekly
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 11, 3, 0)), ["nightly"])
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 11, 3, 5)), [])
        # Sunday 03:30 -> weekly 90-day dreaming (Qwen3.8-Flash-Next swap)
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 11, 3, 30)), ["weekly"])
        # Monday 03:30 -> not Sunday
        self.assertEqual(sched.due_jobs(dt.datetime(2027, 4, 12, 3, 30)), [])

        # External Docker weekly-scheduler mode (ALFRED_WEEKLY_EXTERNAL=1): skip in-container weekly
        sched_ext = CronSchedule(weekly_enabled=False)
        self.assertEqual(sched_ext.due_jobs(dt.datetime(2027, 4, 11, 3, 0)), ["nightly"])
        self.assertEqual(sched_ext.due_jobs(dt.datetime(2027, 4, 11, 3, 30)), [])

    def test_warmup_bocian_kv_cache_warms_both_ha_tools_and_plain_voice(self) -> None:
        client = LocalLLMClient(continuous_url="http://bocian:8080", vision_url="http://gemma:8080")
        sent: list[tuple[str, dict]] = []

        def _fake_post(url: str, body, *, lock_key: str):
            sent.append((url, dict(body)))
            return {"timings": {"prompt_n": 100, "cache_n": 0}}

        client._post_chat = _fake_post  # type: ignore[method-assign]
        res = client.warmup_bocian_kv_cache(tools_schema=DEFAULT_HA_TOOLS_SCHEMA)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][0], "http://bocian:8080")
        self.assertEqual(sent[0][1].get("tools"), DEFAULT_HA_TOOLS_SCHEMA)
        self.assertTrue(sent[0][1].get("cache_prompt"))
        self.assertEqual(sent[0][1].get("max_tokens"), 1)
        self.assertNotIn("tools", sent[1][1])
        self.assertTrue(sent[1][1].get("cache_prompt"))
        self.assertIn("house_control", res)
        self.assertIn("local_voice", res)

    def test_default_embedder_discovery_and_hashing_override(self) -> None:
        prev = os.environ.get("ALFRED_EMBEDDER")
        try:
            os.environ["ALFRED_EMBEDDER"] = "hashing"
            emb = create_default_embedder()
            self.assertIsInstance(emb, HashingPolishEmbedder)
            self.assertEqual(emb.dim, 1024)
        finally:
            if prev is None:
                os.environ.pop("ALFRED_EMBEDDER", None)
            else:
                os.environ["ALFRED_EMBEDDER"] = prev

        # Discovery helper returns valid file pair or None cleanly
        found = default_embedder_paths()
        if found is not None:
            self.assertTrue(found[0].is_file())
            self.assertTrue(found[1].is_file())

    def test_hourly_l3_indexes_pgvector_embeddings_immediately(self) -> None:
        class _FakeLLM:
            def run_skill(self, skill_name, inputs):
                assert skill_name == "knowledge-consolidation"
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "new_facts": [
                                            {
                                                "content": "Romek ma wizytę u dentysty dr. Nowaka w piątek o 15:00.",
                                                "about": "Romek",
                                                "category": "health",
                                                "scope": "HOUSEHOLD",
                                                "secret_cue": None,
                                            }
                                        ],
                                        "updates": [],
                                        "entities": [],
                                        "relations": [],
                                    }
                                )
                            }
                        }
                    ]
                }

        class _FakePG:
            def __init__(self) -> None:
                self.hours_requested: list[int] = []
                self.saved_facts: list[tuple[int, str]] = []
                self.embeddings: dict[int, list[float]] = {}
                self.jobs: list[dict] = []

            def recent_l2_summaries(self, *, days: int = 1, hours: int | None = None, limit: int = 100):
                if hours is not None:
                    self.hours_requested.append(hours)
                return [{"zone": "kuchnia", "topic": "Dentysta", "summary": "Umówiono Romka do dentysty w piątek o 15:00."}]

            def recent_l3_facts(self, *, days: int = 90, limit: int = 200):
                return []

            def save_l3_fact_candidate(self, **kwargs) -> int:
                fid = len(self.saved_facts) + 1
                self.saved_facts.append((fid, kwargs["content"]))
                return fid

            def set_l3_embedding(self, fact_id: int, vec: list[float]) -> None:
                self.embeddings[fact_id] = vec

            def upsert_kg_entity(self, **_kw):
                pass

            def upsert_kg_relation(self, **_kw):
                pass

            def record_kb_job(self, **kwargs) -> int:
                self.jobs.append(kwargs)
                return len(self.jobs)

        pg = _FakePG()
        job = DreamingJob(llm=_FakeLLM(), pg=pg, embedder=HashingPolishEmbedder())  # type: ignore[arg-type]
        stats = job.run_hourly_l3(lookback_hours=1)
        self.assertEqual(pg.hours_requested, [1])
        self.assertEqual(stats["new_facts"], 1)
        self.assertIn(1, pg.embeddings)
        self.assertEqual(len(pg.embeddings[1]), 1024)
        self.assertEqual(pg.jobs[-1]["kind"], "hourly")


@unittest.skipUnless(os.environ.get("ALFRED_LIVE_TESTS") == "1", "Set ALFRED_LIVE_TESTS=1 for full 3-model live E2E")
class TestLiveThreeModelSameDayFlow(unittest.TestCase):
    def test_live_gemma_hourly_l3_pgvector_to_bocian_same_day_answer(self) -> None:
        """Real live E2E on running Gemma (:8445), Bocian (:8443), and PostgreSQL pgvector:
        1. Morning L2 summary saved in Postgres
        2. Gemma runs `run_hourly_l3(lookback_hours=1)` -> extracts L3 fact + 1024-dim pgvector embedding
        3. Afternoon query via TurnHandler (Bocian :8443) retrieves fresh L3 via pgvector and answers accurately!
        """
        from orchestrator.storage import PostgresStore  # noqa: PLC0415

        pg = PostgresStore()
        llm = LocalLLMClient()
        emb = HashingPolishEmbedder()
        sess_id = f"e2e_hourly_{uuid.uuid4().hex[:8]}"
        created_fact_ids: list[int] = []

        try:
            # 1. Insert morning L2 summary (unique unmistakable detail: dr. Kaczmarek, czwartek 16:30)
            pg.upsert_l2_state(
                session_id=sess_id,
                zone="kuchnia",
                state={
                    "participants": ["przemek", "marta"],
                    "active_topic": "Wizyta u okulisty Romka",
                    "positions": {},
                    "rolling_summary": (
                        "Przemek poinformował Martę, że zapisał Romka do nowego stałego okulisty "
                        "dr. Kaczmarka przy ul. Hallera — pierwsza wizyta w przyszły czwartek 7 stycznia 2027 o godzinie 16:30."
                    ),
                },
            )

            # 2. Gemma-4-12B runs hourly L3 consolidation + pgvector indexing
            dreaming = DreamingJob(llm=llm, pg=pg, embedder=emb)
            stats = dreaming.run_hourly_l3(lookback_hours=1)
            self.assertGreaterEqual(stats["new_facts"], 1)

            # Retrieve freshly indexed facts via hybrid pgvector + FTS search (including unconfirmed daytime candidates)
            hits = pg.search_memory_l3(
                "Kiedy Romek ma okulistę?",
                limit=5,
                include_unconfirmed=True,
                query_embedding=emb.embed_query("Kiedy Romek ma okulistę?"),
            )
            created_fact_ids = [f.fact_id for f in hits if "Kaczmar" in f.content or "okulist" in f.content.lower()]
            self.assertTrue(created_fact_ids, f"Expected fresh L3 fact from Gemma hourly job, got: {hits}")

            # 3. Afternoon voice turn answered by Bocian (:8443) using the fresh same-day L3 fact
            th = TurnHandler(local_llm=llm, safety=SafetyPolicy(), pg=pg)
            res = th.handle_turn(
                question="Kiedy Romek ma wizytę u okulisty?",
                requester_id="przemek",
                speaker_name="Przemek",
                zone="salon",
                channel="public",
                privacy=PrivacyState(mode=HouseMode.FAMILY, present_ids=frozenset({"przemek", "marta"})),
                l3_candidates=hits,
            )
            self.assertEqual(res.backend, "bocian")
            self.assertTrue(
                "16:30" in res.text or "czwartek" in res.text.lower() or "kaczmar" in res.text.lower(),
                f"Bocian should use the same-day L3 fact in its answer, got: {res.text!r}",
            )
        finally:
            with pg._connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM memory_l2 WHERE session_id = %s", (sess_id,))
                if created_fact_ids:
                    cur.execute("DELETE FROM memory_l3 WHERE fact_id = ANY(%s)", (created_fact_ids,))
                cur.execute("DELETE FROM kb_jobs WHERE kind = 'hourly' AND finished_at >= NOW() - INTERVAL '5 minutes'")


if __name__ == "__main__":
    unittest.main()
