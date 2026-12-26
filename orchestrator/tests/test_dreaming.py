"""Unit tests for DreamingJob (nightly router training + consolidation, weekly 90-day lookback)."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from orchestrator.classifier import AdaptiveQueryClassifier, RouteTarget
from orchestrator.dreaming import DreamingJob
from orchestrator.privacy import L3Fact


class _FakePG:
    def __init__(self) -> None:
        self.queue = [(1, "Ile kosztuje bilet miesięczny we Wrocławiu?")]
        self.processed: list[int] = []
        self.saved_examples: list[tuple[str, str]] = []
        self.saved_l3: list[dict] = []
        self.entities: list[tuple[str, str]] = []
        self.relations: list[tuple[str, str, str]] = []
        self.jobs: list[dict] = []
        self.saved_l2: list[dict] = []
        self.marked_compressed: list[tuple[list[int], str | None]] = []
        self.uncompressed_batches: list[dict] = []

    def pop_pending_router_samples(self, *, limit: int = 50):
        return self.queue[:limit]

    def mark_router_sample_processed(self, sample_id: int):
        self.processed.append(sample_id)

    def save_router_example(self, query_text: str, label: str, *, source: str = "gemma"):
        self.saved_examples.append((query_text, label))

    def recent_l2_summaries(self, *, days: int = 1, hours: int | None = None, limit: int = 100):
        return [{"zone": "salon", "topic": "ferie", "summary": "Wyjazd do Szklarskiej Poręby", "updated_at": "2027-02-01"}]

    def fetch_uncompressed_chat_batches(self, *, max_batches: int = 12, max_msgs_per_batch: int = 30, platform=None, gap_days: int = 7):
        return list(self.uncompressed_batches[:max_batches])

    def upsert_l2_state(self, *, session_id: str, zone: str, state, embedding=None):
        self.saved_l2.append({"session_id": session_id, "zone": zone, "state": dict(state), "embedding": embedding})

    def mark_messages_compressed_to_l2(self, msg_ids, l2_session_id):
        ids = list(msg_ids)
        self.marked_compressed.append((ids, l2_session_id))
        # Remove processed messages so repeated calls are idempotent
        done = set(ids)
        self.uncompressed_batches = [
            b for b in self.uncompressed_batches if not any(m["msg_id"] in done for m in b["messages"])
        ]
        return len(ids)

    def recent_l3_facts(self, *, days: int = 90, limit: int = 200):
        return [L3Fact(101, "HOUSEHOLD", "Romek chodzi na basen we wtorki.", "marta")]

    def save_l3_fact_candidate(self, **kw):
        self.saved_l3.append(kw)
        return len(self.saved_l3)

    def upsert_kg_entity(self, *, kind: str, name: str, aliases=None, scope="HOUSEHOLD"):
        self.entities.append((kind, name))

    def upsert_kg_relation(self, *, subject: str, predicate: str, obj: str, scope="HOUSEHOLD"):
        self.relations.append((subject, predicate, obj))

    def record_kb_job(self, *, kind: str, lookback_days: int, stats, status="done"):
        self.jobs.append({"kind": kind, "lookback_days": lookback_days, "stats": stats, "status": status})
        return len(self.jobs)


class _FakeLLM:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def run_skill(self, skill_name, inputs, **_kw):
        self.calls.append(skill_name)
        if skill_name == "l2-update":
            l2_out = {
                "zone": "chat:whatsapp",
                "participants": ["Tomek", "Przemek"],
                "topic": "OknoPlast — wycena okien",
                "decisions": ["Wybrano firmę OknoPlast z Wrocławia, montaż 15 maja."],
                "tasks": [{"who": "Przemek", "what": "potwierdzić zaliczkę", "when": "piątek"}],
                "open_questions": [],
                "positions": [],
            }
            return {"choices": [{"message": {"content": json.dumps(l2_out, ensure_ascii=False)}}]}
        assert skill_name in ("knowledge-consolidation", "weekly-dreaming")
        payload = {
            "new_facts": [{
                "content": "Ferie w Szklarskiej Porębie.",
                "about": "ferie",
                "category": "events",
                "scope": "HOUSEHOLD",
                "secret_cue": None,
            }],
            "updates": [],
            "relations": [{"subject": "Przemek", "predicate": "jedzie do", "object": "Szklarska Poręba"}],
        }
        if skill_name == "weekly-dreaming":
            payload["entity_merges"] = [{"canonical": "Katarzyna Nowak", "alias": "Kasia", "kind": "person"}]
        else:
            payload["entities"] = [{"name": "Szklarska Poręba", "kind": "place", "aliases": []}]
        return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


class TestDreamingJob(unittest.TestCase):
    def test_nightly_trains_classifier_and_consolidates(self) -> None:
        pg = _FakePG()
        clf = AdaptiveQueryClassifier()
        job = DreamingJob(llm=_FakeLLM(), pg=pg, classifier=clf)
        with patch.object(clf, "label_with_gemma", return_value=RouteTarget.GEMINI_GENERAL):
            stats = job.run_nightly()
        self.assertEqual(stats["router_labeled"], 1)
        self.assertEqual(pg.processed, [1])
        self.assertEqual(pg.saved_examples[0][1], "GEMINI_GENERAL")
        self.assertEqual(stats["new_facts"], 1)
        self.assertEqual(stats["entities"], 1)
        self.assertEqual(stats["relations"], 1)
        self.assertEqual(pg.jobs[-1]["kind"], "nightly")
        self.assertEqual(pg.jobs[-1]["lookback_days"], 1)

    def test_weekly_deep_uses_90_day_lookback(self) -> None:
        pg = _FakePG()
        job = DreamingJob(llm=_FakeLLM(), pg=pg)
        stats = job.run_weekly_deep(lookback_days=90)
        self.assertEqual(stats["new_facts"], 1)
        self.assertEqual(pg.jobs[-1]["kind"], "weekly")
        self.assertEqual(pg.jobs[-1]["lookback_days"], 90)

    def test_weekly_url_falls_back_to_gemma_when_qwen_flash_unavailable(self) -> None:
        from orchestrator.llm_client import LocalLLMClient  # noqa: PLC0415

        called_urls: list[str] = []
        client = LocalLLMClient(
            continuous_url="http://bocian:8080",
            vision_url="http://gemma:8080",
            weekly_url="http://qwen-flash:8080",
        )

        def fake_post(url: str, body, *, lock_key: str):
            called_urls.append(url)
            if url == "http://qwen-flash:8080":
                raise ConnectionRefusedError("qwen-flash offline")
            return {"choices": [{"message": {"content": "{}"}}]}

        client._post_chat = fake_post  # type: ignore[method-assign]
        res = client.run_skill(
            "weekly-dreaming",
            {"window": "90d", "l2_history": "brak", "existing_facts": "brak", "existing_entities": "brak"},
        )
        self.assertEqual(called_urls, ["http://qwen-flash:8080", "http://gemma:8080"])
        self.assertIn("choices", res)

    def test_compress_chat_messages_to_l2_and_hourly_l3_idempotent(self) -> None:
        pg = _FakePG()
        pg.uncompressed_batches = [
            {
                "platform": "whatsapp",
                "chat_id": "!room_tomek:alfred.local",
                "chat_name": "Tomek",
                "is_group": False,
                "owner_user_id": "przemek",
                "messages": [
                    {"msg_id": 10, "platform": "whatsapp", "chat_id": "!room_tomek:alfred.local", "chat_name": "Tomek", "sender_name": "Tomek", "content": "Rozmawiałem z OknoPlast z Wrocławia, montaż 15 maja.", "sent_at": "2026-12-20T10:00:00+00:00"},
                    {"msg_id": 11, "platform": "whatsapp", "chat_id": "!room_tomek:alfred.local", "chat_name": "Tomek", "sender_name": "Przemek", "content": "Super, potwierdzę zaliczkę w piątek.", "sent_at": "2026-12-20T10:05:00+00:00"},
                ],
            },
            {
                "platform": "whatsapp",
                "chat_id": "!room_img:alfred.local",
                "chat_name": "Memes",
                "is_group": True,
                "owner_user_id": "przemek",
                "messages": [
                    {"msg_id": 12, "platform": "whatsapp", "chat_id": "!room_img:alfred.local", "chat_name": "Memes", "sender_name": "Kuba", "content": "[obraz]", "sent_at": "2026-12-20T11:00:00+00:00"},
                ],
            },
        ]
        llm = _FakeLLM()
        job = DreamingJob(llm=llm, pg=pg)
        res = job.run_hourly_l3(lookback_hours=1)
        chat_st = res["chat_l2"]
        self.assertEqual(chat_st["batches_processed"], 2)
        self.assertEqual(chat_st["messages_compressed"], 3)
        self.assertEqual(chat_st["l2_sessions_created"], 1)
        self.assertEqual(chat_st["skipped_trivial"], 1)
        # Only substantive chat called Gemma l2-update; trivial [obraz] batch skipped LLM!
        self.assertEqual(llm.calls.count("l2-update"), 1)
        self.assertEqual(llm.calls.count("knowledge-consolidation"), 1)
        self.assertEqual(len(pg.saved_l2), 1)
        self.assertEqual(pg.saved_l2[0]["zone"], "chat:whatsapp")
        self.assertTrue(pg.saved_l2[0]["session_id"].startswith("l2:chat:whatsapp:"))
        self.assertIsNotNone(pg.saved_l2[0]["embedding"])
        self.assertEqual(pg.marked_compressed[0][0], [10, 11])
        self.assertEqual(pg.marked_compressed[1], ([12], None))
        # Second call is 100% idempotent (0 batches left!)
        res2 = job.compress_chat_messages_to_l2()
        self.assertEqual(res2["batches_processed"], 0)


if __name__ == "__main__":
    unittest.main()
